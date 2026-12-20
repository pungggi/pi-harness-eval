# Static setup report

`eval_runner.py --report-setups` measures the fixed prompt and tool overhead of
every setup before running a benchmark or spending API credits. It exits with
code `0` on success and `2` on configuration or Docker errors, writes no results
file, and requires no real `EVAL_API_KEY`.

## What is measured

For each selected setup, the runner captures the first `POST /v1/chat/completions`
request body emitted by `pi` inside the runner image and records:

- **`system_prompt_chars`**: Character length of all `messages` entries with
  `role: "system"`, joined with newlines.
- **`est_tokens`**: Rough token estimate computed as
  `system_prompt_chars // 4`. Exact token counts appear in `first_prompt_tokens`
  in `results.csv` after a real run.
- **`tools`**: Number of entries in the request `tools` array.
- **`tool_schema_chars`**: Length of the serialized `tools` JSON array.
- **`tool_names`**: Names extracted from each tool definition (included in
  `--report-json`).
- **`skills` and `skills_source`**: Count of `<skill>` entries inside
  `<available_skills>...</available_skills>` in the captured system prompt text
  (`prompt`). When that block is absent, the runner falls back to counting
  `skills/*/SKILL.md` in the agent directory after the setup hook (`agent_dir`).
- **`packages`**: The `packages` list read from `settings.json` after the setup
  hook runs.

## How it works without a model call

For each setup, the runner executes `hooks/setup.sh` if present, prepares a
writable agent directory with the `eval` provider pointed at a local capture
server, and launches a probe container against a fresh empty `/workspace`. On
Linux, the probe container runs with `--network host` and calls
`http://127.0.0.1:<port>/v1` because Docker's bridge gateway
(`host.docker.internal`) cannot reach a server bound strictly to loopback. On
other platforms (Docker Desktop), the probe container runs with
`--add-host host.docker.internal:host-gateway` and calls
`http://host.docker.internal:<port>/v1`.

The capture server is built with Python's standard library (`http.server` and
`ThreadingHTTPServer`) and binds strictly to `127.0.0.1` on an ephemeral port.
It accepts only the first request to `/v1/chat/completions`, records only
system message content and tool schemas, and immediately returns HTTP `400` with
a JSON error so no completion is ever served. As soon as the request is
captured, the runner kills the probe container by name (hard timeout: 60
seconds).

## Security properties

- **No real credentials**: Each report invocation generates a random dummy key
  for `EVAL_API_KEY` and passes it by environment variable name (`-e
  EVAL_API_KEY`), never on a command line.
- **Loopback bind only**: The capture server refuses any bind address other than
  `127.0.0.1`.
- **Headers discarded**: Request headers are never read into state, logged, or
  written to `--report-json`. HTTP request logging is suppressed so nothing
  reaches stderr.

## Limits

- **Estimate, not tokenizer output**: `est_tokens` uses integer division by 4
  and varies across tokenizers, code-heavy prompts, and non-ASCII text.
- **Static snapshot**: The report covers the first turn only. Runtime growth
  from tool outputs, retries, and compaction is measured during real runs.
- **Host loopback reachability**: On Linux, `--network host` lets the probe
  container reach the `127.0.0.1`-only capture server. On Docker Desktop,
  `host.docker.internal` forwards to host loopback.
- **Single request**: If a setup fails before sending a chat completion request
  or exceeds the 60-second probe limit, the report exits with code `2`.
- **Request framing**: The capture server reads the `Content-Length` of the
  request; a chunked request body would arrive empty and show as 0 tools (`pi`
  sends `Content-Length`).

## Evaluation of HarnessTax

We evaluated [HarnessTax](https://github.com/HarnessTax/harnesstax)
([paper](https://arxiv.org/abs/2612.05657),
[site](https://harnesstax.github.io/)), including its README and `docs/guide.md`,
before building the capture server. HarnessTax is a local Python tool with no
dependencies that reads the session logs Claude Code, Codex, and Pi already
keep (`uvx harnesstax all --open` or `/ht` inside a session) and reports where
tokens and cost went without making model calls.

Because HarnessTax analyzes finished session logs, it cannot measure a setup's
assembled system prompt and tool schemas before a run has taken place. It is
therefore cited as the companion tool for after-run cost accounting rather than
reused for `--report-setups`.
