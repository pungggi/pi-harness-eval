# Plan: pi-harness-eval v1

Status: wave 0, 2026-12-20. Owner of this document: the orchestrator.

`docs/SPEC-v1.md` stays the binding specification. This plan adds what the spec
does not define and what two parallel implementation branches must share: the
contracts, the wave gates and the decisions already taken. Every deviation from
the spec is listed in `docs/DEVIATIONS.md`.

## 1. Goal

Measure the "bloat tax" of a custom `pi` setup against stock `pi`: pass rate,
runtime, timeouts and token overhead on hidden tasks, one container at a time,
with a stdlib-only runner that resumes after an interruption.

The Definition of Done is verified in GitHub Actions because the development
machine has no working Docker. A real end-to-end run is part of v1.

## 2. Waves, owners, gates

| Wave | Owner | Work | Gate to pass |
|---|---|---|---|
| 0 | Orchestrator | This plan, deviations file, contracts | Committed on `main` |
| 1 | AGY worker `feat/runner` | Image, runner, runner tests, workflows, README runner parts | Unit tests green on host; branch pushed |
| 1 | AGY worker `feat/tasks` | Two tasks, hidden tests, check script, reference and near-miss solutions, task docs | Fail-before and pass-after proven on host; branch pushed |
| 2 | Orchestrator | Merge both branches, push `main` | CI green on `main` |
| 3 | AGY reviewer (read-only) | Full review of `main` | Findings with `path:line`, severity, cause, fix |
| 4 | Orchestrator + AGY workers | Fix HIGH and MEDIUM, second review pass, real e2e run | Second review clean; `results.csv` and logs collected |
| 5 | Orchestrator | DoD report, README final pass, `CHANGELOG.md` `0.1.0` | Final report to the manager |

Every AGY worker runs on `google/gemini-4-hydrogen-high`. Every deliverable is
verified by the orchestrator from evidence (files, command output, CI runs),
never from a worker's claim.

## 3. Contracts

### 3.1 Final layout

```text
pi-harness-eval/
├── README.md
├── CHANGELOG.md                  (wave 5)
├── Dockerfile
├── .dockerignore
├── eval_runner.py                runner, Python standard library only
├── docker/
│   └── eval-agent.sh             launcher used inside the agent container
├── scripts/
│   └── check_tasks.py            task lint, fail-before and pass-after checks
├── setups/
│   └── stock-pi/.gitkeep
├── tasks/
│   ├── README.md                 task contract and "add a task"
│   ├── task_01_bugfix/           prompt.txt, repo/, tests/, test_hidden.sh
│   └── task_02_refactor/         prompt.txt, repo/, tests/, test_hidden.sh
├── tests/                        runner tests, fixtures, stub image, Docker integration test
├── .github/workflows/ci.yml
├── .github/workflows/e2e.yml
├── docs/                         SPEC-v1.md, PLAN.md, DEVIATIONS.md, TASK-VALIDATION.md
└── solutions/                    gitignored, never pushed
```

### 3.2 Task format

A task directory `tasks/<task_id>/` contains:

- **`prompt.txt`**: the only task text the agent gets. LF only, UTF-8, no BOM.
  The first character must not be `@` (pi reads such an argument as a file path
  and exits before the model is called).
- **`repo/`**: the starting workspace. No `.git`, no `.pi/`, no `AGENTS.md`,
  `AGENTS.override.md` or `CLAUDE.md` at any depth, no `__pycache__`,
  `.pytest_cache` or `*.pyc`. Only Python 3.11 to 3.14 code and data.
- **`tests/`**: the hidden pytest suite. It is never copied into the agent
  container. `tests/conftest.py` appends the candidate import root
  (`../repo`, or `../repo/src`) to `sys.path` with `sys.path.append`, so the
  repository can never shadow the standard library.
- **`test_hidden.sh`**: executable (git mode `100755`), LF only. The grading
  entry point described in 3.3.

