// Black-box test: the proxy retries an upstream "429 Concurrency limit reached"
// instead of passing it to the agent, and leaves every other 429 alone.
// It starts the real proxy next to a scripted upstream; no Docker is needed.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import http from "node:http";
import path from "node:path";
import { after, test } from "node:test";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const PROXY = path.join(HERE, "..", "..", "docker", "eval-proxy.mjs");
const REAL_KEY = "node-test-upstream-key";
const MODEL = "deepseek-v4.1-flash";
const DELAY_MS = 150;

// The exact body the provider sent on 2026-12-26 (results of run 51971933134).
const CONCURRENCY_429 = JSON.stringify({
  message: "Concurrency limit reached for this key. Finish an in-flight request and retry.",
  type: "throttling_error",
  code: "429",
  param: null,
});
const QUOTA_429 = JSON.stringify({
  message: "This subscription's weekly quota is used up.",
  type: "insufficient_quota",
  code: "429",
  param: null,
});

const STOCK_PIN = {
  model: MODEL,
  reasoning_effort: "medium",
  thinking: null,
  temperature: null,
  top_p: null,
  max_tokens: 65536,
  max_tokens_field: "max_tokens",
};
const STOCK_BODY = {
  model: MODEL,
  messages: [{ role: "user", content: "stock" }],
  stream: true,
  stream_options: { include_usage: true },
  store: false,
  tools: [],
  max_tokens: 65536,
  reasoning_effort: "medium",
};

const liveProxies = [];
const liveServers = [];
after(async () => {
  for (const s of liveProxies) await stop(s);
  for (const s of liveServers) await close(s);
});

function listen(server) {
  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => resolve(server.address().port));
  });
}

function close(server) {
  return new Promise((resolve) => server.close(() => resolve()));
}

function stop(state) {
  return new Promise((resolve) => {
    if (state.child.exitCode !== null) {
      resolve();
      return;
    }
    state.child.once("exit", () => resolve());
    state.child.kill();
  });
}

function startProxy(upstreamPort) {
  const env = {
    ...process.env,
    EVAL_PROXY_MODE: "proxy",
    EVAL_API_KEY: REAL_KEY,
    EVAL_UPSTREAM_URL: `http://127.0.0.1:${upstreamPort}/v1`,
    EVAL_PROXY_BIND_HOST: "127.0.0.1",
    EVAL_PROXY_PORT: "0",
    EVAL_PIN: JSON.stringify(STOCK_PIN),
    // The production delay is 400 seconds; the test must not wait that long.
    EVAL_PROXY_429_DELAY_MS: String(DELAY_MS),
    EVAL_PROXY_429_ATTEMPTS: "4",
  };
  const child = spawn(process.execPath, [PROXY], { env, stdio: ["ignore", "ignore", "pipe"] });
  let stderr = "";
  child.stderr.on("data", (chunk) => {
    stderr += chunk.toString("utf-8");
  });
  const state = { child, text: () => stderr };
  state.ready = new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`proxy not ready:\n${stderr}`)), 15000);
    const poll = () => {
      const match = stderr.match(/READY 127\.0\.0\.1:(\d+)/);
      if (match) {
        clearTimeout(timer);
        resolve(Number(match[1]));
      }
    };
    child.stderr.on("data", poll);
    child.once("exit", (code) => {
      clearTimeout(timer);
      reject(new Error(`proxy exited with code ${code}:\n${stderr}`));
    });
  });
  liveProxies.push(state);
  return state;
}

// A scripted upstream: script[i] is the status the i-th chat request gets.
function startUpstream(script, bodies) {
  const seen = [];
  const server = http.createServer((req, res) => {
    const chunks = [];
    req.on("data", (chunk) => chunks.push(chunk));
    req.on("end", () => {
      const body = Buffer.concat(chunks);
      if (req.url.endsWith("/chat/completions")) {
        const status = script[Math.min(seen.length, script.length - 1)];
        seen.push({ status, body: body.toString("utf8") });
        if (status === 200) {
          res.writeHead(200, { "content-type": "text/event-stream" });
          res.end(
            'data: {"id":"x","choices":[{"index":0,"delta":{"content":"ok"},"finish_reason":null}]}\n\ndata: [DONE]\n\n',
          );
          return;
        }
        res.writeHead(status, { "content-type": "application/json" });
        res.end(bodies[Math.min(seen.length - 1, bodies.length - 1)]);
        return;
      }
      seen.push({ status: 404, body: body.toString("utf8") });
      res.writeHead(404, { "content-type": "application/json" });
      res.end('{"error":"not found"}');
    });
  });
  liveServers.push(server);
  return { server, seen };
}

