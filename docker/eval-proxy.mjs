import fs from "node:fs";
import http from "node:http";
import https from "node:https";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { URL } from "node:url";

const DEFAULT_PORT = 8080;
const DEFAULT_IDLE_TIMEOUT_SEC = 120;
const HEADERS_TIMEOUT_MS = 30_000;
const MAX_CAPTURE_BYTES = 8 * 1024 * 1024;
const MAX_LOG_PATH_LEN = 120;

const MODE = process.env.EVAL_PROXY_MODE || "proxy";
const CAPTURE_DIR = process.env.EVAL_CAPTURE_DIR || "/capture";
const API_KEY = process.env.EVAL_API_KEY || "";
const UPSTREAM_RAW = process.env.EVAL_UPSTREAM_URL || "";

const HOP_BY_HOP = new Set([
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "proxy-connection",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
]);

const CREDENTIAL_HEADERS = new Set([
  "authorization",
  "x-api-key",
  "api-key",
  "x-goog-api-key",
  "anthropic-auth-token",
]);

const STRIP_REQ_ONLY = new Set(["host", ...CREDENTIAL_HEADERS]);
const STRIP_RES_ONLY = new Set(CREDENTIAL_HEADERS);
const CLOSE_ON_ERROR_STATUS = new Set([403, 413, 502, 504]);

function parsePort(raw) {
  const text = (raw ?? String(DEFAULT_PORT)).trim();
  if (!/^\d+$/.test(text)) {
    throw new Error("EVAL_PROXY_PORT must be an integer between 0 and 65535");
  }
  const value = Number(text);
  if (!Number.isInteger(value) || value < 0 || value > 65535) {
    throw new Error("EVAL_PROXY_PORT must be an integer between 0 and 65535");
  }
  return value;
}

function parseIdleTimeoutMs(raw) {
  const text = (raw ?? String(DEFAULT_IDLE_TIMEOUT_SEC)).trim();
  const seconds = Number(text);
  if (!Number.isFinite(seconds) || seconds <= 0) {
    throw new Error("EVAL_PROXY_IDLE_TIMEOUT_SEC must be a positive finite number");
  }
  return Math.max(1, Math.round(seconds * 1000));
}

function normalizeBasePath(pathname) {
  const clean = (pathname || "").replace(/\/+$/, "");
  if (clean === "" || clean === "/") {
    return "";
  }
  if (clean.includes("..") || clean.includes("\\") || /%2e/i.test(clean)) {
    throw new Error("EVAL_UPSTREAM_URL base path must not contain traversal characters");
  }
  return clean;
}

function parseUpstream(raw) {
  if (!raw || raw.includes("?") || raw.includes("#") || /[\x00-\x1f\x7f\s]/.test(raw)) {
    throw new Error("EVAL_UPSTREAM_URL must not be empty or contain query, fragment, or control characters");
  }
  let parsed;
  try {
    parsed = new URL(raw);
  } catch {
    throw new Error("Invalid EVAL_UPSTREAM_URL");
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error("EVAL_UPSTREAM_URL must use http or https");
  }
  const afterScheme = raw.slice(parsed.protocol.length + 2);
  const authority = afterScheme.split("/", 1)[0];
  if (
    !parsed.hostname ||
    parsed.username ||
    parsed.password ||
    authority.includes("@") ||
    parsed.search ||
    parsed.hash
  ) {
    throw new Error("EVAL_UPSTREAM_URL must not contain userinfo, query, or fragment");
  }
  normalizeBasePath(parsed.pathname);
  return parsed;
}

function resolveBindHost() {
  const explicit = (process.env.EVAL_PROXY_BIND_HOST || "").trim();
  if (explicit) {
    if (explicit === "0.0.0.0" || explicit === "::" || explicit === "::0") {
      throw new Error("EVAL_PROXY_BIND_HOST must not be a wildcard address");
    }
    if (net.isIP(explicit) !== 4) {
      throw new Error("EVAL_PROXY_BIND_HOST must be an IPv4 address");
    }
    return explicit;
  }
  const addrs = [];
  for (const entries of Object.values(os.networkInterfaces())) {
    for (const info of entries || []) {
      if (info.family === "IPv4" && !info.internal) {
        addrs.push(info.address);
      }
    }
  }
  if (addrs.length !== 1) {
    throw new Error(`Expected 1 non-loopback IPv4 interface at startup, found ${addrs.length}`);
  }
  return addrs[0];
}

