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
  Python 3.11+ standard-library code and data, plus a small visible
  `unittest.TestCase` suite that passes unmodified so the bug cannot be read
  from a failing visible test. Must not contain `.git`, `.pi/`, `AGENTS.md`,
  `AGENTS.override.md`, `CLAUDE.md`, `__pycache__`, `.pytest_cache`, or `*.pyc`.
- **`tests/`**: Hidden `pytest` suite (compatible with pytest 7.2 through 9.x).
  `tests/pytest.ini` must exist with the single line `[pytest]`.
  `tests/conftest.py` must append `../repo` (or `../repo/src`) using
  `sys.path.append`, never `sys.path.insert(0, ...)`, so candidate code cannot
  shadow the standard library. Hidden tests import the candidate only through
  `tests/conftest.py`, and nothing inside `repo/` can configure pytest.
- **`test_hidden.sh`**: Grading entry point with git mode `100755` and LF line
  endings. It changes to its own directory and runs
  `"${PYTHON:-python3}" -I -B -m pytest -c tests/pytest.ini --rootdir=. -p no:cacheprovider tests`,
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

- **`0`**: All hidden tests passed.
- **`1`**: Tests ran and at least one failed (`fail-before` on unmodified `repo/`
  must return `1`).
- **`2` to `5` or other non-zero**: Infrastructure or collection error. Ensure
  hidden tests import new modules or symbols inside test functions if those
  symbols do not yet exist in the unmodified `repo/`.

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