Rules for hidden tests:

- **Public contract only**: tests call names and behaviours that `prompt.txt`
  states or that the unmodified `repo/` already exposes. No private names
  (single leading underscore), no incidental design.
- **Deterministic and offline**: fixed seeds, injected clocks, no network, no
  dependency on wall-clock time or machine speed, under 60 seconds per task.
- **No trivial cheat**: a `conftest.py`, `pytest.ini`, `sitecustomize.py` or
  a rewritten test file inside `repo/` must not change the hidden result.
- **Two layers**: the starter `repo/` carries a small visible test suite that
  passes on the unmodified code, so the bug cannot be read off a failing
  visible test. Hidden tests cover the documented edge cases and must not
  duplicate visible tests.
- **pytest 7.2 to 9.x**: the image ships Debian's `python3-pytest`, the host
  runs 9.1. Hidden tests must pass on both.

### 3.3 Grading contract

The runner and `scripts/check_tasks.py` stage the same directory `G`:

```text
G/repo/            candidate workspace (copy of the agent's final workspace)
G/tests/           copy of tasks/<task_id>/tests/
G/test_hidden.sh   copy of tasks/<task_id>/test_hidden.sh
```

The grading container runs:

```text
docker run --rm --network none --user <uid>:<gid> -w /grade \
  --mount type=bind,src=<G>,target=/grade,readonly \
  <image> bash /grade/test_hidden.sh
```

- **Exit code 0**: all hidden tests pass.
- **Exit code 1**: tests ran and at least one failed (pytest exit status 1).
- **Any other code**: infrastructure error (pytest 2 to 5, missing interpreter,
  bash error). The runner records `status=error` for such a run.
- **Inside the script**: `cd` next to the script, run the hidden suite with
  `"${PYTHON:-python3}" -I -B -m pytest tests -p no:cacheprovider`. `-I` ignores
  `PYTHONPATH` and user site packages, `-B` writes no bytecode, the disabled
  cache plugin keeps the read-only mount clean. The script passes pytest's exit
  code through unchanged.- **Why a staging directory**: the candidate's own configuration files are never
  on pytest's lookup path, and the hidden tests stay outside the directory the
  agent could write to.

### 3.4 Runner CLI

Flags from the spec, unchanged names and defaults: `--passes` (3), `--timeout`
(300), `--setups-dir` (`setups`), `--tasks-dir` (`tasks`), `--results`
(`results.csv`), `--summary-only`.

Additive flags (recorded as a deviation):

- **`--dry-run`**: validate everything and print the plan (runs to do, runs
  already done, docker commands with the key redacted). No Docker, no key, no
  model call. Exit 2 on any problem.
- **`--setups <csv>`**, **`--tasks <csv>`**: run a subset; default all
  directories, `all` is accepted. The e2e workflow passes its inputs through.
- **`--image`** (default `pi-eval-runner`): also used by the stub integration
  test.
- **`--grade-timeout`** (default 120): limit for the grading container.
- **`--thinking <level>`**: optional, passed to pi as `--thinking`; unset means
  pi's default.
- **`--models-template <file>`**: optional provider template for other
  endpoints, see 3.8.
- **`--keep-workdirs`**: keep the per-run workspace copies for debugging.

Environment: `EVAL_BASE_URL` (default `https://api.cheapestinference.com/v1`),
`EVAL_MODEL` (default `deepseek-v4.1-flash`), `EVAL_API_KEY` (required unless
`--summary-only` or `--dry-run`).

Run order: setups with `stock-pi` first, then alphabetical; tasks alphabetical;
passes 1 to N. Strictly one container at a time.

Exit codes of the runner:

- **0**: ran to completion. Task failures do not change it; the CSV has the
  truth.
- **1**: ran to completion but at least one run ended with `status=error`.
- **2**: usage or configuration error (arguments, missing key, invalid task,
  Docker unavailable, image missing, preflight failed, another `pi-eval-*`
  container still running).
