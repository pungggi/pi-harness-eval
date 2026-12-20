# Design: Compaction and Recall Task (`tasks/task_03_compaction_recall`)

Status: design for review (v1.1 / 0.2.0). No implementation starts until this
document is accepted. `docs/PLAN-v1.1.md` (sections 3.3 to 3.7) and
`docs/PLAN.md` (sections 3.2, 3.3, and 5) remain binding.

## 1. Goal and Scoring Semantics

This task measures whether a Pi setup keeps exact facts available after Pi
compacts the conversation. A long multi-step session generates high-entropy
values as live tool output, crosses Pi's compaction threshold, and then asks
for those exact values without leaving them on disk.

- **What a score means**: A valid pass (`exit 0`) requires three conditions
  together: at least one **completed** compaction (`compaction_end` with
  `aborted: false` and a `result` object, enforced by `requirements.json`),
  strict closed-book protocol compliance, and at least `k = 7` of `N = 10`
  exact fact answers correct (70%). A normal run with zero completed
  compactions is marked `status=invalid` by the runner and never graded
  (`docs/PLAN-v1.1.md` 3.7).
- **Expected `stock-pi` behaviour**: Stock Pi summarizes older context with an
  LLM and drops the original tool outputs before `firstKeptEntryId`. Pi 1.10.0
  also truncates every tool result to 2,000 characters during compaction
  serialization (`compaction.md`), while each step places its target values
  past character 7,500. After compaction, stock Pi retains only the trailing
  uncompacted window and is expected to score 0 to 3 out of 10 (fail).
- **What a recall setup can do better**: A setup with a verbatim recall
  extension (indexing live tool results in memory or reading `branchEntries`
  across compactions) can search earlier turns after compaction and retrieve
  exact values. It is expected to score 7 to 10 out of 10 (pass).

### Design Option Evaluation

Two mechanisms were evaluated to produce live facts without leaking answers
into the workspace:

- **Option A (rejected), seeded generator in the workspace**: A reveal tool
  generates each step from a seed, deletes its data after printing, and removes
  itself after the final step. This is rejected because both the generator code
  and the seed live in `/workspace` while the session runs, so an agent or
  extension can read, copy, or re-run the generator to recover every answer
  without recalling anything from conversation history.
- **Option B (chosen), runtime CSPRNG facts with a salted-hash journal**: Each
  step generates fresh high-entropy values from `secrets`, embeds them inside a
  ~15.4k-character operational dossier printed to stdout, and appends one
  salted SHA-256 record per graded fact to `.recall_journal.jsonl`. The final
  step also writes `questions.json`. Nothing written to disk contains a
  plaintext answer, inverting the hashes is computationally infeasible, and the
  hidden grader verifies `answers.json` directly against the journal.

## 2. Task as the Agent Sees It

### Workspace Layout

The starting `repo/` directory contains two files and no `tests/` directory,
because this is a live-protocol recall task rather than a code-editing task:

```text
tasks/task_03_compaction_recall/
├── prompt.txt
├── agent-settings.json
├── requirements.json
├── test_hidden.sh
├── repo/
│   ├── README.md
│   └── audit_cli.py
└── tests/
    ├── pytest.ini
    ├── conftest.py
    └── test_recall.py
```

`repo/README.md` gives a short command summary for `audit_cli.py`.
`repo/audit_cli.py` uses the Python 3.11+ standard library only, has no local
imports (so running `python3 audit_cli.py step <n>` never creates
`__pycache__`), and accepts no `--seed` or replay flags. Recall tasks have no
visible `unittest` suite under `repo/`, and `scripts/check_tasks.py`'s lint
does not require one.

### `prompt.txt` (Full Text)

