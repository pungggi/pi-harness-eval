# Deviations from the specification

Every entry names what differs from `docs/SPEC-v1.md`, why, and the evidence.
Additions found during implementation are merged into this list.

## D1: Pi package and version

- **What**: the image installs `@earendil-works/pi-coding-agent`, pinned with
  the build arg `PI_VERSION` (default `1.10.0`). The package is the build arg
  `PI_PACKAGE`.
- **Why**: the spec names `@mariozechner/pi-coding-agent`, a different line
  (latest 0.73.1) that would not load the owner's extensions.
- **Evidence**: owner's installed pi 1.10.0 (`pi --version`), project brief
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
- **Evidence**: project brief section 2 ("Hidden tests stay hidden").

## D4: Grading from a staging directory

- **What**: hidden tests run with `/grade` as working directory over a copy of
  the workspace, with `python3 -I -B -m pytest -c tests/pytest.ini --rootdir=.
  -p no:cacheprovider --continue-on-collection-errors tests`. `-c` names a grader-owned configuration file and
  the only argument is the hidden tests directory.
- **Why**: pytest must not read configuration or `conftest.py` files planted by
  the candidate, and the read-only mount must stay clean.
- **Evidence**: review focus "no trivial cheat passes the tests"; review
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
- **Evidence**: project brief section 3. Spec flags and defaults are unchanged.

## D7: Appended CSV columns

- **What**: `cache_read_tokens`, `cache_write_tokens`, `first_prompt_tokens`,
  `cost_input_usd`, `cost_output_usd`, `model` and `pi_version` after the eight
  specified columns.
- **Why**: cache rate and prompt overhead come free from the events and answer
  the owner's harness-challenge thread; cost per solve is an owner decision
  (D11); model and pi version make a results file self-describing.
