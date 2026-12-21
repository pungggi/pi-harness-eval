#!/usr/bin/env node
// Reproducible loopback SSE streaming benchmark for the Node.js built-in http proxy.

import http from "node:http";
import { performance } from "node:perf_hooks";

const ALLOWED_ROUTES = new Set([
  "POST /v1/chat/completions",
  "POST /v1/responses",
  "POST /v1/messages",
  "GET /v1/models",
]);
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
const STRIP_REQ_HEADERS = new Set([
  "host",
  "authorization",
  "x-api-key",
  "api-key",
  "x-goog-api-key",
  "anthropic-auth-token",
]);

function collectStripSet(headers, extra = null) {
  const strip = new Set(HOP_BY_HOP);
  if (extra) {
    for (const key of extra) strip.add(key);
  }
  const conn = headers["connection"];
  const raw = Array.isArray(conn) ? conn.join(",") : conn || "";
  for (const token of raw.split(",")) {
    const clean = token.trim().toLowerCase();
    if (clean) strip.add(clean);
  }
  return strip;
}

function startMockUpstream() {
  return new Promise((resolve) => {
    const srv = http.createServer((req, res) => {
      req.resume();
      req.on("end", () => {
        const auth = req.headers["authorization"] || "";
        res.writeHead(200, {
          "Content-Type": "text/event-stream",
          "Cache-Control": "no-cache",
          "Transfer-Encoding": "chunked",
        });
        res.flushHeaders();
        let idx = 0;
        const sendNext = () => {
          const payload = JSON.stringify({
            chunk: idx,
            sent_ts: performance.now(),
            auth,
          });
          res.write(`data: ${payload}\n\n`);
          idx += 1;
          if (idx < 6) {
            setTimeout(sendNext, 150);
          } else {
            res.end();
          }
        };
        sendNext();
      });
    });
    srv.listen(0, "127.0.0.1", () => resolve({ srv, port: srv.address().port }));
  });
}

function startNodeProxy(upstreamPort) {
  return new Promise((resolve) => {
    const srv = http.createServer((req, res) => {
      const rawUrl = req.url || "/";
      if (rawUrl.includes("?") || rawUrl.includes("#")) {
        res.writeHead(403, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ error: "forbidden target" }));
        return;
      }
      const routeKey = `${(req.method || "").toUpperCase()} ${rawUrl.replace(/\/+$/, "")}`;
      if (!ALLOWED_ROUTES.has(routeKey)) {
        res.writeHead(403, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ error: "path not allowed" }));
        return;
      }
      const reqStrip = collectStripSet(req.headers, STRIP_REQ_HEADERS);
      const fwdHeaders = {};
      for (const [k, v] of Object.entries(req.headers)) {
        if (!reqStrip.has(k.toLowerCase()) && v !== undefined) {
          fwdHeaders[k] = v;
        }
      }
      fwdHeaders["host"] = `127.0.0.1:${upstreamPort}`;
      fwdHeaders["authorization"] = "Bearer REAL_UPSTREAM_KEY";

      const upReq = http.request(
        {
          hostname: "127.0.0.1",
          port: upstreamPort,
          path: rawUrl,
          method: req.method,
          headers: fwdHeaders,
          timeout: 10000,
        },
        (upRes) => {
          const resStrip = collectStripSet(upRes.headers);
          const resHeaders = {};
          for (const [k, v] of Object.entries(upRes.headers)) {
            if (!resStrip.has(k.toLowerCase()) && v !== undefined) {
              resHeaders[k] = v;
            }
          }
          res.writeHead(upRes.statusCode || 502, resHeaders);
          res.flushHeaders();
          upRes.on("error", () => res.destroy());
          upRes.pipe(res);
        },
      );
      upReq.on("error", () => {
        if (!res.headersSent) {
          res.writeHead(502, { "Content-Type": "application/json" });
          res.end(JSON.stringify({ error: "upstream error" }));
        } else {
          res.destroy();
        }
      });
      res.on("close", () => {
        if (!res.writableEnded) upReq.destroy();
      });
      req.on("error", () => upReq.destroy());
      res.on("error", () => upReq.destroy());
      req.pipe(upReq);
    });
    srv.on("connect", (_req, socket) => socket.destroy());
    srv.on("upgrade", (_req, socket) => socket.destroy());
    srv.listen(0, "127.0.0.1", () => resolve({ srv, port: srv.address().port }));
  });
}

function measureSSE(port, label, reqPath = "/v1/chat/completions") {
  return new Promise((resolve, reject) => {
    const req = http.request(
      {
        hostname: "127.0.0.1",
        port,
        path: reqPath,
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: "Bearer CLIENT_DUMMY_KEY",
        },
      },
      (res) => {
        if (res.statusCode !== 200) {
          let body = "";
          res.on("data", (c) => {
            body += c.toString();
          });
          res.on("end", () => {
            console.log(`${label}: status=${res.statusCode}, body=${body}`);
            resolve();
          });
          return;
        }
        let buf = "";
        const latencies = [];
        let authSeen = null;
        res.on("data", (chunk) => {
          const recvTs = performance.now();
          buf += chunk.toString("utf-8");
          while (buf.includes("\n\n")) {
            const idx = buf.indexOf("\n\n");
            const frame = buf.slice(0, idx).trim();
            buf = buf.slice(idx + 2);
            if (frame.startsWith("data: ")) {
              const obj = JSON.parse(frame.slice(6));
              latencies.push(recvTs - obj.sent_ts);
              authSeen = obj.auth;
            }
          }
        });
        res.on("end", () => {
          const sorted = [...latencies].sort((a, b) => a - b);
          const median = sorted[Math.floor(sorted.length / 2)];
          const rounded = latencies.map((x) => Number(x.toFixed(2)));
          console.log(
            `${label}: chunks=${latencies.length}, auth=${authSeen}, ` +
              `latencies_ms=${JSON.stringify(rounded)}, ` +
              `max_ms=${Math.max(...latencies).toFixed(2)}, ` +
              `median_ms=${median.toFixed(2)}`,
          );
          resolve();
        });
      },
    );
    req.on("error", reject);
    req.end(JSON.stringify({ stream: true }));
  });
}

const upstream = await startMockUpstream();
const proxy = await startNodeProxy(upstream.port);

await measureSSE(upstream.port, "direct_upstream_node");
await measureSSE(proxy.port, "node_http_proxy");
await measureSSE(proxy.port, "node_http_proxy_blocked_path", "/v1/evil");

proxy.srv.close();
upstream.srv.close();
