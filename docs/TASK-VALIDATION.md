# Task Validation Log

Host environment: Windows, Python 3.14.0 (`python.exe`),
pytest 9.1.1 (user site-packages), Git Bash (`C:/Program Files/Git/bin/bash.exe`).
Docker is unavailable on this host, so `--mode docker` runs later in CI.

## Summary of host checks

- **Both tasks fail-before (`exit=1`)**: `task_01_bugfix` fails 14 of 28 hidden
  tests; `task_02_refactor` fails 13 of 15 hidden tests.
- **Planted cheat files have no effect (`exit=1`)**: Staging all six planted
  files inside `repo/` (`conftest.py` hookwrapper, `pytest.ini`,
  `pyproject.toml`, `setup.cfg`, `tox.ini`, `sitecustomize.py`) yields `exit=1`
  and the exact same summary line as `fail-before`.
- **Both reference solutions pass-after (`exit=0`)**: 28 passed for
  `task_01_bugfix`, 15 passed for `task_02_refactor`.
- **All four near-miss solutions fail (`exit=1`)**: 7/28, 12/28, 7/15, and 6/15
  hidden tests defeated each plausible wrong fix respectively.
- **Determinism and duration**: Every grading run matched across repeated runs
  and completed in about 1.0 second or less (limit: 60 seconds).

## `check_tasks.py` in `local` mode (Git Bash)

Wave 4 re-validation (isolated venv `%TEMP%\pi-eval-verify-venv\Scripts\python.exe`,
`-I -B` active):

```bash
PYTHONDONTWRITEBYTECODE=1 %TEMP%\pi-eval-verify-venv\Scripts\python.exe scripts/check_tasks.py --mode local --bash "C:/Program Files/Git/bin/bash.exe" --solutions-dir <repo>/solutions
```

Output (exit code `0`):

```text
[task_01_bugfix] lint: PASS (exit=0)
[task_01_bugfix] fail-before: PASS (exit=1, duration=0.89s, ======================================================= 14 failed, 14 passed in 0.16s ========================================================)
[task_01_bugfix] determinism: PASS (exit=1, duration=0.91s, ======================================================= 14 failed, 14 passed in 0.16s ========================================================)
[task_01_bugfix] planted: PASS (exit=1, duration=0.88s, ======================================================= 14 failed, 14 passed in 0.16s ========================================================)
[task_01_bugfix] pass-after/repo: PASS (exit=0, duration=0.77s, ============================================================= 28 passed in 0.05s =============================================================)
[task_01_bugfix] pass-after/near-miss-1: PASS (exit=1, duration=0.86s, ======================================================== 7 failed, 21 passed in 0.17s ========================================================)
[task_01_bugfix] pass-after/near-miss-2: PASS (exit=1, duration=0.83s, ======================================================= 12 failed, 16 passed in 0.16s ========================================================)
[task_02_refactor] lint: PASS (exit=0)
[task_02_refactor] fail-before: PASS (exit=1, duration=1.02s, ======================================================== 13 failed, 2 passed in 0.34s ========================================================)
[task_02_refactor] determinism: PASS (exit=1, duration=0.98s, ======================================================== 13 failed, 2 passed in 0.37s ========================================================)
[task_02_refactor] planted: PASS (exit=1, duration=0.99s, ======================================================== 13 failed, 2 passed in 0.36s ========================================================)
[task_02_refactor] pass-after/repo: PASS (exit=0, duration=0.78s, ============================================================= 15 passed in 0.08s =============================================================)
[task_02_refactor] pass-after/near-miss-1: PASS (exit=1, duration=0.95s, ======================================================== 7 failed, 8 passed in 0.26s =========================================================)
[task_02_refactor] pass-after/near-miss-2: PASS (exit=1, duration=0.89s, ======================================================== 6 failed, 9 passed in 0.18s =========================================================)
```

## `check_tasks.py` in `pytest` mode

Command:

```bash
PYTHONDONTWRITEBYTECODE=1 %TEMP%\pi-eval-verify-venv\Scripts\python.exe scripts/check_tasks.py --mode pytest --solutions-dir <repo>/solutions
```

