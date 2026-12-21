# Plan: pi-harness-eval v1

Status: v1 complete on 2026-12-20.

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

## 2. History

v1 was built and verified in five steps: plan and contracts, two parallel
implementation branches (runner, tasks), merge with CI green, an independent
read-only review, then fixes, a second review pass and the real end-to-end run.
Every deliverable was verified from evidence (files, command output, CI runs).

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
- **Inside the script** (hardened after review): `cd` next to the
  script, then run
  `"${PYTHON:-python3}" -I -B -m pytest -c tests/pytest.ini --rootdir=. -p no:cacheprovider --continue-on-collection-errors tests`.
  `-c` names a grader-owned configuration file (`tests/pytest.ini`, content
  `[pytest]`), `--rootdir=.` pins the root directory to `/grade`, and the only
  argument is the hidden tests directory. `-I` ignores `PYTHONPATH` and does not
  put the working directory on `sys.path`, so the candidate is importable only
  through the grader-owned `tests/conftest.py`. A `conftest.py`, `pytest.ini`,
  `pyproject.toml`, `setup.cfg` or `sitecustomize.py` planted in `repo/` is
  never read. `-B` writes no bytecode and the disabled cache plugin keeps the
  read-only mount clean. `--continue-on-collection-errors` keeps a candidate
  that breaks an import at exit code 1: without it pytest stops with exit code
  2 on a collection error, which would grade a broken solution as an
  infrastructure error. The script passes pytest's exit code through unchanged.
- **Why a staging directory**: the candidate's own configuration files are never
  on pytest's lookup path, and the hidden tests stay outside the directory the
  agent could write to.

### 3.4 Runner CLI

Flags from the spec, unchanged names and defaults: `--passes` (3), `--timeout`
(300; 600 since 0.2.0, see `docs/DEVIATIONS.md` D19), `--setups-dir` (`setups`), `--tasks-dir` (`tasks`), `--results`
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
`--summary-only` or `--dry-run`). Optional prices for cost per solve (3.5):
`EVAL_PRICE_INPUT`, `EVAL_PRICE_OUTPUT`, `EVAL_PRICE_CACHE_READ`,
`EVAL_PRICE_CACHE_WRITE` (USD per million tokens).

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

Header (the eight specified columns keep their order, seven are appended):

```text
setup,task,pass_num,passed,duration_sec,input_tokens,output_tokens,status,cache_read_tokens,cache_write_tokens,first_prompt_tokens,cost_input_usd,cost_output_usd,model,pi_version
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
- **Cost columns**: computed by the runner from its token columns and optional
  prices (`docs/DEVIATIONS.md` D11). Unset or empty means "not set".
  - Cost is known only when `EVAL_PRICE_INPUT` and `EVAL_PRICE_OUTPUT` are set.
    Then an unset cache price falls back to the input price, because cached
    tokens never cost more than fresh input tokens.
  - `cost_input_usd = (input_tokens * P_input + cache_read_tokens *
    P_cache_read + cache_write_tokens * P_cache_write) / 1e6` and
    `cost_output_usd = output_tokens * P_output / 1e6`, formatted with 10
    decimals. When prices are unset both fields are empty: unknown is not free.
  - pi's `usage.cost` is not used and prices never enter `models.json`, so
    there is exactly one method.
- **`model`**: the `EVAL_MODEL` value of the run. **`pi_version`**: output of
  `pi --version` inside the image, captured once in the preflight. The resume key
  stays `(setup, task, pass_num)`, so one results file belongs to one model.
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
| Setup | Pass Rate | Runs | Avg Time | Timeouts | Avg Tokens | Delta vs. stock-pi | Cost per Solve |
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
- **Cost per Solve** (one added column, owner decision of 2026-12-20): sum of
  the costs of the setup's completed runs divided by its number of passed runs,
  formatted like `$0.0123`. `n/a` when prices are unset, when any of those rows
  has an empty cost, or when nothing passed. Failed and timed-out runs make it
  rise.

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
  through; it never shows up in a process list. Since 0.3.0 the agent
  container receives only a dummy value this way; the real key reaches the
  proxy container only (D24, D25).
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
container with `/pi-setup` read-only, `/pi-agent` read-write, the same
user and `HOME`, and without `EVAL_API_KEY`. Since 0.3.0 it is bounded by
`--hook-timeout` (default 300 s, D26). A non-zero exit gives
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
  scripts/check_tasks.py --mode docker --image pi-eval-runner` (includes the
  planted-files check of 3.10); the image
  contains no task or solution file; `git ls-files --eol` shows no `CRLF`;
  `shellcheck` on every `.sh`; the stub integration test with
  `RUN_DOCKER_TESTS=1`.

