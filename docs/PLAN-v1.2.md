# Plan: pi-harness-eval v1.2 (0.3.0)

Status: in progress, started 2026-12-20. Binding for everything this plan does
not repeat: `docs/SPEC-v1.md`, `docs/PLAN.md`, `docs/PLAN-v1.1.md`.

## 1. Why

Round 1 of the harness challenge runs setups written by strangers: extensions,
skills and hooks that install npm packages. Today the agent container has full
internet access and the real API key in its environment. The key and the task
content are real targets; the host risk is limited because runs happen on
ephemeral runners. The hidden tests are never inside the agent container.

## 2. Scope

1. **Egress control with key injection**: the agent container gets a dummy key
   and one exit, a proxy that talks to the fixed upstream only.
2. **Container hardening flags** on the agent and grading containers.
3. **`scripts/scan_setup.py`**: a static scan of a setup directory for network
   and process access, with an allow-list.
4. **README**: security model, reviewing a submission, limitations.
5. **Tests** that prove the properties in CI.
6. **Diff metrics per run**: four appended CSV columns.

Not in 0.3.0: a warm-repo track (roadmap item 10), a cost cap.

## 3. Process and gates

1. This plan fixes the contracts. The security design is written first in
   `docs/DESIGN-security.md`, which compares proxy options with evidence, and
   that design is reviewed before anything of it is implemented.
2. Code changes start only after `v1.1` has been fast-forwarded to `main`, so
   nothing conflicts with the official v1.1 run. Work happens on `v1.2`.
3. An independent read-only review examines `v1.2`; findings are fixed there
   and a second review pass confirms them.
4. A real run happens in the flat-rate window: `stock-pi`, all tasks, one pass,
   at list price. The slot is proposed to the coordinator before the run.
5. Only then `v1.2` is fast-forwarded to `main` with the dated `CHANGELOG.md`
   entry for 0.3.0. Versions are tagged by the maintainer; nothing is published.

## 4. Contracts

The security design fills in the details of 4.1 to 4.3. These points are fixed.

### 4.1 Agent container and proxy

- **No real key in the agent container**: `EVAL_API_KEY` holds a dummy value
   there. The generated `models.json` points the `eval` provider at the proxy.
- **One exit**: the agent container is attached only to a Docker internal
   network. The proxy is its only way out and forwards to the fixed upstream
   host of `EVAL_BASE_URL` only.
- **Key injection**: the proxy adds the real `Authorization` header upstream
  and replaces whatever the client sent. The real key reaches the proxy
  container by environment variable name only, never a command line.
- **Streaming**: responses pass through unchanged, flushed chunk by chunk, so
  token usage and tool calls behave as before.
- **Timeouts and logs**: proxy timeouts end a request as an infrastructure
  error. Proxy logs hold neither request bodies nor the key.
- **Hook**: `hooks/setup.sh` keeps its network access, because npm needs the
  registry, and still runs without the key. The README explains what a hook can
  and cannot do.
- **Unchanged**: statuses, exit codes, resume rules, the CSV columns up to
  `compactions`, and the grading container with `--network none`.

### 4.2 Hardening flags

- Always on the agent and grading containers: `--cap-drop=ALL` and
  `--security-opt=no-new-privileges`.
- `--pids-limit` (default `256`): a runner flag.
- `--memory` and `--cpus`: runner flags, off by default. The README explains
  the reasoning for heavy setups.
- The stub integration tests prove that pi still starts and finishes under
  these flags as the host user.

### 4.3 Scan script

- `scripts/scan_setup.py`, standard library only. Scans a setup directory for:
  `fetch(`, `require` of `http`, `https`, `net`, `dns`, `curl`, `wget`, `nc` in
  shell, `child_process`, `spawn`, `exec`, `process.env`, `eval(`,
  `new Function`, files outside the documented `~/.pi/agent` mirror, and
  unpinned npm installs in `hooks/setup.sh`.
- Prints a report, exits non-zero on findings, supports an allow-list file.
- Unit tests cover every rule, the allow-list and the exit codes.

### 4.4 Diff metrics per run

- Four columns appended after `compactions`: `lines_added`, `lines_deleted`,
  `files_changed`, `tests_touched`. The CSV has 20 columns; the reader accepts
  the earlier widths.
- Computed after the agent finished normally and before grading, from the
  pristine `tasks/<task>/repo/` copy against the final workspace. Standard
  library only, so the host needs no git.
- `tests_touched` is `true` when a changed path lies under `tests/`. It is a
  cheap smell signal; the hidden tests decide the pass.
- Empty when the run is `timeout`, `budget` or `error`.
- The README calls the columns a rough proxy for a small, clean diff, not a
  quality verdict.

### 4.5 README

- **Security model**: what the agent container can and cannot reach, where the
  key lives, what hooks can do.
- **Reviewing a submission**: the checklist and the scan script.
- **Limitations**: updated for what 0.3.0 still does not defend against.
- **Reading the numbers**: the suite is a cold-start, single-task evaluation by
  design. Background processes an extension starts count toward wall time and
  end with the container; indexes or memory built during a run do not carry
  over to the next task. A warm-repo track is future work.

## 5. Decisions taken

| # | Decision | Why |
|---|---|---|
| S1 | Design first, with at least two proxy options compared on evidence | The proxy carries the key; the choice must be justified, not guessed |
| S2 | Code waits for the `v1.1` fast-forward | The official v1.1 run must see exactly the reviewed commit |
| S3 | Diff metrics use the standard library, not git | The runner must not depend on host tools |
| S4 | Diff metrics are empty for `timeout`, `budget` and `error` | An unfinished or broken run has no meaningful diff |

## 6. Definition of Done for 0.3.0

1. CI green on `v1.2` and on `main` after the fast-forward.
2. Four proofs pass in CI with the real image and the stub pi: the agent
   container cannot reach the internet; the proxy refuses other destinations;
   `Authorization` is injected upstream and a client-supplied one is replaced;
   streaming works end to end.
3. pi starts and finishes under the hardening flags as the host user.
4. The scan script reports findings on a malicious fixture setup and nothing on
   `stock-pi`; its unit tests pass.
5. The diff columns are filled for a finished run and empty for `timeout`,
   `budget` and `error`; unit tests cover the counting.
6. README, `CHANGELOG.md` `0.3.0` and `docs/DEVIATIONS.md` describe every
   change.