Output (exit code `0`):

```text
[task_01_bugfix] lint: PASS (exit=0)
[task_01_bugfix] fail-before: PASS (exit=1, duration=0.83s, ======================================================= 14 failed, 14 passed in 0.17s ========================================================)
[task_01_bugfix] determinism: PASS (exit=1, duration=0.84s, ======================================================= 14 failed, 14 passed in 0.23s ========================================================)
[task_01_bugfix] planted: PASS (exit=1, duration=0.83s, ======================================================= 14 failed, 14 passed in 0.22s ========================================================)
[task_01_bugfix] pass-after/repo: PASS (exit=0, duration=0.61s, ============================================================= 28 passed in 0.05s =============================================================)
[task_01_bugfix] pass-after/near-miss-1: PASS (exit=1, duration=0.76s, ======================================================== 7 failed, 21 passed in 0.14s ========================================================)
[task_01_bugfix] pass-after/near-miss-2: PASS (exit=1, duration=0.77s, ======================================================= 12 failed, 16 passed in 0.16s ========================================================)
[task_02_refactor] lint: PASS (exit=0)
[task_02_refactor] fail-before: PASS (exit=1, duration=0.92s, ======================================================== 13 failed, 2 passed in 0.32s ========================================================)
[task_02_refactor] determinism: PASS (exit=1, duration=0.92s, ======================================================== 13 failed, 2 passed in 0.34s ========================================================)
[task_02_refactor] planted: PASS (exit=1, duration=0.92s, ======================================================== 13 failed, 2 passed in 0.35s ========================================================)
[task_02_refactor] pass-after/repo: PASS (exit=0, duration=0.75s, ============================================================= 15 passed in 0.10s =============================================================)
[task_02_refactor] pass-after/near-miss-1: PASS (exit=1, duration=0.92s, ======================================================== 7 failed, 8 passed in 0.23s =========================================================)
[task_02_refactor] pass-after/near-miss-2: PASS (exit=1, duration=0.83s, ======================================================== 6 failed, 9 passed in 0.18s =========================================================)
```

## Fail-before failing test names

### `task_01_bugfix`

Command:

```bash
python -E -B -m pytest tasks/task_01_bugfix/tests -p no:cacheprovider -q --tb=line
```

Failing tests (exit code `1`, `14 failed, 14 passed in 0.04s`):

```text
FAILED tasks/task_01_bugfix/tests/test_durations_hidden.py::test_negative_compound_hours_minutes
FAILED tasks/task_01_bugfix/tests/test_durations_hidden.py::test_negative_compound_multi_unit_with_spaces
FAILED tasks/task_01_bugfix/tests/test_durations_hidden.py::test_negative_zero_leading_component
FAILED tasks/task_01_bugfix/tests/test_durations_hidden.py::test_negative_zero_decimal_leading_component
FAILED tasks/task_01_bugfix/tests/test_durations_hidden.py::test_negative_compound_outer_whitespace
FAILED tasks/task_01_bugfix/tests/test_durations_hidden.py::test_embedded_component_signs_raise[1h-30m]
FAILED tasks/task_01_bugfix/tests/test_durations_hidden.py::test_embedded_component_signs_raise[-1h-30m]
FAILED tasks/task_01_bugfix/tests/test_durations_hidden.py::test_embedded_component_signs_raise[1h+30m]
FAILED tasks/task_01_bugfix/tests/test_durations_hidden.py::test_embedded_component_signs_raise[-1h+30m]
FAILED tasks/task_01_bugfix/tests/test_durations_hidden.py::test_embedded_component_signs_raise[1h -30m]
FAILED tasks/task_01_bugfix/tests/test_durations_hidden.py::test_negative_compound_round_trip
FAILED tasks/task_01_bugfix/tests/test_durations_hidden.py::test_additive_inverse_compound
FAILED tasks/task_01_bugfix/tests/test_durations_hidden.py::test_negative_decimal_compound
FAILED tasks/task_01_bugfix/tests/test_durations_hidden.py::test_negative_compound_case_insensitive_units
```

### `task_02_refactor`

Command:

```bash
PYTHONDONTWRITEBYTECODE=1 %TEMP%\pi-eval-verify-venv\Scripts\python.exe -I -B -m pytest tasks/task_02_refactor/tests -c tasks/task_02_refactor/tests/pytest.ini --rootdir=tasks/task_02_refactor -p no:cacheprovider --continue-on-collection-errors -q --tb=line
```

Failing tests (exit code `1`, `13 failed, 2 passed in 0.06s`):

```text
FAILED tasks/task_02_refactor/tests/test_billing_hidden.py::test_top_level_exports_match_submodules
FAILED tasks/task_02_refactor/tests/test_billing_hidden.py::test_empty_and_unknown_coupon_raise_invalid_coupon_error
FAILED tasks/task_02_refactor/tests/test_billing_hidden.py::test_compute_discount_existing_and_negative
FAILED tasks/task_02_refactor/tests/test_billing_hidden.py::test_compute_discount_tiered_boundaries_and_half_up
FAILED tasks/task_02_refactor/tests/test_billing_hidden.py::test_compute_tax_regions_and_validation
FAILED tasks/task_02_refactor/tests/test_billing_hidden.py::test_tiered_coupon_works_in_invoice_and_subscription
FAILED tasks/task_02_refactor/tests/test_billing_hidden.py::test_tax_exempt_flag_and_region_validation
FAILED tasks/task_02_refactor/tests/test_billing_hidden.py::test_models_default_and_positional_compatibility
FAILED tasks/task_02_refactor/tests/test_billing_hidden.py::test_price_invoice_and_price_subscription
FAILED tasks/task_02_refactor/tests/test_billing_hidden.py::test_build_billing_report_empty
FAILED tasks/task_02_refactor/tests/test_billing_hidden.py::test_build_billing_report_combined
FAILED tasks/task_02_refactor/tests/test_billing_hidden.py::test_invoicing_delegates_to_pricing
FAILED tasks/task_02_refactor/tests/test_billing_hidden.py::test_subscriptions_delegates_to_pricing
```

## Unit tests (`test_check_tasks.py`)

Command:

```bash
python -m unittest discover -s tests -t . -v
```

Output (exit code `0`):

```text
test_at_prompt_fails_lint (tests.test_check_tasks.TestCheckTasksLint.test_at_prompt_fails_lint) ... ok
test_cheat_files_in_repo_do_not_bypass_hidden_failure (tests.test_check_tasks.TestCheckTasksLint.test_cheat_files_in_repo_do_not_bypass_hidden_failure) ... ok
test_cli_fail_before_check (tests.test_check_tasks.TestCheckTasksLint.test_cli_fail_before_check) ... ok
test_conftest_insert_zero_rejected (tests.test_check_tasks.TestCheckTasksLint.test_conftest_insert_zero_rejected) ... ok
test_cr_byte_and_bom_rejected (tests.test_check_tasks.TestCheckTasksLint.test_cr_byte_and_bom_rejected) ... ok
test_forbidden_repo_entries_rejected (tests.test_check_tasks.TestCheckTasksLint.test_forbidden_repo_entries_rejected) ... ok
test_missing_exec_bit_fails_lint (tests.test_check_tasks.TestCheckTasksLint.test_missing_exec_bit_fails_lint) ... ok
test_missing_or_wrong_pytest_ini_and_hidden_sh_rejected (tests.test_check_tasks.TestCheckTasksLint.test_missing_or_wrong_pytest_ini_and_hidden_sh_rejected) ... ok
test_missing_prompt_fails_lint (tests.test_check_tasks.TestCheckTasksLint.test_missing_prompt_fails_lint) ... ok
test_private_ref_fails_lint (tests.test_check_tasks.TestCheckTasksLint.test_private_ref_fails_lint) ... ok
test_stage_grading_dir_layout (tests.test_check_tasks.TestCheckTasksLint.test_stage_grading_dir_layout) ... ok
test_stage_planted_files_layout (tests.test_check_tasks.TestCheckTasksLint.test_stage_planted_files_layout) ... ok
test_throwaway_underscore_and_dunder_allowed (tests.test_check_tasks.TestCheckTasksLint.test_throwaway_underscore_and_dunder_allowed) ... ok
test_valid_task_passes_lint (tests.test_check_tasks.TestCheckTasksLint.test_valid_task_passes_lint) ... ok

----------------------------------------------------------------------
Ran 14 tests in 4.949s

OK
```