Stub integration test (no API key, no model call): `tests/stub/Dockerfile`
builds `pi-eval-stub` from the real image with a fake `pi` first on `PATH`.
Fixture setups under `tests/fixtures/setups/` (task fixtures of the runner under `tests/fixtures/stub_tasks/`, kept apart from the task-lint fixtures in `tests/fixtures/tasks/`) carry a `stub-mode` file
(`fix`, `noop`, `hang`, `error`, `crash`, `cheat`, `assert`). The fake pi writes
canned JSONL events, plants cheat files in `cheat` mode (the hidden tests must
still fail) and, in `assert` mode, verifies from inside the container: the
setup is read-only, the agent dir is writable and holds the copied setup files
and the generated `models.json` with the literal `$EVAL_API_KEY`, the hidden
test marker is nowhere on the filesystem, the user is not root (the assertion
fails on a root host instead of passing vacuously), `/pi-agent`,
`/pi-agent/sessions`, `/workspace` and `HOME` are writable, the key arrives
through the environment. The test asserts the CSV rows, the scrubbed logs and
the resume behaviour.

`e2e.yml` with `workflow_dispatch`:

- **Inputs**: `setups` (default `stock-pi`), `tasks` (default `all`), `passes`
  (default `1`), `timeout` (default `300`; `600` since 0.2.0, see the
  deviations, D19), and the optional price inputs
  `price_input`, `price_output`, `price_cache_read`, `price_cache_write`
  (strings, default empty) mapped to the `EVAL_PRICE_*` variables.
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
  reference no private names (`._name` or an imported `_name`, dunders excepted);
  `tests/pytest.ini` exists with the content `[pytest]`; `test_hidden.sh`
  contains the exact pytest invocation of 3.3.
- **Fail-before**: the unmodified `repo/` must exit exactly 1.
- **Planted files have no effect**: a second copy of the unmodified `repo/`
  gets a planted `conftest.py` (hook wrapper that turns failures into passes),
  `pytest.ini`, `pyproject.toml`, `setup.cfg`, `tox.ini` and a `sitecustomize.py`
  that exits 0. It must exit exactly 1 with the same pytest summary line as the
  plain fail-before run.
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

## 4. Decisions taken

| # | Decision | Why |
|---|---|---|
| D1 | `error` detection is based on the JSON events, not on pi's exit code | pi exits 0 after its retries fail (host probe, 2026-12-20) |
| D2 | `error` rows are retried, not completed | HTTP 429 outside the slot window is not a property of the setup |
| D3 | A timed-out run is not graded | A fix that arrives after the limit is not a solve; grading costs time |
| D4 | Seven columns appended to the CSV | Cache rate, prompt overhead, cost, model and pi version come free from the run; the eight specified columns keep their order |
| D5 | `--offline` for the agent run | No pi.dev dependency, no catalog drift, same startup cost for every setup |
| D6 | Grading runs from a staging directory with `python3 -I -B` | Candidate files cannot alter pytest's configuration or the hidden tests |
| D7 | Grading exit code 1 means fail, anything else means error | Separates "tests ran and failed" from a broken harness |
| D8 | Agent container runs as the host user | Temp cleanup keeps working; files are not root-owned |
| D9 | Setup hook runs without the API key | A setup's install script has no reason to see the credential |
| D10 | Summary table keeps the seven specified columns | The spec binds them; extra metrics were decided separately |
| D11 | `Cost per Solve` added as the last summary column, costs computed by the runner | Maintainer decision of 2026-12-20: the public Reddit reply promises cost per solve for v1 |
| D12 | Grading calls pytest with `-c tests/pytest.ini --rootdir=.` | Review note: pytest must never read a file the candidate controls |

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
- User-level npm packages install into `<agent-dir>/npm`. A package that is
  installed there and matches its pinned version is loaded under `--offline`:
  `dist/core/package-manager.js` only skips installs and update checks in
  offline mode. A setup hook therefore runs `pi --agent-dir /pi-agent update`
  (online, untimed) before the agent run.
