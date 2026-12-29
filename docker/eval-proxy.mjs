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
const MAX_PIN_BYTES = 64 * 1024 * 1024;
const MAX_LOG_VALUE_LEN = 40;
const MAX_LOG_SETUP_LEN = 60;
const SETUP_HEADER = "x-eval-setup";
// Fields the runner pins for every chat completion: a value is enforced (added when
// missing, replaced when different), null means the field must be absent.
const PINNED_FIELDS = ["model", "reasoning_effort", "thinking", "temperature", "top_p", "max_tokens"];
// Top-level keys of the stock chat completion. pi 1.10.0 is pinned in the image, so
// this set is fixed; with a pin active every other key is removed, and a knob that
// is missing from a deny-list cannot slip through.
const STOCK_BODY_KEYS = [
  "model",
  "messages",
  "stream",
  "stream_options",
  "store",
  "tools",
  "reasoning_effort",
];
const ALLOWED_MAX_TOKENS_FIELDS = ["max_tokens", "max_completion_tokens"];

const MODE = process.env.EVAL_PROXY_MODE || "proxy";
const CAPTURE_DIR = process.env.EVAL_CAPTURE_DIR || "/capture";
const API_KEY = process.env.EVAL_API_KEY || "";
const UPSTREAM_RAW = process.env.EVAL_UPSTREAM_URL || "";
const PIN_RAW = process.env.EVAL_PIN || "";

// The flat-rate slot allows one in-flight request per key. Two parallel jobs on one
// key meet "429 Concurrency limit reached"; the agent retries three times with
// eight seconds and then gives the run up. The proxy waits and sends again, so the
// run never sees the 429. Delay and attempts can be set for tests.
const RETRY_429_DELAY_MS = Number(process.env.EVAL_PROXY_429_DELAY_MS ?? 400_000);
const RETRY_429_ATTEMPTS = Number(process.env.EVAL_PROXY_429_ATTEMPTS ?? 4);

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

const STRIP_REQ_ONLY = new Set(["host", SETUP_HEADER, ...CREDENTIAL_HEADERS]);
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

const CONTROL_CHARS_RE = /[\x00-\x1f\x7f]/g;
const UNSAFE_LOG_TOKEN_RE = /[^A-Za-z0-9._\[\]-]/g;

function redactSecret(text) {
  return API_KEY ? text.split(API_KEY).join("[REDACTED]") : text;
}

function sanitizeLogPath(raw) {
  return redactSecret(String(raw || "/")).replace(CONTROL_CHARS_RE, "?").slice(0, MAX_LOG_PATH_LEN);
}

function sanitizeLogMethod(method) {
  return String(method || "UNKNOWN").replace(/[^A-Z0-9_-]/gi, "?").slice(0, 16);
}

function logStart(method, reqPath) {
  process.stderr.write(
    `${new Date().toISOString()} ${sanitizeLogMethod(method)} ${sanitizeLogPath(reqPath)} START\n`,
  );
}

function sanitizeLogSetup(headers) {
  const raw = headers[SETUP_HEADER];
  const one = Array.isArray(raw) ? raw[0] : raw;
  // The header is client-controlled: redact the raw value first, so a cut can never
  // split the key, then drop every character that is not safe in a log line (the
  // brackets of the redaction marker stay).
  const clean = redactSecret(String(one || ""))
    .replace(UNSAFE_LOG_TOKEN_RE, "?")
    .slice(0, MAX_LOG_SETUP_LEN);
  return clean || "-";
}

function sanitizeLogKey(key) {
  return String(key).replace(UNSAFE_LOG_TOKEN_RE, "?").slice(0, MAX_LOG_VALUE_LEN);
}

function logRejected(setup, method, reqPath, reason) {
  // Never the body: only why it was refused.
  process.stderr.write(
    `${new Date().toISOString()} REJECTED setup=${setup} route=${sanitizeLogMethod(method)} ${sanitizeLogPath(reqPath)} reason=${reason}\n`,
  );
}

function logRefusedRoute(headers, method, reqPath) {
  process.stderr.write(
    `${new Date().toISOString()} REFUSED setup=${sanitizeLogSetup(headers)} route=${sanitizeLogMethod(method)} ${sanitizeLogPath(reqPath)} reason=closed-by-pin\n`,
  );
}

function formatLogValue(value) {
  if (value === undefined) {
    return "<absent>";
  }
  let text;
  try {
    text = String(JSON.stringify(value) ?? value);
  } catch {
    text = "[unserializable]";
  }
  return redactSecret(text).replace(CONTROL_CHARS_RE, "?").slice(0, MAX_LOG_VALUE_LEN);
}

function logRewrite(setup, rewrite) {
  process.stderr.write(
    `${new Date().toISOString()} REWRITE setup=${setup} field=${rewrite.field} old=${formatLogValue(rewrite.old)} new=${formatLogValue(rewrite.new)}\n`,
  );
}

