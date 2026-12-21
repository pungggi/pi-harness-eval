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
- **`thinking` and `reasoning_effort`**: What the first request carried, each
  only when present. With `--thinking-mode enabled` or `disabled` the table's
  `Thinking` column shows that value, otherwise `-`.

## How it works without a model call

For each setup, the runner executes `hooks/setup.sh` if present (bounded by
`--hook-timeout`) and prepares a writable agent directory whose `eval` provider
points at `http://eval-proxy:8080<base path>`. It then creates a fresh Docker
`--internal` network, starts the built-in proxy (`/usr/local/bin/eval-proxy.mjs`)
in capture mode on that network, and launches the probe container on the same
network against a fresh empty `/workspace`.

The proxy is never attached to the default bridge, so nothing on that network
can reach the internet or the host. It reads the first request, writes the
system messages and the tool schemas (plus the request's `thinking` object and
`reasoning_effort` value when they are present) to `request.json` in a temporary capture
directory, and answers with HTTP `400` and a JSON error so no completion is ever
served. As soon as the capture file exists, the runner kills the probe container
by name (hard timeout: 60 seconds).

## Security properties

- **No real credentials**: Each report invocation generates a random dummy key
  for `EVAL_API_KEY` and passes it by environment variable name (`-e
  EVAL_API_KEY`), never on a command line. The real key is not read for a
  report.
- **No route out**: The capture proxy and the probe sit on an internal network
  without a bridge attachment, so a setup can reach neither the internet nor
  host loopback services during a report. This replaces the `--network host`
  probe that earlier versions used on Linux.
- **Headers discarded**: The proxy stores the `messages` entries with the
  system role, the `tools` array, and (when present) the `thinking` object and
  the `reasoning_effort` value; nothing else of the body. Request headers are
  never written to the
  capture file, to `--report-json`, or to a log.
- **Hardened containers**: The probe and the proxy run with `--cap-drop=ALL`,
  `--security-opt=no-new-privileges`, and a PID limit; the proxy's root
  filesystem is read-only.

## Limits

- **Estimate, not tokenizer output**: `est_tokens` uses integer division by 4
  and varies across tokenizers, code-heavy prompts, and non-ASCII text.
- **Static snapshot**: The report covers the first turn only. Runtime growth
  from tool outputs, retries, and compaction is measured during real runs.
- **Single request**: If a setup fails before sending a chat completion request
  or exceeds the 60-second probe limit, the report exits with code `2`.
- **Request framing**: The capture proxy reads the whole request body before
  parsing it, so both `Content-Length` and chunked bodies work. Bodies over
  8 MB get HTTP `413`. A body that is not a JSON object writes no capture file,
  and the report fails with exit code `2`.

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
