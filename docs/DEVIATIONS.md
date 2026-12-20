# Deviations from the specification

Every entry names what differs from `docs/SPEC-v1.md`, why, and the evidence.
Additions made by the implementation branches are merged here in wave 2.

## D1: Pi package and version

- **What**: the image installs `@earendil-works/pi-coding-agent`, pinned with
  the build arg `PI_VERSION` (default `1.10.0`). The package is the build arg
  `PI_PACKAGE`.
- **Why**: the spec names `@mariozechner/pi-coding-agent`, a different line
  (latest 0.73.1) that would not load the owner's extensions.
- **Evidence**: owner's installed pi 1.10.0 (`pi --version`), manager brief
  section 2.

## D2: Endpoint configuration

- **What**: the runner passes `EVAL_API_KEY` with `-e` by name and generates a
  `models.json` provider `eval` (`baseUrl` from `EVAL_BASE_URL`, `apiKey:
  "$EVAL_API_KEY"`). It does not pass `OPENAI_BASE_URL` or `OPENAI_API_KEY`.
- **Why**: pi ignores `OPENAI_BASE_URL`; providers are configured in
  `<agent-dir>/models.json`.
- **Evidence**: pi docs `models-configuration.md`; host probe of 2026-12-20
  resolved the provider and sent the request to the configured base URL.

## D3: Hidden tests outside `repo/`

- **What**: hidden tests live in `tasks/<task>/tests/`; the spec's layout lists
  only `prompt.txt`, `repo/` and `test_hidden.sh`.
- **Why**: the agent container only sees a copy of `repo/`, so tests inside it
  would leak.
- **Evidence**: manager brief section 2 ("Hidden tests stay hidden").

## D4: Grading from a staging directory

- **What**: hidden tests run with `/grade` as working directory over a copy of
  the workspace, with `python3 -I -B -m pytest -c tests/pytest.ini --rootdir=.
  -p no:cacheprovider tests`. `-c` names a grader-owned configuration file and
  the only argument is the hidden tests directory.
- **Why**: pytest must not read configuration or `conftest.py` files planted by
  the candidate, and the read-only mount must stay clean.
- **Evidence**: review focus "no trivial cheat passes the tests"; manager review
  flag of 2026-12-20 (isolated mode ignores `PYTHONPATH`); `scripts/check_tasks.py`
  grades a planted `conftest.py`, `pytest.ini`, `pyproject.toml`, `setup.cfg`,
  `tox.ini` and `sitecustomize.py` and gets the same result as the plain run
  (`docs/TASK-VALIDATION.md`).

## D5: Event-based error detection

- **What**: a run is `error` when pi's event stream ends in an error, not when
  pi exits non-zero.
- **Why**: pi exits 0 after its automatic retries fail.
- **Evidence**: host probe of 2026-12-20 with an unreachable endpoint: exit 0
  after `auto_retry_end` with `success: false`.

## D6: Additional runner flags

- **What**: `--dry-run`, `--setups`, `--tasks`, `--image`, `--grade-timeout`,
  `--thinking`, `--models-template`, `--keep-workdirs`.
- **Why**: the e2e workflow needs subset filters; DoD 3 asks for a dry run; the
  stub integration test needs another image.
- **Evidence**: manager brief section 3. Spec flags and defaults are unchanged.

## D7: Appended CSV columns

- **What**: `cache_read_tokens`, `cache_write_tokens`, `first_prompt_tokens`,
  `cost_input_usd`, `cost_output_usd`, `model` and `pi_version` after the eight
  specified columns.
- **Why**: cache rate and prompt overhead come free from the events and answer
  the owner's harness-challenge thread; cost per solve is an owner decision
  (D11); model and pi version make a results file self-describing.
- **Evidence**: manager message of 2026-12-20 (appended columns may be adopted
  directly); owner decisions of 2026-12-20 on the proposal table.

## D8: Additional pi flags and container settings

- **What**: `--offline`, `--no-session`, `--user <uid>:<gid>`,
  `HOME=/pi-agent`, a launcher that copies the setup into a writable agent
  directory.
- **Why**: pi always writes into its agent dir, so a read-only agent dir fails;
  `--offline` removes pi.dev requests and catalog drift; the host user keeps
  ownership of workspace files.
- **Evidence**: host probe created `auth.json` and `models-store.json` in the
  agent dir; pi docs `packages.md` (offline mode loads cached packages only).

## D9: `error` rows are not completed

- **What**: auto-resume skips `passed`, `failed` and `timeout` rows and retries
  `error` rows.
- **Why**: an infrastructure failure such as HTTP 429 outside the flat-rate
  window says nothing about the setup.
- **Evidence**: manager brief section 2 ("Provider errors get `status`
  `error` (infrastructure), not a failed task").

## D10: Log files

- **What**: `<task>_pass<n>.stderr.log` and `<task>_pass<n>.grade.log` next to
  the specified `<task>_pass<n>.log`, which holds pi's JSONL stream.
- **Why**: `--mode json` reserves stdout for events; stderr and grading output
  are needed to debug a failed run.
- **Evidence**: pi docs `json.md`.

## D11: Cost per Solve

- **What**: one added summary column, `Cost per Solve`, and two appended CSV
  columns, `cost_input_usd` and `cost_output_usd`. The runner computes costs
  from its own token columns and optional prices (`EVAL_PRICE_INPUT`,
  `EVAL_PRICE_OUTPUT`, `EVAL_PRICE_CACHE_READ`, `EVAL_PRICE_CACHE_WRITE`, USD
  per million tokens). pi's `usage.cost` is not used.
- **Why**: the owner's public Reddit reply promises cost per solve for v1; one
  computation method keeps the numbers reproducible.
- **Evidence**: owner decision of 2026-12-20, relayed by the manager (message
  `01a294e5-7fb9-702c-812c-2c18592da8fd`): "v1 IS FROZEN ... ONE EXCEPTION,
  owner-approved because his public Reddit reply promises it for v1: COST PER
  SOLVE, minimal".
