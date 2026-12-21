# Changelog

All notable changes to `pi-harness-eval`. Format: Keep a Changelog, date format
YYYY-MM-DD. A version marks a reviewed state of `main`; nothing is published
beyond the repository itself.

## [0.3.0] - Unreleased

### Added

- **Static setup scanner (`scripts/scan_setup.py`, standard library only)**: scans a setup directory read-only for 16 security rules covering network calls, child processes, environment reads, dynamic code evaluation, `models.json` `"!command"` hooks, `mcp.json` servers, symlinks, forbidden or unexpected layout files, extra files under `hooks/`, unpinned or URL/git/tarball package installs, and dynamic `settings.json` writes. Supports pinned JSON allow-lists (no wildcards, stale waiver detection), `--json` output, and exit codes `0`, `1`, and `2`. Includes malicious and clean fixtures under `tests/fixtures/scan/`, unit tests in `tests/test_scan_setup.py`, and CI checks in the `python` job. Why: flags risky patterns before a maintainer reviews or runs a community setup.
- **Security and review documentation (`README.md`)**: adds `Security model` (egress boundary, proxy key injection, hardening flags, hook scope, and capture proxy isolation), `Reviewing a submission` (scanner usage, allow-list rules, and manual checklist), updated `Limitations`, and a note on the diff columns in `Reading the numbers`. Why: documents both the protections of `0.3.0` and what remains out of scope.

## [0.2.0] - Unreleased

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
