# Plan: pi-harness-eval v1.1 (0.2.0)

Status: in progress, started 2026-12-20. `docs/SPEC-v1.md` and `docs/PLAN.md`
remain binding for everything this plan does not change.

## 1. Scope

Three items, decided by the maintainer after the first real run:

1. **Token budget per run**: `--max-tokens`, status `budget`.
2. **Static setup report**: `--report-setups`, no model call.
3. **Compaction and recall task**: a third starter task whose long history is
   generated live, with compactions forced by a task-level Pi settings override,
   a task-level compaction requirement and status `invalid`.

Not in 0.2.0: a cost cap (`--max-cost`), the two-tier model matrix, task packs.

## 2. Process and gates

1. This plan fixes the contracts. The compaction task is designed first in
   `docs/DESIGN-compaction-task.md` and that design is reviewed before anything
   of it is implemented.
2. Implementation happens on feature branches that are merged into the
   integration branch `v1.1`. CI must be green there.
3. An independent read-only review examines `v1.1`. Findings are fixed on `v1.1`
   and a second review pass confirms them.
4. The real run happens on `v1.1` inside the flat-rate window, at list price:
   `stock-pi`, all tasks, one pass, with `--timeout 600`. Since 0.2.0 the
   runner's default is 600 seconds as well (`docs/DEVIATIONS.md`, D19), and
   the `E2E Eval` workflow defaults to 600 seconds too. The compaction task
   must show at least one compaction in its events.
5. Only then `v1.1` is merged into `main`. Versions are tagged by the
   maintainer after acceptance; nothing is published.

## 3. Contracts

### 3.1 Token budget

- **`--max-tokens <int>`** (default `0`, no budget): the cap for one run.
  A negative value or a non-integer is a usage error (exit 2).
- **What counts**: every token Pi reports for the run, summed over the assistant
  messages: `usage.totalTokens`, which is input, output, cache read and cache
  write tokens together. Cache reads count because a large prompt is paid on
  every turn, even where it is cheap. The check uses the newest usage seen so
  far, so a run is stopped during a message and not only after it.
- **Enforcement**: the runner reads the event stream while the container runs.
  When the running total exceeds the cap, the agent container is killed by
  name, exactly like a timeout.
- **Status `budget`**: `passed` is `false`, the run is not graded, and the token
  columns hold what was consumed until the kill.
- **Resume**: a `budget` row is completed and is skipped on the next run. An
  overrun is a property of the setup, unlike an infrastructure error.
- **Summary**: `budget` rows count as completed runs in `Runs`, `Pass Rate`,
  `Avg Time`, `Avg Tokens` and `Cost per Solve`. A note under the table gives
  the number of budget overruns, next to the note about error rows.
- **e2e workflow**: optional input `max_tokens` (default `0`).
- **Stub integration test**: a stub mode that reports more usage than the cap
  must end as `budget`, and a second invocation must skip that row.

### 3.2 Static setup report

- **`--report-setups`**: prints one Markdown table, one row per setup, and exits.
  No API key, no model call, no results file. Exit 2 on a configuration error.
- **`--report-json <file>`**: optional. Writes the same data as JSON, including
  the full system prompt text and the tool names, for inspection.
- **What is measured per setup**: the system prompt as Pi assembles it for the
  first request (all sections: preamble, tools list, rules, docs, context files,
  appended instructions, skills index), and the tool schemas sent with it.
  - `system_prompt_chars`: characters of the system prompt text.
  - `est_tokens`: `system_prompt_chars / 4`. It is an estimate; the CSV column
    `first_prompt_tokens` holds the real number after a run.
  - `tools`: number of tool schemas; `tool_schema_chars`: their JSON size.
  - `skills`: number of skills offered in the prompt.
  - `packages`: the `packages` list of the setup's `settings.json`.
