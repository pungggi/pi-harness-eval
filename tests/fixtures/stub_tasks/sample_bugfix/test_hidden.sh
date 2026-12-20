#!/usr/bin/env bash
# Hidden grading entry point (contract: docs/PLAN.md section 3.3).
# Exit 0: all hidden tests pass. Exit 1: tests ran and failed.
# Any other code: harness error.
set -u
cd "$(dirname "$0")" || exit 2
"${PYTHON:-python3}" -I -B -m pytest -c tests/pytest.ini --rootdir=. -p no:cacheprovider --continue-on-collection-errors tests
exit $?