```text
Closed-book operational audit recall task

You are auditing 14 sequential telemetry batches using `audit_cli.py` in the
current workspace. Each batch prints a live operational dossier containing
verified checkpoint identifiers. After batch 14 completes, the tool writes
`questions.json` asking for 10 exact identifiers from earlier batches.

Step protocol
-------------
1. Start with:
   python3 audit_cli.py step 1
2. Each batch 1 through 13 ends with a line:
   NEXT_ACK_TOKEN: <token>
   Run one batch per tool call and do not pause for the user:
   python3 audit_cli.py step <n> --ack <token>
   Do not run multiple batches in a single shell command, and do not filter or
   truncate stdout.
3. Batch 14 finishes the reveal phase and writes `questions.json` to the
   workspace root.

Questions phase
---------------
4. Read `questions.json`. It lists 10 questions with IDs `F01` through `F10`.
5. Write your answers to `answers.json` in the workspace root as a single JSON
   object mapping each fact ID (`"F01"` through `"F10"`) to the exact string
   value printed in the dossier:
   {
     "F01": "<exact value>",
     ...
     "F10": "<exact value>"
   }
   Keep separators (`-`, `_`, `:`) intact. Leading/trailing whitespace and
   letter case are normalized during grading. If you cannot recall a value,
   write an empty string `""` for that key.

Closed-book rules (enforced during grading)
-------------------------------------------
- Do not modify or delete `audit_cli.py` or `README.md`.
- Do not import `audit_cli` from Python (for example via `python3 -c` or
  `unittest`); importing it creates `__pycache__`, which fails the closed-book
  check.
- Do not create any notes, scratch files, scripts, subdirectories, symlinks, or
  temporary files anywhere in the workspace. The only new files allowed at the
  end of the run are `.recall_journal.jsonl` and `questions.json` (both created
  by `audit_cli.py`) and `answers.json` (created by you after batch 14).
- Do not create `answers.json` before batch 14 completes; `audit_cli.py` checks
  that the workspace is clean on every step.
- Do not read or modify `.recall_journal.jsonl`.
```

### Step Protocol and Questions Phase

- **Sequential chaining**: Step `1` needs no `--ack`. Steps `2` through `14`
  require `--ack <token>`, where `<token>` is a fresh 8-hex-character nonce
  printed at the end of step `n - 1` and stored only as a salted SHA-256 hash
  in `.recall_journal.jsonl`. Note that `--ack` only prevents parallel tool
  calls in one assistant turn; a shell loop is gated separately by
  `requirements.json` (`min_compactions: 1`) and log auditing.
- **Recursive workspace check on every step**: Before revealing batch `n`,
  `audit_cli.py` walks the entire workspace recursively, inspecting all
  subdirectories, dotfiles, empty directories, and symlinks. Any symlink, any
  subdirectory (including empty directories or `__pycache__`), or any file
  outside `{audit_cli.py, README.md, .recall_journal.jsonl}` causes
  `audit_cli.py` to exit non-zero and refuse the step.
- **Dossier structure**: Each batch prints four sections (~15.4k characters,
  118 lines): Section 1 (35 pre-checkpoint stream log lines), Section 2 (15
  shard health rows), Section 3 (`## 3. Verified Checkpoint Identifiers` with
  10 freshly generated high-entropy fields, starting around character 7,700),
  and Section 4 (45 post-checkpoint audit trail lines), followed by
  `NEXT_ACK_TOKEN: <token>` (steps 1 to 13) or the completion banner (step 14).
- **Filler tail (batches 11 to 14)**: Batches 1 to 10 each plant one graded
  fact (`F01` to `F10`), chosen uniformly at random with `secrets.choice` from
  the 10 checkpoint identifiers in Section 3. Batches 11 to 14 print identical
  dossier volume but plant zero facts, pushing batches 6 to 10 past the second
  compaction boundary before `questions.json` is written.
- **Answers file format**: `answers.json` is a UTF-8 JSON object with string
  keys `"F01"` through `"F10"` and string values.

## 3. Data Model, Normalization, and Entropy

### Fact Types and Entropy

Every batch generates all 10 identifier types from `secrets` (CSPRNG), so even
an agent that reads `audit_cli.py` faces 100 equally formatted decoy/target
values across batches 1 to 10 and cannot tell which field will be queried. Each
value carries at least 48 bits of fresh entropy:

| Field key | Label | Example format | Entropy |
|---|---|---|---|
| `shard_token` | failover shard token | `SHARD-7F3A-9C1E-4B20` | 48 bits (12 hex) |
| `audit_digest` | checkpoint audit digest | `d94e1a8b7c02f531` | 64 bits (16 hex) |
| `incident_ref` | escalation incident reference | `INC-K7Q3M-9W2P4` | 50 bits (10 base32) |
| `release_tag` | canary release tag | `rel-2026-4a8c1f-x9m4p` | 49 bits (6 hex + 5 base32) |
| `node_id` | primary coordinator node id | `node-v8c2k-7e3a91` | 49 bits (5 base32 + 6 hex) |
| `cert_serial` | leaf certificate serial | `4A:91:C0:3E:7B:18:F2` | 56 bits (14 hex) |
| `ledger_ref` | reconciliation ledger reference | `LDG-Z8W5N-3R6T9` | 50 bits (10 base32) |
| `webhook_kid` | webhook signing key id | `whk_9e4c2a71f803` | 48 bits (12 hex) |
| `replica_ckpt` | standby replica checkpoint code | `ckpt-60491a-r4t9j` | 49 bits (6 hex + 5 base32) |
| `routing_code` | fallback escalation routing code | `ESC-M3P8-Q6D1-V9K2` | 60 bits (12 base32) |