function parsePin(raw) {
  if (!raw || !raw.trim()) {
    return null;
  }
  let doc;
  try {
    doc = JSON.parse(raw);
  } catch {
    throw new Error("EVAL_PIN must be a JSON object");
  }
  if (!doc || typeof doc !== "object" || Array.isArray(doc)) {
    throw new Error("EVAL_PIN must be a JSON object");
  }
  if (typeof doc.model !== "string" || !doc.model) {
    throw new Error("EVAL_PIN must define a model string");
  }
  for (const field of PINNED_FIELDS) {
    const value = doc[field];
    if (value === null || value === undefined) {
      doc[field] = null;
    } else if (field === "max_tokens" && !Number.isInteger(value)) {
      throw new Error(`EVAL_PIN field ${field} must be an integer or null`);
    } else if ((field === "model" || field === "reasoning_effort") && typeof value !== "string") {
      throw new Error(`EVAL_PIN field ${field} must be a string or null`);
    } else if ((field === "temperature" || field === "top_p") && typeof value !== "number") {
      throw new Error(`EVAL_PIN field ${field} must be a number or null`);
    } else if (field === "thinking" && (typeof value !== "object" || Array.isArray(value))) {
      throw new Error(`EVAL_PIN field ${field} must be an object or null`);
    }
  }
  if (doc.max_tokens_field !== undefined && !ALLOWED_MAX_TOKENS_FIELDS.includes(doc.max_tokens_field)) {
    throw new Error(`EVAL_PIN max_tokens_field must be one of ${ALLOWED_MAX_TOKENS_FIELDS.join(", ")}`);
  }
  return doc;
}

function sameJson(a, b) {
  return JSON.stringify(a) === JSON.stringify(b);
}

// Rewrite a chat completion body in place and return the list of rewrites.
// `new` is undefined when the field was removed. Pinned fields are enforced first;
// then every top-level key outside the stock set (plus the pinned optional
// fields) is removed.
function pinCompletionBody(body, pin) {
  const rewrites = [];
  const apply = (field, wanted) => {
    const has = Object.prototype.hasOwnProperty.call(body, field);
    const current = has ? body[field] : undefined;
    if (wanted === null || wanted === undefined) {
      if (has) {
        delete body[field];
        rewrites.push({ field, old: current, new: undefined });
      }
      return;
    }
    if (!has || !sameJson(current, wanted)) {
      body[field] = wanted;
      rewrites.push({ field, old: current, new: wanted });
    }
  };
  const maxField = pin.max_tokens_field || "max_completion_tokens";
  for (const field of PINNED_FIELDS) {
    apply(field === "max_tokens" ? maxField : field, pin[field]);
  }
  const allowed = new Set([...STOCK_BODY_KEYS, maxField]);
  for (const field of ["thinking", "temperature", "top_p"]) {
    if (pin[field] !== null && pin[field] !== undefined) {
      allowed.add(field);
    }
  }
  for (const key of Object.keys(body)) {
    if (!allowed.has(key)) {
      rewrites.push({ field: sanitizeLogKey(key), old: body[key], new: undefined });
      delete body[key];
    }
  }
  return rewrites;
}

function readLimitedBody(req, res, maxBytes, method, normalizedPath, startMs, logOnce, onBody) {
  const chunks = [];
  let totalBytes = 0;
  let finished = false;

  const fail = (status, message) => {
    if (finished) {
      return;
    }
    finished = true;
    chunks.length = 0;
    req.pause();
    sendJson(res, status, { error: message }, method, normalizedPath, startMs, logOnce, () => {
      if (!req.destroyed) {
        req.destroy();
      }
    });
  };

  req.on("data", (chunk) => {
    if (finished) {
      return;
    }
    totalBytes += chunk.length;
    if (totalBytes > maxBytes) {
      fail(413, "request body too large");
      return;
    }
    chunks.push(chunk);
  });
  req.on("error", () => {
    if (!finished && !res.writableEnded) {
      finished = true;
      res.destroy();
    }
    logOnce(400, 0);
  });
  res.on("error", () => {
    finished = true;
    req.destroy();
  });
  req.on("end", () => {
    if (finished) {
      return;
    }
    finished = true;
    onBody(Buffer.concat(chunks));
  });
}

// Read the whole request, pin it when it is a chat completion, then continue.
function readPinnedBody(req, res, method, normalizedPath, startMs, logOnce, done) {
  const encoding = String(req.headers["content-encoding"] || "").trim().toLowerCase();
  if (encoding && encoding !== "identity") {
    req.resume();
    sendJson(res, 415, { error: "compressed request bodies are not supported" }, method, normalizedPath, startMs, logOnce);
    return;
  }
  const setup = sanitizeLogSetup(req.headers);
  readLimitedBody(req, res, MAX_PIN_BYTES, method, normalizedPath, startMs, logOnce, (body) => {
    // Fail closed: only a JSON object with a messages array is a completion request.
    // Anything else is refused and never reaches the upstream.
    let parsed;
    let parsedOk = true;
    try {
      parsed = JSON.parse(body.toString("utf-8"));
    } catch {
      parsedOk = false;
    }
    let reason = null;
    if (!parsedOk) {
      reason = "not-json";
    } else if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      reason = "not-object";
    } else if (!Array.isArray(parsed.messages)) {
      reason = "no-messages";
    }
    if (reason !== null) {
      logRejected(setup, method, normalizedPath, reason);
      sendJson(res, 400, { error: "invalid chat completion request" }, method, normalizedPath, startMs, logOnce);
      return;
    }
    const rewrites = pinCompletionBody(parsed, pin);
    for (const rewrite of rewrites) {
      logRewrite(setup, rewrite);
    }
    // Always the re-serialised object, never the original bytes: duplicate keys are
    // gone and what goes upstream is exactly what was checked.
    done(Buffer.from(JSON.stringify(parsed), "utf-8"));
  });
}