- **How, without a model call**: the runner prepares the agent directory as for
  a run (setup hook included, so packages are installed), but points the `eval`
  provider at a local capture server on the host. That server is part of the
  runner (standard library only), accepts the first chat completion request,
  records it, and never answers a completion. The runner kills the probe
  container as soon as the request is captured. The container reaches the server
  through `host.docker.internal` (`--add-host host.docker.internal:host-gateway`
  on Linux). The container gets a dummy key.
- **Relation to HarnessTax**: HarnessTax (<https://harnesstax.github.io/>) is an
  accountant that reads the session logs agents already keep and reports where
  tokens and cost went, locally and without model calls. It needs a finished
  session, so it cannot produce this report before a run. It is cited in the
  README as the tool for after-run accounting; the evaluation is recorded in
  `docs/SETUP-REPORT.md`.
- **CI**: a Docker test with the real image runs the report for `stock-pi` and a
  fixture setup and checks: `stock-pi` reports 4 tools, a fixture with an
  appended instruction and a skill reports a larger prompt and one skill, and
  the JSON file contains the system prompt text.

### 3.3 Task-level Pi settings

- A task may ship `tasks/<task>/agent-settings.json`, a JSON object.
- The runner deep-merges it into the `settings.json` of the writable agent
  directory: task values win over the setup's values, nested objects are merged
  key by key, lists are replaced. An invalid file is a configuration error
  (exit 2). A task without the file behaves as before.
- The placeholder key `"eval/{{EVAL_MODEL}}"` is replaced by the run's actual
  model reference, so a task can override settings per model without knowing
  the model name.
- `scripts/check_tasks.py` lints the file (valid JSON object, placeholder only
  as an object key).

### 3.4 CSV column `compactions`

- Appended as the 16th column after `pi_version`: `compactions`, the number of
  **completed** compactions in the run's event stream: `compaction_end` events
  with `aborted` false and a `result` object. It is `0` for tasks without
  compaction and for runs that ended before any.
- Why completed and not started: `compaction_start` is emitted before the
  `session_before_compact` hook runs, and a hook can still cancel the
  compaction. A started-then-cancelled compaction kept the full history and
  must not count.
- The reader accepts rows with 8, 11, 13 or 15 columns as before.

### 3.5 Compaction and recall task

The binding design is `docs/DESIGN-compaction-task.md`. Fixed here:

- **Live history**: the facts exist only as tool output produced during the
  session. Nothing in the workspace can regenerate or reveal them afterwards.
- **Forced compaction**: through `agent-settings.json`
  (`compaction.modelOverrides` for the run's model), with margins that
  guarantee at least one compaction before the questions are asked.
- **Grading**: N fact questions, pass at k correct. The exit code contract is
  unchanged (0 pass, 1 fail, other error). The mechanism is part of the design.
- **Seeded sessions are never graded**: a variant that opens a prepared session
  (`--session`) is a development stepping stone only.
- **Validation on the host**: the unmodified repo fails, a reference run passes,
  a near miss with k-1 correct answers fails. Reference material stays outside
  the repository (`solutions/`, gitignored).
- **Trust model**: the workspace is writable by the agent. The design makes
  cheating visible (protocol tests, logged tool calls, the `compactions`
  column and the status below) but cannot prevent a deliberately cheating
  setup from forging files. The README says so.

### 3.6 Threshold grading in the check script

- A task declares a threshold with `pass_threshold = <k>` in `tests/pytest.ini`.
- For such a task the script accepts exit 0 together with failing fact tests
  when the grader-owned summary line reports the threshold as met. The output
  format of that line is defined in the design.
- Fail-before, determinism, planted files and near misses keep their meaning.

### 3.7 Compaction requirement and status `invalid`

- A task may declare `tasks/<task>/requirements.json`, for example
  `{"min_compactions": 1}`. `min_compactions` is a non-negative integer; a
  task without the file requires nothing.
- When the agent finished normally (no timeout, error or budget) and the run's
  completed compactions are below `min_compactions`, the runner records
  `status=invalid`: `passed` is `false`, the run is not graded, and the row is
  completed for resume. Rerunning would only spend tokens on a run that cannot
  test what the task measures.
- Why: a pass without a completed compaction did not test recall. Examples are
  a setup that cancels compaction, or an agent that runs every step in one
  shell command and keeps notes outside the conversation.
- In the summary, `invalid` rows count like `failed` rows: they are completed
  runs that did not pass. A note under the table gives their number.
- `scripts/check_tasks.py` lints the file: a JSON object with known keys only
  and an integer `min_compactions` of at least 0.

### 3.8 Uncertainty in the summary

- **Pass Rate cell**: the percentage followed by the 95 % Wilson interval in
  square brackets, for example `66.7 % [20.8, 93.9]`. Both bounds are printed in
  percentage points with one decimal. With no completed run the cell is `n/a`.
- **Wilson interval**: for `k` passed of `n` completed runs, `p = k / n` and
  `z = 1.959964`:
  `center = (p + z^2 / (2n)) / (1 + z^2 / n)` and
  `half = z * sqrt(p * (1 - p) / n + z^2 / (4n^2)) / (1 + z^2 / n)`.
  Completed runs are `passed`, `failed`, `timeout`, `budget` and `invalid`.
- **Per-task line below the table**: one line per task that has completed runs,
  in task order, with the lowest and the highest number of passed runs per
  setup. One setup: `- task_01_bugfix: passed 2/5 (stock-pi)`. Several setups:
  `- task_01_bugfix: passed 1/5 (heavy) to 3/5 (stock-pi)`. A task without
  completed runs is listed as `- task_x: no completed runs`.
- **Why inside the cell**: the column list of the summary table stays as it is.
- **Tests**: known values for n = 0, n = 1 and n = 30. n = 1 with k = 0 gives
  `[0.0, 79.3]`, n = 1 with k = 1 gives `[20.7, 100.0]`, n = 30 with k = 15
  gives `[33.2, 66.8]`.

## 4. Decisions taken

| # | Decision | Why |
|---|---|---|
| V1 | The budget counts `totalTokens`, cache reads included | A large prompt is paid on every turn; a cost cap can follow separately |
| V2 | `budget` rows are completed | An overrun is a property of the setup |
| V3 | The report captures the first request with a local server | It shows exactly what the model would see, for any setup, without a model call |
| V4 | HarnessTax is cited, not reused for the static report | It analyses finished sessions, not setups before a run |
| V5 | Task settings are merged over setup settings, task wins | A task must be able to force compaction for every setup |
| V6 | `v1.1` is reviewed before it reaches `main` | The repository is public: only reviewed work lands on `main` |
| V7 | `compactions` counts completed compactions | A started compaction can still be cancelled by a hook |
| V8 | Status `invalid` when a task's compaction requirement is not met | A pass without compaction did not test recall and must not count |
| V9 | The summary prints a 95 % Wilson interval and a per-task line | A pass rate over few runs is noise; the table must show it |

## 5. Definition of Done for 0.2.0

1. CI green on `v1.1` and on `main` after the merge.
2. Budget: unit tests and the stub integration test prove status `budget`,
   the kill, and the resume behaviour.
2a. Compaction requirement: unit tests prove that a run below `min_compactions`
   gets `status=invalid`, is not graded and is skipped on resume, and that a
   cancelled compaction does not count.
2b. Uncertainty: unit tests prove the Wilson interval at n = 0, n = 1 and
   n = 30 and the per-task line for zero, one and several setups.
3. Report: the Docker test with the real image proves the table for `stock-pi`
   and a fixture setup without any API key.
4. Compaction task: fail-before, reference pass and near miss proven on the host
   and recorded in `docs/TASK-VALIDATION.md`.
5. Real run on `v1.1`, at list price, with `--timeout 600`: both earlier
   tasks and the new task run; the new task records at least one completed
   compaction (`compactions` of at least 1 in `results.csv`) and no `invalid`
   row; `results.csv` has the `compactions` column.
6. README, `CHANGELOG.md` `0.2.0` and `docs/DEVIATIONS.md` describe every
   change.