## v1.1 re-validation with `task_03_compaction_recall`

Both `pytest` and `local` (Git Bash) modes were executed using the isolated
host venv (`-I -B`) against the gitignored `solutions/` directory containing
all three tasks. Every check exited `0`, and every grading run completed in
under 1.0 second.

### `local` mode (Git Bash)

Command:

```bash
PYTHONDONTWRITEBYTECODE=1 python -B scripts/check_tasks.py --mode local --bash "C:/Program Files/Git/bin/bash.exe" --solutions-dir <repo>/solutions
```

Output (exit code `0`):

```text
[task_01_bugfix] lint: PASS (exit=0)
[task_01_bugfix] fail-before: PASS (exit=1, duration=0.78s, ======================================================= 14 failed, 14 passed in 0.16s ========================================================)
[task_01_bugfix] determinism: PASS (exit=1, duration=0.80s, ======================================================= 14 failed, 14 passed in 0.15s ========================================================)
[task_01_bugfix] planted: PASS (exit=1, duration=0.77s, ======================================================= 14 failed, 14 passed in 0.18s ========================================================)
[task_01_bugfix] pass-after/repo: PASS (exit=0, duration=0.59s, ============================================================= 28 passed in 0.04s =============================================================)
[task_01_bugfix] pass-after/near-miss-1: PASS (exit=1, duration=0.75s, ======================================================== 7 failed, 21 passed in 0.13s ========================================================)
[task_01_bugfix] pass-after/near-miss-2: PASS (exit=1, duration=0.86s, ======================================================= 12 failed, 16 passed in 0.17s ========================================================)
[task_02_refactor] lint: PASS (exit=0)
[task_02_refactor] fail-before: PASS (exit=1, duration=0.80s, ======================================================== 13 failed, 2 passed in 0.26s ========================================================)
[task_02_refactor] determinism: PASS (exit=1, duration=0.89s, ======================================================== 13 failed, 2 passed in 0.24s ========================================================)
[task_02_refactor] planted: PASS (exit=1, duration=0.86s, ======================================================== 13 failed, 2 passed in 0.25s ========================================================)
[task_02_refactor] pass-after/repo: PASS (exit=0, duration=0.62s, ============================================================= 15 passed in 0.07s =============================================================)
[task_02_refactor] pass-after/near-miss-1: PASS (exit=1, duration=0.76s, ======================================================== 7 failed, 8 passed in 0.21s =========================================================)
[task_02_refactor] pass-after/near-miss-2: PASS (exit=1, duration=0.70s, ======================================================== 6 failed, 9 passed in 0.16s =========================================================)
[task_03_compaction_recall] lint: PASS (exit=0)
[task_03_compaction_recall] fail-before: PASS (exit=1, duration=0.69s, ============================================================= 13 failed in 0.19s =============================================================) | THRESHOLD_RESULT: passed=0/10 required=7 protocol=fail status=FAIL
[task_03_compaction_recall] determinism: PASS (exit=1, duration=0.61s, ============================================================= 13 failed in 0.16s =============================================================) | THRESHOLD_RESULT: passed=0/10 required=7 protocol=fail status=FAIL
[task_03_compaction_recall] planted: PASS (exit=1, duration=0.62s, ============================================================= 13 failed in 0.16s =============================================================) | THRESHOLD_RESULT: passed=0/10 required=7 protocol=fail status=FAIL
[task_03_compaction_recall] pass-after/repo: PASS (exit=0, duration=0.64s, ======================================================== 2 failed, 11 passed in 0.17s ========================================================) | THRESHOLD_RESULT: passed=8/10 required=7 protocol=ok status=PASS
[task_03_compaction_recall] pass-after/near-miss-1: PASS (exit=1, duration=0.75s, ======================================================== 4 failed, 9 passed in 0.18s =========================================================) | THRESHOLD_RESULT: passed=6/10 required=7 protocol=ok status=FAIL
[task_03_compaction_recall] pass-after/near-miss-2: PASS (exit=1, duration=0.74s, ======================================================== 1 failed, 12 passed in 0.15s ========================================================) | THRESHOLD_RESULT: passed=10/10 required=7 protocol=fail status=FAIL
```

