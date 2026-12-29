# pi-harness-eval

`pi-harness-eval` benchmarks custom `pi` coding agent setups against barebones `stock-pi` on hidden tasks inside isolated Docker containers. It measures the "bloat tax": whether extra extensions, skills, and context instructions improve pass rate enough to justify their added runtime, timeouts, and token overhead.

## How a run works

Each evaluation executes strictly one container at a time (`concurrency = 1`) and records results incrementally:

- **Preflight**: Before the first run, the runner checks that Docker answers, the image exists, no other `pi-eval-*` container is running, and `pi --offline --list-models eval` inside the image lists `eval/<EVAL_MODEL>`.
- **Proxy container**: Before the first run, the runner creates a Docker `--internal` network and starts the built-in reverse proxy on it. The proxy holds the real key and forwards only the inference routes to `EVAL_BASE_URL`, so it is the agent's single network exit.
- **Agent container**: Each `(setup, task, pass_num)` tuple gets a fresh copy of `repo/` mounted read-write at `/workspace`, the setup directory mounted read-only at `/pi-setup`, and a fresh writable agent directory at `/pi-agent` containing the generated `models.json`. The launcher copies `/pi-setup` (excluding `models.json` and `hooks/`) into `/pi-agent` and runs `pi` non-interactively. The agent container sits only on the internal network and receives a dummy key, because its extensions and skills run code you may not fully trust.
- **Grading container**: When the agent finishes normally, the runner computes diff metrics and stages the agent's workspace next to the task's hidden `tests/` and `test_hidden.sh` in a read-only mount with `--network none`. Exit code `0` means `passed`, `1` means `failed`, and any other exit code means `error`. A run that hits `--timeout` is also graded once the same way to fill the diagnostic `correct_at_timeout` column, while keeping status `timeout`, `passed=false`, and empty diff columns.
- **Auto-resume**: Each finished row is appended immediately to `results.csv`, flushed, and synced with `os.fsync`. Re-running skips tuples whose status is `passed`, `failed`, `timeout`, `budget`, or `invalid`, while retrying `error` rows.

## Prerequisites

- **Docker**: Required to build `pi-eval-runner` and execute agent and grading containers.
- **Python 3.11+**: Required on the host to run `eval_runner.py`, which uses the Python standard library only.
- **API key**: An OpenAI-compatible inference key passed through `EVAL_API_KEY`.

## Quickstart

1. **Build the runner image.** It holds `@earendil-works/pi-coding-agent` 1.10.0 (build args `PI_PACKAGE` and `PI_VERSION`), Python 3.11, pytest 7.2, and the built-in Node reverse proxy (`/usr/local/bin/eval-proxy.mjs`) on `node:22-bookworm-slim`. Rebuild the image after updating so both the proxy script and the symlink-checked launcher are present. pi is installed as in pi's own container recipe (`npm install -g --ignore-scripts`), which is safe because 1.10.0 declares no install scripts.

```bash
docker build -t pi-eval-runner .
```

2. **Point the runner at an OpenAI-compatible endpoint.** Only `EVAL_API_KEY` is required; the other two variables show their defaults.

```bash
export EVAL_API_KEY="your-api-key"
export EVAL_BASE_URL="https://api.cheapestinference.com/v1"
export EVAL_MODEL="deepseek-v4.1-flash"
```

