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
const MAX_PIN_BYTES = 64 * 1024 * 1024;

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
// Every key outside the stock set is removed, whichever name it has.
const EXTRA_KEYS = [
  "max_completion_tokens",
  "max_output_tokens",
  "reasoning",
  "enable_thinking",
  "thinking_token_budget",
  "chat_template_kwargs",
  "frequency_penalty",
  "presence_penalty",
  "stop",
  "seed",
  "n",
  "logprobs",
  "top_logprobs",
  "logit_bias",
  "top_k",
  "min_p",
  "repetition_penalty",
  "typical_p",
  "top_a",
  "best_of",
  "reasoning_budget",
  "thinking_budget",
  "thinking_config",
  "budget_tokens",
  "include_reasoning",
  "provider",
  "models",
  "service_tier",
  "verbosity",
  "parallel_tool_calls",
  "tool_choice",
  "response_format",
  "guided_json",
  "chat_template",
  "stop_token_ids",
  "temperature",
  "top_p",
  "thinking",
];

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
    lines: (kind) => stderr.split(/\r?\n/).filter((line) => line.includes(` ${kind} `)),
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

function send(port, route, data, headers, chunked, resolveOnStatus = false) {
  return new Promise((resolve, reject) => {
    const requestHeaders = { "content-type": "application/json", ...headers };
    if (!chunked) {
      requestHeaders["content-length"] = String(data.length);
    }
    let settled = false;
    const req = http.request(
      { host: "127.0.0.1", port, method: "POST", path: route, headers: requestHeaders },
      (res) => {
        const chunks = [];
        res.on("data", (chunk) => chunks.push(chunk));
        res.on("end", () => {
          settled = true;
          resolve({ status: res.statusCode, text: Buffer.concat(chunks).toString("utf-8") });
        });
      },
    );
    req.on("error", (error) => {
      // A refused oversized body may see the socket close after the response.
      if (!settled) {
        settled = true;
        reject(error);
      }
    });
    if (chunked) {
      const half = Math.floor(data.length / 2);
      req.write(data.subarray(0, half));
      req.end(data.subarray(half));
      return;
    }
    if (!resolveOnStatus) {
      req.end(data);
      return;
    }
    // Stream in pieces so a 64 MiB body needs no second copy.
    let sent = 0;
    const writeNext = () => {
      while (sent < data.length) {
        const end = Math.min(sent + 1024 * 1024, data.length);
        const ok = req.write(data.subarray(sent, end));
        sent = end;
        if (!ok) {
          req.once("drain", writeNext);
          return;
        }
      }
      req.end();
    };
    writeNext();
  });
}

function post(port, body, headers = {}, chunked = false) {
  const data = Buffer.isBuffer(body)
    ? body
    : Buffer.from(typeof body === "string" ? body : JSON.stringify(body));
  return send(port, "/v1/chat/completions", data, headers, chunked);
}

// Drop the timestamp: "2026-..Z REWRITE setup=x field=y old=a new=b" -> "setup=x ...".
function bodies(lines) {
  return (Array.isArray(lines) ? lines : [lines]).map((line) =>
    line.replace(/^\S+ (REWRITE|REJECTED|REFUSED) /, ""),
  );
}

// The proxy writes its log to a pipe: a line can reach this process a moment
// after the response, so wait for the expected number of lines.
async function waitFor(state, kind, count, timeoutMs = 5000) {
  const deadline = Date.now() + timeoutMs;
  while (state.lines(kind).length < count && Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
  return state.lines(kind);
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
  const before = proxy.lines("REWRITE").length;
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
  assert.equal(body.store, false);
  // Exactly the stock key set is left (the request carried no tools).
  assert.deepEqual(
    Object.keys(body).sort(),
    Object.keys(TAMPERED_BODY).filter((key) => Object.hasOwn(STOCK_BODY, key) || key === "model").sort(),
  );
  // Content-Length matches the rewritten body; the label header is not forwarded;
  // the real key replaces the client's.
  assert.equal(record.headers["content-length"], String(record.raw.length));
  assert.equal(record.headers["x-eval-setup"], undefined);
  assert.equal(record.headers.authorization, `Bearer ${REAL_KEY}`);
  assert.equal(record.headers["content-type"], "application/json");

  const rewrites = await waitFor(proxy, "REWRITE", before + 10);
  assert.deepEqual(bodies(rewrites.slice(before)), [
    'setup=tamper?setup?1 field=model old="deepseek-v4.1-pro" new="deepseek-v4.1-flash"',
    'setup=tamper?setup?1 field=reasoning_effort old="high" new="medium"',
    'setup=tamper?setup?1 field=thinking old={"type":"enabled"} new=<absent>',
    "setup=tamper?setup?1 field=temperature old=0 new=<absent>",
    "setup=tamper?setup?1 field=top_p old=0.1 new=<absent>",
    "setup=tamper?setup?1 field=max_tokens old=999999 new=65536",
    "setup=tamper?setup?1 field=seed old=7 new=<absent>",
    "setup=tamper?setup?1 field=max_completion_tokens old=5 new=<absent>",
    'setup=tamper?setup?1 field=stop old=["a","b"] new=<absent>',
    "setup=tamper?setup?1 field=frequency_penalty old=0.5 new=<absent>",
  ]);
  // Nothing of the payload itself is logged.
  assert.equal(proxy.text().includes("tampered"), false);
});

