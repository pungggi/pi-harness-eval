# Plan: pi-harness-eval v1.3 (0.4.0)

Three small changes to the runner and one to the proxy. They make a timed-out
run informative, keep the token accounting complete, name one provider error
clearly, and leave a trace for a request that is cut. None of them changes how
a setup is executed.

## 1. Why

- **A timeout hides the result.** A run that hits the time limit is killed and
  recorded as `timeout`. Nobody can tell whether the workspace was already
  correct when the limit hit. A calibration on the single-concurrency
  flat-rate slot hit the 600 s limit in 15 of 30 passes. Six of those timeouts
  went into one very long prose reply of the model (67,000 to 83,000
  characters); the other nine into ordinary work with 19 to 93 tool calls.
- **A cut reply loses its tokens.** When the kill arrives while a reply is
  still streaming, that reply has no usage record. Its output tokens are
  missing from the row.
- **One provider error is bare.** A reply ended by the provider with the finish
  reason `content_filter` arrives as an error without a telling detail.
- **A request in flight leaves no trace.** The proxy access log writes one line
  when a request completes. A request that is still open when the agent is
  killed never gets its line. In the official run of 0.3.0 a timed-out task
  waited 5 minutes and 49 seconds on one request, and the log shows nothing
  for that time.

## 2. Scope

| # | Change | Kind |
|---|---|---|
| T1 | Column `correct_at_timeout`: grade the final workspace of a timed-out run | Diagnostic |
| T2 | Column `tokens_estimated`: estimate the output tokens of a cut reply | Accounting |
| T3 | Error detail "provider content filter" | Error reporting |
| T4 | README, changelog and deviations for T1 to T3 | Documentation |
| T5 | Proxy access log: a line when a request starts and one when it completes | Observability |

Out of scope: a per-task timeout (roadmap R12), tiered reporting (R13), the
thinking level of the model, and grading a `budget` row.

## 3. Process and gates

1. This plan fixes the contracts. `docs/DESIGN-v1.3.md` describes the control
   flow, the tests and the wording before anything is implemented.
2. Work happens on `v1.3`. It started after `v1.2` was fast-forwarded to `main`
   on 2026-12-21.
3. An independent read-only review examines `v1.3`; findings are fixed there
   and a second review pass confirms them.
4. A real run covers all tasks with one pass at list price. The slot is
   proposed to the coordinator before the run. The gate is the amended gate of
   D30: no row with status `error` or `invalid`, at least one row `passed`,
   and clean harness evidence. A `timeout` row is a measured outcome.
5. Only then `v1.3` is fast-forwarded to `main` with the dated `CHANGELOG.md`
   entry for 0.4.0. Versions are tagged by the maintainer; nothing is
   published.

## 4. Contracts

### 4.1 `correct_at_timeout` (T1)

- **Status unchanged.** A run that hits the time limit keeps the kill and the
  status `timeout`. It counts as not passed in the pass rate, the Wilson
  interval, the per-task counts and the Cost per Solve. It stays a completed
  row for resume.
- **Grading after the kill.** The hidden tests run on the final workspace in
  the separate no-network grading container, under the grading contract of
  `docs/PLAN.md` section 3.3.
- **Column values.** `true` when the hidden tests pass on that workspace,
  `false` when they fail, empty in every other case: the row is not a timeout,
  or the grading of a timed-out run ends with another exit code or hits the
  grading timeout. In that last case a note goes into the grade log and the
  status stays `timeout`; it never becomes `error`.
- **Diagnostic only.** The README labels the column as diagnostic. The per-task
  line of the summary adds the clause `time-limited, of which correct` when
  the task and setup have a timeout row. The columns of the summary table stay
  as they are.
- **Time accounting.** `duration_sec` of a timeout row stays the agent time,
  so the row compares with rows that were not timed out.
- **Diff columns.** They stay as they are today: empty for a `timeout` row.

### 4.2 `tokens_estimated` (T2)

- **Estimate.** When the agent run is killed while a reply is still streaming,
  the output tokens of that reply are estimated as its streamed characters
  divided by 4, rounded up, and added to `output_tokens`. Costs are computed
  from the recorded tokens, the estimate included.
- **Flag.** The last column `tokens_estimated` is `true` for such a row and
  `false` for every other row.
- **Documented as an estimate.** The README and the deviations file say when
  the estimate applies.

### 4.3 Content-filter detail (T3)

- A reply that the provider ends with the finish reason `content_filter` keeps
  the status `error`.
- The error detail says `provider content filter`, in the stderr log note and
  on the console line, instead of a bare error.
- The runner detects the case from event fields, not from a localized
  message. If the only signal is the provider's error text, the design names
  the exact match.

### 4.4 CSV

`results.csv` grows to 22 columns: the 20 columns of 0.3.0, then
`correct_at_timeout`, then `tokens_estimated`. The reader accepts files with
8, 11, 13, 15, 16, 20, 21 and 22 columns. `e2e.yml` gets no new input.

### 4.5 README (T4)

- The two column entries, one labelled diagnostic and one labelled estimate
  with its rule; the per-task clause; the content-filter detail.
- Guidance for task authors on latency waits for the measured result of the
  thinking-level experiment and is added afterwards.
- The `proxy.log` entry of the Logs section describes the two kinds of lines.

### 4.6 Proxy access log (T5)

- **Two lines per request.** The proxy writes one line when a request starts
  (time, method and sanitized path) and a second line when it completes (the
  line of today: status, duration and bytes). A request that is still open
  when the agent is killed therefore leaves its start line.
- **Nothing new in the log.** No bodies and no headers, as before; the path is
  sanitized and capped as today.
- **Scope guard.** This is a change of a few lines of code. If it grows beyond
  that, it goes to the backlog and the coordinator is told.

## 5. Definition of Done for 0.4.0

1. CI green on `v1.3` and on `main` after the fast-forward.
2. Unit tests with the stub pi cover T1 (grading once after a timeout, the
   three column values, empty columns for every other status, the summary
   clause), T2 (the estimate for a cut reply, `false` otherwise) and T3 (the
   detail in the stderr log, status `error`).
3. The docker job grades one timed-out run with the stub pi. One test with the
   stub pi proves that a request in flight at the kill leaves its start line.
4. A real run on `v1.3` covers all tasks; the new columns follow the rules
   above. If it has no `timeout` row, it becomes the cleaner reference run.
5. README, `CHANGELOG.md` 0.4.0 and `docs/DEVIATIONS.md` (D31 to D33) describe
   every change.

## 6. Open items

- Wording of the latency guidance for task authors: pending.
- The fixed thinking level for the first round: a maintainer decision, pending.