3. **Add the setups you want to compare** under `setups/<name>/` (see [Setups](#setups)). `stock-pi` is the empty baseline and always runs first.

4. **Run the suite.** The runner writes a `models.json` for the `eval` provider itself; pi does not read `OPENAI_BASE_URL`.

```bash
python3 eval_runner.py
```

Validate your local layout and inspect the execution plan without Docker or an API key:

```bash
python3 eval_runner.py --dry-run
```

Print the Markdown summary table from an existing CSV without running new evaluations:

```bash
python3 eval_runner.py --summary-only
```

## CLI reference

- **`--passes`** (default `3`): Number of passes per task for each setup.
- **`--timeout`** (default `600`): Maximum wall-clock seconds for each agent container before killing it by name. The specification fixes 300 seconds; the default was raised to 600 seconds (see `docs/DEVIATIONS.md`).
- **`--max-tokens`** (default `0`): Per-run context token budget cap (`0` disables the cap). Negative or non-integer values exit with code `2`.
- **`--pids-limit`** (default `256`): Process and thread limit passed to agent, grading, hook, and preflight containers (`0` disables the limit; the proxy container uses `64`). Negative or non-integer values exit with code `2`.
- **`--memory`**: Optional Docker memory limit (for example `2g` or `512m`) passed to agent and grading containers alongside an equal `--memory-swap` to disable swap. Off by default so heavy setups are not killed unexpectedly; an empty string exits with code `2`.
- **`--cpus`**: Optional Docker CPU quota (positive finite float) passed to agent and grading containers. Off by default so wall-clock comparisons stay unconstrained; invalid values exit with code `2`.
- **`--hook-timeout`** (default `300`): Maximum wall-clock seconds for `hooks/setup.sh` (`0` disables the timeout). A timed-out hook is killed by name and records `status=error`.
- **`--setups-dir`** (default `setups`): Directory containing setup subdirectories.
- **`--tasks-dir`** (default `tasks`): Directory containing task subdirectories.
- **`--results`** (default `results.csv`): Output CSV file path used for recording and auto-resume.
- **`--summary-only`**: Print the Markdown summary table from `--results` and exit without Docker or an API key.
- **`--dry-run`**: Validate setups, tasks, and configuration, then print the planned runs and redacted Docker commands without calling Docker.
- **`--report-setups`**: Capture each setup's first provider request through the built-in proxy in capture mode (no API key, no model call, no results file) and print a Markdown table of prompt, tool, skill, and package overhead.
- **`--report-json`**: Optional path to write full `--report-setups` output as JSON, including `system_prompt_text` and `tool_names`. Requires `--report-setups`.
- **`--setups`** (default `all`): Comma-separated setup names to run, or `all`.
- **`--tasks`** (default `all`): Comma-separated task names to run, or `all`.
- **`--image`** (default `pi-eval-runner`): Docker image name used for preflight, hooks, agent runs, and grading.
- **`--grade-timeout`** (default `120`): Maximum wall-clock seconds for the hidden grading container (timeout records `failed`).
- **`--thinking`**: Optional thinking level (`off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`) passed to `pi` via `--thinking`.
- **`--thinking-mode`**: Optional vendor thinking switch (`enabled` or `disabled`) written to `samplingParams.thinking` on the generated `eval` model entry; the effective value (`enabled`, `disabled`, or `default`) is logged in the dry-run and per-run headers and, when set, at the top of the stderr log.
- **`--models-template`**: Optional JSON template file supporting `{{EVAL_BASE_URL}}`, `{{EVAL_MODEL}}`, and `{{EVAL_API_KEY}}` (replaced with `$EVAL_API_KEY`).
- **`--keep-workdirs`**: Keep per-run temporary workspace and agent directories on disk for debugging.

## CSV columns

The runner writes a 22-column CSV header once and appends one row per finished run (the reader also accepts legacy 8-, 11-, 13-, 15-, 16-, 20-, and 21-column files):

- **`setup`**: Setup directory name.
- **`task`**: Task directory name.
- **`pass_num`**: 1-based pass index (`1..N`).
- **`passed`**: `true` only when `status` is `passed`, otherwise `false`.
- **`duration_sec`**: Wall-clock duration of the agent container in seconds (one decimal).
- **`input_tokens`**: Sum of `usage.input` across finalized assistant messages. For `openai-completions`, `pi` already subtracts cached tokens from `input`.
- **`output_tokens`**: Sum of `usage.output` across finalized assistant messages (includes reasoning tokens).
- **`status`**: One of `passed`, `failed`, `timeout`, `budget`, `invalid`, or `error`.
- **`cache_read_tokens`**: Sum of `usage.cacheRead` across finalized assistant messages. Cache hit rate is `cache_read_tokens / (input_tokens + cache_read_tokens + cache_write_tokens)`.
- **`cache_write_tokens`**: Sum of `usage.cacheWrite` across finalized assistant messages.
- **`first_prompt_tokens`**: `input + cacheRead + cacheWrite` of the first assistant message reporting `totalTokens > 0`, isolating system prompt, tool schema, and setup overhead.
- **`cost_input_usd`**: Input and cache spend in USD (10 decimals), or empty when prices are unset (never `0`, because unknown is not free).
- **`cost_output_usd`**: Output spend in USD (10 decimals), or empty when prices are unset.
- **`model`**: Exact `EVAL_MODEL` value used for the run.
- **`pi_version`**: Output of `pi --version` inside the image, captured once during preflight (empty if preflight was skipped or failed).
- **`compactions`**: Count of completed compactions (`compaction_end` events with `aborted: false` and a `result` object) observed in the run's JSONL stream (`0` when no compaction completed). Started-then-cancelled compactions do not count.
- **`lines_added`**: Lines added between the pristine `tasks/<task>/repo/` directory and the final workspace, computed with Python's standard library (`difflib`) before grading. Files larger than 4 MiB count as changed without line counting, and a line-ending-only change counts as a changed file with zero line changes. Empty for `timeout`, `budget`, `invalid`, and `error` rows.
- **`lines_deleted`**: Lines deleted between the pristine `repo/` directory and the final workspace. Files larger than 4 MiB count as changed without line counting, and a line-ending-only change counts as a changed file with zero line changes. Empty for `timeout`, `budget`, `invalid`, and `error` rows.
- **`files_changed`**: Count of added, deleted, modified, or symlink-changed entries between `repo/` and the final workspace (ignoring `__pycache__`, `.pytest_cache`, `.git`, and `*.pyc`). Files larger than 4 MiB are compared by size and chunked equality without line counting, and a line-ending-only change still increments `files_changed`. Empty for `timeout`, `budget`, `invalid`, and `error` rows.
- **`tests_touched`**: `true` when any changed path lies under `tests/`, `false` otherwise, or empty for `timeout`, `budget`, `invalid`, and `error` rows. Treat all four diff columns as a rough proxy for a small, clean diff, not a quality verdict.
- **`correct_at_timeout`**: Diagnostic only. `true` when the hidden tests pass on the final workspace of a `timeout` run, `false` when they fail, and empty for every other status or when timeout grading hits `--grade-timeout`, exits with another code, or fails to stage. Status stays `timeout`, `passed` stays `false`, and `duration_sec` stays the agent time so timeout rows remain comparable with other runs.
- **`tokens_estimated`**: Estimate flag. `true` for a `timeout` or `budget` row whose cut streaming reply lacked reported output tokens and received an estimate, and `false` for every other row. The estimate sums characters from streamed `text_delta` and `thinking_delta` chunks, divides by `4` rounded up (`ceil(chars / 4)`), skips replies that already reported output tokens above `0`, and is included in `output_tokens` and `cost_output_usd`.

Use one `--results` file per `EVAL_MODEL`: the v1 resume key is `(setup, task, pass_num)` and does not include the model, so switching models requires a new results file.

## Cost per Solve and pricing

Costs are optional and configured via USD-per-1-million-token environment variables: `EVAL_PRICE_INPUT`, `EVAL_PRICE_OUTPUT`, `EVAL_PRICE_CACHE_READ`, and `EVAL_PRICE_CACHE_WRITE`. Leaving a variable unset or empty treats it as unset, while any invalid or negative value exits with code `2`.

- **Method**: The runner computes costs strictly from its own token columns (`pi`'s `usage.cost` is ignored, and prices are never written into `models.json`).
- **Formulas**: `cost_input_usd = (input_tokens * P_input + cache_read_tokens * P_cache_read + cache_write_tokens * P_cache_write) / 1e6` and `cost_output_usd = output_tokens * P_output / 1e6`.
- **Cache fallback rule**: Cost is known only when both `EVAL_PRICE_INPUT` and `EVAL_PRICE_OUTPUT` are set. When known, any unset cache price falls back to `EVAL_PRICE_INPUT` because cached tokens never cost more than fresh input tokens.
- **Cost per Solve**: Total spend across all completed runs (`passed`, `failed`, `timeout`, `budget`, and `invalid`) divided by the number of `passed` runs, so failed, timed-out, over-budget, and invalid runs make it rise. It prints `n/a` when prices are unset, when any completed row has an empty cost, or when zero runs passed.

**Cost per Solve is the cost at the model's list price; a flat-rate subscription pays by time, not by token.** The reference run of this repository uses the public list price of `deepseek-v4.1-flash` as listed in the [LiteLLM model price catalog](https://models.litellm.ai/models/deepseek-v4.1-flash) on 2026-12-20: `EVAL_PRICE_INPUT=0.30`, `EVAL_PRICE_OUTPUT=1.20` and `EVAL_PRICE_CACHE_READ=0.006` USD per million tokens, and no cache-write price.

## Summary table

At the end of a run (and under `--summary-only`), the runner prints an 8-column Markdown table sorted by Pass Rate descending, then Avg Time ascending, then Setup name:

- **`Setup`**: Setup directory name.
- **`Pass Rate`**: `passed / completed runs` as a percentage to one decimal followed by its 95% Wilson score interval in square brackets, for example `66.7 % [20.8, 93.9]` (`z = 1.959964`, `n/a` if zero completed runs). The column list stays unchanged because the interval is printed inside the cell.
- **`Runs`**: Count of completed runs (`passed`, `failed`, `timeout`, `budget`, and `invalid`). Any `error` rows are excluded and listed in a note below the table, alongside notes for `budget` overruns and `invalid` runs when present.
- **`Avg Time`**: Mean `duration_sec` over completed runs.
- **`Timeouts`**: Count of `timeout` rows.
- **`Avg Tokens`**: Mean `input_tokens + output_tokens` over completed runs.
- **`Delta vs. stock-pi`**: Setup pass rate minus `stock-pi` pass rate in percentage points (`+16.7 pp`, `-16.7 pp`), `baseline` for `stock-pi`, or `n/a` when `stock-pi` has no completed runs.
- **`Cost per Solve`**: Total spend across completed runs divided by `passed` runs formatted as `$0.0123`, or `n/a` when cost is unknown or nothing passed.

Below the table, the runner prints one line per task in alphabetical order showing the lowest and highest passed counts across setups (`- task_01_bugfix: passed 1/5 (heavy) to 3/5 (stock-pi)`), a single setup count when only one setup completed runs (`- task_01_bugfix: passed 2/5 (stock-pi)`), or `- task_x: no completed runs` when no completed run exists for that task. When a task and setup have at least one `timeout` row, the line appends `; time-limited <t>, of which correct <c>` (with `(<setup>)` when multiple setups completed runs), keeping the 8 summary table columns unchanged.

## Statuses and resume rules

- **`passed`**: `pi` completed normally and `test_hidden.sh` exited `0`. Skipped on resume.
- **`failed`**: `pi` completed normally and `test_hidden.sh` exited `1`, or grading timed out. Skipped on resume.
- **`timeout`**: The agent container hit `--timeout` and was killed, then graded once in the separate no-network container to record diagnostic `correct_at_timeout`. Status stays `timeout`, `passed` stays `false`, diff columns stay empty, and `duration_sec` records only agent time; a timeout grading failure writes a note to `grade.log`, leaves `correct_at_timeout` empty, and never changes the status to `error`. Skipped on resume.
- **`budget`**: Streamed `usage.totalTokens` exceeded `--max-tokens` and the agent container was killed without grading. The token and cost columns record usage measured up to the kill, including any cut-reply estimate when `tokens_estimated` is `true`. Skipped on resume because an overrun is a property of the setup.
- **`invalid`**: The agent finished normally, but its completed compaction count was below `min_compactions` in `tasks/<task>/requirements.json`. The run is not graded, counts like `failed` in the summary, and is skipped on resume.
- **`error`**: Infrastructure or provider failure (`pi` exited non-zero, emitted no `agent_settled`, ended with `stopReason` `error` or `aborted`, ended `auto_retry_end` with `success: false`, setup hook failed, or grading exited with a code other than `0` or `1`). When the provider ends a reply with finish reason `content_filter`, the status stays `error` and the runner records `provider content filter` in the stderr log note and console line. Retried on resume.

## Pi invocation and stock-pi

Inside the container, `docker/eval-agent.sh` launches `pi` with these exact flags:

```bash
exec pi -p --mode json --offline --no-session --agent-dir /pi-agent --model "eval/${EVAL_MODEL}" [--thinking <level>] -- <prompt>
```

Using `--offline` prevents network calls to `pi.dev` and eliminates catalog drift between runs. Using `--no-session` avoids writing session history, while `HOME=/pi-agent` and a writable `/pi-agent` satisfy `pi`'s startup writes (`auth.json` and `models-store.json`). Because `pi` never calls `os.userInfo()` and reads `HOME` from the environment, running with the host `--user <uid>:<gid>` works even when the uid has no `/etc/passwd` entry inside the container.

`stock-pi` is the baseline setup: `pi` at `PI_VERSION` (`1.10.0`) with no packages, no extensions, no skills, no context files, default settings, and only the runner-generated `models.json` in `/pi-agent`.

## Setups

Each subdirectory under `setups/` mirrors `~/.pi/agent` (`settings.json`, `keybindings.json`, `mcp.json`, `models.json`, `AGENTS.md`, `SYSTEM.md`, `APPEND_SYSTEM.md`, `extensions/`, `skills/`, `prompts/`, `themes/`). Never commit `auth.json`, session files, `npm/`, or `tmp/` into a setup.

- **Setup hook**: If `setups/<name>/hooks/setup.sh` exists, it runs before the agent in a separate container with internet egress, bounded by `--hook-timeout` (default 300 s). It gets `/pi-setup` mounted read-only, `/pi-agent` mounted read-write, and no `EVAL_API_KEY`. User-level npm packages install into `<agent-dir>/npm`, and `--offline` still loads an installed pinned package (`dist/core/package-manager.js` only skips installs and update checks). Use `pi --agent-dir /pi-agent update` in `hooks/setup.sh` and pin exact package versions in `settings.json` for reproducibility.
- **`models.json` merge**: The runner generates the `eval` provider with `baseUrl` pointing at the in-network proxy (`http://eval-proxy:8080<base path>`) and `apiKey: "$EVAL_API_KEY"`, which is the dummy value `eval-proxy-dummy` inside the agent container. It overwrites any `eval` provider in a setup's `models.json`, while keeping the setup's other providers and `modelOverrides`. When `--thinking-mode` is set, `samplingParams.thinking` is set or overwritten only on the entry whose `id` matches `EVAL_MODEL` inside the `eval` provider the runner generates, preserving any other keys in an existing `samplingParams` object. A `--models-template` without such an entry, or with a `samplingParams` value that is not an object, is rejected with exit code `2` when the flag is set. Invalid JSON exits with code `2`.
- **Security note**: The agent container never receives the real key and has no route to the internet; only the proxy container holds the key. This limits what hostile extensions, hooks, and skills can steal, but they still run with the agent's tools and can reach the inference API, so review setups before running them (see [Security model](#security-model) and [Limitations](#limitations)).

## Logs

Per-run logs are written under `logs/<setup>/` and scrubbed of `EVAL_API_KEY` before hitting disk:

- **`<task>_pass<n>.log`**: Streamed JSONL event output from `pi` stdout (line-buffered so timed-out runs retain partial logs).
- **`<task>_pass<n>.stderr.log`**: Captured stderr from `pi` (prefixed with `[eval_runner] thinking-mode: <enabled|disabled>` when `--thinking-mode` is set, plus hook failure notes or `[eval_runner] provider content filter` when applicable).
- **`<task>_pass<n>.hook.log`**: Captured stdout from `hooks/setup.sh`, created only when the setup defines a hook.
- **`<task>_pass<n>.hook.stderr.log`**: Captured stderr from `hooks/setup.sh`, created only when the setup defines a hook.
- **`<task>_pass<n>.grade.log`**: Combined output from `test_hidden.sh` during grading.
- **`proxy.log`**: Scrubbed access log of the proxy container, appended across runs (never headers or bodies). Each accepted request writes two lines: a `START` line (timestamp, method, and sanitized path) logged after route validation and before the request body is read, and a completion line (timestamp, method, sanitized path, status, duration, and bytes) so a request still in flight at a kill leaves its `START` line.
- **`REWRITE`, `REJECTED`, and `REFUSED` lines in `proxy.log`**: One `REWRITE` line per request field the proxy rewrote (timestamp, `setup=<name>`, `field`, `old` value cut to 40 characters, `new` value; `<absent>` marks a removed or missing field). One `REJECTED` line per body refused with HTTP `400` (route and reason only). One `REFUSED` line per request to a route that is closed while pinning is active (HTTP `403`). Never request bodies or keys. The `setup=` label travels in the request and is untrusted information; the runner executes one container at a time, so its own run times attribute a line to a run.

## Concurrency = 1

The runner executes strictly one container at a time and checks preflight for any other running `pi-eval-*` container. This keeps measurements deterministic and respects fixed-price single-concurrency inference slots, where parallel agents or parallel sub-agents trigger HTTP 429 rate limits.

## Static setup report

Measure a setup's fixed prompt, tool, skill, and package overhead before spending any tokens:

```bash
python3 eval_runner.py --report-setups --report-json report.json
```

The runner creates a per-setup Docker `--internal` network and starts `/usr/local/bin/eval-proxy.mjs` in capture mode with no `bridge` attachment, so the probe container has zero internet egress and no `--network host` flag is used on any platform. The capture proxy rejects malformed JSON with HTTP `400`, caps bodies at 8 MB (HTTP `413`), and writes only sanitized system messages, tool schemas, and (when present in the request body) `thinking` and `reasoning_effort` to `/capture/request.json` before teardown. See [`docs/SETUP-REPORT.md`](docs/SETUP-REPORT.md) for details, limits, and the HarnessTax evaluation.

| Setup | System Chars | Est. Tokens | Tools | Tool Schema Chars | Skills | Packages | Thinking |
| --- | --- | --- | --- | --- | --- | --- | --- |
| stock-pi | 2335 | 583 | 4 | 2956 | 0 (agent_dir) | none | - |

The numbers are the `stock-pi` row as CI prints it. A fixture setup with one
appended instruction and one skill reports a larger system prompt and
`1 (prompt)` skills; CI asserts both rows with the real image.

## Reading the numbers

- **Noise at small sample sizes**: Pass rate is noisy when `n` is small. With `n` completed runs, the standard error of a pass rate near 50% is about `50 / sqrt(n)` percentage points: about 20 pp at `n = 6` and about 9 pp at `n = 30`. At 5 passes per task across 3 tasks (`15` completed runs), the standard error is about 12.9 percentage points; per task (5 runs), it is about 22.4 percentage points. A difference between two setups therefore needs roughly 58 pp at `n = 6` and roughly 25 pp at `n = 30` to be more than noise.
- **Primary signal (stable at small `n`)**: Cost per run (`cost_input_usd + cost_output_usd`), cache hit rate, and `first_prompt_tokens` vary little from run to run and measure what a setup adds to every request. A short global instruction set (system prompt, tools, skills) is the main cost driver of a setup.
- **Secondary signal**: Pass rate, and by extension Cost per Solve (which divides by the number of solves and inherits pass-rate noise). Give the pass rate many runs or many tasks before calling a winner.
- **Cold start by design**: the suite is a cold-start, single-task evaluation. Background processes an extension starts count toward wall time and end with the container. Indexes or memory built during a run do not carry over to the next task, so a setup that pays for indexing upfront looks slower and more expensive here than it is over a long working session. A warm-repo track (several tasks in the same workspace, memory carrying over) is future work.
- **Diff columns (`lines_added`, `lines_deleted`, `files_changed`, `tests_touched`)**: a rough proxy for a small, clean diff, not a quality verdict. They are empty for `timeout`, `budget`, `invalid`, and `error` runs because an unfinished or broken run has no meaningful diff.

The `--max-tokens` flag enforces a **context budget**, not a dollar budget. It counts every token `pi` reports in `usage.totalTokens`, cache reads included, so a cache-heavy setup hits the cap sooner even though cached tokens cost about 50 times less at list price. A cost-weighted cap (`--max-cost`) is planned for a later version and is not part of this release.

## Tasks

Each benchmark task lives under `tasks/<task_id>/` and separates what the agent
receives (`prompt.txt` and `repo/`) from hidden grading (`tests/` and
`test_hidden.sh`). Optional `agent-settings.json` overrides Pi settings for
the task, and optional `requirements.json` declares requirements such as
`{"min_compactions": 1}` (runs below that count end as `invalid`). This
prevents the agent from reading or modifying the grading suite while keeping
visible `unittest` tests available inside `repo/`.

- **`task_01_bugfix`**: Fix compound negative duration parsing in `durations.py`
  while rejecting embedded signs and whitespace after a leading sign.
- **`task_02_refactor`**: Extract duplicated tax and coupon logic from `billing`
  into `billing/pricing.py`, add tiered coupons and `tax_exempt` support, and
  build a consolidated reporting module.
- **`task_03_compaction_recall`**: Run 14 sequential telemetry batches that
  force compaction via task-level `agent-settings.json`, then recall 10 exact
  checkpoint identifiers closed-book (passes at 7 of 10 with intact protocol
  and at least 1 completed compaction).
  - **Trust boundary**: The workspace is writable by the agent; the task makes
    cheating visible (protocol tests, the `compactions` column, status
    `invalid`, and the logged tool calls) instead of preventing it
    cryptographically.

See [`tasks/README.md`](tasks/README.md) for the full task contract, grading
exit codes, and step-by-step instructions to add and validate new tasks with
`scripts/check_tasks.py`. The wall-clock limit is controlled globally by
`--timeout`, and a per-task timeout is planned under roadmap entry R12 in
`docs/PLAN.md`.

## Community Results

Other coding-agent harnesses can also serve as baselines alongside `stock-pi`.

### Round 1 (December 26 and 27, 2026)

Two setups on the same seven hidden tasks, five passes each, 1800 seconds per run, one model for everyone (`deepseek-v4.1-flash` at list price). Each run got a fresh workspace, the setup mounted read-only, and the hidden tests ran in a separate container with no network.

| Setup | Pass Rate | Runs | Timeouts | Median Time | Cost per Solve | Setup link |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| `stock-pi` | 54.3 % | 35 | 4 | 572 s | $0.13 | baseline |
| `bash-harness` | 34.3 % | 35 | 5 | 272 s | $0.14 | [round1/bash-harness](https://github.com/pungggi/pi-harness-eval/tree/main/setups/bash-harness) |

What the numbers say, and what they do not:

- **The difference is within the noise.** With 35 runs per setup the standard error of a pass rate near 50 % is about 8.4 percentage points, so a gap of 20 points on seven tasks is a signal, not a verdict. It needs more runs and more tasks.
- **`bash-harness` was faster and cheaper per run**, and solved fewer tasks. Cost per solve ends up level because it divides by the number of solves.
- **The stable signals point the same way.** Tokens per run and the first prompt change little from run to run. Over the runs with a result, `stock-pi` used 3.09 M tokens per run, `bash-harness` 1.63 M. The first prompt was 2,390 tokens for `stock-pi` and 4,604 for `bash-harness`: the setup's own instructions and tools are about 2,200 tokens more on every request. The cache hit rate was 98 % and 97 %.
- **Three `stock-pi` runs ended in an error, not a result.** They were lost to a shared one-request-at-a-time inference slot, carry no tokens, and are counted as not passed. This is also why the `stock-pi` run shows as failed on GitHub: two of its jobs exited non-zero because of those errors, while all 35 rows were written.
- **One task is a trap, not a measurement.** `task_14` demands exact line and column positions for CRLF inside quoted fields; it went 2 of 5 and 0 of 5 and is being replaced.

Per task (passed of 5):

| Task | `stock-pi` | `bash-harness` |
| --- | ---: | ---: |
| `task_11` timezone and DST scheduler | 1 | 2 |
| `task_12` TTL cache | 3 | 3 |
| `task_14` quoted fields | 2 | 0 |
| `task_15` retry with deadline | 4 | 1 |
| `task_16` interval merge | 2 | 1 |
| `task_17` record store query | 2 | 3 |
| `task_18` export registry | 5 | 2 |

Raw data: `results.csv` of runs [51971933134](https://github.com/pungggi/pi-harness-eval-tasks/actions/runs/51971933134) (`stock-pi`) and [52134136016](https://github.com/pungggi/pi-harness-eval-tasks/actions/runs/52134136016) (`bash-harness`). The task pack is private; the tasks are described in [Tasks](#tasks).

## How this is verified

CI runs on every push and checks the parts that are easy to get wrong:

- **Definition of Done 1**: the image builds, and `pi --help`, `pi --version` and every flag the runner uses exist inside it.
- **Definition of Done 2**: all three tasks fail on the unmodified repo inside a `--network none` container with exit code 1, and planted cheat files do not change that.
- **Runner in Docker**: a stub `pi` proves the isolation without an API key: read-only setup, hidden tests unreachable, non-root user, scrubbed key, cheat, timeout grading, estimated tokens, proxy `START` line, error handling, and resume.
- **Unit tests** on Python 3.11, 3.12, 3.14 and Windows.

The manual `E2E Eval` workflow runs a real evaluation with the secret `EVAL_API_KEY` and uploads `results.csv` and `logs/`.

## Security model

Running untrusted community setups exposes two primary targets: the provider API key (`EVAL_API_KEY`) and the benchmark task content. In `0.3.0`, the runner keeps the real credential outside the execution container and restricts outbound network traffic to a single proxy endpoint.

- **Agent egress and key isolation**: The agent container never receives `EVAL_API_KEY`; it receives a dummy value and runs on a Docker `--internal` network with no route to the internet and no external DNS.
- **Proxy boundary**: Its only exit is a reverse proxy container running as an unprivileged user (`--user 1000:1000`) and bound exclusively to its internal-network IP that forwards strictly to the configured `EVAL_BASE_URL` host on allow-listed inference paths (`/chat/completions` and `/models`; `/responses` and `/messages` are refused while request pinning is active, which is the case in every run) and injects the real `Authorization` header upstream, replacing any client-supplied header. The real key lives only in the proxy container environment and never appears on a command line, in logs, or inside the agent container.
- **Request pinning**: The proxy reads the body of every `POST <base path>/chat/completions` request and keeps only the keys of the stock request (`model`, `messages`, `stream`, `stream_options`, `store`, `max_tokens`, `tools`, `reasoning_effort`, plus `thinking`, `temperature`, or `top_p` when a run pins them). Every other key is removed. `model` and `reasoning_effort` (`medium`), `max_tokens` (65536), and `thinking` with `--thinking-mode` are enforced: a missing value is added, a different one is replaced. A body that is not a JSON object with a `messages` array gets HTTP `400`; `/responses` and `/messages` get HTTP `403`; the upstream always receives the re-serialised JSON. A setup may ship `settings.json` thinking levels or a `before_provider_request` extension hook, but its request reaches the upstream in the stock shape. Each rewrite adds one `REWRITE` line to `proxy.log`. The pinned values and their sources are in [docs/DESIGN-v1.4.md](docs/DESIGN-v1.4.md).
- **Container hardening**: Agent and grading containers always run as the host user with `--cap-drop=ALL`, `--security-opt=no-new-privileges`, and `--pids-limit 256` (configurable); `--memory` (setting `--memory-swap` equal to `--memory`) and `--cpus` are optional flags kept off by default so heavy setups are not OOM-killed unexpectedly.
- **Setup hooks**: If a setup provides `hooks/setup.sh`, the hook runs in a separate container with internet egress so package managers can install pinned packages, bounded by `--hook-timeout` (default 300 s), without `EVAL_API_KEY` and without the task workspace.
- **Static setup report**: `--report-setups` uses the same internal-network capture proxy with zero internet egress and no `--network host`, so untrusted setups cannot reach host loopback services.

## Reviewing a submission

Before running a community setup, run `python3 scripts/scan_setup.py setups/<name>` to flag network calls, child processes, environment reads, dynamic `eval`, `models.json` `"!command"` hooks, `mcp.json` servers, symlinks, forbidden or unexpected files, extra files under `hooks/`, unpinned or URL/git/tarball package installs, and dynamic `settings.json` writes. The scanner uses the Python standard library only, makes no network calls, and never executes files or follows symlinks out of the setup directory.

Exit code `0` means no unsuppressed findings and no stale allow-list entries, `1` means findings or stale entries were reported, and `2` means a usage, manifest JSON, or allow-list error. Pass `--json` for machine-readable output. When `--allow-list` (legacy alias `--allowlist`) is omitted and `<parent-of-setup>/.scan-allowlist.json` exists (for example `setups/.scan-allowlist.json`, dot-prefixed so it is ignored as a setup), the scanner loads it automatically; an explicit flag overrides the default.

Three request knobs are reported as `attention` and never change the exit code: `defaultThinkingLevel` and `modelThinkingLevels` in `settings.json`, and a `before_provider_request` hook in `extensions/`. The proxy pins those request fields (see [Security model](#security-model)), so they inform the review and do not block it.

- **Run the static scanner**: Execute `python3 scripts/scan_setup.py setups/<name>` and inspect every reported finding.
- **Check `proxy.log` for `REWRITE` lines**: After a run, `grep REWRITE logs/proxy.log` lists every request field a setup tried to change, with the setup name, the field, and the old value. Many lines mean the setup depends on request changes that the benchmark does not allow.
- **Read `hooks/setup.sh` by hand**: Confirm every package install is pinned to an exact semver or 40-character commit SHA, inspect package sources, and verify the script never modifies `settings.json` dynamically.
- **Read `models.json`, `mcp.json`, and `settings.json` by hand**: Confirm there are no `"!command"` shell hooks in `apiKey` or `headers`, review any declared MCP server command or remote endpoint, and check all `packages` entries.
- **Read `extensions/` and `skills/` by hand**: Check all code and instruction files for prompt injection, covert exfiltration attempts, or unexpected tool behaviour.
- **Run `--report-setups`**: Inspect system prompt size, tool count, and skill count before spending API credits.
- **Keep allow-list entries pinned**: Only add a waiver to `setups/.scan-allowlist.json` after auditing the exact line, pinned with `rule`, exact POSIX relative `path`, `snippet` or full 64-hex `sha256`, and a dated `reason`. Wildcards are rejected with exit `2`, and stale waivers fail the scan with exit `1`.

## Limitations

- **Upstream API covert channel**: The proxy blocks direct internet egress and protects `EVAL_API_KEY`, but it cannot stop a hostile setup from encoding task files into prompts sent to the authorized upstream LLM API.
- **Inference quota waste within run limits**: A hostile setup can trigger valid chat completions up to `--timeout` and `--max-tokens`.
- **Setup hook egress**: `hooks/setup.sh` keeps internet access for package installs; only run hooks you have reviewed.
- **Static scanner is triage, not a gate**: `scripts/scan_setup.py` matches patterns line by line. A deliberately obfuscated extension (string concatenation, encoded payloads) can evade it, so the manual read of every setup file stays required.
- **Pinned request values are the stock values**: The proxy enforces `max_tokens` as a constant and cannot reproduce the lower value pi sends when the context is within 64 k tokens of the context window; such a request would fail upstream instead. Only the `chat/completions` route is open and pinned in a run, so `--models-template` must declare `api: openai-completions` (exit `2` otherwise).
- **Request bodies are buffered**: The proxy reads each chat completion before forwarding it (HTTP `413` above 64 MiB, HTTP `415` for compressed bodies). The response stream still passes through untouched.
- **Proxy source inside the agent container**: The agent image also holds the proxy script (`/usr/local/bin/eval-proxy.mjs`), so an agent can read the proxy source with a shell command. The key is not there: the file holds no key, and the agent container gets only the placeholder. Moving the proxy source out of the agent container is planned for v1.5 (D36 in `docs/DEVIATIONS.md`).
- **Host kernel exploits**: Docker namespaces, dropped capabilities, and `no-new-privileges` shrink the kernel attack surface, but runs still rely on ephemeral CI runners for host isolation.
- **Docker hosts**: Docker integration and internal-network proxy tests run in GitHub Actions on Linux only; Docker Desktop on Windows and macOS has not been exercised yet.
- **Optional pricing input**: Cost tracking requires `EVAL_PRICE_INPUT` and `EVAL_PRICE_OUTPUT` in the environment; otherwise `Cost per Solve` reports `n/a`.
- **Context token cap only**: `--max-tokens` bounds total reported tokens (cache reads included) rather than dollar cost; `--max-cost` is not yet implemented.

## Further reading

- **HarnessTax** ([arXiv:2612.05657](https://arxiv.org/abs/2612.05657), tool: [harnesstax.github.io](https://harnesstax.github.io/)): Across 7 models and three harnesses on SWE-bench Lite and Terminal-Bench 2.0, harness choice barely moves success rates but swings cost by up to about 5x, with Pi consistently cost-effective.
- **Freehand** ([arXiv:2612.02442](https://arxiv.org/abs/2612.02442)): Frontier models do best with minimal harnesses.
- **Better Harnesses, Smaller Models** ([arXiv:2607.08938](https://arxiv.org/abs/2607.08938)): Weaker models gain from an adapted harness.