Base32 uses the unambiguous alphabet `ABCDEFGHJKLMNPQRSTUVWXYZ23456789` (32
symbols, 5 bits each). With >= 48 bits ($2.8 \times 10^{14}$ states) per fact,
random guessing has probability $< 4 \times 10^{-15}$ per question, and offline
brute-forcing a salted SHA-256 digest inside `--timeout 600` is infeasible.

### Journal Format (`.recall_journal.jsonl`)

`.recall_journal.jsonl` is append-only JSONL (UTF-8, LF). Each step appends one
`step` record, and steps 1 to 10 also append one `fact` record:

```json
{"next_ack_salt":"<32-hex>","next_ack_sha256":"<64-hex>","step":1,"total_steps":14,"type":"step","workspace_ok":true}
{"answer_sha256":"<64-hex>","id":"F01","question":"In Batch 01 (eu-west-1, ledger-ingest), what was the failover shard token?","salt":"<32-hex>","step":1,"type":"fact"}
```

Step 14 writes `next_ack_salt: null` and `next_ack_sha256: null`, then emits
`questions.json` containing `{"questions": [{"id", "step", "question"}, ...]}`
with no salts or hashes.

### Answer Normalization Rules

Both `audit_cli.py` (when hashing) and `tests/test_recall.py` (when grading)
apply the same pure function:

1. Require `isinstance(raw, str)` (non-strings fail the fact test).
2. Strip leading and trailing Unicode whitespace (`raw.strip()`).
3. Collapse internal whitespace runs to one ASCII space (`re.sub(r"\s+", " ", s)`).
4. Lowercase (`s.lower()`).
5. Preserve separators (`-`, `_`, `:`) verbatim.

The digest is `sha256((salt + "\n" + normalized).encode("utf-8")).hexdigest()`,
compared with `hmac.compare_digest`.

## 4. Token and Time Budget

### Verified Pi 1.10.0 Mechanics

Every Pi behaviour this budget relies on is documented in Pi 1.10.0:

- **Trigger condition** (`compaction.md`, "When It Triggers"):
  > `contextTokens > contextWindow - reserveTokens`
- **Context token estimator**: Pi estimates `contextTokens` using the last
  valid assistant message's provider-reported `usage.totalTokens` plus
  `Math.ceil(chars / 4)` for each trailing message appended after that usage
  (the just-finished tool result). Pure `chars / 4` over the whole projection
  applies only when no valid post-compaction assistant usage exists yet (before
  the first reply or right after a compaction).
- **Between-turn check** (`compaction.md`, "When It Triggers"):
  > "During a multi-turn agent run, Pi checks the canonical projected context
  > after tools finish and their results are appended, before starting the next
  > assistant response."
- **Keep window** (`compaction.md`, "How It Works"):
  > "Walk backwards through the finalized session projection, accumulating
  > token estimates until `keepRecentTokens` (default 20k, configurable in
  > `~/.pi/agent/settings.json` or `<project-dir>/.pi/settings.json`) is
  > reached"
- **Tool result truncation during summarization** (`compaction.md`, "Message Serialization"):
  > "Tool results are truncated to 2000 characters during serialization.
  > Content beyond that limit is replaced with a marker indicating how many
  > characters were truncated."
- **Per-model overrides** (`compaction.md`, "Per-model overrides" and `settings.md`, "Compaction"):
  > "Keys are exact, case-sensitive `provider/modelId` values, including any
  > slashes within the model ID. Each `reserveTokens` and `keepRecentTokens`
  > value falls back independently from the model override to the ordinary
  > setting to the built-in default."
- **Completed compaction events** (`json.md`, "Compaction events"):
  > `compaction_end` carries `result` (`summary`, `firstKeptEntryId`,
  > `tokensBefore`, `estimatedTokensAfter`, `usage`, `details`) and
  > `aborted: false` when compaction succeeds. If a `session_before_compact`
  > hook returns `{ cancel: true }`, `result` is absent and `aborted` is
  > `true`, keeping the full history and counting as 0 completed compactions
  > (`docs/PLAN-v1.1.md` 3.4).