- pi never calls `os.userInfo()` and takes `HOME` from the environment, so a
  uid without a passwd entry works with `--user`.
- `--session <path|id>` opens an existing session; compaction is controlled by
  `compaction.reserveTokens` (default 16384) and `compaction.modelOverrides`
  keyed by `provider/modelId` (relevant for the v1.1 compaction task).
- pytest exit codes, probed with pytest 9.2 and `python -I -B`: a collection
  error exits 2 by default (`Interrupted: 1 error during collection`) and 1
  with `--continue-on-collection-errors`; no tests collected exits 5; an
  unknown path argument exits 4; a missing pytest module exits 1 without a
  summary line, which is why `scripts/check_tasks.py` requires a pytest
  summary line before it accepts an exit code.

## 6. Reddit thread 1ypjogc: decisions and roadmap

The owner's post asks for a harness challenge: same model, same budget, hidden
tasks, stock pi as the baseline, ranked by pass rate and cost per solve. The
comments add cache rates, prompt overhead, prompt junk, harder tasks and
compaction. The maintainer decided on 2026-12-20:

- **v1 is frozen**: the spec plus the non-breaking items adopted below.
- **One exception for v1**: cost per solve in its minimal form.
- **v1.1 backlog**: token budget per run, static setup report, compaction and
  recall task.
- **Pool without a target version**: spread, cost features beyond the minimal
  form, task pack format, task pack composition.
- **v2**: two-tier model matrix.

Adopted in v1 (small, non-breaking):

- **CSV columns** after the eight specified ones: `cache_read_tokens`,
  `cache_write_tokens`, `first_prompt_tokens`, `cost_input_usd`,
  `cost_output_usd`, `model`, `pi_version`.
- **Summary**: one added column, `Cost per Solve`.
- **README**: a rule of thumb on noise with few passes, the cache hit rate
  formula, a note on other harnesses as baselines, a Community Results table
  with `Setup | Pass Rate | Cost per Solve | Setup link`, a security note for
  submissions, a "Further reading" section.

