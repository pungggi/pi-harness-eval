# Task Implementation Deviations

Additions and host-specific adjustments discovered while implementing
`feat/tasks`, for merging into `docs/DEVIATIONS.md` in wave 2.

## DT1: Host-only `-E -B` fallback in `scripts/check_tasks.py`

- **What**: In `local` and `pytest` modes (never in `docker` mode),
  `scripts/check_tasks.py` probes `sys.executable -I -B -m pytest --version`.
  When `-I` fails because `pytest` is installed only in user site-packages
  and `-E -B -m pytest --version` succeeds, it prints a notice and uses `-E -B`
  (via a temporary `PYTHON` wrapper script in `local` mode) while stripping
  `PYTHONPATH`.
- **Why**: `test_hidden.sh` keeps `python3 -I -B` per `docs/PLAN.md` section 3.3
  so Docker and CI runs ignore user site-packages and resist cheats. On Windows
  dev hosts where `pip install pytest` lands in user site-packages
  (`AppData\Roaming\Python\Python314\site-packages`), `-I` implies `-s` and
  exits `1` with `No module named pytest`, which would mask real `fail-before`
  results and fail every `pass-after` check.
- **Evidence**: Host probe on 2026-12-20:
  `python -I -B -m pytest --version` exited `1` (`No module named pytest`),
  while `python -E -B -m pytest --version` exited `0` (`pytest 9.1.1`).

## DT2: `tests/__init__.py` for `unittest discover`

- **What**: Added an empty `tests/__init__.py` alongside `tests/test_check_tasks.py`
  and `repo/tests/__init__.py` inside each task's visible test directory.
- **Why**: `python -m unittest discover -s tests -t . -v` requires `tests/` to
  be an importable package (`ImportError: Start directory is not importable`
  without `__init__.py`).
- **Evidence**: Host run of `python -m unittest discover -s tests -t . -v` on
  Python 3.14.0 failed with `ImportError` before adding `tests/__init__.py` and
  passed all 12 tests after adding it.

## DT3: Hardened grading invocation (Addendum 1)

- **What**: Added `tests/pytest.ini` (`[pytest]`) to every task and fixture,
  pinned grading in `test_hidden.sh` and `scripts/check_tasks.py` to
  `-c tests/pytest.ini --rootdir=. -p no:cacheprovider tests`, and added the
  `planted` check in `scripts/check_tasks.py`.
- **Why**: `python3 -I` ignores `PYTHONPATH` and working directory imports, so
  pinning `-c` and `--rootdir=.` to grader-owned files guarantees that planted
  `conftest.py`, `pytest.ini`, `pyproject.toml`, `setup.cfg`, `tox.ini`, or
  `sitecustomize.py` inside `repo/` are never read.
- **Evidence**: Manager review flag on D4 (Addendum 1 of 2026-12-20); verified
  by the `planted` check on both tasks in `docs/TASK-VALIDATION.md`.