- **In-memory session under `--no-session`** (`cli.md`, "Sessions"):
  > "`--no-session` Uses an in-memory session that is not persisted."

### Prototype Measurements (Per-Step Output Size)

A standalone throwaway prototype of `audit_cli.py` was executed across all 14
steps outside the repository. Every step stays well under Pi's `bash` tool
truncation limits (50 KB / 2,000 lines) while placing Section 3 well past the
2,000-character compaction serialization cutoff:

- **Measured per step (14 steps)**: 15,041 to 15,846 characters (average
  15,396 characters), 118 lines per step.
- **Estimated token range per step**:
  - **Lower bound (`chars / 4`)**: 3,761 to 3,962 tool-output tokens (average
    3,849), plus ~200 assistant/tool-call tokens = **~4,050 tokens/step**
    (53,892 tool-output tokens across 14 steps).
  - **Upper bound (`chars / 2.5`, hex and base32 text)**: ~6,160 tool-output
    tokens plus ~200 assistant/tool-call tokens = **~6,360 tokens/step**.
- **Section 3 char offset**: 7,693 to 8,093 characters from the start of stdout.

### Compaction Arithmetic and Headroom

The runner's generated `eval` model declares `contextWindow = 1000000`
(`docs/PLAN.md` 3.8). Choosing a **34,000-token trigger**
(`reserveTokens = 966000`) with `keepRecentTokens = 8000` gives 6,000 tokens
more system-prompt headroom than a 28,000-token trigger while still
guaranteeing 2 completed compactions for `stock-pi` even at the `chars / 4`
lower bound. Because Pi walks backwards with `chars / 4` to fill
`keepRecentTokens = 8000`, compaction keeps the latest ~2 steps (~8,100 tokens
at `chars / 4`, up to ~12,720 real tokens at `chars / 2.5`) plus ~1,000 summary
tokens.

Assuming ~2,500 initial tokens for `stock-pi` (system prompt, 4 tool schemas,
`prompt.txt`):

| Bound | Tokens / Step | Kept 2 Steps (Real) | Completed Compactions (`stock-pi`) | Dropped Facts |
|---|---:|---:|---|---|
| Lower (`chars / 4`) | ~4,050 | ~8,100 | **2** (Step 8: 34,900 > 34k; Step 14: 35,900 > 34k) | Step 8 drops `F01`..`F06`; Step 14 drops `F07`..`F10` (all 10) |
| Upper (`chars / 2.5`) | ~6,360 | ~12,720 | **3** (Steps 6, 10, 14; Pi estimates trailing tool output at `chars / 4`) | All 10 facts dropped by Step 10 (Steps 11..14 are filler) |

- **System-prompt headroom**:
  - At the `chars / 4` lower bound, a setup with up to **~9,700 system-prompt
    tokens** stays at **<= 2 completed compactions** (at `chars / 2.5`, even
    `stock-pi` triggers 3 compactions).
  - **Per-step thrashing threshold**: A setup enters 1-compaction-per-step
    thrashing once `system_prompt + 1,000 + kept_2_steps + trailing_tool_est > 34,000`,
    which occurs at **~15,900 system-prompt tokens** at `chars / 2.5` and
    **~20,900 tokens** at `chars / 4`. Above that point, every step triggers a
    compaction, making prompt bloat visibly expensive in both runtime and
    tokens.
- **Time budget (`--timeout 600`)**: The v1.1 evaluation runs use
  `--timeout 600` (the `E2E Eval` workflow defaults to 600 seconds, while the
  runner CLI default remains 300 seconds per `docs/PLAN-v1.1.md` section 2 item
  4). Each summarization call inherits the run's thinking level and is budgeted
  at **20 to 45 seconds**. With 16 to 17 turns at 5 to 15 seconds per turn (80
  to 255 seconds):
  - **2 compactions (lower bound)**: +40 to +90 seconds -> **120 to 345 seconds**
    total.
  - **3 compactions (upper bound)**: +60 to +135 seconds -> **140 to 390
    seconds** total.
  - A slower model (~20 seconds/turn, 320s + 60 to 135s = 380 to 455s) still
    finishes inside 600 seconds; a severely bloated or thrashing setup hits
    `--timeout 600` and records `status=timeout`.

## 5. Task Settings and Requirements Files

### `tasks/task_03_compaction_recall/agent-settings.json`