function isPinnedRoute(method, normalizedPath) {
  return pin !== null && `${method} ${normalizedPath}` === `POST ${basePath}/chat/completions`;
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
  readLimitedBody(req, res, MAX_CAPTURE_BYTES, method, normalizedPath, startMs, logOnce, (body) => {
    if (routeKey === `POST ${basePath}/chat/completions`) {
      try {
        const parsed = JSON.parse(body.toString("utf-8"));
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
  if (isPinnedRoute(method, normalizedPath)) {
    readPinnedBody(req, res, method, normalizedPath, startMs, logOnce, (body) => {
      forwardRequest(req, res, upstream, idleTimeoutMs, method, normalizedPath, startMs, logOnce, body);
    });
    return;
  }
  // A retry needs the body again, so every request is read first (the agent's
  // requests are small JSON; the pinned route has its own size limit above).
  readLimitedBody(req, res, MAX_PIN_BYTES, method, normalizedPath, startMs, logOnce, (body) => {
    forwardRequest(req, res, upstream, idleTimeoutMs, method, normalizedPath, startMs, logOnce, body);
  });
}

// Only the concurrency limit is retried, told apart by the provider's message
// (it comes in the body, not in a header). A quota that is used up stays an error.
function isRetryable429(status, errorBody) {
  return status === 429 && RETRY_429_ATTEMPTS >= 1 && /concurren|in-flight/i.test(errorBody);
}

function forwardRequest(req, res, upstream, idleTimeoutMs, method, normalizedPath, startMs, logOnce, pinnedBody, retryAttempt = 0) {
  const reqStrip = collectStripSet(req.headers, STRIP_REQ_ONLY);
  const fwdHeaders = filterHeaders(req.headers, reqStrip);
  fwdHeaders["host"] = upstream.host;
  fwdHeaders["authorization"] = `Bearer ${API_KEY}`;
  if (pinnedBody !== null) {
    fwdHeaders["content-length"] = String(pinnedBody.length);
  }

  const transport = upstream.protocol === "https:" ? https : http;
  const defaultPort = upstream.protocol === "https:" ? 443 : 80;
  let upstreamStatus = 502;
  let bytesOut = 0;
  let timedOut = false;
  let retried = false;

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
      // The concurrency 429 is answered before anything reaches the agent: read
      // the error body, and if it is the concurrency limit, wait and send the
      // same request again. Any other 429 (quota) goes through unchanged.
      if (retryAttempt < RETRY_429_ATTEMPTS && upstreamStatus === 429) {
        const errChunks = [];
        upRes.on("data", (chunk) => errChunks.push(chunk));
        upRes.on("end", () => {
          if (retried || res.writableEnded) {
            return;
          }
          if (!isRetryable429(upstreamStatus, Buffer.concat(errChunks).toString("utf8"))) {
            const resStrip = collectStripSet(upRes.headers, STRIP_RES_ONLY);
            res.writeHead(upstreamStatus, filterHeaders(upRes.headers, resStrip));
            res.end(Buffer.concat(errChunks));
            logOnce(upstreamStatus, bytesOut);
            return;
          }
          retried = true;
          // The 429s on the way are not logged: the access log shows the result
          // the agent got, so a retried run does not look like a failed one.
          setTimeout(() => {
            if (!res.writableEnded) {
              forwardRequest(req, res, upstream, idleTimeoutMs, method, normalizedPath, startMs, logOnce, pinnedBody, retryAttempt + 1);
            }
          }, RETRY_429_DELAY_MS);
        });
        return;
      }
      res.writeHead(upstreamStatus, resHeaders);
      res.flushHeaders();
      upRes.on("data", (chunk) => {
        bytesOut += chunk.length;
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
  if (pinnedBody !== null) {
    upReq.end(pinnedBody);
  } else {
    upReq.end();
  }
}

let listenPort;
let idleTimeoutMs;
let bindHost;
let upstream;
let basePath;
let pin = null;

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
    pin = parsePin(PIN_RAW);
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
// Only chat completions are pinned, so the two other inference routes are closed
// while a pin is active.
const CLOSED_BY_PIN_ROUTES = new Set([`POST ${basePath}/responses`, `POST ${basePath}/messages`]);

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

  if (pin !== null && CLOSED_BY_PIN_ROUTES.has(routeKey)) {
    logRefusedRoute(req.headers, method, normalizedPath);
    req.resume();
    sendJson(
      res,
      403,
      { error: "route closed while request pinning is active" },
      method,
      normalizedPath,
      startMs,
      logOnce,
    );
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