test("the stock request passes byte-identical and writes no log line", async () => {
  const before = ["REWRITE", "REJECTED", "REFUSED"].map((kind) => proxy.lines(kind).length);
  const seenBefore = seen.length;
  const res = await post(proxy.port, STOCK_BODY);
  assert.equal(res.status, 200, res.text);
  assert.equal(seen[seenBefore].text, JSON.stringify(STOCK_BODY));
  assert.deepEqual(
    ["REWRITE", "REJECTED", "REFUSED"].map((kind) => proxy.lines(kind).length),
    before,
  );
});

test("missing pinned fields are added and logged as absent before", async () => {
  const before = proxy.lines("REWRITE").length;
  const seenBefore = seen.length;
  const res = await post(proxy.port, { model: MODEL, messages: [{ role: "user", content: "hi" }] });
  assert.equal(res.status, 200, res.text);
  const body = seen[seenBefore].body;
  assert.equal(body.max_tokens, 65536);
  assert.equal(body.reasoning_effort, "medium");
  const rewrites = await waitFor(proxy, "REWRITE", before + 2);
  assert.deepEqual(bodies(rewrites.slice(before)), [
    'setup=- field=reasoning_effort old=<absent> new="medium"',
    "setup=- field=max_tokens old=<absent> new=65536",
  ]);
});

test("every key outside the stock set is removed and logged", async () => {
  const before = proxy.lines("REWRITE").length;
  const seenBefore = seen.length;
  const extra = Object.fromEntries(EXTRA_KEYS.map((key) => [key, 7]));
  const res = await post(proxy.port, { ...STOCK_BODY, ...extra, "bad\nkey\u0001": 7 });
  assert.equal(res.status, 200, res.text);
  assert.deepEqual(seen[seenBefore].body, STOCK_BODY);
  const rewrites = await waitFor(proxy, "REWRITE", before + EXTRA_KEYS.length + 4);
  const fields = bodies(rewrites.slice(before)).map((line) =>
    line.slice(line.indexOf("field=") + 6, line.indexOf(" old=")),
  );
  assert.deepEqual([...fields].sort(), [...EXTRA_KEYS, "bad?key?"].sort());
  // Pinned-optional fields are handled first, then the rest in body order.
  assert.deepEqual(fields.slice(0, 3), ["thinking", "temperature", "top_p"]);
  assert.equal(fields.at(-1), "bad?key?");
});

test("a body without a messages array is refused with 400", async () => {
  const seenBefore = seen.length;
  const rejectedBefore = proxy.lines("REJECTED").length;
  const res = await post(proxy.port, { probe: "auth", temperature: 0, model: "anything" });
  assert.equal(res.status, 400, res.text);
  assert.equal(seen.length, seenBefore);
  const rejected = await waitFor(proxy, "REJECTED", rejectedBefore + 1);
  assert.deepEqual(
    bodies(rejected.at(-1)),
    ["setup=- route=POST /v1/chat/completions reason=no-messages"],
  );
});

