# Plan: pi-harness-eval v1.5

Stub of 2026-12-24. It lists the candidates and nothing more. Scope, design,
process, and gate follow in a full plan before any code changes, as for v1.1
to v1.4.

## 1. Timing

v1.5 starts after Round 1. The owner decided so on 2026-12-24. Nothing changes
on the runner before then.

## 2. Candidates

| # | Candidate | Source | Kind |
|---|---|---|---|
| V1 | Proxy source out of the agent container, or the limitation documented | D36, official run 51386392995 | Security boundary |
| V2 | Wait count in the proxy pin test | v1.4 review, LOW | Test time |
| V3 | Key redaction in `sanitizeLogKey` | v1.4 review, LOW | Hardening |
| V4 | Test for the per-level sampling parameters of a template | v1.4 review, LOW | Test gap |

Line numbers refer to `bbedf56`. The code is the same at `a201e3d`.

### V1: Proxy source out of the agent container

- **What**: the image that runs the agent also holds the proxy script
  (`Dockerfile`, line 23, `/usr/local/bin/eval-proxy.mjs`). In the official
  run of v1.4 the agent of `task_03_compaction_recall` read the first lines of
  that file with a shell command.
- **Why**: D36: the key is not in the file, but the infrastructure should not
  be in the agent container either.
- **Options** (D36): move the proxy source out of the agent container, or
  keep it and document the limitation. The `Limitations` section of the
  `README.md` documents it since this change.
- **Source**: D36 in `docs/DEVIATIONS.md`; run 51386392995.

### V2: Wait count in the proxy pin test

- **Where**: `tests/node/proxy-pin.test.mjs:348`.
- **Note of the reviewer**: `waitFor(proxy, "REWRITE", before + EXTRA_KEYS.length + 4)`
  waits for 42 lines when only 39 are emitted (`thinking`/`temperature`/`top_p`
  are already in `EXTRA_KEYS`, `:89-91`), stalling 5004ms before passing.
- **Fix proposed by the reviewer**: `+ 1`.

### V3: Key redaction in `sanitizeLogKey`

- **Where**: `docker/eval-proxy.mjs:211-213`. The proxy calls the helper at
  line 324 for the name of each key it removes from a body.
- **Note of the reviewer**: `sanitizeLogKey` omits `API_KEY` redaction (safe
  while agents only hold dummy key).
- **Fix to decide**: the same redaction as in `formatLogValue` and
  `sanitizeLogSetup`.

### V4: Test for the per-level sampling parameters of a template

- **Where**: `tests/test_request_pin.py:152`; `build_request_pin` in
  `eval_runner.py`, which merges the override of the effective level at
  lines 968 to 970.
- **Note of the reviewer**: tests setup `models.json` stripping, not template
  `samplingParamsByThinkingLevel` resolution in `build_request_pin`.
- **Fix to decide**: a test that hands `build_request_pin` a template entry
  with `samplingParamsByThinkingLevel` and checks the override of the
  effective level in the pin.

## 3. Sources

- **V1**: D36 in `docs/DEVIATIONS.md`, written after the official run
  51386392995 on `bbedf56` (2026-12-23).
- **V2 to V4**: v1.4 review (read-only reviewer on `bbedf56`, 2026-12-22),
  non-blocking notes deferred to v1.5 by the manager.