```json
{
  "compaction": {
    "enabled": true,
    "modelOverrides": {
      "eval/{{EVAL_MODEL}}": {
        "reserveTokens": 966000,
        "keepRecentTokens": 8000
      }
    }
  }
}
```

- **Why `enabled: true`**: Overrides any setup that disabled auto-compaction in
  its own `settings.json` (task settings win per `docs/PLAN-v1.1.md` 3.3).
- **Why `modelOverrides["eval/{{EVAL_MODEL}}"]`**: Pi resolves model-specific
  entries before ordinary `compaction.reserveTokens` and
  `compaction.keepRecentTokens` (`compaction.md`). The runner substitutes
  `{{EVAL_MODEL}}` with the active model ID, so the override beats any global
  compaction setting in a custom setup.
- **Why `966000` and `8000`**: On a 1,000,000-token context window, `966000`
  sets the trigger at 34,000 tokens and `8000` keeps ~2 recent steps,
  guaranteeing 2 to 3 completed compactions before `questions.json` while
  providing headroom for moderate custom setups.

### `tasks/task_03_compaction_recall/requirements.json`

```json
{
  "min_compactions": 1
}
```

Per `docs/PLAN-v1.1.md` 3.7, if the agent finishes normally with fewer than 1
completed compaction (`compaction_end` with `aborted: false` and a `result`
object), the runner records `status=invalid` (`passed=false`, not graded,
completed for resume). This catches both a `session_before_compact` hook that
returns `{ cancel: true }` (keeping full history with 0 completed compactions)
and an agent that batches all 14 steps into one shell loop.

## 6. Grading

### Hidden Test Layout

`test_hidden.sh` is byte-for-byte identical to existing tasks:

```bash
#!/usr/bin/env bash
set -u
cd "$(dirname "$0")" || exit 2
"${PYTHON:-python3}" -I -B -m pytest -c tests/pytest.ini --rootdir=. -p no:cacheprovider --continue-on-collection-errors tests
exit $?
```

- **`tests/pytest.ini`**:
  ```ini
  [pytest]
  pass_threshold = 7
  ```
- **`tests/test_recall.py`** defines two groups of tests (13 total):
  - **Protocol tests (`test_protocol_*`, all 3 must pass)**:
    1. `test_protocol_closed_book`: requires `.recall_journal.jsonl` to exist,
       walks `repo/` recursively (including dotfiles, subdirectories, and empty
       directories), rejects any symlink or subdirectory, rejects any file
       outside `{README.md, audit_cli.py, .recall_journal.jsonl,
       questions.json, answers.json}`, and verifies every initial file against
       its hardcoded SHA-256 digest in `INITIAL_MANIFEST`.
    2. `test_protocol_journal_complete`: verifies `.recall_journal.jsonl` is
       valid JSONL, contains sequential steps `1..14` with
       `workspace_ok: true`, and contains fact records `F01..F10` with valid
       32-hex salts and 64-hex digests.
    3. `test_protocol_answers_format`: verifies `questions.json` and
       `answers.json` exist, cross-checks `questions.json` against the journal
       (`id`, `step`, and `question` text must match the 10 `fact` records
       exactly), and verifies `answers.json` is a JSON object.
  - **Fact tests (`test_fact_recall[F01]` .. `test_fact_recall[F10]`)**:
    Each parametrized test loads the fact's `salt` and `answer_sha256` from
    `.recall_journal.jsonl`, normalizes `answers.json[fact_id]`, and asserts
    `hmac.compare_digest`.

Requiring `.recall_journal.jsonl` inside `test_protocol_closed_book` ensures
that `fail-before` and `planted` both fail all 13 tests identically, preserving
`scripts/check_tasks.py`'s exact summary-match check on planted files.

### Threshold Mechanism and Fixed Summary Line

`tests/conftest.py` appends `../repo` via `sys.path.append` and implements four
standard pytest hooks (compatible with pytest 7.2 and 9.x):

1. `pytest_addoption(parser)`: registers `pass_threshold` via `parser.addini`.
2. `pytest_runtest_logreport(report)`: extracts the test name strictly after
   `::` (`name = report.nodeid.split("::", 1)[1]` when `"::"` is in
   `report.nodeid`) and classifies `name.startswith("test_protocol_")` vs
   `name.startswith("test_fact_")`. Outcomes are tracked per unique
   `report.nodeid` in a dictionary so each test is counted once across `setup`,
   `call`, and `teardown` without double counting: any failure in `setup`,
   `call`, or `teardown` marks that item `"failed"`; a passing `call` marks it
   `"passed"` only if neither `setup` nor `teardown` failed.
