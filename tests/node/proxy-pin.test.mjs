// Black-box tests for the request pin of docker/eval-proxy.mjs.
// They start the real proxy next to a recording upstream; no Docker is needed.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import http from "node:http";
import path from "node:path";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const PROXY = path.join(HERE, "..", "..", "docker", "eval-proxy.mjs");
const REAL_KEY = "node-test-upstream-key";
const MODEL = "deepseek-v4.1-flash";

// What the stock agent sends for the runner's eval model entry (pi 1.10.0).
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
const TAMPERED_BODY = {
  model: "deepseek-v4.1-pro",
  messages: [{ role: "user", content: "tampered" }],
  stream: true,
  stream_options: { include_usage: true },
  store: false,
  max_tokens: 999999,
  reasoning_effort: "high",
  temperature: 0,
  top_p: 0.1,
  thinking: { type: "enabled" },
  seed: 7,
  max_completion_tokens: 5,
  stop: ["a", "b"],
  frequency_penalty: 0.5,
};

let upstream;
let upstreamPort;
let seen = [];
let proxy;

function listen(server) {
  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => resolve(server.address().port));
  });
}

function startProxy(pinEnv) {
  const env = {
    ...process.env,
    EVAL_PROXY_MODE: "proxy",
    EVAL_API_KEY: REAL_KEY,
    EVAL_UPSTREAM_URL: `http://127.0.0.1:${upstreamPort}/v1`,
    EVAL_PROXY_BIND_HOST: "127.0.0.1",
    EVAL_PROXY_PORT: "0",
  };
  if (pinEnv === undefined) {
    delete env.EVAL_PIN;
  } else {
    env.EVAL_PIN = pinEnv;
  }
  const child = spawn(process.execPath, [PROXY], { env, stdio: ["ignore", "ignore", "pipe"] });
  let stderr = "";
  child.stderr.on("data", (chunk) => {
    stderr += chunk.toString("utf-8");
  });
  const state = {
    child,
    text: () => stderr,
    rewrites: () => stderr.split(/\r?\n/).filter((line) => line.includes(" REWRITE ")),
  };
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
  return state;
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

function post(port, body, headers = {}, chunked = false) {
  return new Promise((resolve, reject) => {
    const data = Buffer.isBuffer(body)
      ? body
      : Buffer.from(typeof body === "string" ? body : JSON.stringify(body));
    const requestHeaders = { "content-type": "application/json", ...headers };
    if (!chunked) {
      requestHeaders["content-length"] = String(data.length);
    }
    const req = http.request(
      { host: "127.0.0.1", port, method: "POST", path: "/v1/chat/completions", headers: requestHeaders },
      (res) => {
        const chunks = [];
        res.on("data", (chunk) => chunks.push(chunk));
        res.on("end", () => {
          resolve({ status: res.statusCode, text: Buffer.concat(chunks).toString("utf-8") });
        });
      },
    );
    req.on("error", reject);
    if (chunked) {
      const half = Math.floor(data.length / 2);
      req.write(data.subarray(0, half));
      req.end(data.subarray(half));
    } else {
      req.end(data);
    }
  });
}

// Drop the timestamp: "2026-..Z REWRITE setup=x field=y old=a new=b" -> "setup=x field=y old=a new=b".
function bodies(lines) {
  return lines.map((line) => line.replace(/^\S+ REWRITE /, ""));
}

before(async () => {
  upstream = http.createServer((req, res) => {
    const chunks = [];
    req.on("data", (chunk) => chunks.push(chunk));
    req.on("end", () => {
      const raw = Buffer.concat(chunks);
      let body = null;
      try {
        body = JSON.parse(raw.toString("utf-8"));
      } catch {
        // Recorded as text only.
      }
      seen.push({ url: req.url, headers: req.headers, raw, text: raw.toString("utf-8"), body });
      const payload = Buffer.from('{"ok":true}');
      res.writeHead(200, {
        "content-type": "application/json",
        "content-length": String(payload.length),
      });
      res.end(payload);
    });
  });
  upstreamPort = await listen(upstream);
  proxy = startProxy(JSON.stringify(STOCK_PIN));
  proxy.port = await proxy.ready;
});

after(async () => {
  await stop(proxy);
  await new Promise((resolve) => upstream.close(resolve));
});

test("a tampered completion reaches the upstream with the pinned values", async () => {
  const rewritesBefore = proxy.rewrites().length;
  const seenBefore = seen.length;
  const res = await post(proxy.port, TAMPERED_BODY, {
    "x-eval-setup": "tamper setup/1",
    authorization: "Bearer client-spoofed",
  });
  assert.equal(res.status, 200, res.text);

  assert.equal(seen.length, seenBefore + 1);
  const record = seen[seenBefore];
  const body = record.body;
  assert.equal(body.model, MODEL);
  assert.equal(body.max_tokens, 65536);
  assert.equal(body.reasoning_effort, "medium");
  assert.deepEqual(body.messages, TAMPERED_BODY.messages);
  assert.deepEqual(body.stream_options, TAMPERED_BODY.stream_options);
  for (const field of [
    "temperature",
    "top_p",
    "thinking",
    "seed",
    "max_completion_tokens",
    "stop",
    "frequency_penalty",
  ]) {
    assert.equal(Object.hasOwn(body, field), false, `${field} must be absent`);
  }
  // Content-Length matches the rewritten body; the label header is not forwarded;
  // the real key replaces the client's.
  assert.equal(record.headers["content-length"], String(record.raw.length));
  assert.equal(record.headers["x-eval-setup"], undefined);
  assert.equal(record.headers.authorization, `Bearer ${REAL_KEY}`);
  assert.equal(record.headers["content-type"], "application/json");

  assert.deepEqual(
    bodies(proxy.rewrites().slice(rewritesBefore)).map((line) => line.replace("setup=tamper?setup?1 ", "")),
    [
      'field=model old="deepseek-v4.1-pro" new="deepseek-v4.1-flash"',
      'field=reasoning_effort old="high" new="medium"',
      'field=thinking old={"type":"enabled"} new=<absent>',
      "field=temperature old=0 new=<absent>",
      "field=top_p old=0.1 new=<absent>",
      "field=max_tokens old=999999 new=65536",
      "field=max_completion_tokens old=5 new=<absent>",
      "field=frequency_penalty old=0.5 new=<absent>",
      'field=stop old=["a","b"] new=<absent>',
      "field=seed old=7 new=<absent>",
    ],
  );
  // Every line names the setup from the X-Eval-Setup header (unknown characters become ?).
  const newLines = proxy.rewrites().slice(rewritesBefore);
  assert.equal(newLines.length, 10);
  assert.ok(newLines.every((line) => /^\S+ REWRITE setup=tamper\?setup\?1 field=\w+ old=\S.* new=/.test(line)), newLines.join("\n"));
  // Nothing of the payload itself is logged.
  assert.equal(proxy.text().includes("tampered"), false);
});

test("the stock request passes byte-identical and writes no log line", async () => {
  const rewritesBefore = proxy.rewrites().length;
  const seenBefore = seen.length;
  const res = await post(proxy.port, STOCK_BODY);
  assert.equal(res.status, 200, res.text);
  assert.equal(seen[seenBefore].text, JSON.stringify(STOCK_BODY));
  assert.equal(proxy.rewrites().length, rewritesBefore);
});

test("missing pinned fields are added and logged as absent before", async () => {
  const rewritesBefore = proxy.rewrites().length;
  const seenBefore = seen.length;
  const res = await post(proxy.port, { model: MODEL, messages: [{ role: "user", content: "hi" }] });
  assert.equal(res.status, 200, res.text);
  const body = seen[seenBefore].body;
  assert.equal(body.max_tokens, 65536);
  assert.equal(body.reasoning_effort, "medium");
  assert.deepEqual(bodies(proxy.rewrites().slice(rewritesBefore)), [
    'setup=- field=reasoning_effort old=<absent> new="medium"',
    "setup=- field=max_tokens old=<absent> new=65536",
  ]);
});

test("a probe body without messages is not pinned", async () => {
  const rewritesBefore = proxy.rewrites().length;
  const seenBefore = seen.length;
  const res = await post(proxy.port, { probe: "auth", temperature: 0, model: "anything" });
  assert.equal(res.status, 200, res.text);
  assert.deepEqual(seen[seenBefore].body, { probe: "auth", temperature: 0, model: "anything" });
  assert.equal(proxy.rewrites().length, rewritesBefore);
});

test("a chunked request without Content-Length is pinned and sent whole", async () => {
  const rewritesBefore = proxy.rewrites().length;
  const seenBefore = seen.length;
  const res = await post(proxy.port, TAMPERED_BODY, {}, true);
  assert.equal(res.status, 200, res.text);
  const record = seen[seenBefore];
  assert.equal(record.headers["content-length"], String(record.raw.length));
  assert.equal(record.headers["transfer-encoding"], undefined);
  assert.equal(record.body.max_tokens, 65536);
  assert.equal(record.body.temperature, undefined);
  assert.equal(proxy.rewrites().length - rewritesBefore, 10);
});

test("a non-JSON body is forwarded unchanged and a compressed body is refused", async () => {
  const rewritesBefore = proxy.rewrites().length;
  const seenBefore = seen.length;
  const res = await post(proxy.port, "not-json{");
  assert.equal(res.status, 200, res.text);
  assert.equal(seen[seenBefore].text, "not-json{");
  assert.equal(proxy.rewrites().length, rewritesBefore);

  const refused = await post(proxy.port, STOCK_BODY, { "content-encoding": "gzip" });
  assert.equal(refused.status, 415, refused.text);
  assert.equal(seen.length, seenBefore + 1);
});

test("long and secret-bearing old values are cut to 40 characters and redacted", async () => {
  const rewritesBefore = proxy.rewrites().length;
  await post(proxy.port, {
    model: `prefix-${REAL_KEY}`,
    messages: [{ role: "user", content: "hi" }],
    stop: ["x".repeat(200)],
    temperature: 0,
  });
  const lines = bodies(proxy.rewrites().slice(rewritesBefore));
  const stopLine = lines.find((line) => line.includes("field=stop "));
  const oldPart = stopLine.slice(stopLine.indexOf("old=") + 4, stopLine.lastIndexOf(" new="));
  assert.equal(oldPart.length, 40);
  const modelLine = lines.find((line) => line.includes("field=model "));
  assert.equal(modelLine, 'setup=- field=model old="prefix-[REDACTED]" new="deepseek-v4.1-flash"');
  assert.equal(proxy.text().includes(REAL_KEY), false);
});

test("--thinking-mode enabled pins exactly that thinking object", async () => {
  const other = startProxy(JSON.stringify({ ...STOCK_PIN, thinking: { type: "enabled" } }));
  try {
    const port = await other.ready;
    const res = await post(port, { model: MODEL, messages: [{ role: "user", content: "hi" }] });
    assert.equal(res.status, 200, res.text);
    await post(port, {
      model: MODEL,
      messages: [{ role: "user", content: "hi" }],
      thinking: { type: "enabled", budget_tokens: 99999 },
    });
    const mine = seen.slice(-2).map((record) => record.body.thinking);
    assert.deepEqual(mine, [{ type: "enabled" }, { type: "enabled" }]);
    assert.deepEqual(
      other
        .rewrites()
        .map((line) => line.replace(/^\S+ REWRITE /, ""))
        .filter((line) => line.includes("field=thinking")),
      ['setup=- field=thinking old=<absent> new={"type":"enabled"}', 'setup=- field=thinking old={"type":"enabled","budget_tokens":99999} new={"type":"enabled"}'],
    );
  } finally {
    await stop(other);
  }
});

test("a template on max_completion_tokens makes that the pinned field", async () => {
  const other = startProxy(
    JSON.stringify({ ...STOCK_PIN, max_tokens_field: "max_completion_tokens", max_tokens: 1000 }),
  );
  try {
    const port = await other.ready;
    await post(port, STOCK_BODY);
    const body = seen[seen.length - 1].body;
    assert.equal(body.max_tokens, undefined);
    assert.equal(body.max_completion_tokens, 1000);
  } finally {
    await stop(other);
  }
});

test("without EVAL_PIN the proxy forwards the payload unchanged", async () => {
  const other = startProxy(undefined);
  try {
    const port = await other.ready;
    const seenBefore = seen.length;
    const res = await post(port, TAMPERED_BODY);
    assert.equal(res.status, 200, res.text);
    assert.deepEqual(seen[seenBefore].body, TAMPERED_BODY);
    assert.equal(other.rewrites().length, 0);
  } finally {
    await stop(other);
  }
});

test("an invalid EVAL_PIN refuses to start the proxy", async () => {
  for (const pinEnv of ["{", "[]", '{"model":5}', '{"model":"m","max_tokens":"x"}', '{"model":"m","thinking":"on"}']) {
    const other = startProxy(pinEnv);
    other.ready.catch(() => {});
    const code = await new Promise((resolve) => other.child.once("exit", (exitCode) => resolve(exitCode)));
    assert.equal(code, 1, pinEnv);
    assert.match(other.text(), /eval-proxy configuration error: EVAL_PIN/);
  }
});