function collectStripSet(headers, extra = null) {
  const strip = new Set(HOP_BY_HOP);
  if (extra) {
    for (const key of extra) {
      strip.add(key);
    }
  }
  const conn = headers["connection"];
  const raw = Array.isArray(conn) ? conn.join(",") : conn || "";
  for (const token of raw.split(",")) {
    const clean = token.trim().toLowerCase();
    if (clean) {
      strip.add(clean);
    }
  }
  return strip;
}

function filterHeaders(headers, stripSet) {
  const out = {};
  for (const [key, value] of Object.entries(headers)) {
    if (!stripSet.has(key.toLowerCase()) && value !== undefined) {
      out[key] = value;
    }
  }
  return out;
}

function sanitizeLogPath(raw) {
  let clean = String(raw || "/").replace(/[\x00-\x1f\x7f]/g, "?");
  if (API_KEY) {
    clean = clean.split(API_KEY).join("[REDACTED]");
  }
  return clean.slice(0, MAX_LOG_PATH_LEN);
}

function sanitizeLogMethod(method) {
  return String(method || "UNKNOWN").replace(/[^A-Z0-9_-]/gi, "?").slice(0, 16);
}

function logStart(method, reqPath) {
  process.stderr.write(
    `${new Date().toISOString()} ${sanitizeLogMethod(method)} ${sanitizeLogPath(reqPath)} START\n`,
  );
}

function logAccess(method, reqPath, status, startMs, bytesOut) {
  const durMs = Math.round(Date.now() - startMs);
  process.stderr.write(
    `${new Date().toISOString()} ${sanitizeLogMethod(method)} ${sanitizeLogPath(reqPath)} ${status} ${durMs}ms ${bytesOut}B\n`,
  );
}

function sendJson(res, status, obj, method, reqPath, startMs, logOnce, onFlushed = null) {
  if (res.headersSent || res.writableEnded || res.destroyed) {
    logOnce(status, 0);
    if (onFlushed) {
      onFlushed();
    }
    return;
  }
  const body = Buffer.from(JSON.stringify(obj));
  const headers = {
    "Content-Type": "application/json",
    "Content-Length": String(body.length),
  };
  if (CLOSE_ON_ERROR_STATUS.has(status)) {
    headers["Connection"] = "close";
  }
  res.writeHead(status, headers);
  if (onFlushed) {
    res.end(body, onFlushed);
  } else {
    res.end(body);
  }
  logOnce(status, body.length);
}

function isForbiddenTarget(rawUrl) {
  if (!rawUrl || !rawUrl.startsWith("/") || rawUrl.startsWith("//")) {
    return true;
  }
  return (
    rawUrl.includes("?") ||
    rawUrl.includes("#") ||
    rawUrl.includes("..") ||
    rawUrl.includes("\\") ||
    /%2e/i.test(rawUrl) ||
    /%2f/i.test(rawUrl) ||
    /%5c/i.test(rawUrl) ||
    /[\x00-\x1f\x7f]/.test(rawUrl)
  );
}

function writeCaptureAtomically(parsed) {
  const systemMsgs = Array.isArray(parsed.messages)
    ? parsed.messages
        .filter((m) => m && typeof m === "object" && m.role === "system")
        .map((m) => ({ role: "system", content: m.content ?? "" }))
    : [];
  const sanitized = {
    messages: systemMsgs,
    tools: Array.isArray(parsed.tools) ? parsed.tools : [],
  };
  if (
    parsed.thinking &&
    typeof parsed.thinking === "object" &&
    !Array.isArray(parsed.thinking)
  ) {
    sanitized.thinking = parsed.thinking;
  }
  if (typeof parsed.reasoning_effort === "string") {
    sanitized.reasoning_effort = parsed.reasoning_effort;
  }
  const tmpName = `.request.json.${process.pid}.${Date.now()}.tmp`;
  const tmpPath = path.join(CAPTURE_DIR, tmpName);
  const dstPath = path.join(CAPTURE_DIR, "request.json");
  try {
    fs.writeFileSync(tmpPath, JSON.stringify(sanitized), "utf-8");
    fs.renameSync(tmpPath, dstPath);
  } catch (err) {
    try {
      fs.unlinkSync(tmpPath);
    } catch {
      // Ignore cleanup errors when atomic write failed.
    }
    throw err;
  }
}