| # | Idea | Concrete change | Effort | Target | Status |
|---|---|---|---|---|---|
| R1 | Token budget per run | `--max-tokens`, status `budget`, container killed when the streamed usage exceeds the cap; `--max-cost` once prices exist | S | v1.1 | backlog; the v1 runner already streams events |
| R2 | Cost per solve | prices from `EVAL_PRICE_*`, cost columns, summary `Cost per Solve` | S | v1 | in v1 in the minimal form (3.5); `Avg Cost` and other extras stay in the pool |
| R3 | Spread | summary columns for min and max time and pass spread | S | pool | the README rule of thumb ships in v1 |
| R4 | Static setup report | `--report-setups`: system prompt size, tool count and skill count per setup, read from the first JSON events against a dummy endpoint, no model call. Before building it, evaluate reusing the HarnessTax local accountant | M | v1.1 | backlog |
| R5 | Task pack format | a separate repository used through `--tasks-dir`, same task layout plus per-task metadata (title, difficulty, category, licence, upstream source) | M | pool | `--tasks-dir` exists in v1 |
| R6 | Task-pack composition | harder SWE-bench-like tasks that need more turns and context, mixed with a curated non-SWE set | content L | pool | content work, no runner change |
| R7 | Compaction and recall task | a task type whose many steps produce the facts live; compactions are forced with a per-task `agent-settings.json` (low `reserveTokens`); the facts are asked afterwards; the hidden test passes at k of N correct answers; appended column `compactions` | M | v1.1 | backlog. Owner constraint: the long history must be generated live by the agent, because recall extensions that index during live turns never see a seeded history. A seeded session (`--session`) is a development stepping stone only |
| R8 | Two-tier model matrix | same setups and tasks on a small cheap model and on a frontier model; results and summary grouped by model; the resume key gains the model | M | v2 | backlog; the `model` and `pi_version` columns ship in v1 |
| R9 | Submission format | a setup is a plain copy of `~/.pi/agent` without `auth.json`, sessions, `npm/` and `tmp/`, plus an optional `hooks/setup.sh` that installs pinned packages (`pi --agent-dir /pi-agent update`) | S | v1 docs | done in README |
| R10 | Confidence intervals | a 95 % Wilson interval next to Pass Rate in the summary table, and a per-task line with the lowest and highest number of passed runs | S | v1.1 | maintainer decision of 2026-12-20; contract in `docs/PLAN-v1.1.md` section 3.8 |
| R11 | Warm-repo track | a sequence of related tasks in one workspace across compactions, measuring whether setups that index or remember avoid repeated mistakes; metrics: pass rate over the sequence, lines changed per task, repeated-mistake count | L | v2 | the suite is a cold-start evaluation by design (README, "Reading the numbers"); no code before the maintainer decides |
| R12 | Per-task timeout | a task carries its own agent timeout in its metadata (for example 1,800 seconds), so a pack of long tasks runs next to short ones without a global override | S | v1.3 candidate | maintainer decision of 2026-12-21 |
| R13 | Tiered reporting | results from different packs (starter, hidden small pack, L-pack, later SWE-bench) appear in separate summary tables and are never blended; the summary names the pack and its tier | M | v1.3 or later | maintainer decision of 2026-12-21; the public starter tasks take under 200k tokens in total, so their ranking reflects prompt and tool size more than long-horizon ability |
| R14 | SWE-bench Verified importer | convert 15 to 30 instances into the task format with per-task environments; a scoping spike in January, design first | L | spike in January | maintainer decision of 2026-12-21: do not start before the maintainer's go. Constraints to verify in the spike: instances need repo-specific dependencies and Python versions (the official harness builds a conda environment per instance), so a "lite" subset that installs with pip into one Python 3.11 image at build time is the realistic first step; grading needs FAIL_TO_PASS and PASS_TO_PASS lists instead of a bare pytest exit code; runs take 15 to 60 minutes |

Further reading (cited in the README):

- **HarnessTax** (<https://arxiv.org/abs/2612.05657>, tool
  <https://harnesstax.github.io/>): across 7 models and three harnesses on
  SWE-bench Lite and Terminal-Bench 2.0, the harness choice barely moves success
  rates but swings cost by up to about 5x, with Pi consistently cost-effective.
- **Freehand** (<https://arxiv.org/abs/2612.02442>): frontier models do best
  with minimal harnesses.
- **Better Harnesses, Smaller Models** (<https://arxiv.org/abs/2607.08938>):
  weaker models gain from an adapted harness.

These results explain why cost per solve and prompt overhead are first-class
metrics here.

## 7. Open items

- Prices for the real run: the owner chose the public list price of
  `deepseek-v4.1-flash` (LiteLLM model price catalog, 2026-12-20): input 0.30,
  output 1.20, cache read 0.006 USD per million tokens. Cost per Solve is the
  cost at list price; the flat-rate slot itself pays by time, not by token.
- Windows and macOS hosts are untested for Docker (no Docker on the dev
  machine); the pure-Python parts are tested on Windows in CI.
- A CI check with the real pi that an npm package installed by a setup hook
  still loads under `--offline` (source-verified in section 5, not yet
  exercised in CI).