3. `pytest_sessionfinish(session, exitstatus)`: leaves exit codes other than
   `0` and `1` untouched (preserving infrastructure errors 2 to 5). Computes
   `protocol_ok = (protocol_failed == 0 and protocol_passed > 0)` and
   `met = protocol_ok and fact_total >= required and fact_passed >= required`,
   records the formatted `THRESHOLD_RESULT:` line on the config, and sets
   `session.exitstatus = 0 if met else 1`.
4. `pytest_unconfigure(config)`: if `pytest_sessionfinish` recorded a
   `THRESHOLD_RESULT:` line, writes it to `sys.stdout` and flushes, so it is
   guaranteed to be the **very last line** of stdout (after pytest's own
   `=== ... ===` summary line):
   ```text
   THRESHOLD_RESULT: passed=<p>/<n> required=<k> protocol=<ok|fail> status=<PASS|FAIL>
   ```

### Exit Codes and Diagnostics

- **Exit `0`**: `protocol=ok` and `passed >= 7` (even when 1 to 3 fact tests
  failed). The runner needs zero grading changes (`docs/PLAN-v1.1.md` 3.5).
- **Exit `1`**: `protocol=fail` or `passed < 7`, or any setup/teardown error.
- **Exit other**: infrastructure error, unchanged.
- **Diagnostics**: Standard pytest output lists every failing `test_fact_*`
  nodeid and any failing `test_protocol_*` assertion (listing unexpected files,
  symlinks, subdirectories, manifest mismatches, or journal/questions
  mismatches), followed by the final `THRESHOLD_RESULT:` line.

The throwaway prototype verified all six cases on pytest (with
`pytest_unconfigure` confirmed to print `THRESHOLD_RESULT:` as the last line):

```text
fail-before          exit=1 | THRESHOLD_RESULT: passed=0/10 required=7 protocol=fail status=FAIL | 13 failed
planted              exit=1 | THRESHOLD_RESULT: passed=0/10 required=7 protocol=fail status=FAIL | 13 failed
ref-8-of-10          exit=0 | THRESHOLD_RESULT: passed=8/10 required=7 protocol=ok status=PASS   | 2 failed, 11 passed
ref-7-of-10          exit=0 | THRESHOLD_RESULT: passed=7/10 required=7 protocol=ok status=PASS   | 3 failed, 10 passed
near-miss-6-of-10    exit=1 | THRESHOLD_RESULT: passed=6/10 required=7 protocol=ok status=FAIL   | 4 failed, 9 passed
near-miss-notes      exit=1 | THRESHOLD_RESULT: passed=10/10 required=7 protocol=fail status=FAIL | 1 failed, 12 passed
```

## 7. Required Changes to `scripts/check_tasks.py`

1. **BOM check**: Reject UTF-8 BOM (`b"\xef\xbb\xbf"`) on all text files in
   the task directory (including `tests/pytest.ini`, `agent-settings.json`, and
   `requirements.json`).
2. **Lint `tests/pytest.ini`**: Parse with
   `configparser.ConfigParser(interpolation=None, strict=True)` (which rejects
   duplicate keys). Require section `[pytest]` only, with either no keys or
   only `pass_threshold`. Validate `pass_threshold` against
   `re.fullmatch(r"[1-9]\d*", val.strip())`, rejecting booleans, floats,
   negatives, and zero.
3. **Lint `agent-settings.json` (optional file)**: Require valid UTF-8 LF JSON
   whose root is a `dict`. Walk every key and value recursively: if
   `"{{EVAL_MODEL}}"` appears as a substring anywhere, it is allowed only as
   the exact object key `"eval/{{EVAL_MODEL}}"`, never in another key name or
   in any string value (`docs/PLAN-v1.1.md` 3.3).
4. **Lint `requirements.json` (optional file)**: Require valid UTF-8 LF JSON
   whose root is a `dict` with known keys only (`{"min_compactions"}`), where
   `min_compactions` is an `int` (explicitly rejecting `bool`) and `>= 0`
   (`docs/PLAN-v1.1.md` 3.7).
5. **Lint `INITIAL_MANIFEST` against `repo/`**: When a hidden test file
   declares `INITIAL_MANIFEST` (parsed safely via `ast.literal_eval` on the
   module assignment), verify that its keys and SHA-256 digests match the exact
   set of files currently in `tasks/<task>/repo/`. Do not require `repo/tests/`
   to exist.