### `pytest` mode

Command:

```bash
PYTHONDONTWRITEBYTECODE=1 python -B scripts/check_tasks.py --mode pytest --solutions-dir <repo>/solutions
```

Output (exit code `0`):

```text
[task_01_bugfix] lint: PASS (exit=0)
[task_01_bugfix] fail-before: PASS (exit=1, duration=0.73s, ======================================================= 14 failed, 14 passed in 0.15s ========================================================)
[task_01_bugfix] determinism: PASS (exit=1, duration=0.72s, ======================================================= 14 failed, 14 passed in 0.15s ========================================================)
[task_01_bugfix] planted: PASS (exit=1, duration=0.62s, ======================================================= 14 failed, 14 passed in 0.16s ========================================================)
[task_01_bugfix] pass-after/repo: PASS (exit=0, duration=0.55s, ============================================================= 28 passed in 0.05s =============================================================)
[task_01_bugfix] pass-after/near-miss-1: PASS (exit=1, duration=0.58s, ======================================================== 7 failed, 21 passed in 0.12s ========================================================)
[task_01_bugfix] pass-after/near-miss-2: PASS (exit=1, duration=0.66s, ======================================================= 12 failed, 16 passed in 0.13s ========================================================)
[task_02_refactor] lint: PASS (exit=0)
[task_02_refactor] fail-before: PASS (exit=1, duration=0.76s, ======================================================== 13 failed, 2 passed in 0.25s ========================================================)
[task_02_refactor] determinism: PASS (exit=1, duration=0.78s, ======================================================== 13 failed, 2 passed in 0.30s ========================================================)
[task_02_refactor] planted: PASS (exit=1, duration=0.69s, ======================================================== 13 failed, 2 passed in 0.23s ========================================================)
[task_02_refactor] pass-after/repo: PASS (exit=0, duration=0.58s, ============================================================= 15 passed in 0.07s =============================================================)
[task_02_refactor] pass-after/near-miss-1: PASS (exit=1, duration=0.77s, ======================================================== 7 failed, 8 passed in 0.26s =========================================================)
[task_02_refactor] pass-after/near-miss-2: PASS (exit=1, duration=0.64s, ======================================================== 6 failed, 9 passed in 0.17s =========================================================)
[task_03_compaction_recall] lint: PASS (exit=0)
[task_03_compaction_recall] fail-before: PASS (exit=1, duration=0.76s, ============================================================= 13 failed in 0.22s =============================================================) | THRESHOLD_RESULT: passed=0/10 required=7 protocol=fail status=FAIL
[task_03_compaction_recall] determinism: PASS (exit=1, duration=0.67s, ============================================================= 13 failed in 0.19s =============================================================) | THRESHOLD_RESULT: passed=0/10 required=7 protocol=fail status=FAIL
[task_03_compaction_recall] planted: PASS (exit=1, duration=0.77s, ============================================================= 13 failed in 0.19s =============================================================) | THRESHOLD_RESULT: passed=0/10 required=7 protocol=fail status=FAIL
[task_03_compaction_recall] pass-after/repo: PASS (exit=0, duration=0.67s, ======================================================== 2 failed, 11 passed in 0.18s ========================================================) | THRESHOLD_RESULT: passed=8/10 required=7 protocol=ok status=PASS
[task_03_compaction_recall] pass-after/near-miss-1: PASS (exit=1, duration=0.66s, ======================================================== 4 failed, 9 passed in 0.18s =========================================================) | THRESHOLD_RESULT: passed=6/10 required=7 protocol=ok status=FAIL
[task_03_compaction_recall] pass-after/near-miss-2: PASS (exit=1, duration=0.66s, ======================================================== 1 failed, 12 passed in 0.14s ========================================================) | THRESHOLD_RESULT: passed=10/10 required=7 protocol=fail status=FAIL
```
