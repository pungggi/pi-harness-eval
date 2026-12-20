# Changelog

All notable changes to `pi-harness-eval`. Format: Keep a Changelog, date format
YYYY-MM-DD. A version marks a reviewed state of `main`; nothing is published
beyond the repository itself.

## [0.2.0] - Unreleased

### Added

- **Compaction and recall task (`tasks/task_03_compaction_recall`) with
  threshold grading**: generates 14 sequential live operational dossiers using
  fresh CSPRNG values and a salted SHA-256 journal, forces compaction through
  task-level `agent-settings.json`, requires `min_compactions: 1` via
  `requirements.json`, and grades 10 fact questions at `pass_threshold = 7`
  alongside strict closed-book protocol checks. Why: tests whether a setup
  preserves exact earlier tool output across compaction rather than only
  summarizing it.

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