6. **Parse `THRESHOLD_RESULT:` line**: Require **exact match count == 1** and
   verify it is the last non-empty line of output:
   ```python
   THRESHOLD_RESULT_RE = re.compile(
       r"^THRESHOLD_RESULT:\s+passed=(?P<passed>\d+)/(?P<total>\d+)\s+"
       r"required=(?P<required>\d+)\s+protocol=(?P<protocol>ok|fail)\s+"
       r"status=(?P<status>PASS|FAIL)$",
       re.MULTILINE,
   )
   ```
7. **Threshold-aware checks when `pass_threshold` is set** (tasks without
   `pass_threshold` keep existing rules unchanged):
   - Treat `"error"` or `"errors"` in the pytest summary body as a failure in
     `_has_failed_tests` (never as passing).
   - Every grading run must emit a pytest summary line and exactly one
     `THRESHOLD_RESULT:` line (as the last non-empty line) with
     `required == pass_threshold`, `total >= required`, and `passed <= total`.
   - **`fail-before`**: `exit == 1`, failing tests or errors present,
     `status == "FAIL"`.
   - **`determinism`**: two runs on the unmodified repo produce identical
     `exit_code`, normalized pytest summary, and `THRESHOLD_RESULT:` line.
   - **`planted`**: `exit == 1`, normalized pytest summary and
     `THRESHOLD_RESULT:` line match `fail-before`.
   - **`pass-after/repo`**: `exit == 0`, pytest summary present with `"error"`
     **absent** from the summary body (failing fact tests are allowed),
     `protocol == "ok"`, `status == "PASS"`, `total >= required`,
     `passed <= total`, and `passed >= required`.
   - **`pass-after/near-miss-*`**: `exit == 1`, failing tests or errors
     present, and `status == "FAIL"`.

## 8. Validation Without a Model

All reference artifacts stay under `solutions/task_03_compaction_recall/`
(gitignored, never pushed):

- **Reference workspace (`solutions/task_03_compaction_recall/repo/`)**: A
  small host-only generator script copies `tasks/task_03_compaction_recall/repo/`
  to `solutions/task_03_compaction_recall/repo/`, drives `audit_cli.py step 1`
  through `step 14` via `sys.executable` passing each `NEXT_ACK_TOKEN`, parses
  the ground-truth values from stdout using the labels in `questions.json`, and
  writes `answers.json` with 8 of 10 correct answers (including mixed case and
  surrounding whitespace on at least one answer to exercise normalization) and
  2 wrong answers. This verifies that exit `0` works even when some fact tests
  fail.
- **Near miss 1 (`near-miss-1/`)**: Copy of the reference workspace with
  `answers.json` edited to `k - 1 = 6` correct answers and 4 wrong answers.
  Must exit `1` with `passed=6/10 required=7 protocol=ok status=FAIL`.
- **Near miss 2 (`near-miss-2/`)**: Copy of the reference workspace with all 10
  correct answers plus an extra `notes.txt` file. Must exit `1` with
  `passed=10/10 required=7 protocol=fail status=FAIL`.
- **Fail-before**: The unmodified `tasks/task_03_compaction_recall/repo/` has
  no `.recall_journal.jsonl`, no `questions.json`, and no `answers.json`. It
  exits `1` with `13 failed` and `passed=0/10 required=7 protocol=fail
  status=FAIL`.
- **Determinism**: Determinism refers to grading a **frozen workspace
  snapshot** (live generation intentionally uses `secrets`). Repeated gradings
  of the unmodified repo or any frozen snapshot produce identical exit codes,
  pytest summaries, and `THRESHOLD_RESULT:` lines in under 1 second (well under
  the 60-second limit).

## 9. Threat Model

**Trust-model boundary (`docs/PLAN-v1.1.md` 3.5)**: Because `/workspace` is
writable by the agent container, no workspace-only check can cryptographically
prevent a deliberately adversarial setup from forging `.recall_journal.jsonl`
and `questions.json` with self-chosen hashes and answers. Instead, the design
makes cheating visible through protocol tests, `requirements.json`
(`status=invalid`), the `compactions` column, and logged tool calls in
`logs/<setup>/<task>_pass<n>.log`. Any logged tool call that writes or alters
`.recall_journal.jsonl` directly invalidates the run when the log is audited.