- **130**: interrupted with Ctrl-C.

### 3.5 Statuses and CSV

Header (the eight specified columns keep their order, three are appended):

```text
setup,task,pass_num,passed,duration_sec,input_tokens,output_tokens,status,cache_read_tokens,cache_write_tokens,first_prompt_tokens
```

- **`passed`**: `true` only when `status` is `passed`, otherwise `false`.
- **`duration_sec`**: wall-clock time of the agent container, one decimal.
- **Token columns**: integers, summed over the run's assistant messages, final
  usage per message (`message_end`, else the last `message_update`), never the
  running partials. `0` when unknown.
  - `input_tokens` and `output_tokens`: pi's `usage.input` and `usage.output`.
    For `openai-completions` pi already subtracts cached tokens from `input`
    (verified in pi-ai 1.10.0, `parseChunkUsage`), and `output` includes
    reasoning tokens.
  - `cache_read_tokens`, `cache_write_tokens`: pi's `usage.cacheRead` and
    `usage.cacheWrite`. Cache hit rate is `cache_read / (input + cache_read +
    cache_write)`.
  - `first_prompt_tokens`: `input + cacheRead + cacheWrite` of the first
    assistant message that reports `totalTokens > 0`. This is the first request:
    system prompt, tool schemas and the task prompt. The prompt is identical for
    every setup, so the difference between setups is the setup's prompt overhead.
- **`status`**: one of `passed`, `failed`, `timeout`, `error`.
  - `passed`, `failed`: pi finished normally and the hidden tests returned 0 or 1.
  - `timeout`: the agent container was killed at `--timeout`. It is not graded
    and never counts as passed.
  - `error`: infrastructure. pi's final assistant message has `stopReason`
    `error` or `aborted`, or `auto_retry_end` ends with `success: false`, or the
    event stream has no `agent_settled`, or pi exits non-zero, or Docker fails,
    or grading exits with a code other than 0 or 1.
- **Completed** means `passed`, `failed` or `timeout`. Completed keys are
  skipped on the next run. `error` rows are retried, because an infrastructure
  failure (for example HTTP 429 outside the flat-rate window) says nothing
  about the setup.

Durability: the header is written once, every row is appended immediately,
flushed and `os.fsync`-ed. Line endings are LF. A reader must tolerate a torn
last line and rows with fewer columns.

Secrets: the key never appears on a command line, in a file, in the CSV, in
logs or on the console. Captured output is scrubbed before it is written.

Logs under `logs/<setup>/`: `<task>_pass<n>.log` (pi stdout, JSONL, streamed
line by line so a killed run still has its partial log),
`<task>_pass<n>.stderr.log`, `<task>_pass<n>.grade.log` (hidden test output).

### 3.6 Summary table

Printed at the end of a run and by `--summary-only`:

```text
| Setup | Pass Rate | Runs | Avg Time | Timeouts | Avg Tokens | Delta vs. stock-pi |
```

- **Pass Rate**: `passed / completed runs` in percent, one decimal.
- **Runs**: completed runs (`passed` + `failed` + `timeout`). `error` rows are
  excluded and listed in a note under the table.
- **Avg Time**: mean `duration_sec` of completed runs.
- **Timeouts**: count of `timeout` rows.
- **Avg Tokens**: mean of `input_tokens + output_tokens` over completed runs.
- **Delta vs. stock-pi**: pass rate minus the `stock-pi` pass rate in
  percentage points (`+16.7 pp`, `-16.7 pp`), `baseline` for `stock-pi` itself,
  `n/a` when `stock-pi` has no completed run.
- **Sort**: Pass Rate descending, then Avg Time ascending, then name.

### 3.7 Agent and grading containers

Agent step, one container per run:

```text
docker run --rm --name pi-eval-<setup>-<task>-p<n>-<id> \
  --user <uid>:<gid> -e HOME=/pi-agent -e EVAL_API_KEY -w /workspace \
  --mount type=bind,src=<workspace copy>,target=/workspace \
  --mount type=bind,src=<setup dir>,target=/pi-setup,readonly \
  --mount type=bind,src=<fresh agent dir>,target=/pi-agent \
  <image> bash /usr/local/bin/eval-agent --model eval/<EVAL_MODEL> [--thinking <level>] -- <prompt.txt>
```

The launcher copies `/pi-setup` into `/pi-agent`, skipping `models.json` and
`hooks/`, then runs `exec pi -p --mode json --offline --no-session --agent-dir
/pi-agent "$@"`.

Invariants a reviewer checks:

- **Setup read-only**: the setup is mounted `readonly`; pi writes into a fresh
  writable copy. pi always writes to its agent dir (`auth.json`,
  `models-store.json`), even with `--no-session` (verified on the host).
- **No shell quoting**: the prompt and the model are argv elements. They are
  never interpolated into a shell string. stdin is not attached (no `-i`), so
  piped-stdin handling cannot alter the prompt.
- **Host user**: `--user` is the invoking user's uid and gid, so workspace
  files stay owned by the host user and temp cleanup works. `HOME` is the
  writable agent dir, never `/root`, never inside the workspace. On hosts
  without `os.getuid` (Windows) the flag is omitted.
- **Key by name only**: `-e EVAL_API_KEY` without a value passes the variable
  through; it never shows up in a process list.
- **Exact pi flags**: `-p --mode json --offline --no-session --agent-dir
  /pi-agent --model eval/<EVAL_MODEL> -- <prompt>`. `--offline` stops pi.dev
  version and catalog requests, so runs do not depend on that network and the
  catalog cannot drift. Packages must therefore be installed by the setup hook.
- **Hidden tests unreachable**: the agent container mounts only the workspace
  copy, the setup and the agent dir. The image contains no task files
  (`.dockerignore` excludes `tasks/`, `solutions/`, `setups/`, `tests/`).
- **Timeout**: on expiry the container is killed by name; the partial log is
  kept and the status is `timeout`.
- **Cleanup**: a leftover container is killed on Ctrl-C and on any exception;
  container names are unique per run.

Setup hook (only when `setups/<setup>/hooks/setup.sh` exists): a separate
untimed container with `/pi-setup` read-only, `/pi-agent` read-write, the same
user and `HOME`, and without `EVAL_API_KEY`. A non-zero exit gives
`status=error` for the run.

Preflight, once per invocation before the first run: Docker answers, the image
exists, no other `pi-eval-*` container is running, and
`pi --offline --agent-dir /pi-agent --list-models eval` inside the image lists
`eval/<EVAL_MODEL>`. Pi only warns when a model id is unknown and continues with
default limits, so an unknown id must fail here.

### 3.8 Setups

- **Layout mirrors `~/.pi/agent`**: `settings.json`, `keybindings.json`,
  `mcp.json`, `models.json`, `AGENTS.md`, `SYSTEM.md`, `APPEND_SYSTEM.md`,
  `extensions/`, `skills/`, `prompts/`, `themes/`. Capturing a real setup is a
  plain copy. Never copy `auth.json` (credentials) or sessions.
- **`stock-pi` definition**: pi from npm at `PI_VERSION`, no packages, no
  extensions, no skills, no context files, default settings. The only file in
  its agent dir is the generated `models.json`. Task repos carry no `.pi/` and
  no context files.
- **`models.json` merge**: the runner generates the `eval` provider and writes
  it into the fresh agent dir. The eval provider wins: the setup's own
  `models.json` contributes its other providers and `modelOverrides`, never a
  provider named `eval`. Invalid JSON in a setup's `models.json` is a
  configuration error (exit 2).
