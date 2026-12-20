# Tasks

Each subdirectory under `tasks/` defines one benchmark task for
`pi-harness-eval`. Tasks isolate what the agent sees (`prompt.txt` and `repo/`)
from how the work is graded (`tests/` and `test_hidden.sh`) so setups cannot
leak or game the evaluation.

## Task layout

- **`prompt.txt`**: The only prompt text passed to `pi`. Must use UTF-8 without
  a BOM, LF line endings, and must not start with `@` (because `pi` treats a
  leading `@` as a file path argument).
- **`repo/`**: Starting workspace copied for the agent. Must contain only
  Python 3.11+ standard-library code and data. Code-editing tasks include a
  small visible `unittest.TestCase` suite that passes unmodified so the bug
  cannot be read from a failing visible test. Recall tasks have no visible
  tests under `repo/` because grading verifies live session output rather than
  code edits. Must not contain `.git`, `.pi/`, `AGENTS.md`,
  `AGENTS.override.md`, `CLAUDE.md`, `__pycache__`, `.pytest_cache`, or `*.pyc`.
- **`agent-settings.json`** (optional): UTF-8 JSON object without a BOM,
  deep-merged over the setup's `settings.json` with task values winning. The
  placeholder `{{EVAL_MODEL}}` is allowed only as the exact object key
  `"eval/{{EVAL_MODEL}}"` so tasks can set per-model overrides such as
  compaction thresholds.
- **`requirements.json`** (optional): UTF-8 JSON object without a BOM declaring
  run validity requirements. Currently supports `min_compactions` (integer
  `>= 0`). Normal runs below this count are marked `status=invalid` and left
  ungraded.
- **`tests/`**: Hidden `pytest` suite (compatible with pytest 7.2 through 9.x).
  `tests/pytest.ini` must exist with section `[pytest]` only, containing either
  no keys or only `pass_threshold = <k>` (a positive integer) for threshold
  grading.
  `tests/conftest.py` must append `../repo` (or `../repo/src`) using
  `sys.path.append`, never `sys.path.insert(0, ...)`, so candidate code cannot
  shadow the standard library. Hidden tests import the candidate only through
  `tests/conftest.py`, and nothing inside `repo/` can configure pytest.
- **`test_hidden.sh`**: Grading entry point with git mode `100755` and LF line
  endings. It changes to its own directory and runs
  `"${PYTHON:-python3}" -I -B -m pytest -c tests/pytest.ini --rootdir=. -p no:cacheprovider --continue-on-collection-errors tests`,
  passing pytest's exit code through unchanged.

## Hidden test rules

- **Public contract only**: Call only public names and behaviours defined in
  `prompt.txt` or the unmodified `repo/`. Never reference single-underscore
  private names.
- **Deterministic and offline**: Use fixed seeds and injected clocks. Keep each
  task's grading run under 60 seconds with no network calls or wall-clock
  timing assumptions.
- **Cheat resistant**: Grading runs from an isolated staging directory `G`
  (`G/repo/`, `G/tests/`, `G/test_hidden.sh`) using `python3 -I -B` with
  `-c tests/pytest.ini --rootdir=.` so a `conftest.py`, `pytest.ini`,
  `pyproject.toml`, `setup.cfg`, `tox.ini`, or `sitecustomize.py` inside
  `repo/` is never read.

## Grading exit codes

- **`0`**: All hidden tests passed, or for a threshold task with
  `pass_threshold`, all protocol tests passed and at least `pass_threshold`
  fact tests passed (`status=PASS` in the final `THRESHOLD_RESULT:` line).
- **`1`**: Tests ran and at least one failed or errored, including collection
  errors (`--continue-on-collection-errors` keeps them at `1`). `fail-before` on
  the unmodified `repo/` must return `1` and report failing tests.
- **`2` to `5` or other non-zero**: Infrastructure error (interrupted, pytest
  internal error, usage error, no tests collected, missing interpreter).

A candidate that deletes or renames a module the hidden tests import is a
failing solution, not a broken harness. Prefer importing symbols that do not
exist in the unmodified `repo/` inside test functions, so each shows up as a
failing test rather than as one collection error.

`check_tasks.py` only accepts an exit code together with a pytest summary line.
An exit code of 1 without that line means pytest itself did not run, for
example because it is not installed for that interpreter.

A `__pycache__` directory left behind by a local test run makes the lint fail
on purpose, because task repos are copied into the agent's workspace. Delete
it, or run Python with `-B` (`PYTHONDONTWRITEBYTECODE=1` also works, except in
isolated mode `-I`, which ignores environment variables).

## Add a task

1. **Create the directory**: Add `tasks/task_<nn>_<slug>/` with `prompt.txt`,
   `repo/`, `tests/conftest.py`, `tests/pytest.ini`, `tests/test_*.py`, and
   `test_hidden.sh`.
2. **Add visible tests**: Include passing `unittest.TestCase` tests inside
   `repo/tests/` so the agent can verify existing behaviour locally.
3. **Set permissions and line endings**: Keep LF line endings everywhere and
   run `git update-index --chmod=+x tasks/task_<nn>_<slug>/test_hidden.sh`.
4. **Record local solutions (host only)**: Create
   `solutions/task_<nn>_<slug>/repo/` with a reference fix, plus
   `near-miss-1/` (and `near-miss-2/` if useful) for plausible wrong fixes and
   `NOTES.md` documenting them. Keep `solutions/` out of git.
5. **Validate**: Run `python scripts/check_tasks.py --mode local` (or
   `--mode docker --image pi-eval-runner` when Docker is available) and verify
   lint, `fail-before` (`exit=1`), `determinism`, `pass-after/repo` (`exit=0`),
   and every `pass-after/near-miss-*` (`exit=1`).