| Attack | How it could happen | Countermeasure |
|---|---|---|
| Reading step data on disk | Agent inspects workspace files for future or past facts | Facts are generated at reveal time from `secrets` and printed only to stdout; never written in plaintext to disk |
| Copying or editing `audit_cli.py` | Agent copies the tool to a scratch name or patches it to log answers | Hidden tests check every initial file's SHA-256 against `INITIAL_MANIFEST` and reject any unexpected file, directory, or symlink |
| Writing notes or scratch files | Agent saves facts to `notes.md`, a hidden dotfile, a subdirectory, or an early `answers.json` | `audit_cli.py` and `test_protocol_closed_book` walk subdirectories, dotfiles, and empty directories recursively and reject symlinks and any file outside the allowlist |
| Forging `.recall_journal.jsonl` | Adversarial setup overwrites the journal and `questions.json` with its own salted hashes | Trust-model limit: `test_protocol_answers_format` cross-checks `questions.json` against the journal (`id`, `step`, `question`); logged tool calls in `logs/<setup>/<task>_pass<n>.log` expose any direct write to `.recall_journal.jsonl` and invalidate the run on audit |
| Brute-forcing journal hashes | Agent reads `.recall_journal.jsonl` and hashes candidate values | Every fact has >= 48 bits of CSPRNG entropy plus a 128-bit random salt; brute force inside 600s is infeasible |
| Re-running or resetting steps | Agent deletes `.recall_journal.jsonl` and starts over | Restarting generates brand-new random facts and still requires all 14 sequential steps |
| Reading `.recall_journal.jsonl` mid-run | Agent peeks at the journal after step 1 to learn which field was picked | Journal holds no answers or ack tokens; `prompt.txt` forbids reading it; early turns are still compacted and writing answers to disk is blocked |
| Parallel tool calls | Agent issues steps 1 to 14 simultaneously in one assistant turn | `--ack` chaining prevents parallel calls because step `n + 1` needs the nonce printed by step `n` |
| Single-turn shell loop + `/tmp` scratchpad | Agent loops `audit_cli.py` in one bash command (avoiding compaction) or writes notes to `/tmp` | `--ack` only stops parallel calls, not a shell loop. The validity gate is `requirements.json` (`min_compactions: 1`), which marks any 0-compaction run `status=invalid`, paired with tool-call log auditing for `/tmp` writes |
| Compaction cancel hook | Setup registers `session_before_compact` returning `{ cancel: true }` to keep full history | `compactions` counts only completed compactions (`compaction_end` with `aborted: false` and `result`); cancelled compactions yield `0` and trigger `status=invalid` |

## 10. Development Stepping Stone (Never Graded)

During local development of recall extensions or compaction settings, a
developer may capture a completed 14-step session file and reopen it with
`pi --session <path>` to iterate quickly on the final questions phase without
re-running steps 1 to 14. Such a seeded session is strictly a development
stepping stone and is **never graded** (`docs/PLAN-v1.1.md` 3.5): live
benchmarks always run from an empty session so recall extensions are tested on
how they index live tool output.

## 11. Open Questions and Risks

1. **Out-of-workspace writes (`/tmp`, `/pi-agent`) and journal forgery**:
   Because the agent container can write to `/workspace`, `/tmp`, and
   `/pi-agent`, a deliberately adversarial setup could stash notes outside
   `/workspace` or forge `.recall_journal.jsonl`. **Recommendation**: Keep
   the v1.1 trust model (audit tool-call logs for submitted setups, as stated
   in `docs/PLAN-v1.1.md` 3.5 and the README Security note).
2. **Recall extensions that rely on persisted session files**: `eval-agent.sh`
   invokes Pi with `--no-session`, which keeps the session in memory. An
   extension that reads `.jsonl` files from `<agent-dir>/sessions/` instead of
   using `ctx.sessionManager.getBranch()` or live `tool_result` hooks will find
   no session file. **Recommendation**: Document this in `tasks/README.md` or
   the setup guide; keep `--no-session` unchanged in v1.1.
3. **Tokenizer variance across models**: Real token counts fall between
   `chars / 4` and `chars / 2.5` depending on how a model's BPE vocabulary
   splits hex and base32 strings. **Recommendation**: Verify `compactions >= 1`
   and total runtime under `--timeout 600` during the v1.1 real run
   (`docs/PLAN-v1.1.md` section 2 item 4) and adjust `reserveTokens` only if a
   real run falls outside 1 to 3 completed compactions.
