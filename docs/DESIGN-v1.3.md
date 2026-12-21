# Design: pi-harness-eval v1.3 (0.4.0)

Status: design for `v1.3` (`0.4.0`). Binding contracts remain in `docs/PLAN-v1.3.md`,
`docs/PLAN.md` sections 3.3 and 3.5, `docs/PLAN-v1.1.md` section 3.7, and
`docs/PLAN-v1.2.md` section 4.4. Line numbers refer to `eval_runner.py` and
`docker/eval-proxy.mjs` at `38f5c5a3a0823c13b879b1b38cbf1f81ecb63a3c`.

## 1. Motivation

Four small gaps appeared during calibration and official `0.3.0` runs. Each change
improves observability or accounting without changing how a setup executes or how
pass rates are scored.

- **Timed-out runs hide workspace state (T1)**: In a calibration (6 tasks, 30
  passes), 15 hit the 600 s limit: six in one long regular text reply (67,000 to
  83,000 chars, not a thinking block), nine in ordinary work (19 to 93 tool calls,
  20,000 to 30,000 output tokens). Whether caused by slot latency or a long reply,
  `timeout` says nothing about whether the workspace was already correct.
- **Cut replies lose output tokens (T2)**: A kill mid-reply drops the trailing
  message before its usage chunk arrives, losing those output tokens and cost.
- **Content-filter stops look generic (T3)**: An OpenAI-compatible
  `finish_reason: "content_filter"` records a bare `error` with no readable detail.
- **In-flight requests leave no trace (T5)**: `docker/eval-proxy.mjs` logs only on
  completion. In the official `0.3.0` run, a timed-out task waited 5 minutes and
  49 seconds on an open request with no line in `proxy.log`.

## 2. Timeout grading and `correct_at_timeout` (T1)

### Control flow in `execute_single_run`

Today `execute_single_run` (`eval_runner.py:2511`) calls `_run_container_streaming`
(`eval_runner.py:2416`) and `classify_agent_outcome` (`eval_runner.py:1336`), then
returns early at lines 2692 to 2710 without grading. In `0.4.0`:

- **Non-timeout failures (`budget`, `error`, `invalid`)**: Return immediately with
  `correct_at_timeout=None`. `budget` is not graded and still beats `timeout`.
- **Timeout runs (`timeout`)**: Skip `compute_diff_metrics` (`eval_runner.py:879`)
  so all four diff columns stay empty, then grade the final workspace once. Status
  stays `timeout` and `passed` stays `False`.
- **Normal finishes**: Compute diffs (`eval_runner.py:2713`) and grade via
  `classify_grade_outcome` (`eval_runner.py:1361`) with `correct_at_timeout=None`.

Extract lines 2714 to 2770 (staging, grading run, `grade.stderr.tmp` merge) into a
shared `_stage_and_run_grade(...)` helper so both branches stay DRY.

### Interplay, time accounting, and interrupts

- **Compaction requirement**: `classify_agent_outcome` checks `min_compactions`
  after `budget`, `timeout`, and `error`, so timeouts are still never `invalid`.
- **Time accounting**: `duration_sec` stays the agent time (near `--timeout`),
  excluding grading time for comparability with non-timed-out rows.
- **Ctrl-C and SIGTERM**: Timeout grading uses `_run_container_streaming` and
  `ActiveContainerTracker`, so interrupts kill it, write no row, and exit `130`.

### Grading timeout and the three outcomes

Timeout grading keeps `--grade-timeout` (default `120` s) and the existing grading
contract (`--network none`, read-only staged mount of `repo/`, `tests/`, and
`test_hidden.sh`, `symlinks=True`). Do not reuse `classify_grade_outcome`
(`eval_runner.py:1361`) for timeout rows because it maps `timed_out=True` to
`"failed"` for normal runs.

Add `classify_timeout_grade_outcome(timed_out, returncode) -> Optional[bool]`:

| Grading outcome | `correct_at_timeout` | `status` / `passed` | `grade.log` note |
| --- | --- | --- | --- |
| Exit code `0`, not timed out | `true` | `timeout` / `false` | None |
| Exit code `1`, not timed out | `false` | `timeout` / `false` | None |
| Other exit code, grade timeout, or staging error | empty (`None`) | `timeout` / `false` | `[eval_runner]` note |

