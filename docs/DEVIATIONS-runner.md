# Runner Deviations (feat/runner)

Additions and adjustments discovered while implementing `feat/runner` against
`docs/SPEC-v1.md` and `docs/PLAN.md`. Merged into `docs/DEVIATIONS.md` in wave 2.

## R-D1: Pinned Debian Bookworm base tag (`node:22-bookworm-slim`)

- **What**: `Dockerfile` defaults `ARG NODE_IMAGE` to `node:22-bookworm-slim`
  instead of unpinned `node:22-slim` (or `node:22-slim-bookworm`).
- **Why**: Official `nodejs/docker-node` tags use `22-bookworm-slim` (there is no
  `22-slim-bookworm` tag). Pinning to Debian 12 Bookworm keeps the container on
  Python 3.11 and `python3-pytest` 7.2.1 even if `node:22-slim` advances.
- **Evidence**: Web verification against `nodejs/docker-node` (`22/bookworm-slim/Dockerfile`)
  and Debian Bookworm `python3-pytest` package metadata (`7.2.1-2`).

## R-D2: `npm install -g --ignore-scripts` and `bash`/`ca-certificates` in Dockerfile

- **What**: `Dockerfile` installs `@earendil-works/pi-coding-agent@1.10.0` with
  `npm install -g --ignore-scripts` and includes `bash` and `ca-certificates` in
  the `apt-get` layer alongside `git`, `python3`, `python3-pip`, `python3-venv`,
  `curl`, and `python3-pytest`.
- **Why**: Mirrors `pi`'s official `containerization.md` recipe; `pi-coding-agent`
  1.10.0 defines no `install`/`postinstall` scripts in `package.json`, and
  `bash` + `ca-certificates` are required for `eval-agent`, `test_hidden.sh`,
  and HTTPS endpoints.
- **Evidence**: `@earendil-works/pi-coding-agent/package.json` (`1.10.0`) and
  `docs/containerization.md` in the installed package.

## R-D3: Preflight `--list-models` passes `-e EVAL_API_KEY`

- **What**: `run_preflight` passes `-e EVAL_API_KEY` (by name, never value) to
  the `pi --offline --agent-dir /pi-agent --list-models eval` container.
- **Why**: `models.json` sets `"apiKey": "$EVAL_API_KEY"`. Without `EVAL_API_KEY`
  in the process environment, `pi --list-models eval` prints `No models available`
  and exits 0 without listing `eval/<EVAL_MODEL>`.
- **Evidence**: Host probe on `pi` 1.10.0 with a throwaway `--agent-dir` and
  `EVAL_API_KEY` unset vs. set.

## R-D4: `setups/stock-pi/.gitkeep` included in `feat/runner`

- **What**: Added empty `setups/stock-pi/.gitkeep` on `feat/runner`.
- **Why**: `docs/PLAN.md` 3.1 includes `setups/stock-pi/.gitkeep`, and `ci.yml`
  (`--dry-run`) plus `e2e.yml` (`setups: stock-pi`) require `setups/stock-pi/`
  to exist once wave 1 branches merge.
- **Evidence**: `docs/PLAN.md` sections 3.1 and 3.9.

## R-D5: Cost per Solve, 15-column CSV, and 8-column summary table (D11 + Addendum 2)

- **What**: Appended `cost_input_usd`, `cost_output_usd`, `model`, and
  `pi_version` to `results.csv` (now 15 columns, reading 8/11/13/15 columns),
  and added `Cost per Solve` as the 8th column of the summary table (`PLAN.md`
  section 3.6 originally listed 7 columns).
- **Why**: Owner decisions (Addendum 1 D11 and Addendum 2 of 2026-12-20) add
  reproducible runner-computed USD spend and model/`pi --version` provenance.
- **Evidence**: Orchestrator Addendums 1 and 2 (`id=01a294e7-8a6b-79ec-aa4f-413eb42bf3b1`,
  `id=01a294e8-a743-73e9-bfca-72ebf590ea8d`).

## R-D6: Hardened hidden pytest config invocation in fixture tasks

- **What**: Fixture `test_hidden.sh` runs `python3 -I -B -m pytest -c
  tests/pytest.ini --rootdir=. -p no:cacheprovider tests` with a minimal
  `tests/pytest.ini`.
- **Why**: Prevents candidate-planted `conftest.py`, `pytest.ini`,
  `pyproject.toml`, `setup.cfg`, or `sitecustomize.py` under `repo/` from
  altering pytest discovery, options, or outcomes.
- **Evidence**: Orchestrator Addendum 1 item 2 (manager review flag on D4).

