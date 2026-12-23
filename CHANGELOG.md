# Changelog

All notable changes to `pi-harness-eval`. Format: Keep a Changelog, date format
YYYY-MM-DD. A version marks a reviewed state of `main`; nothing is published
beyond the repository itself.

## [0.5.0] - 2026-12-23

### Added

- **Request pinning at the proxy (`docker/eval-proxy.mjs`)**: In forward mode with `EVAL_PIN` set, the proxy reads every `POST <base path>/chat/completions` body and forwards only the re-serialised JSON, with a corrected `Content-Length`. `model` and `reasoning_effort` are set to the pinned values when missing or different, `max_tokens` (the field the model entry's `compat` names) likewise, and `thinking` only when `--thinking-mode` is set. An allow-list then keeps only the keys of the stock request (`model`, `messages`, `stream`, `stream_options`, `store`, `max_tokens`, `tools`, `reasoning_effort`, plus pinned `thinking`, `temperature`, or `top_p`); every other top-level key is removed. A body that is not a JSON object with a `messages` array gets HTTP `400`; `/responses` and `/messages` get HTTP `403`. Each rewrite writes one `REWRITE` line, each refused body one `REJECTED` line, and each request to a closed route one `REFUSED` line (setup, field, old value cut to 40 characters, new value, or route and reason; never bodies or keys). Compressed bodies get HTTP `415`, bodies over 64 MiB HTTP `413`. Without `EVAL_PIN` the proxy behaves as before; an invalid `EVAL_PIN` keeps it from starting.
- **Runner side**: `build_request_pin` derives the pinned values from the eval model entry the runner generates, `ProxySession` passes them as one `EVAL_PIN` environment argument, and the dry run and the run log print `request pin`. The generated `eval` provider sends an `X-Eval-Setup` header (stripped upstream) so log lines name the setup. `--models-template` must declare `api: openai-completions`, an entry for `EVAL_MODEL`, and a `compat.maxTokensField` of `max_tokens` or `max_completion_tokens` (exit `2` otherwise).
- **Context-length error detail**: A provider message that reports an over-long prompt (`context length`, `maximum context`, `too many tokens`, and similar) now gives `error_detail=context_length` instead of an empty value.
- **Scanner attention rules**: `scripts/scan_setup.py` reports `defaultThinkingLevel` and `modelThinkingLevels` in `settings.json` and a `before_provider_request` hook in JS/TS files as `attention` findings (`REQ_THINKING_LEVEL_DEFAULT`, `REQ_THINKING_LEVELS_PER_MODEL`, `REQ_PAYLOAD_REWRITE`): printed as `[ATTENTION]`, listed under `attention` in `--json`, never part of the exit code, never waived.
- **Tests**: `tests/node/proxy-pin.test.mjs` starts the real proxy next to a recording upstream (tampered, stock, missing-field, every removed key, the `400`, `403`, `413`, and `415` refusals, duplicate keys, chunked bodies, truncation and redaction, the label cut, thinking-mode, a pinned temperature, the alternate output-limit field, no-pin, and invalid-pin cases) and runs inside the Python suite through `tests/test_proxy_pin_node.py`. `tests/test_request_pin.py` covers the pin derivation, the label header, the proxy command, the unsupported output-limit field, and that a setup's `samplingParamsByThinkingLevel` does not survive the merge. `tests/test_runner_core.py` covers `error_detail=context_length`. The fake-docker run asserts the `EVAL_PIN` argument and the label header per setup. A Docker stub test sends what a `before_provider_request` hook returns and asserts the upstream saw the stock request and that `proxy.log` has the seven `REWRITE` lines; the stub's other proxy probes now send stock-shaped completions, because bodies without `messages` are refused.
- **Documentation**: README sections `Logs`, `Security model`, `Reviewing a submission`, and `Limitations`; `docs/DESIGN-v1.4.md` with the pinned-values table; deviations D35 and D36.

### Changed

- **Scanner output**: `--json` gains an `attention` list, and the text summary ends with the number of attention findings.

Official run on commit `bbedf56` (E2E Eval workflow run 51386392995 in this
repository, 2026-12-23): `stock-pi` passed 2 of 3 tasks (66.7 %, 95 % Wilson
interval 20.8 to 93.9). `task_01_bugfix` passed in 66.4 s, `task_02_refactor` in
150.6 s. `task_03_compaction_recall` timed out at 600 s after 7 completed
compactions; 2 of its 13 hidden tests passed, the ten recall tests failed, and
`correct_at_timeout` is false. All 97 model requests went through the proxy and
returned 200; the proxy wrote no `REWRITE` line. One `REJECTED` and one `REFUSED`
line answer four requests that the agent itself sent to the proxy at 17:00:57 UTC
after reading the proxy source in its container: a body without `messages`
(HTTP 400) and requests to routes that are closed or unknown (HTTP 403). The
owner accepted the run with this reading of the gate (D36).

## [0.4.0] - 2026-12-22

### Added

- **Diagnostic timeout grading (`correct_at_timeout`)**: Timed-out runs are now graded once on their final workspace inside the separate no-network grading container so reviewers can tell whether a workspace was already correct when `--timeout` hit. The new 21st CSV column records `true`, `false`, or empty (for non-timeout rows, non-0/1 exit codes, grade timeouts, or staging errors, each noted in `grade.log` without turning the row into `error`), and per-task summary lines append `; time-limited <t>, of which correct <c>` when a task and setup have timeout rows. Why: a `timeout` outcome otherwise hides whether work was already solved.
- **Estimated output tokens (`tokens_estimated`)**: Replies cut while streaming on `timeout` or `budget` rows now estimate missing output tokens as `ceil(chars / 4)` over streamed `text_delta` and `thinking_delta` chunks, skipped when the reply already reported output tokens above `0`. The estimate is added to `output_tokens` and included in `cost_output_usd`, and the new 22nd CSV column marks those rows `true` (`false` otherwise). Why: killing a streaming reply drops its final usage chunk, undercounting tokens and list-price cost.
- **Content-filter error detail**: When a provider ends a reply with finish reason `content_filter` (matched on `rawStopReason`, with an exact fallback on `errorMessage`), the runner appends `[eval_runner] provider content filter` to the stderr log and prints `-> error: provider content filter (...)` on the console line without adding a CSV column. Status stays `error` so resume retries it. Why: a bare `error` hides why the provider stopped the reply.
- **Proxy request `START` line (`docker/eval-proxy.mjs`)**: Writes one timestamped `START` line (method and sanitized path) after route validation and before reading the request body, alongside the unchanged completion line and single-log guard. No headers or bodies are logged. Why: a request still open when the agent is killed previously left no trace in `proxy.log`.
- **Vendor thinking switch (`--thinking-mode enabled|disabled`)**: Sets `samplingParams.thinking` (`{"type": "enabled"}` or `{"type": "disabled"}`) on the `EVAL_MODEL` entry inside the generated `eval` provider while preserving other keys of an existing `samplingParams` object. Keeps `results.csv` at 22 columns, logs `thinking_mode=<enabled|disabled|default>` in dry-run and per-run headers, writes `[eval_runner] thinking-mode: <enabled|disabled>` at the top of `stderr.log` when set, and extends capture mode and `--report-setups` (JSON and table `Thinking` column) to record `thinking` and `reasoning_effort` when present. Why: lets callers pass the vendor's `thinking.type` parameter through `pi`'s `samplingParams` and verify it in `--report-setups`.
- **Unit, fake-docker, and Docker stub tests**: Covers timeout grading outcomes, all CSV widths and tail validation, the per-task time-limited clause, token estimates for `timeout` and `budget` (and `false` elsewhere), all three content-filter variants, Docker timeout grading, and proxy `START` line persistence for an in-flight request.
- **Documentation**: Updates `README.md` for the 22 columns, diagnostic and estimate labels, per-task clause, content-filter detail, two-line `proxy.log`, and the `--timeout` / R12 sentence in `Tasks`, and adds deviations D31 to D34 in `docs/DEVIATIONS.md`.

### Changed

- **CSV schema (22 columns)**: Appends `correct_at_timeout` and `tokens_estimated` after `tests_touched`. The reader accepts 8-, 11-, 13-, 15-, 16-, 20-, 21-, and 22-column files.
- **Timeout row grading and summary**: `status` stays `timeout`, `passed` stays `false`, diff columns stay empty, `duration_sec` stays the agent time, and the summary table keeps its 8 columns. Staging and grading now share `_stage_and_run_grade(...)` so normal and timeout grading follow the same container contract.

## [0.3.0] - 2026-12-21

Official run on commit `fd6fac0` (E2E Eval workflow run 50890618770 in this
repository): `stock-pi` passed 2 of 3 tasks (66.7 %, 95 % Wilson interval 20.8
to 93.9). `task_03_compaction_recall` timed out at 600 s after 5 completed
compactions; its last request returned no output for 5 minutes and 49 seconds,
while a job of another evaluation used the second slot until 20:39:21 UTC.
Every request went through the proxy. A timeout row is a measured outcome
(D30).

### Added

- **Internal-network reverse proxy (`docker/eval-proxy.mjs`)**: Node built-in HTTP/HTTPS proxy copied into `/usr/local/bin/eval-proxy.mjs` with zero external dependencies. It binds strictly to its internal-network IPv4 address, allows only exact inference routes (`POST <base>/chat/completions`, `POST <base>/responses`, `POST <base>/messages`, `GET <base>/models`), strips hop-by-hop, `Connection`-listed, and credential headers in both directions, injects the real `Authorization: Bearer` header upstream, streams responses unbuffered with configurable idle timeout (`EVAL_PROXY_IDLE_TIMEOUT_SEC`, default `120` s), destroys sockets on `CONNECT`, `Upgrade`, and mid-stream failures, and logs sanitized, body-free, key-free access lines.
- **Capture mode for `--report-setups`**: `EVAL_PROXY_MODE=capture` replaces the host-bound `RequestCaptureServer` and removes `--network host` on Linux. Bodies over 8 MB return HTTP `413`, invalid JSON returns HTTP `400`, and only sanitized system messages and tool schemas are written atomically to `/capture/request.json`.
- **Proxy DNS pre-check**: After attaching the proxy container to `bridge`, the runner verifies hostname resolution with `node:dns` and exits `2` with cleanup when lookup fails. Literal IP upstreams skip the lookup.
- **Hardening flags and hook timeout**: Added `--pids-limit` (default `256`, `64` on proxy), optional `--memory` (with equal `--memory-swap`), optional `--cpus`, and `--hook-timeout` (default `300`, `0` to disable). Applied `--cap-drop=ALL` and `--security-opt=no-new-privileges` to agent, grading, hook, proxy, and preflight containers, and `--read-only` with a `/tmp` tmpfs to grading and proxy containers.
- **Symlink escape guard in `docker/eval-agent.sh`**: Rejects any symlink whose `realpath -m` target is neither `/pi-setup` nor under `/pi-setup/`, blocking sibling prefix tricks such as `/pi-setup-evil`.
- **Appended CSV diff metrics (20 columns)**: Added `lines_added`, `lines_deleted`, `files_changed`, and `tests_touched` after `compactions`, computed with the Python standard library before grading and left empty for `timeout`, `budget`, `invalid`, and `error` rows. The reader accepts 8-, 11-, 13-, 15-, 16-, and 20-column files.
- **Workflow inputs and CI proofs**: Added `pids_limit`, `memory`, `cpus`, and `hook_timeout` inputs to `.github/workflows/e2e.yml`, added `node --check /usr/local/bin/eval-proxy.mjs` to the `docker` job of `.github/workflows/ci.yml`, and added Docker integration tests proving no egress, DNS behaviour, proxy refusals, header stripping, key injection, chunked requests, SSE streaming, error pass-through, capture bounds, and hardening compatibility.
- **Static setup scanner (`scripts/scan_setup.py`, standard library only)**: scans a setup directory read-only for 16 security rules covering network calls, child processes, environment reads, dynamic code evaluation, `models.json` `"!command"` hooks, `mcp.json` servers, symlinks, forbidden or unexpected layout files, extra files under `hooks/`, unpinned or URL/git/tarball package installs, and dynamic `settings.json` writes. Supports pinned JSON allow-lists (no wildcards, stale waiver detection), `--json` output, and exit codes `0`, `1`, and `2`. Includes malicious and clean fixtures under `tests/fixtures/scan/`, unit tests in `tests/test_scan_setup.py`, and CI checks in the `python` job. Why: flags risky patterns before a maintainer reviews or runs a community setup.
- **Security and review documentation (`README.md`)**: adds `Security model` (egress boundary, proxy key injection, hardening flags, hook scope, and capture proxy isolation), `Reviewing a submission` (scanner usage, allow-list rules, and manual checklist), updated `Limitations`, and a note on the diff columns in `Reading the numbers`. Why: documents both the protections of `0.3.0` and what remains out of scope.

### Changed

- **Key isolation for agent and preflight containers**: `EVAL_API_KEY` inside agent and preflight containers is now the dummy value `eval-proxy-dummy`, while `models.json` points at `http://eval-proxy:8080<base_path>`. The real key reaches only the proxy container via `-e EVAL_API_KEY`.
- **Dry-run output**: `--dry-run` now prints the redacted internal network creation, proxy startup, `bridge` connect, teardown, and hardened container commands.
## [0.2.0] - 2026-12-21

### Added

- **Token budget (`--max-tokens`)**: monitors streamed `usage.totalTokens` across assistant messages (including cache reads) and kills the agent container when the running total exceeds the cap. Overruns record status `budget` with token counts captured up to the kill, are skipped on resume, and are reported in a summary note (`Budget overruns: N run(s).`).
- **Static setup report (`--report-setups`, `--report-json`)**: captures each setup's first `/v1/chat/completions` system prompt and tool schemas using a loopback-only stdlib capture server and a dummy key, without model calls or real credentials. Includes `docs/SETUP-REPORT.md` with the HarnessTax evaluation and a real-image Docker check in CI.
- **Task-level settings (`tasks/<task>/agent-settings.json`)**: deep-merges optional per-task settings over setup settings (task wins, nested objects merged key by key, lists replaced) and resolves `"eval/{{EVAL_MODEL}}"` object keys to the active model reference.
- **CSV `compactions` column**: appended as the 16th column counting completed compactions (`compaction_end` events with `aborted: false` and a `result` object); the reader continues to tolerate 8-, 11-, 13-, and 15-column files.
- **Summary uncertainty (Wilson interval and per-task lines)**: prints the 95% Wilson score interval inside the `Pass Rate` cell (`66.7 % [20.8, 93.9]`, keeping the column list unchanged) and one per-task range line below the table.
- **Compaction requirement (`tasks/<task>/requirements.json`) and status `invalid`**: optional per-task `min_compactions` requirement. Normal runs below that count are recorded as `invalid` (not graded, counted like `failed`, skipped on resume) with a summary note reporting their count.
- **Compaction and recall task (`tasks/task_03_compaction_recall`) with
  threshold grading**: generates 14 sequential live operational dossiers using
  fresh CSPRNG values and a salted SHA-256 journal, forces compaction through
  task-level `agent-settings.json`, requires `min_compactions: 1` via
  `requirements.json`, and grades 10 fact questions at `pass_threshold = 7`
  alongside strict closed-book protocol checks. Why: tests whether a setup
  preserves exact earlier tool output across compaction rather than only
  summarizing it.

### Changed

- **Default `--timeout` raised to 600 seconds** in both `eval_runner.py` and `.github/workflows/e2e.yml` so longer setups and compaction tasks have enough headroom.
## [0.1.0] - 2026-12-20

First working version. A real run of `stock-pi` with `deepseek-v4.1-flash`
passed both starter tasks (`E2E Eval` workflow run 50672406539 in this
repository, commit `b432840`).

### Added

- **Runner (`eval_runner.py`, standard library only)**: runs every
  `(setup, task, pass)` tuple in one ephemeral agent container and grades it in
  a second container without network. A row is appended to `results.csv` the
  moment a run ends. Why: a fixed-price inference slot serves one request at a
  time, and an interrupted run must resume where it stopped.
- **Auto-resume**: rows with status `passed`, `failed` or `timeout` are skipped
  on the next run, `error` rows are retried. Why: an infrastructure failure such
  as HTTP 429 outside the flat-rate window says nothing about the setup.
- **CSV with 15 columns**: the eight specified columns in order, then
  `cache_read_tokens`, `cache_write_tokens`, `first_prompt_tokens`,
  `cost_input_usd`, `cost_output_usd`, `model` and `pi_version`. Why: cache
  rate, prompt overhead, cost and provenance come free from the run.
- **Markdown summary table** sorted by pass rate, with `Delta vs. stock-pi` and
  `Cost per Solve`. Prices are optional (`EVAL_PRICE_INPUT`,
  `EVAL_PRICE_OUTPUT`, `EVAL_PRICE_CACHE_READ`, `EVAL_PRICE_CACHE_WRITE`) and
  the runner computes costs from its own token columns.
- **Image**: `node:22-bookworm-slim` with Python 3.11, pytest and
  `@earendil-works/pi-coding-agent` 1.10.0; build args `PI_PACKAGE` and
  `PI_VERSION`.
- **Setups** mirror `~/.pi/agent`. They are mounted read-only and copied into a
  writable agent directory; an optional `hooks/setup.sh` installs packages
  before the timed run.
- **Two starter tasks** with hidden tests outside the workspace:
  `task_01_bugfix` and `task_02_refactor`.
- **Task checks (`scripts/check_tasks.py`)**: lint, fail-before, planted cheat
  files, determinism, duration, pass-after for reference solutions and near
  misses.
- **CI**: unit tests on Python 3.11, 3.12, 3.14 and Windows; image build;
  `pi --help` and version; both tasks fail on the unmodified repo in a
  `--network none` container; a stub-pi Docker test that proves isolation
  without an API key.
- **Manual `E2E Eval` workflow**: runs a real evaluation and uploads
  `results.csv` and `logs/`.

### Fixed

- Findings of two independent review passes: grading never follows symlinks
  created by the agent, the torn-line repair of `results.csv` is atomic, Ctrl-C
  during the preflight exits 130 and kills its containers, a run is `error`
  only when pi's event stream says so (pi exits 0 after failed retries), and a
  collection error in the hidden tests counts as a failed run, not as a broken
  harness.

### Tests

- 63 unit tests and one Docker integration test with a stub pi (64 discovered
  in total).