For the third outcome, status stays `timeout` (never `error`) and a scrubbed note
is appended to `<task>_pass<n>.grade.log`:

- **Grade timeout**: `[eval_runner] Grading timed out after {grade_timeout_sec}s (timeout diagnostic left empty)`
- **Non-0/1 exit**: `[eval_runner] Timeout diagnostic grading exited with code {grade_rc} (left empty)`
- **Staging error**: `[eval_runner] Failed to stage grading directory for timeout diagnostic: {exc}`

### Resume rules and summary

Resume is unchanged: `timeout` stays in `COMPLETED_STATUSES` (`eval_runner.py:93`)
and is skipped; `error` is retried. `format_summary` (`eval_runner.py:1420`) keeps
its 8 columns, `Pass Rate`, Wilson interval, and `Cost per Solve` formula untouched
(`Avg Tokens` and `Cost per Solve` read stored CSV columns, so T2 estimates flow in).

In `_format_per_task_lines` (`eval_runner.py:1387`), count per `(task, setup)`
rows with `status == "timeout"` (`t`) and the subset with
`correct_at_timeout is True` (`c`):

- **Single completed setup, `t > 0`**: Append `; time-limited {t}, of which correct {c}`
  (example: `- task_02_refactor: passed 1/2 (stock-pi); time-limited 1, of which correct 1`).
- **Multiple completed setups**: For each setup of the task with `t > 0`, sorted
  alphabetically, append `; time-limited {t}, of which correct {c} ({setup})`.
- **No timeout row for the task and setup**: Omit the clause.

## 3. CSV schema (22 columns)

`results.csv` grows to 22 columns: column 21 is `correct_at_timeout` and column 22
is `tokens_estimated`. `e2e.yml` gets no new input.

- **`CSV_COLUMNS` (`eval_runner.py:62`)**: Append `"correct_at_timeout"` and
  `"tokens_estimated"`; add `CSV_COLUMNS_20` and `CSV_COLUMNS_21` beside lines 84-88.
- **`ResultRow` (`eval_runner.py:122`)**: Add `correct_at_timeout: Optional[bool] = None`,
  `tokens_estimated: bool = False`, and in-memory-only `error_detail: str = ""`.
- **`_parse_csv_row` (`eval_runner.py:953`)**: Accept 8, 11, 13, 15, 16, 20, 21,
  and 22 columns (widths <= 20 default to `None`/`False`; width 21 defaults
  `tokens_estimated` to `False`). Column 21 takes `""`/`"true"`/`"false"`; column 22
  takes `"true"`/`"false"`.
- **`_read_results_with_status` (`eval_runner.py:1067`)**: Accept `CSV_COLUMNS_21`
  and `CSV_COLUMNS_20` headers. **`_format_csv_row` (`eval_runner.py:1122`)**:
  Write column 21 as `""`/`"true"`/`"false"` and column 22 as `"true"`/`"false"`.

## 4. Estimated tokens for a cut reply (T2)

### Streamed events in `pi` 1.10.0

`toJsonEvent` in `json-event.js` wraps each `message_update` as
`{"type": "message_update", "usage": ..., "assistantMessageEvent": ...}` without
the cumulative `partial` snapshot. In `openai-completions.js`, `output.usage.output`
stays `0` during streaming until the final usage chunk arrives right before
`finish_reason` and `message_end`.

Text chunks emit `assistantMessageEvent.type == "text_delta"` and reasoning chunks
emit `"thinking_delta"`, each with a string `delta`. `text_end` and `thinking_end`
repeat the full block text and are ignored to prevent double-counting.
`toolcall_delta` is excluded because the contract counts text and reasoning only.

### Changes to `EventStreamAccumulator` and `execute_single_run`

Today `EventStreamAccumulator` (`eval_runner.py:1200`) parses events across
`__init__` (1203), `_finalize_current` (1215), `running_total_tokens` (1228),
`feed_line` (1235), and `finalize` (1292), called by `parse_jsonl_events` (1328).
Track `_current_streamed_chars = 0` on the open assistant message:

- **Reset**: `_finalize_current` resets `_current_streamed_chars` to `0`.
- **Count deltas**: On `message_update`, set `_in_assistant = True` and, even
  without `usage`, add `len(delta)` for `text_delta` and `thinking_delta` strings.
- **Finalize**: Before `_finalize_current()`, if `_in_assistant`,
  `_current_streamed_chars > 0`, and `_current_usage` is `None` or has `output == 0`:

```python
estimated = (self._current_streamed_chars + 3) // 4  # math.ceil(chars / 4)
```

Store `estimated_partial_output_tokens: int = 0` on `UsageSummary`
(`eval_runner.py:158`). Requiring `output == 0` avoids double-counting when a reply
already reported `usage.output > 0` before the kill. `running_total_tokens` (1228)
stays on reported `usage.totalTokens` so `--max-tokens` enforcement is unchanged.

In `execute_single_run` (2511), apply the estimate only on `timeout` or `budget`
before `compute_run_costs` (`eval_runner.py:258`):

```python
tokens_estimated = (
    agent_failure_status in ("timeout", "budget")
    and usage.estimated_partial_output_tokens > 0
)
output_tokens = usage.output_tokens + (
    usage.estimated_partial_output_tokens if tokens_estimated else 0
)
```

Earlier finalized messages stay in `_assistant_usages`, so `output_tokens` adds
the estimate to prior output and `cost_output_usd` includes it. `passed`, `failed`,
`invalid`, and `error` rows always record `tokens_estimated=false`.

## 5. Content-filter error detail (T3)

For `openai-completions`, `pi` 1.10.0 (`openai-completions.js`,
`openrouter-finish-reason.js`, `error-body.js`, `json-event.js`) maps
`choice.finish_reason == "content_filter"` to `rawStopReason: "content_filter"`
(or `"content_filter.<native>"` on OpenRouter), `stopReason: "error"`, and
`errorMessage: "Provider finish_reason: content_filter"` (plus
`" (native_finish_reason: <native>)"` when OpenRouter differs). `retry.js` matches
`"provider finish_reason: error"` but not `"content_filter"`, so `pi` does not
auto-retry it and `message_end` reaches stdout untouched.

Extend `EventStreamAccumulator` (`eval_runner.py:1200`) to capture `rawStopReason`
and `errorMessage` on assistant `message_start` and `message_end`, overwriting
`_final_raw_stop_reason` and `_final_error_message` together with
`_final_stop_reason` in `_finalize_current` (so an earlier retried message cannot
leak). Store both (default `None`) on `UsageSummary` (`eval_runner.py:158`).

Add `classify_error_detail(usage) -> Optional[str]`. When
`usage.final_stop_reason == "error"`, return `"provider content filter"` if:

- **Primary match (event field)**: `final_raw_stop_reason == "content_filter"` or
  `final_raw_stop_reason.startswith("content_filter.")`.
- **Fallback match (no `rawStopReason`)**:
  `final_error_message == "Provider finish_reason: content_filter"` or
  `final_error_message.startswith("Provider finish_reason: content_filter (")`.

`classify_agent_outcome` (`eval_runner.py:1336`) still returns `error` (retried on
resume). When `agent_failure_status == "error"` and `error_detail` matches, append
`[eval_runner] provider content filter\n` (scrubbed) to `<task>_pass<n>.stderr.log`,
store `error_detail` on `ResultRow` (`eval_runner.py:122`), and print
`  -> error: provider content filter ({duration:.1f}s, in=..., out=...)` in `main`
(`eval_runner.py:3465`, lines 3663 to 3667).

## 6. Proxy access log start line (T5)

In `docker/eval-proxy.mjs`, extract the method sanitizer from `logAccess`
(`docker/eval-proxy.mjs:166`) into `sanitizeLogMethod(method)`, add
`logStart(method, reqPath)`, and call `logStart(method, normalizedPath)` inside
`server` (`docker/eval-proxy.mjs:445`) right **after** `isForbiddenTarget`
(`docker/eval-proxy.mjs:199`) and `ALLOWED_ROUTES.has(routeKey)`
(`docker/eval-proxy.mjs:438`). This skips synchronous `403` rejections and matches
`normalizedPath` on the completion line. Both lines reuse `sanitizeLogPath`
(`docker/eval-proxy.mjs:158`) with `MAX_LOG_PATH_LEN` (`docker/eval-proxy.mjs:13`),
with no headers or bodies:

```text
2026-12-21T23:00:00.123Z POST /v1/chat/completions START
2026-12-21T23:05:49.456Z POST /v1/chat/completions 200 349333ms 12345B
```

The completion line and `logOnce` guard stay unchanged. When an agent is killed
mid-request, `START` is already on stderr and captured by `ProxySession.stop`
(`eval_runner.py:2114`) into `proxy.log`.

The edit is about 8 lines (inside the ~15-line scope guard). Under
`concurrency = 1`, no request ID is needed; D30 status audits ignore `START` lines.

## 7. Tests

Update existing 20-column and no-grade-on-timeout assertions in
`tests/test_runner_core.py`, `tests/test_runner_subprocess.py`, and
`tests/test_docker_integration.py` (including `setup-hang`), and add:

- **Timeout grading (unit / fake docker)**: Short `--timeout` with a hang stub
  asserts one grade run, `status=timeout`, `passed=false`, empty diff columns,
  `duration_sec` near `--timeout`, and `correct_at_timeout` `true` (solvable) or
  `false` (unsolvable). Grade exit `2`, grade timeout, and staging error each give
  empty `correct_at_timeout`, `status=timeout`, and a `grade.log` note. `passed`,
  `failed`, `invalid`, `budget`, and `error` rows keep the column empty.
- **CSV and summary (`tests/test_runner_core.py`)**: 22-column round trip, readers
  for 8, 11, 13, 15, 16, 20, 21, and 22 columns, invalid value rejections for
  columns 21 and 22, and the per-task clause present, absent, zero correct, and
  with multiple setups.
- **Estimated tokens (unit / `tests/stub/fake_pi.sh`)**: Add `stream-cut` (complete
  turn 1 with usage, then `thinking_delta` and `text_delta` with `output: 0` or no
  `usage`, sleeping until killed). Assert `output_tokens == prior + ceil(chars / 4)`,
  `tokens_estimated=true`, and cost includes the estimate (for both `timeout` and
  `budget`). Assert `false` on normal finishes, `error`, and `hang`/`spend` modes
  that already report `output > 0`.
- **Content filter (unit / fake docker)**: Stub modes for `rawStopReason: "content_filter"`,
  OpenRouter suffix, and fallback without `rawStopReason`; assert `status=error`
  and `provider content filter` in stderr log and console output.
- **Proxy start line (Docker stub)**: Stub mode `hang-in-flight` hitting a slow
  fake upstream; assert `POST /v1/chat/completions START` appears before kill and
  stays in `proxy.log` after kill.
- **Docker timeout grading (`tests/test_docker_integration.py`)**: Prove the
  `docker` job grades one timed-out stub run under `--network none` and records
  `correct_at_timeout`.

## 8. README, deviations, and Definition of Done

- **README (T4)**: Document 22 columns and reader widths; label `correct_at_timeout`
  diagnostic and `tokens_estimated` an estimate with its `ceil(chars / 4)` rule;
  note timeout grading, `provider content filter`, `time-limited, of which correct`,
  and two-line `proxy.log`. In Tasks, add one neutral sentence naming `--timeout`
  and planned per-task timeout (R12), with no numbers or latency guidance.
- **Deviations (`docs/DEVIATIONS.md`)**: **D31** (timeout grading; supersedes D3's
  no-grading clause), **D32** (estimated output tokens on `timeout`/`budget`,
  included in costs), and **D33** (content-filter detail, status stays `error`).
- **Definition of Done (0.4.0)**: Per `docs/PLAN-v1.3.md` section 5: green CI on
  `v1.3` and `main`; unit tests for T1 to T3; Docker job grading a timed-out run and
  verifying the proxy `START` line; one real all-task run at list price passing the
  D30 gate and new column rules; README, `CHANGELOG.md` 0.4.0, and D31 to D33.
