# pi-harness-eval v1: specification

This is the owner's master prompt, verbatim (2026-12-20). It is binding for scope,
directory layout, CLI, CSV columns, summary table and Definition of Done, except
where an assumption is corrected by a verified fact. Every deviation is listed in
`docs/DEVIATIONS.md` with its reason and evidence.

## Owner decisions of 2026-12-20 (read first)

1. **Definition of Done runs in GitHub Actions.** The development machine has no
   working Docker, so the image build and all Docker checks run in CI on every push.
2. **The repository stays private** until the owner decides otherwise.
3. **A real end-to-end run is part of v1:** `stock-pi`, both tasks, one pass, model
   `deepseek-v4.1-flash` via CheapestInference, started manually with
   `workflow_dispatch`. The repository secret `EVAL_API_KEY` is set. It is never
   printed, logged or committed.

---

# Task: Build `pi-harness-eval` (v1)

Build a lightweight, reproducible open-source evaluation suite called `pi-harness-eval` to benchmark custom `pi` coding agent setups (extensions, skills, configs) against barebones **Stock `pi`**.

## 1. Core Requirements & Constraints
- **Target Use Case:** Compare `stock-pi` (baseline) vs. custom setups on pass rate (3 passes per task to reduce variance), runtime, timeouts, and token/cost overhead ("bloat tax").
- **Strict Sequential Execution (`concurrency = 1`):** Must run one container at a time to support fixed-price single-concurrency inference slots (e.g., CheapestInference with `deepseek-v4.1-flash`).
- **Auto-Resume:** Log every completed run immediately to `results.csv`. If interrupted (e.g., 8-hour slot expires) or new setups are added, re-running must skip already completed `(setup, task, pass_num)` tuples.
- **Zero External Python Dependencies:** Use Python 3 standard library only for the runner.
- **Docker Isolation:**
  - Agent runs inside an ephemeral container (`--rm`) with the task workspace mounted read-write and the setup config mounted read-only (`:ro`).
  - Hidden grading tests (`test_hidden.sh`) MUST run in a separate container with `--network none`.

## 2. Directory Structure
Create the following repository structure:

```text
pi-harness-eval/
├── README.md
├── Dockerfile
├── eval_runner.py
├── .gitignore
├── setups/
│   └── stock-pi/
│       └── .gitkeep
└── tasks/
    ├── task_01_bugfix/
    │   ├── prompt.txt
    │   ├── repo/
    │   └── test_hidden.sh
    └── task_02_refactor/
        ├── prompt.txt
        ├── repo/
        └── test_hidden.sh

```

## 3. Component Specifications

### A. `Dockerfile`

* Base image: `node:22-slim`.
* Install `git`, `python3`, `python3-pip`, `python3-venv`, `curl`, `pytest`.
* Install `@mariozechner/pi-coding-agent` globally via `npm install -g`.
* Set `WORKDIR /workspace`.
* **Important Verification Step:** After building the image, run `docker run --rm pi-eval-runner pi --help` to verify the exact non-interactive CLI flags (e.g. `-p` / `--print`), JSON output flag (for token usage if supported), and default config directory path (`/root/.pi` vs. `~/.pi` vs. `.pi`), and wire those exact flags into `eval_runner.py`.

### B. `eval_runner.py`

Implement a clean CLI script with `argparse` supporting:

* `--passes` (default: `3`)
* `--timeout` (default: `300` seconds)
* `--setups-dir` (default: `setups`)
* `--tasks-dir` (default: `tasks`)
* `--results` (default: `results.csv`)
* `--summary-only` (flag to only print the Markdown summary table from existing `results.csv` without running new evals)

Environment variables:

* `EVAL_BASE_URL` (default: `https://api.cheapestinference.com/v1`)
* `EVAL_API_KEY` (required unless `--summary-only`)
* `EVAL_MODEL` (default: `deepseek-v4.1-flash`)

Behavior:

1. Load completed `(setup, task, pass_num)` keys from `results.csv` if it exists.
2. Iterate sequentially over `setups` (always run `stock-pi` first if present) -> `tasks` -> `1..passes`.
3. For each run:
* Copy `task/repo/` into a fresh `tempfile.TemporaryDirectory()`.
* Run `pi` inside `pi-eval-runner` with `OPENAI_BASE_URL` and `OPENAI_API_KEY` passed via `-e`.
* Capture stdout/stderr to a log file under `logs/<setup>/<task>_pass<n>.log` (add `logs/` and `results.csv` to `.gitignore`).
* If `pi` outputs token usage (via JSON mode or stdout), parse `input_tokens` and `output_tokens`; otherwise record `0` and leave a clear TODO hook.
* Run `test_hidden.sh` in a second container with `--network none` and check exit code (`0` = pass, non-zero = fail).
* Append row immediately to `results.csv` with columns:
`setup,task,pass_num,passed,duration_sec,input_tokens,output_tokens,status`


4. At the end, print a clean **Markdown Summary Table** sorted by Pass Rate descending:
* Columns: `Setup`, `Pass Rate`, `Runs`, `Avg Time`, `Timeouts`, `Avg Tokens`, `Delta vs. stock-pi`



### C. Two Starter Tasks (`tasks/`)

Create 2 small, self-contained, realistic Python starter tasks so the pipeline can be tested end-to-end immediately:

1. `task_01_bugfix`: A small Python module with a subtle edge-case bug (e.g., date/timezone handling or rate-limiter/cache bug) + `prompt.txt` + `test_hidden.sh` running `pytest` on hidden tests that fail initially and pass once fixed.
2. `task_02_refactor`: A multi-file Python mini-project requiring a clean refactor/feature addition across 2–3 files + `prompt.txt` + `test_hidden.sh`.

Make sure `test_hidden.sh` is executable (`chmod +x`) and fails on the unmodified `repo/` for both tasks.

### D. `README.md`

Write a concise, developer-friendly `README.md` (no marketing fluff) covering:

* Purpose: Measuring the "bloat tax" (pass rate, runtime, token overhead vs. `stock-pi`).
* Prerequisites (Docker, Python 3, OpenAI-compatible API key).
* Quickstart commands (build image, add a setup under `setups/`, set env vars, run `eval_runner.py`).
* Note on `concurrency = 1` (compatible with fixed-price inference slots; parallel sub-agents may hit rate limits).
* How to add custom tasks (`prompt.txt`, `repo/`, `test_hidden.sh`).
* Empty placeholder table for Community Results.

## 4. Definition of Done (Verify Before Finishing)

1. Build the Docker image (`docker build -t pi-eval-runner .`) and confirm `pi --help` works inside it.
2. Verify that `test_hidden.sh` for both starter tasks **fails** on the initial unmodified `repo/` inside Docker with `--network none`.
3. Run `python3 eval_runner.py --summary-only` (and a dry-run/syntax check) to ensure zero Python errors.
4. Report the exact `pi` CLI flags discovered and any assumptions made.