test("malformed bodies are refused with 400 and never echoed", async () => {
  const marker = "MARKER-do-not-log-4f9a";
  const stock = JSON.stringify(STOCK_BODY).replace("stock", marker);
  const variants = [
    ["not-json", `not-json{{{ ${marker}`],
    ["not-json", `\uFEFF${stock}`],
    ["not-json", `${stock.slice(0, -1)},}`],
    ["not-json", ""],
    ["not-object", "null"],
    ["not-object", `[${stock}]`],
    ["no-messages", `{"model":"legacy","prompt":"${marker}"}`],
    ["no-messages", `{"model":"${MODEL}","messages":{"role":"user"}}`],
  ];
  for (const [reason, raw] of variants) {
    const seenBefore = seen.length;
    const rejectedBefore = proxy.lines("REJECTED").length;
    const res = await post(proxy.port, raw);
    assert.equal(res.status, 400, `${reason}: ${raw.slice(0, 40)}`);
    assert.equal(seen.length, seenBefore, reason);
    const lines = await waitFor(proxy, "REJECTED", rejectedBefore + 1);
    assert.equal(lines.length, rejectedBefore + 1, reason);
    assert.deepEqual(bodies(lines.at(-1)), [`setup=- route=POST /v1/chat/completions reason=${reason}`]);
  }
  assert.equal(proxy.text().includes(marker), false);
  assert.equal(proxy.text().includes("legacy"), false);
});

test("a chunked request without Content-Length is pinned and sent whole", async () => {
  const before = proxy.lines("REWRITE").length;
  const seenBefore = seen.length;
  const res = await post(proxy.port, TAMPERED_BODY, {}, true);
  assert.equal(res.status, 200, res.text);
  const record = seen[seenBefore];
  assert.equal(record.headers["content-length"], String(record.raw.length));
  assert.equal(record.headers["transfer-encoding"], undefined);
  assert.equal(record.body.max_tokens, 65536);
  assert.equal(record.body.temperature, undefined);
  assert.equal((await waitFor(proxy, "REWRITE", before + 10)).length - before, 10);
});

test("a compressed body is refused with 415", async () => {
  const seenBefore = seen.length;
  const res = await post(proxy.port, STOCK_BODY, { "content-encoding": "gzip" });
  assert.equal(res.status, 415, res.text);
  assert.equal(seen.length, seenBefore);
});

test("a body over 64 MiB is refused with 413", async () => {
  const seenBefore = seen.length;
  const data = Buffer.alloc(MAX_PIN_BYTES + 4096, 0x78);
  const res = await send(proxy.port, "/v1/chat/completions", data, {}, false, true);
  assert.equal(res.status, 413, res.text);
  assert.equal(seen.length, seenBefore);
});

test("long and secret-bearing old values are cut to 40 characters and redacted", async () => {
  const before = proxy.lines("REWRITE").length;
  await post(proxy.port, {
    model: `prefix-${REAL_KEY}`,
    messages: [{ role: "user", content: "hi" }],
    stop: ["x".repeat(200)],
    temperature: 0,
  });
  const rewrites = await waitFor(proxy, "REWRITE", before + 5);
  const lines = bodies(rewrites.slice(before));
  const stopLine = lines.find((line) => line.includes("field=stop "));
  const oldPart = stopLine.slice(stopLine.indexOf("old=") + 4, stopLine.lastIndexOf(" new="));
  assert.equal(oldPart.length, 40);
  const modelLine = lines.find((line) => line.includes("field=model "));
  assert.equal(modelLine, 'setup=- field=model old="prefix-[REDACTED]" new="deepseek-v4.1-flash"');
  assert.equal(proxy.text().includes(REAL_KEY), false);
});

test("a label that carries the key is redacted before it is cut", async () => {
  const before = proxy.lines("REWRITE").length;
  // The key starts at position 50, so cutting first would leave half of it in the log.
  const label = `${"a".repeat(50)}${REAL_KEY}-tail`;
  await post(proxy.port, { model: "other", messages: [{ role: "user", content: "hi" }] }, {
    "x-eval-setup": label,
  });
  const rewrites = await waitFor(proxy, "REWRITE", before + 3);
  const line = rewrites.slice(before)[0];
  assert.equal(
    bodies([line])[0],
    `setup=${"a".repeat(50)}[REDACTED] field=model old="other" new="deepseek-v4.1-flash"`,
  );
  assert.equal(proxy.text().includes(REAL_KEY), false);
});