function post(port, route, data) {
  return new Promise((resolve, reject) => {
    const req = http.request(
      {
        host: "127.0.0.1",
        port,
        method: "POST",
        path: route,
        headers: {
          "content-type": "application/json",
          "content-length": String(Buffer.byteLength(data)),
        },
      },
      (res) => {
        const chunks = [];
        res.on("data", (chunk) => chunks.push(chunk));
        res.on("end", () => resolve({ status: res.statusCode, text: Buffer.concat(chunks).toString("utf-8") }));
      },
    );
    req.on("error", reject);
    req.end(data);
  });
}

async function setup(script, bodies) {
  const up = startUpstream(script, bodies);
  const upstreamPort = await listen(up.server);
  const state = startProxy(upstreamPort);
  const port = await state.ready;
  return { up, port, state };
}

test("a concurrency 429 is retried, the agent sees the 200", async () => {
  const { up, port, state } = await setup([429, 429, 200], [CONCURRENCY_429, CONCURRENCY_429]);
  const t0 = Date.now();
  const res = await post(port, "/v1/chat/completions", JSON.stringify(STOCK_BODY));
  const elapsed = Date.now() - t0;
  assert.equal(res.status, 200, `agent should get 200, got ${res.status}: ${res.text}`);
  assert.equal(up.seen.length, 3, `upstream should have been asked 3 times, was asked ${up.seen.length}`);
  // Every retry sends the same bytes: the body must survive the retry.
  for (const s of up.seen) assert.deepEqual(JSON.parse(s.body), STOCK_BODY);
  assert.ok(elapsed >= 2 * DELAY_MS - 40, `two delays of ${DELAY_MS} ms must pass, took ${elapsed} ms`);
  await stop(state);
  await close(up.server);
});

test("after the last attempt the 429 goes to the agent unchanged", async () => {
  const { up, port, state } = await setup([429, 429, 429, 429, 429], [CONCURRENCY_429]);
  const res = await post(port, "/v1/chat/completions", JSON.stringify(STOCK_BODY));
  assert.equal(res.status, 429);
  assert.equal(up.seen.length, 5, `1 try + 4 retries = 5 requests, got ${up.seen.length}`);
  assert.match(res.text, /Concurrency limit/);
  await stop(state);
  await close(up.server);
});

test("a quota 429 is NOT retried", async () => {
  const { up, port, state } = await setup([429], [QUOTA_429]);
  const t0 = Date.now();
  const res = await post(port, "/v1/chat/completions", JSON.stringify(STOCK_BODY));
  const elapsed = Date.now() - t0;
  assert.equal(res.status, 429);
  assert.equal(up.seen.length, 1, `a quota 429 must be asked once, was asked ${up.seen.length}`);
  assert.ok(elapsed < DELAY_MS, `no delay for a quota 429, took ${elapsed} ms`);
  await stop(state);
  await close(up.server);
});

test("a non-pinned route is still forwarded (GET /models, the one open while a pin is active)", async () => {
  const { up, port, state } = await setup([200], [CONCURRENCY_429]);
  const res = await new Promise((resolve, reject) => {
    const req = http.request({ host: "127.0.0.1", port, method: "GET", path: "/v1/models" }, (r) => {
      const chunks = [];
      r.on("data", (chunk) => chunks.push(chunk));
      r.on("end", () => resolve({ status: r.statusCode, text: Buffer.concat(chunks).toString("utf-8") }));
    });
    req.on("error", reject);
    req.end();
  });
  // The scripted upstream answers 404 on anything but chat completions; the
  // recorded request is the proof the route reached the upstream.
  assert.equal(res.status, 404);
  assert.equal(up.seen.length, 1);
  assert.equal(up.seen[0].status, 404);
  await stop(state);
  await close(up.server);
});