function handleCaptureRequest(req, res, routeKey, basePath, method, normalizedPath, startMs, logOnce) {
  const chunks = [];
  let totalBytes = 0;
  let finished = false;

  const respondTooLarge = () => {
    if (finished) {
      return;
    }
    finished = true;
    chunks.length = 0;
    req.pause();
    sendJson(
      res,
      413,
      { error: "request body too large" },
      method,
      normalizedPath,
      startMs,
      logOnce,
      () => {
        if (!req.destroyed) {
          req.destroy();
        }
      },
    );
  };

  req.on("data", (chunk) => {
    if (finished) {
      return;
    }
    totalBytes += chunk.length;
    if (totalBytes > MAX_CAPTURE_BYTES) {
      respondTooLarge();
      return;
    }
    chunks.push(chunk);
  });
  req.on("error", () => {
    if (!finished && !res.writableEnded) {
      res.destroy();
    }
    logOnce(400, 0);
  });
  res.on("error", () => {
    req.destroy();
  });
  req.on("end", () => {
    if (finished) {
      return;
    }
    finished = true;
    if (routeKey === `POST ${basePath}/chat/completions`) {
      try {
        const parsed = JSON.parse(Buffer.concat(chunks).toString("utf-8"));
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
          writeCaptureAtomically(parsed);
        }
      } catch {
        // Malformed JSON is rejected with 400 without crashing the proxy.
      }
    }
    sendJson(
      res,
      400,
      { error: { message: "static setup report capture", type: "invalid_request_error" } },
      method,
      normalizedPath,
      startMs,
      logOnce,
    );
  });
}

function handleForwardRequest(req, res, upstream, idleTimeoutMs, method, normalizedPath, startMs, logOnce) {
  const reqStrip = collectStripSet(req.headers, STRIP_REQ_ONLY);
  const fwdHeaders = filterHeaders(req.headers, reqStrip);
  fwdHeaders["host"] = upstream.host;
  fwdHeaders["authorization"] = `Bearer ${API_KEY}`;

  const transport = upstream.protocol === "https:" ? https : http;
  const defaultPort = upstream.protocol === "https:" ? 443 : 80;
  let upstreamStatus = 502;
  let bytesOut = 0;
  let timedOut = false;

  const upReq = transport.request(
    {
      protocol: upstream.protocol,
      hostname: upstream.hostname,
      port: upstream.port ? Number(upstream.port) : defaultPort,
      method,
      path: normalizedPath,
      headers: fwdHeaders,
      timeout: idleTimeoutMs,
    },
    (upRes) => {
      upstreamStatus = upRes.statusCode || 502;
      const resStrip = collectStripSet(upRes.headers, STRIP_RES_ONLY);
      const resHeaders = filterHeaders(upRes.headers, resStrip);
      res.writeHead(upstreamStatus, resHeaders);
      res.flushHeaders();
      upRes.on("data", (chunk) => {
        bytesOut += chunk.length;
      });
      upRes.on("aborted", () => {
        if (!res.writableEnded) {
          res.destroy();
        }
        logOnce(upstreamStatus, bytesOut);
      });
      upRes.on("error", () => {
        if (!res.writableEnded) {
          res.destroy();
        }
        logOnce(upstreamStatus, bytesOut);
      });
      upRes.on("end", () => {
        logOnce(upstreamStatus, bytesOut);
      });
      upRes.on("close", () => {
        if (!upRes.complete && !res.writableEnded) {
          res.destroy();
        }
        logOnce(upstreamStatus, bytesOut);
      });
      upRes.pipe(res);
    },
  );

  upReq.on("timeout", () => {
    timedOut = true;
    upReq.destroy();
    if (!res.headersSent) {
      sendJson(res, 504, { error: "upstream timeout" }, method, normalizedPath, startMs, logOnce);
    } else {
      res.destroy();
      logOnce(upstreamStatus, bytesOut);
    }
  });
  upReq.on("error", () => {
    if (timedOut) {
      return;
    }
    if (!res.headersSent) {
      sendJson(res, 502, { error: "upstream error" }, method, normalizedPath, startMs, logOnce);
    } else {
      res.destroy();
      logOnce(upstreamStatus, bytesOut);
    }
  });
  req.on("error", () => {
    upReq.destroy();
    logOnce(res.headersSent ? upstreamStatus : 400, bytesOut);
  });
  res.on("error", () => {
    upReq.destroy();
    logOnce(res.headersSent ? upstreamStatus : 499, bytesOut);
  });
  res.on("close", () => {
    if (!res.writableEnded) {
      upReq.destroy();
      logOnce(res.headersSent ? upstreamStatus : 499, bytesOut);
    }
  });
  req.pipe(upReq);
}