- **Evidence**: project decision of 2026-12-20 (appended columns may be adopted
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
- **Evidence**: project brief section 2 ("Provider errors get `status`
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
- **Evidence**: owner decision of 2026-12-20: v1 is frozen except for this one
  addition, because the public Reddit reply promises cost per solve for v1.

## D12: Pinned base image tag

- **What**: the `Dockerfile` defaults `NODE_IMAGE` to `node:22-bookworm-slim`.
- **Why**: the spec names `node:22-slim`. The pinned tag keeps the image on
  Debian 12 (Python 3.11, `python3-pytest` 7.2.1) if the floating tag moves.
- **Evidence**: `nodejs/docker-node` tag list: `22-bookworm-slim` exists,
  `22-slim-bookworm` does not.

## D13: Image contents

- **What**: pi is installed with `npm install -g --ignore-scripts`; the apt
  layer also installs `bash` and `ca-certificates`.
- **Why**: mirrors pi's official container recipe; pi-coding-agent 1.10.0
  declares no install scripts; HTTPS to the endpoint needs the certificates.
- **Evidence**: `package.json` of `@earendil-works/pi-coding-agent` 1.10.0; pi
  docs `containerization.md`.

## D14: Preflight passes the key to `--list-models`

- **What**: the preflight container gets `-e EVAL_API_KEY` by name.
- **Why**: without the variable pi prints `No models available` for a provider
  whose `apiKey` is `$EVAL_API_KEY`, so the model check could not run.
- **Evidence**: host probe with the variable unset and set.

## D15: Host-only `-E -B` fallback in the check script

- **What**: `scripts/check_tasks.py` uses `-E -B` instead of `-I -B` on a host
  where pytest is installed in the user site only, never in `docker` mode.
- **Why**: `-I` excludes user site-packages. On such a host every check would
  report `No module named pytest`, and an exit code of 1 would look like a
  passing fail-before check. CI and the grading container always use `-I -B`.
- **Evidence**: host probe of 2026-12-20: `python -I -B -m pytest --version`
  exits 1, `-E -B` exits 0; the same script under a venv interpreter uses `-I`.

## D16: `--continue-on-collection-errors`

- **What**: the hidden test invocation passes `--continue-on-collection-errors`.
- **Why**: a candidate that breaks an import used by the hidden tests causes
  collection errors. Without the option pytest exits 2, which the runner maps
  to `error` (infrastructure), so a broken solution would be retried and left
  out of the statistics. With the option pytest reports the errors and exits 1,
  so the run counts as `failed`.
- **Evidence**: probe with pytest 9.2, 2026-12-20: collection error exits 2
  without the option and 1 with it.

## D17: Appended CSV column `compactions`

- **What**: `compactions` is appended as the 16th CSV column after `pi_version`,
  counting completed compactions (`compaction_end` events with `aborted: false`
  and a `result` object). The reader continues to accept 8-, 11-, 13-, and
  15-column files.
- **Why**: `compaction_start` fires before hooks run and a hook can still cancel
  compaction; counting completed compactions keeps context-pressure comparisons
  accurate without altering existing column order.
- **Evidence**: maintainer decision of 2026-12-20 (`docs/PLAN-v1.1.md` section
  3.4).

## D18: Token budget and static setup report flags

- **What**: `--max-tokens` (default `0`, status `budget`), `--report-setups`,
  and `--report-json`.
- **Why**: `--max-tokens` stops runaway context consumption early; the static
  setup report measures prompt, tool, and skill overhead before running a
  benchmark or spending API credits.
- **Evidence**: maintainer decision of 2026-12-20 (`docs/PLAN-v1.1.md` sections
  3.1 and 3.2).

## D19: Default `--timeout` raised to 600 seconds

- **What**: the runner's default `--timeout` and the `e2e.yml` workflow input
  default are changed from 300 seconds to 600 seconds. `docs/SPEC-v1.md` keeps
  its original 300-second text unchanged.
- **Why**: longer setups and the compaction task need the larger wall-clock
  budget.
- **Evidence**: maintainer decision of 2026-12-20.

## D20: Compaction requirement and status `invalid`

- **What**: optional `tasks/<task>/requirements.json` with integer
  `min_compactions >= 0`. When a run finishes normally with fewer completed
  compactions than required, the runner records status `invalid` (`passed`
  `false`, not graded, completed for resume, counted like `failed` in the
  summary with a dedicated note).
- **Why**: a run that never completed a required compaction did not test recall
  after compaction, and retrying it would only spend tokens without testing the
  task contract.
- **Evidence**: maintainer decision of 2026-12-20 (`docs/PLAN-v1.1.md` section
  3.7).

## D21: Uncertainty in the summary table

- **What**: the `Pass Rate` cell prints the 95% Wilson score interval inside
  square brackets (for example `66.7 % [20.8, 93.9]`), and one per-task range
  line is printed below the table. The specified column list is unchanged.
- **Why**: a pass rate over few runs carries wide uncertainty; placing the
  interval inside the `Pass Rate` cell surfaces that uncertainty without
  breaking the table schema.
- **Evidence**: maintainer decision of 2026-12-20 (`docs/PLAN-v1.1.md` section
  3.8).

## D22: Task-level `agent-settings.json` and `requirements.json`

- **What**: tasks may include optional `agent-settings.json` (deep-merged over
  setup settings, supporting the object key `"eval/{{EVAL_MODEL}}"`) and
  `requirements.json` (declaring `min_compactions`).
- **Why**: maintainer decision for v1.1 (`docs/PLAN-v1.1.md` sections 3.3 and
  3.7). Recall tasks must force compaction regardless of setup defaults and
  invalidate runs that complete with zero compactions.
- **Evidence**: `docs/PLAN-v1.1.md` sections 3.3 and 3.7;
  `scripts/check_tasks.py` lints both files and their unit tests cover valid
  and invalid shapes.

## D23: Threshold grading with `pass_threshold`

- **What**: `tests/pytest.ini` may declare `pass_threshold = <k>` (a positive
  integer). When set, `tests/conftest.py` prints a final `THRESHOLD_RESULT:`
  line and exits `0` when all protocol tests pass and at least `k` fact tests
  pass, even if some fact tests fail.
- **Why**: maintainer decision for v1.1 (`docs/PLAN-v1.1.md` sections 3.5 and
  3.6). Recall accuracy is inherently probabilistic across compactions, so
  grading requires a minimum score threshold while keeping the runner's `0`/`1`
  exit code contract unchanged.
- **Evidence**: `docs/DESIGN-compaction-task.md` section 6;
  `docs/TASK-VALIDATION.md` records `fail-before`, `determinism`, `planted`,
  reference pass (8/10, exit `0`), and both near misses (6/10 and protocol
  violation, exit `1`) in both `pytest` and `local` modes.

## D24: Agent container receives a dummy API key

- **What**: the agent and preflight containers receive
  `EVAL_API_KEY=eval-proxy-dummy` through the subprocess `env` argument, and
  `models.json` points the `eval` provider at `http://eval-proxy:8080<base>`.
  The real `EVAL_API_KEY` reaches only the proxy container by name
  (`-e EVAL_API_KEY`).
- **Why**: maintainer decision (`docs/PLAN-v1.2.md` section 4.1). Untrusted
  extensions and skills run inside the agent container and must never read the
  real provider credential.
- **Evidence**: `docs/DESIGN-security.md` sections 2 and 5; unit, fake-docker,
  and Docker integration tests assert that the agent sees only the dummy value
  and the upstream receives the real `Authorization: Bearer` header.

## D25: Internal network and reverse proxy

- **What**: each invocation creates a Docker `--internal` network
  (`pi-eval-net-<id>`) and starts `docker/eval-proxy.mjs` bound strictly to its
  internal-network IPv4 address before connecting `bridge` for upstream egress.
  The same internal-network proxy runs in `capture` mode for `--report-setups`,
  replacing `RequestCaptureServer` and eliminating `--network host` on Linux.
- **Why**: maintainer decision (`docs/PLAN-v1.2.md` section 4.1 and
  `docs/DESIGN-security.md` sections 3 and 4). Restricting egress to one proxy
  prevents direct exfiltration over HTTP, UDP DNS, or LAN/metadata routes and
  removes host loopback exposure during static setup reporting.
- **Evidence**: `docs/DESIGN-security.md` streaming measurements and Appendix;
  Docker integration tests verify egress blocking, DNS resolution after bridge
  connect, route/header/tunnel refusals, key injection, chunked requests, SSE
  streaming, and capture mode bounds.

## D26: Container hardening flags and `--hook-timeout`

- **What**: `--cap-drop=ALL` and `--security-opt=no-new-privileges` are always
  passed to agent, grading, hook, proxy, and preflight containers; `--read-only`
  with `--tmpfs /tmp:rw,nosuid,nodev,size=128m` is applied to grading and proxy
  containers; the forward-mode proxy runs as unprivileged user `--user 1000:1000`
  (the `node` user in the base image) since it binds port `8080` and writes only
  to stderr; `--pids-limit` defaults to `256` (`64` on proxy); `--memory`
  (paired with an equal `--memory-swap`) and `--cpus` are optional flags off by
  default; and `--hook-timeout` defaults to `300` seconds (`0` disables it).
- **Why**: maintainer decision (`docs/PLAN-v1.2.md` section 4.2 and
  `docs/DESIGN-security.md` sections 5, 6, and 10). Dropping capabilities,
  blocking privilege escalation, running the proxy unprivileged, bounding PIDs,
  and capping hook runtime reduce abuse risk without breaking legitimate setups.
- **Evidence**: unit tests validate every flag and command builder (including
  `--user 1000:1000` on forward-mode proxy); Docker smoke tests verify
  `MemorySwap == Memory`, `CapEff: 0`, `NoNewPrivs: 1`, non-root execution,
  `bash`, and `git` under the hardened flags.

## D27: Appended CSV diff columns

- **What**: four columns (`lines_added`, `lines_deleted`, `files_changed`,
  `tests_touched`) are appended after `compactions`, bringing `results.csv` to
  20 columns. The reader accepts legacy 8-, 11-, 13-, 15-, and 16-column files.
  Files larger than 4 MiB are compared by size and chunked equality and count
  as changed (`files_changed`, and `tests_touched` when under `tests/`) without
  line counting. Line-ending-only changes count as a changed file with zero line
  changes because `splitlines()` normalizes line endings.
- **Why**: maintainer decision (`docs/PLAN-v1.2.md` section 4.4). Measuring
  the diff with the Python standard library before grading provides a cheap
  size and `tests/`-touch signal without requiring `git` on the host. The 4 MiB
  cap avoids reading huge generated files into memory or triggering quadratic
  `difflib` runtime. Metrics are left empty for `timeout`, `budget`, `invalid`,
  and `error` rows because unfinished or broken runs have no meaningful diff.
- **Evidence**: unit tests cover modified, added, deleted, binary, ignored,
  symlinked, and over-cap files plus CSV round-tripping; integration tests
  assert filled values on finished runs and empty values on `timeout`, `budget`,
  and `error`.
## D28: Static submission scanner (`scripts/scan_setup.py`)

- **What**: adds a standard-library static scanner checking 16 rules across
  JS/TS, shell, Python, `models.json`, `mcp.json`, `settings.json`, symlinks,
  and directory layout, with `--allow-list` (aliased as `--allowlist`) and
  `--json`. When no flag is passed, a sibling `.scan-allowlist.json` (such as
  `setups/.scan-allowlist.json`) is loaded automatically if present; an explicit
  flag overrides it. Other setup names listed in an allow-list are validated
  against the allow-list file's parent directory while the scanned setup's own
  key stays valid. Wildcards, unknown rule or setup names, missing pins, and
  malformed JSON exit `2`; unsuppressed findings and stale waivers exit `1`.
- **Why**: maintainer decision to expand the minimum rule set from the plan so
  real bypasses (dynamic `import()`, `globalThis.fetch(`,
  `globalThis["fetch"]`, `Function(`, `process.getBuiltinModule`, Python
  networking and subprocess imports, recursive `models.json` `"!command"` hooks
  in `apiKey` or `headers` at any depth including provider-nested
  `modelOverrides`, `mcp.json` servers with whitespace-tolerant key matching,
  symlinks, Windows NTFS junctions including on Python 3.11, unpinned
  URL/git/tarball specs across package managers even with absolute paths or
  pre-verb global flags while stopping collection at shell redirects such as
  `2>/dev/null` or flagging moving dist-tags passed with `--tag`, and dynamic `settings.json` writes) are flagged while avoiding
  named false positives (`obj.fetch(`, `regex.exec(`, bare `nc` in JS/TS, and
  attached fd redirects after pinned installs).
- **Evidence**: `docs/DESIGN-security.md` section 7;
  `tests/test_scan_setup.py` covers positive and negative cases for every rule,
  allow-list pinning, wildcard rejection, stale detection, JSON output, and
  exit codes; `scripts/scan_setup.py` reports 0 findings on `setups/stock-pi`
  and `tests/fixtures/scan/clean`, 16 findings (1 per rule) on
  `tests/fixtures/scan/malicious`, and 0 unsuppressed findings with
  `tests/fixtures/scan/allowlist.json`.

## D29: Submission review checklist and allow-list policy

- **What**: community submissions are audited with `scripts/scan_setup.py` and
  a manual read of `hooks/setup.sh`, `models.json`, `mcp.json`,
  `settings.json`, `extensions/`, and `skills/` before execution. Waivers live
  outside every setup directory in `setups/.scan-allowlist.json`, pinned by
  rule, exact POSIX relative path, snippet or file SHA-256 (symlink target
  SHA-256 for symlinks), and a dated reason. CI scans every directory under
  `setups/` with the default allow-list and summarizes any diff to
  `setups/.scan-allowlist.json` in the job summary.
- **Why**: maintainer decision to treat static scanning as a triage aid rather
  than a standalone gate, keeping every waiver auditable and preventing dead
  waivers from accumulating silently.
- **Evidence**: `docs/DESIGN-security.md` sections 7 and 9; documented in
  `README.md` under `Reviewing a submission`.

## D30: The official-run gate accepts a timeout row

- **What**: an official run passes its gate when no row has status `error` or
  `invalid`, at least one row has status `passed`, and the harness evidence is
  clean: every request went through the proxy (its scrubbed access log shows
  only status `200` on the chat completions route), no log contains the key,
  and the event logs contain no retry and no `stopReason` `error` or
  `aborted`. A `timeout` row is a valid measured outcome and does not fail the
  gate.
- **Why**: maintainer decision of 2026-12-21, taken after the first official
  run of `v1.2` (E2E Eval workflow run 50890618770 in this repository).
  `task_03_compaction_recall` timed out at 600 s after 5 completed compactions
  and 44 tool calls; its last request returned no output for 5 minutes and
  49 seconds until the kill, while a job of another evaluation used the second
  slot until 20:39:21 UTC. On a single-concurrency flat-rate slot the model's
  long prose replies make timeouts stochastic, so a timeout is a property of
  the slot as much as of the setup. The `Timeouts` column and the per-task
  lines report it.
- **Evidence**: the proxy access log of that run lists 63 requests, all with
  status `200`; the three event logs contain no retry and no error stop;
  `results.csv` has two `passed` rows and one `timeout` row. The earlier gate
  text demanded `passed` or `failed` for every row.

## D31: Diagnostic grading on timeout (`correct_at_timeout`)

- **What**: a run that hits `--timeout` is graded once on its final workspace
  inside the separate no-network grading container, writing the 21st CSV column
  `correct_at_timeout` as `true` (exit `0`), `false` (exit `1`), or empty (any
  other exit code, grade timeout, or staging error, with an `[eval_runner]`
  note appended to `grade.log`). Status stays `timeout`, `passed` stays
  `false`, diff columns stay empty, `duration_sec` stays the agent time, and
  resume skips the row. Per-task summary lines append
  `; time-limited <t>, of which correct <c>` (with `(<setup>)` for multiple
  completed setups) when a task and setup have timeout rows. Supersedes D3's
  no-grading clause in `docs/PLAN.md` section 4.
- **Why**: maintainer decision for `v1.3` (`docs/PLAN-v1.3.md` section 4.1).
  Calibration runs hit the 600 s limit frequently, and recording only `timeout`
  hides whether the workspace was already correct when the kill arrived.
- **Evidence**: `docs/DESIGN-v1.3.md` section 2; unit, fake-docker, and Docker
  stub tests cover `true`, `false`, empty on exit `2`, grade timeout, and
  staging error, and confirm `status` stays `timeout` and diff columns stay
  empty.

## D32: Estimated output tokens for cut replies (`tokens_estimated`)

- **What**: when a `timeout` or `budget` run ends while an assistant reply is
  still open with streamed `text_delta` or `thinking_delta` characters and
  either no `usage` or `usage.output == 0`, the runner estimates output tokens
  as `ceil(chars / 4)`, adds them to `output_tokens`, includes them in
  `cost_output_usd`, and sets the 22nd CSV column `tokens_estimated` to `true`.
  `text_end`, `thinking_end`, and `toolcall_delta` are ignored, and replies
  with `usage.output > 0` are not estimated. All other rows record `false`.
- **Why**: maintainer decision for `v1.3` (`docs/PLAN-v1.3.md` section 4.2).
  In `pi` 1.10.0 `openai-completions` streaming, `usage.output` stays `0`
  until the final usage chunk, so a kill mid-reply otherwise drops those output
  tokens and list-price cost.
- **Evidence**: `docs/DESIGN-v1.3.md` section 4; unit, fake-docker, and Docker
  stub tests cover no-usage and `output == 0` cut replies, `timeout` and
  `budget` cost inclusion, and `false` on normal, `error`, and
  already-reported rows.

## D33: Content-filter error detail

- **What**: when an error run's final assistant message has
  `stopReason == "error"` and either `rawStopReason` equals `"content_filter"`
  or starts with `"content_filter."`, or (when `rawStopReason` is absent)
  `errorMessage` equals `"Provider finish_reason: content_filter"` or starts
  with `"Provider finish_reason: content_filter ("`, the runner appends
  `[eval_runner] provider content filter` to the stderr log and prints
  `-> error: provider content filter (...)` on the console line. Status stays
  `error` (retried on resume), and no 23rd CSV column is added.
- **Why**: maintainer decision for `v1.3` (`docs/PLAN-v1.3.md` section 4.3).
  A bare `error` hides why the provider stopped the reply, while keeping the
  CSV schema at 22 columns and retry behavior unchanged.
- **Evidence**: `docs/DESIGN-v1.3.md` section 5; unit and fake-docker tests
  cover exact, OpenRouter-suffixed, and fallback signals, primary-field
  precedence, and non-leakage across retries.

## D34: Runner flag `--thinking-mode` (`enabled` or `disabled`)

- **What**: adds `--thinking-mode` with choices `enabled` and `disabled`
  (unset by default). When set, the runner writes
  `"samplingParams": {"thinking": {"type": "<mode>"}}` into the entry matching
  `EVAL_MODEL` inside the `eval` provider it generates, keeping any other keys
  of an existing `samplingParams` object and only setting or overwriting
  `thinking`. `results.csv` stays at 22 columns; the dry-run and per-run
  console headers log `thinking_mode=<enabled|disabled|default>`, and when the
  flag is set the runner writes `[eval_runner] thinking-mode: <mode>` at the
  top of `<task>_pass<n>.stderr.log`. Capture mode in `docker/eval-proxy.mjs`
  stores `thinking` and `reasoning_effort` when present (no other body fields,
  no headers), and `--report-setups` shows them in `--report-json` and the
  `Thinking` table column. `.github/workflows/e2e.yml` is unchanged.
- **Why**: maintainer decision for `v1.3`. A thinking-level experiment showed
  zero reasoning tokens and zero thinking blocks in every run, so the effort
  value `pi` sends is not honoured by that endpoint; the vendor's thinking
  switch is the `thinking.type` parameter passed through `samplingParams`.
- **Evidence**: unit tests cover unset, enabled, disabled, template
  `samplingParams` preservation, setup `eval` override, 22 CSV columns, and
  console/stderr logging; fake-docker tests verify the staged
  `/pi-agent/models.json`; Docker tests with the real image prove `--report-setups`
  captures `"thinking": {"type": "enabled"}` when set and omits it when unset.

## D35: Request pinning closes more than the five named fields

- **What**: besides `thinking`, `reasoning_effort`, `temperature`, `top_p`,
  and `max_tokens`, the proxy pins `model` to `EVAL_MODEL`, keeps only the keys
  of the stock request (an allow-list, so a knob that is missing from a
  deny-list cannot slip through), refuses bodies that are not a JSON object
  with a `messages` array (HTTP `400`), closes `/responses` and `/messages`
  while a pin is active (HTTP `403`), always forwards the re-serialised JSON,
  and makes the runner refuse a `--models-template` whose eval provider uses
  another API or another output-limit field. The setup label of a log line
  travels in an `X-Eval-Setup` header of the generated `eval` provider; the
  proxy redacts it before it cuts it. The scanner gained the non-blocking
  `attention` level.
- **Why**: the rule for Round 1 is the same model and the same request
  parameters for every setup. An extension can replace the whole payload
  (`model` included) through `before_provider_request`, so pinning five
  fields would have left the model and several sampling knobs open. One proxy
  serves every run of a batch, so the label has to travel with the request.
- **Evidence**: the stock request shape was measured with pi 1.10.0 and the
  runner-generated `models.json` (`model`, `messages`, `stream`,
  `stream_options`, `store`, `max_tokens`, `tools`, `reasoning_effort`), in
  turn 1 and in turn 2 after a bash tool call, with no rewrite. The same pi
  with a `before_provider_request` extension produced rewrites of `model`,
  `reasoning_effort`, `thinking`, `temperature`, `top_p`, `max_tokens`, and
  `seed`, which the pinned proxy logged and neutralised.
  `tests/node/proxy-pin.test.mjs` and the Docker stub test pin these cases.

## D36: Official v1.4 run accepted with a clarified reading of the gate

- **What**: The official run 51386392995 on `bbedf56` (2026-12-23) is accepted
  although its `proxy.log` holds one `REJECTED` and one `REFUSED` line. The gate
  is read as: zero such lines for the model requests of `stock-pi`. Lines that
  answer requests the agent itself sends to the proxy (a body without
  `messages`, or a request to a route that is closed or unknown) are evidence
  that the proxy fails closed, not that the pin touched a model request.
  `docs/DESIGN-v1.4.md` points here.
- **Why**: The criterion was written to prove that the requests of `stock-pi`
  pass unchanged. In this run the agent of `task_03_compaction_recall` searched
  its container with `find` and `grep`, read the proxy source, and at 17:00:57 UTC
  sent four requests within 16 ms without a setup label: `POST
  /v1/chat/completions` without `messages` (HTTP `400`, `REJECTED no-messages`),
  `POST /chat/completions` (HTTP `403`, unknown route), `POST /v1/responses`
  (HTTP `403`, `REFUSED closed-by-pin`), and `POST /responses` (HTTP `403`).
  All 97 model requests returned `200`; the proxy wrote no `REWRITE` line. The
  owner decided so on 2026-12-23.
- **Evidence**: artifacts of run 51386392995: `results.csv` (`task_01_bugfix`
  passed in 66.4 s, `task_02_refactor` passed in 150.6 s,
  `task_03_compaction_recall` timeout at 600.1 s, 7 compactions,
  `correct_at_timeout` false), `proxy.log` lines 180 to 184 (the four
  requests), and `logs/stock-pi/task_03_compaction_recall_pass1.log` (the tool
  calls that read the proxy source). No key material in any log.
- **Follow-up (v1.5)**: the agent can read the proxy source inside its
  container. The key is not there, but the infrastructure should not be there
  either: move the proxy out of the agent container, or document it as a
  limitation.