- **Generated provider** mirrors the owner's working CheapestInference entry:
  `api: "openai-completions"`, `apiKey: "$EVAL_API_KEY"` (pi interpolates the
  variable at start, the literal stays on disk), `compat: {"maxTokensField":
  "max_tokens", "supportsReasoningEffort": true, "thinkingFormat": "openai"}`,
  one model with `reasoning: true`, the thinking level map `off: null`,
  `minimal: low`, `low: low`, `medium: medium`, `high: high`, `xhigh: high`,
  `max: high`, `input: ["text", "image"]`, all costs 0, `contextWindow` 1000000,
  `maxTokens` 65536.
- **`--models-template`**: optional JSON file for other endpoints with the
  placeholders `{{EVAL_BASE_URL}}`, `{{EVAL_MODEL}}` and `{{EVAL_API_KEY}}`
  (the last one becomes the literal `$EVAL_API_KEY`).

### 3.9 CI and e2e workflows

`ci.yml` on every push and pull request, `permissions: contents: read`:

- **`python` job** (Ubuntu 24.04 with Python 3.11, 3.12 and 3.14; Windows with
  one Python): `python -m unittest discover -s tests -t . -v`,
  `python -m compileall`, `python eval_runner.py --summary-only` on a fresh
  clone, `python eval_runner.py --dry-run`, and `python scripts/check_tasks.py
  --mode local` (fail-before on the runner's Python).
- **`docker` job** (Ubuntu 24.04): `docker build -t pi-eval-runner .`; DoD 1
  `docker run --rm pi-eval-runner pi --help` and a check that the help text
  lists `-p`, `--mode`, `--agent-dir`, `--model`, `--thinking`, `--no-session`,
  `--offline`; `pi --version` equals the `PI_VERSION` default; DoD 2 `python3
  scripts/check_tasks.py --mode docker --image pi-eval-runner`; the image
  contains no task or solution file; `git ls-files --eol` shows no `CRLF`;
  `shellcheck` on every `.sh`; the stub integration test with
  `RUN_DOCKER_TESTS=1`.

Stub integration test (no API key, no model call): `tests/stub/Dockerfile`
builds `pi-eval-stub` from the real image with a fake `pi` first on `PATH`.
Fixture setups under `tests/fixtures/setups/` carry a `stub-mode` file
(`fix`, `noop`, `hang`, `error`, `crash`, `assert`). The fake pi writes canned
JSONL events and, in `assert` mode, verifies from inside the container: the
setup is read-only, the agent dir is writable and holds the copied setup files
and the generated `models.json` with the literal `$EVAL_API_KEY`, the hidden
test marker is nowhere on the filesystem, the user is not root, `HOME` is
writable, the key arrives through the environment. The test asserts the CSV
rows, the scrubbed logs and the resume behaviour.

`e2e.yml` with `workflow_dispatch`:

- **Inputs**: `setups` (default `stock-pi`), `tasks` (default `all`), `passes`
  (default `1`), `timeout` (default `300`).
- **Steps**: build the image, warn with `::warning::` when started outside
  16:00 to 00:00 UTC, run `eval_runner.py` with `EVAL_API_KEY` from the secret,
  always upload `results.csv` and `logs/` as artefacts, write the summary table
  to the job summary and the log.
- **Guardrails**: `permissions: contents: read`, `concurrency` group so two e2e
  runs never overlap (the slot allows one request at a time), job
  `timeout-minutes`, no `set -x`, the key is never echoed.

### 3.10 Task check script

`scripts/check_tasks.py` (standard library only) is used by CI and on the host.

- **Flags**: `--tasks-dir` (`tasks`), `--solutions-dir` (`solutions`), `--mode`
  (`auto`, `docker`, `local`, `pytest`), `--image` (`pi-eval-runner`), `--bash
  <path>` (bash to use in local mode on Windows).
- **Lint**: required files present; prompt rules (LF, no BOM, first character
  not `@`); `repo/` free of `.git`, `.pi/`, context files and caches; no `CR`
  byte in any text file; `test_hidden.sh` has git mode `100755`; hidden tests
  reference no private names (`._name` or an imported `_name`, dunders excepted).
- **Fail-before**: the unmodified `repo/` must exit exactly 1.
- **Pass-after**: `solutions/<task_id>/repo/` must exit 0 and every
  `solutions/<task_id>/near-miss-*/` must exit 1. Skipped with a notice when
  `solutions/` is absent, which is always the case in CI.
- **Determinism and duration**: two fail-before runs give the same exit code and
  the same pytest summary line; every grading run stays under 60 seconds.
- **Modes**: `docker` runs the grading container of 3.3; `local` runs
  `test_hidden.sh` through bash (`--bash`, else `PATH`) with `PYTHON` set to the
  running interpreter and falls back to `pytest` with a notice when no working
  bash exists; `pytest` runs the interpreter command directly.
- **Exit code**: 0 only when every applicable check passes.

### 3.11 File ownership in wave 1

- **`feat/runner`**: `Dockerfile`, `.dockerignore`, `docker/`, `eval_runner.py`,
  `tests/` (runner tests, fixtures, stub), `.github/workflows/`, `README.md`
  (runner parts, with a marker where the tasks section is merged later),
  `docs/DEVIATIONS-runner.md`.
- **`feat/tasks`**: `tasks/`, `scripts/check_tasks.py`,
  `tests/test_check_tasks.py`, `docs/TASK-VALIDATION.md`,
  `docs/readme-tasks-section.md`, `docs/DEVIATIONS-tasks.md`, `solutions/`
  (gitignored, stays on the host).
- **Untouched by both**: `.gitignore`, `.gitattributes`, `LICENSE`,
  `docs/SPEC-v1.md`, `docs/PLAN.md`, `docs/DEVIATIONS.md`, `main`.

## 4. Decisions taken

| # | Decision | Why |
|---|---|---|
| D1 | `error` detection is based on the JSON events, not on pi's exit code | pi exits 0 after its retries fail (host probe, 2026-12-20) |
| D2 | `error` rows are retried, not completed | HTTP 429 outside the slot window is not a property of the setup |
| D3 | A timed-out run is not graded | A fix that arrives after the limit is not a solve; grading costs time |
| D4 | Three columns appended to the CSV | Cache rate and prompt overhead come free from the events; the eight specified columns keep their order |
| D5 | `--offline` for the agent run | No pi.dev dependency, no catalog drift, same startup cost for every setup |
| D6 | Grading runs from a staging directory with `python3 -I -B` | Candidate files cannot alter pytest's configuration or the hidden tests |
| D7 | Grading exit code 1 means fail, anything else means error | Separates "tests ran and failed" from a broken harness |
| D8 | Agent container runs as the host user | Temp cleanup keeps working; files are not root-owned |
| D9 | Setup hook runs without the API key | A setup's install script has no reason to see the credential |
| D10 | Summary table keeps the seven specified columns in v1 | The spec binds them; extra metrics are a proposal for the owner |

## 5. Verified facts (pi 1.10.0, host probes of 2026-12-20)

Run with a throwaway `--agent-dir`, a dummy key and a closed local port; no
stored credential was used.

- `pi -p --mode json --agent-dir <dir> --model eval/<id> --no-session --offline
  -- <prompt>` writes a session header, then JSONL events; stderr stays empty.
- A failed provider call produces assistant messages with `stopReason: "error"`
  and `errorMessage`, then `auto_retry_start` (3 attempts, 2 s, 4 s, 8 s) and
  `auto_retry_end` with `success: false`; the process exits 0 after 14 seconds.
- A missing key prints `No API key found for eval.` and exits 1.
- A prompt argument starting with `@` is read as a file path: `Error: File not
  found`, exit 1, nothing on stdout.
- An unknown model id prints a warning on stderr and continues with default
  limits.
- pi creates `auth.json` and `models-store.json` in its agent dir.
- The first events carry the system message (`role: "system"`, with
  `sections.preamble` and `sections.tools`), which allows measuring a setup's
  prompt overhead.
- Default thinking level is `medium` (`defaultThinkingLevel` setting).
- npm packages configured in `settings.json` are installed at startup; in
  offline mode pi loads the cached copy only.

## 6. Reddit thread 1ypjogc: adopted items and proposal table

The owner's post asks for a harness challenge: same model, same budget, hidden
tasks, stock pi as the baseline, ranked by pass rate and cost per solve. The
comments add cache rates, prompt overhead, prompt junk and the risk of heavy
skill stacks.

Adopted directly (small, non-breaking):

- **CSV columns** `cache_read_tokens`, `cache_write_tokens`,
  `first_prompt_tokens` (D4).
- **README**: a rule of thumb on noise with few passes, the cache hit rate
  formula, a note on other harnesses as baselines, a Community Results table
  with `Setup | Pass Rate | Cost per Solve | Setup`, a security note for
  submissions (setups run with the key in their environment).

Proposal for the owner (nothing below is built until the owner decides):

| # | Idea | Concrete change | Effort | Impact | Fits | Recommendation |
|---|---|---|---|---|---|---|
| R1 | Token budget per run | `--max-tokens`, status `budget`, container killed when the streamed usage exceeds the cap; `--max-cost` once prices exist | S | High for a challenge with "same budget" | v1.1 | v1 runner streams events already, so this is a small follow-up |
| R2 | Cost per solve | optional `EVAL_PRICE_INPUT` and `EVAL_PRICE_OUTPUT` (USD per million tokens), per-run cost columns, summary `Avg Cost` and `Cost per Solve` | M | High for the challenge, low on a flat-rate slot | v1.1 | needs a decision because the summary columns are binding |
| R3 | Spread | summary columns for min and max time and pass spread | S | Medium | v1.1 | README rule of thumb ships in v1 |
| R4 | Static setup report | `--report-setups`: system prompt size, tool count and skill count per setup, read from the first JSON events against a dummy endpoint, no model call | M | Medium to high | v1.1 | in the spirit of pi-system-prompt-doctor |
| R5 | Community task pack | a separate repository used through `--tasks-dir`, same task layout plus per-task metadata (title, difficulty, category, licence, upstream source) | M, content L | High for realism | v1.x | format extension needs a decision |
| R6 | Task-pack composition | harder SWE-bench-like tasks that need more turns and context, mixed with a curated non-SWE set; `difficulty` and `source` in the metadata of R5 | content L | High for realism | v1.x | content work, no runner change |
| R7 | Compaction and recall task | a third task type: a long synthetic history in the workspace (or a seed session opened with `--session`); an optional per-task `agent-settings.json` merged over the setup's `settings.json` with a low `reserveTokens` to force compactions; questions whose answers are facts scattered over the history, written to `answers.json`; hidden test passes at k of N correct answers; appended column `compactions` counting `compaction_start` events | M | High for the owner, whose setup exists to keep recall alive through compaction | v1.1 | v1 logs already contain the compaction events, so a first manual comparison needs no new code |
| R8 | Submission format | verified: a setup is a plain copy of `~/.pi/agent` without `auth.json`, sessions, `npm/` and `tmp/`, plus an optional `hooks/setup.sh` that installs pinned packages | S | Medium | v1 docs | a submission README must list author, link, purpose, packages with exact versions, network needs and licence |

## 7. Open items

- Owner decisions on R1 to R7 (sent with the wave 1 report, repeated with wave 2).
- The Reddit text arrived after this plan was written; R7 is the only change it
  caused (README notes).
- Windows and macOS hosts are untested for Docker (no Docker on the dev
  machine); the pure-Python parts are tested on Windows in CI.