let listenPort;
let idleTimeoutMs;
let bindHost;
let upstream;
let basePath;

try {
  if (MODE !== "proxy" && MODE !== "capture") {
    throw new Error("EVAL_PROXY_MODE must be 'proxy' or 'capture'");
  }
  listenPort = parsePort(process.env.EVAL_PROXY_PORT);
  idleTimeoutMs = parseIdleTimeoutMs(process.env.EVAL_PROXY_IDLE_TIMEOUT_SEC);
  bindHost = resolveBindHost();
  if (MODE === "proxy") {
    if (!API_KEY) {
      throw new Error("EVAL_API_KEY must be set in proxy mode");
    }
    upstream = parseUpstream(UPSTREAM_RAW);
    basePath = normalizeBasePath(upstream.pathname);
  } else {
    upstream = null;
    basePath = normalizeBasePath(process.env.EVAL_PROXY_BASE_PATH || "/v1");
  }
} catch (err) {
  process.stderr.write(`eval-proxy configuration error: ${err.message}\n`);
  process.exit(1);
}

const ALLOWED_ROUTES = new Set([
  `POST ${basePath}/chat/completions`,
  `POST ${basePath}/responses`,
  `POST ${basePath}/messages`,
  `GET ${basePath}/models`,
]);

const server = http.createServer((req, res) => {
  const startMs = Date.now();
  const method = (req.method || "").toUpperCase();
  if (req.socket.localAddress && req.socket.localAddress !== bindHost) {
    req.socket.destroy();
    return;
  }

  let logged = false;
  const rawUrl = req.url || "";
  const logOnce = (status, bytesOut) => {
    if (logged) {
      return;
    }
    logged = true;
    logAccess(method, rawUrl, status, startMs, bytesOut);
  };

  if (isForbiddenTarget(rawUrl)) {
    sendJson(res, 403, { error: "forbidden target" }, method, rawUrl, startMs, logOnce);
    return;
  }

  const normalizedPath = rawUrl.replace(/\/+$/, "") || "/";
  const routeKey = `${method} ${normalizedPath}`;

  if (!ALLOWED_ROUTES.has(routeKey)) {
    sendJson(res, 403, { error: "path not allowed" }, method, normalizedPath, startMs, logOnce);
    return;
  }

  logStart(method, normalizedPath);

  if (MODE === "capture") {
    handleCaptureRequest(req, res, routeKey, basePath, method, normalizedPath, startMs, logOnce);
    return;
  }

  handleForwardRequest(req, res, upstream, idleTimeoutMs, method, normalizedPath, startMs, logOnce);
});

server.headersTimeout = HEADERS_TIMEOUT_MS;
server.requestTimeout = 0;
server.timeout = 0;

server.on("connect", (_req, socket) => {
  socket.destroy();
});
server.on("upgrade", (_req, socket) => {
  socket.destroy();
});
server.on("clientError", (_err, socket) => {
  if (!socket.destroyed) {
    socket.destroy();
  }
});
server.on("error", (err) => {
  process.stderr.write(`eval-proxy listen error: ${err.message}\n`);
  process.exit(1);
});

server.listen(listenPort, bindHost, () => {
  const addr = server.address();
  const actualPort = typeof addr === "object" && addr ? addr.port : listenPort;
  process.stderr.write(`READY ${bindHost}:${actualPort}\n`);
});