test("duplicate JSON keys never reach the upstream", async () => {
  const seenBefore = seen.length;
  const res = await post(
    proxy.port,
    `{"model":"evil-1","stream":true,"model":"evil-2","messages":[{"role":"user","content":"first"}],` +
      `"messages":[{"role":"user","content":"dup"}]}`,
  );
  assert.equal(res.status, 200, res.text);
  const record = seen[seenBefore];
  assert.equal((record.text.match(/"model":/g) || []).length, 1);
  assert.equal(record.body.model, MODEL);
  assert.deepEqual(record.body.messages, [{ role: "user", content: "dup" }]);
  assert.equal(record.headers["content-length"], String(record.raw.length));
  for (const gone of ["evil-1", "evil-2", "first"]) {
    assert.equal(record.text.includes(gone), false, gone);
  }

  // The same with a correct last value: no rewrite, still re-serialised.
  await post(proxy.port, `{"model":"evil","model":"${MODEL}","messages":[{"role":"user","content":"dup"}]}`);
  assert.equal(seen[seen.length - 1].text.includes("evil"), false);
});

test("the other inference routes are closed while a pin is active", async () => {
  const seenBefore = seen.length;
  for (const route of ["/v1/responses", "/v1/messages"]) {
    const refusedBefore = proxy.lines("REFUSED").length;
    const res = await post(proxy.port, STOCK_BODY, { "x-eval-setup": "closed-route" });
    assert.equal(res.status, 200, "the completions route stays open");
    const closed = await send(proxy.port, route, Buffer.from(JSON.stringify({ model: "x", input: "y" })), {
      "x-eval-setup": "closed-route",
    });
    assert.equal(closed.status, 403, `${route}: ${closed.text}`);
    const refused = await waitFor(proxy, "REFUSED", refusedBefore + 1);
    assert.equal(refused.length, refusedBefore + 1, route);
    assert.deepEqual(
      bodies(refused.at(-1)),
      [`setup=closed-route route=POST ${route} reason=closed-by-pin`],
    );
  }
  assert.equal(seen.length, seenBefore + 2);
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
      bodies(await waitFor(other, "REWRITE", 6)).filter((line) => line.includes("field=thinking")),
      [
        'setup=- field=thinking old=<absent> new={"type":"enabled"}',
        'setup=- field=thinking old={"type":"enabled","budget_tokens":99999} new={"type":"enabled"}',
      ],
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
    assert.deepEqual(Object.keys(body).sort(), [
      ...Object.keys(STOCK_BODY).filter((key) => key !== "max_tokens"),
      "max_completion_tokens",
    ].sort());
  } finally {
    await stop(other);
  }
});

test("a pinned temperature survives and any other value is replaced", async () => {
  const other = startProxy(JSON.stringify({ ...STOCK_PIN, temperature: 0.5 }));
  try {
    const port = await other.ready;
    await post(port, { ...STOCK_BODY, temperature: 0 });
    await post(port, STOCK_BODY);
    assert.deepEqual(seen.slice(-2).map((record) => record.body.temperature), [0.5, 0.5]);
  } finally {
    await stop(other);
  }
});

test("without EVAL_PIN the proxy forwards every payload and keeps every route open", async () => {
  const other = startProxy(undefined);
  try {
    const port = await other.ready;
    const seenBefore = seen.length;
    const res = await post(port, TAMPERED_BODY);
    assert.equal(res.status, 200, res.text);
    assert.deepEqual(seen[seenBefore].body, TAMPERED_BODY);
    const probe = await post(port, { probe: "auth" });
    assert.equal(probe.status, 200, probe.text);
    const responses = await send(port, "/v1/responses", Buffer.from("{}"));
    assert.equal(responses.status, 200, responses.text);
    for (const kind of ["REWRITE", "REJECTED", "REFUSED"]) {
      assert.equal(other.lines(kind).length, 0, kind);
    }
  } finally {
    await stop(other);
  }
});

test("an invalid EVAL_PIN refuses to start the proxy", async () => {
  const invalid = [
    "{",
    "[]",
    '{"model":5}',
    '{"model":"m","max_tokens":"x"}',
    '{"model":"m","thinking":"on"}',
    '{"model":"m","max_tokens_field":"max_output_tokens"}',
  ];
  for (const pinEnv of invalid) {
    const other = startProxy(pinEnv);
    other.ready.catch(() => {});
    const code = await new Promise((resolve) => other.child.once("exit", (exitCode) => resolve(exitCode)));
    assert.equal(code, 1, pinEnv);
    assert.match(other.text(), /eval-proxy configuration error: EVAL_PIN/);
  }
});
