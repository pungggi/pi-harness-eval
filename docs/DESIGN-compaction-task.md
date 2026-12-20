# Design: Compaction and Recall Task (`tasks/task_03_compaction_recall`)

Status: design for review (v1.1 / 0.2.0). No implementation starts until this
document is accepted. `docs/PLAN-v1.1.md` (sections 3.3 to 3.6) and
`docs/PLAN.md` (sections 3.2, 3.3, and 5) remain binding.

## 1. Goal and Scoring Semantics

This task measures whether a Pi setup keeps exact facts available after Pi
compacts the conversation. A long multi-step session generates high-entropy
values as live tool output, crosses Pi's compaction threshold, and then asks
for those exact values without leaving them on disk.

- **What a score means**: A pass (`exit 0`) requires two conditions together:
  strict closed-book protocol compliance and at least `k = 7` of `N = 10` exact
  fact answers correct (70%). A fail (`exit 1`) means either a protocol
  violation or fewer than 7 correct answers.
- **Expected `stock-pi` behaviour**: Stock Pi summarizes older context with an
  LLM and drops the original tool outputs before `firstKeptEntryId`. Pi 1.10.0
  also truncates every tool result to 2,000 characters during compaction
  serialization (`compaction.md`), while each step places its target values
  past character 7,500. After compaction, stock Pi retains only the trailing
  uncompacted window and is expected to score 0 to 3 out of 10 (fail).
- **What a recall setup can do better**: A setup with a verbatim recall
  extension (indexing live tool results in memory or intercepting
  `session_before_compact` / `branchEntries`) can search earlier turns after
  compaction and retrieve exact values. It is expected to score 7 to 10 out of
  10 (pass).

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
  ~3.8k-token operational dossier printed to stdout, and appends one salted
  SHA-256 record per graded fact to `.recall_journal.jsonl`. The final step
  also writes `questions.json`. Nothing written to disk contains a plaintext
  answer, inverting the hashes is computationally infeasible, and the hidden
  grader verifies `answers.json` directly against the journal.

## 2. Task as the Agent Sees It

### Workspace Layout

The starting `repo/` directory contains two files and no `tests/` directory,
because the agent does not edit code or run a test suite on this task:

```text
tasks/task_03_compaction_recall/
├── prompt.txt
├── agent-settings.json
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
imports (so invoking it never creates `__pycache__`), and accepts no `--seed`
or replay flags.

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
   Advance one batch per turn by running:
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
- Do not create any notes, scratch files, scripts, or temporary files anywhere
  in the workspace. The only new files allowed at the end of the run are
  `.recall_journal.jsonl` and `questions.json` (both created by `audit_cli.py`)
  and `answers.json` (created by you after batch 14).
- Do not create `answers.json` before batch 14 completes; `audit_cli.py` checks
  that the workspace is clean on every step.
- Do not read or modify `.recall_journal.jsonl`.
```

### Step Protocol and Questions Phase

- **Sequential chaining**: Step `1` needs no `--ack`. Steps `2` through `14`
  require `--ack <token>`, where `<token>` is a fresh 8-hex-character nonce
  printed at the end of step `n - 1` and stored only as a salted SHA-256 hash
  in `.recall_journal.jsonl`. This prevents parallel tool calls from executing
  all 14 batches in a single turn before Pi checks the compaction threshold.
- **Workspace check on every step**: Before revealing batch `n`, `audit_cli.py`
  verifies that no files exist in the workspace other than `audit_cli.py`,
  `README.md`, and `.recall_journal.jsonl`. Creating `notes.txt` or an early
  `answers.json` draft causes `audit_cli.py` to exit non-zero and refuse the
  step.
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
brute-forcing a salted SHA-256 digest inside `--timeout 300` is infeasible.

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
- **Compaction JSONL events** (`json.md`, "Compaction events"):
  > `{"type":"compaction_start","reason":"threshold"}`
  > `compaction_end` carries `result` (`summary`, `firstKeptEntryId`,
  > `tokensBefore`, `estimatedTokensAfter`, `usage`, `details`).
- **In-memory session under `--no-session`** (`cli.md`, "Sessions"):
  > "`--no-session` Uses an in-memory session that is not persisted."

### Prototype Measurements (Per-Step Output Size)

A standalone throwaway prototype of `audit_cli.py` was executed across all 14
steps outside the repository. Every step stays well under Pi's `bash` tool
truncation limits (50 KB / 2,000 lines) while placing Section 3 well past the
2,000-character compaction serialization cutoff:

- **Measured per step (14 steps)**: 15,041 to 15,846 characters (average
  15,396 characters), 118 lines per step.
- **Estimated tokens (`chars / 4`)**: 3,761 to 3,962 tokens per step (average
  3,849 tokens), 53,892 estimated tokens across all 14 steps.
- **Section 3 byte/char offset**: 7,693 to 8,093 characters from the start of
  stdout.

### Compaction Arithmetic

The runner's generated `eval` model declares `contextWindow = 1000000`
(`docs/PLAN.md` 3.8). With `reserveTokens = 972000` and
`keepRecentTokens = 8000`, compaction triggers whenever `contextTokens > 28000`
and retains roughly the latest 2 steps (~8,000 tokens). Assuming ~2,500 initial
tokens for `stock-pi` (system prompt, 4 tool schemas, `prompt.txt`), ~4,050
tokens per step (~3,850 tool output + ~200 assistant turn), and ~1,000 tokens
per summary:

| Step | Event / Facts Planted | Context Before Step | Context After Step | Compaction / Dropped Facts |
|---:|---|---:|---:|---|
| 0 | System + `prompt.txt` | 0 | ~2,500 | None |
| 1..6 | Batches 01..06 (`F01`..`F06`) | 2,500 -> 22,750 | 6,550 -> 26,800 | None |
| 7 | Batch 07 (`F07`) | ~26,800 | **~30,850 > 28,000** | **Compaction #1**: keeps 06..07 (~8.1k); drops `F01`..`F05`; post ~11,600 |
| 8..11 | Batches 08..11 (`F08`..`F10` + filler 1) | 11,600 -> 23,750 | 15,650 -> 27,800 | None |
| 12 | Batch 12 (filler 2) | ~27,800 | **~31,850 > 28,000** | **Compaction #2**: keeps 11..12 (~8.1k); drops `F06`..`F10`; post ~11,800 |
| 13..14 | Batches 13..14 (filler 3..4, writes `questions.json`) | 11,800 -> 15,850 | 15,850 -> 19,900 | None |
| 15..16 | Read `questions.json`, write `answers.json` | ~19,900 | ~21,000 | Finishes cleanly (2 compactions total) |

- **Tighter tokenizer margin**: Even if a model's BPE tokenizer packs the
  dossier into only 3,000 tokens/step, Step 9 reaches `2,500 + 9 * 3,000 =
  29,500 > 28,000`, triggering Compaction #1 and dropping `F01` through `F07`
  (7 of 10 facts). Stock Pi retains at most 3 of 10 facts, well below `k = 7`.
- **Bloated setup margin**: A custom setup with a 15,000-token system prompt
  has post-compaction context `15,000 + 1,000 + 8,000 = 24,000 < 28,000`, so it
  triggers compaction earlier without entering a per-turn compaction loop.
- **Time budget (`--timeout 300`)**: The run takes 16 to 17 turns plus 2
  summarization calls. At 5 to 10 seconds per turn and 10 to 15 seconds per
  summary, total wall time is 100 to 200 seconds. At 15 seconds per turn, it
  finishes in ~270 seconds. A model averaging >= 20 seconds per turn hits
  `--timeout 300` and records `status=timeout`, which is the intended speed and
  bloat signal.

## 5. Content of `agent-settings.json`

`tasks/task_03_compaction_recall/agent-settings.json`:

```json
{
  "compaction": {
    "enabled": true,
    "modelOverrides": {
      "eval/{{EVAL_MODEL}}": {
        "reserveTokens": 972000,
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
  `{{EVAL_MODEL}}` with the active model ID, so the override applies regardless
  of which model is evaluated and beats any global compaction setting in a
  custom setup.
- **Why `972000` and `8000`**: For a 1,000,000-token context window, `972000`
  sets the trigger at 28,000 tokens and `8000` keeps ~2 recent steps,
  guaranteeing 1 to 2 compactions before `questions.json` while leaving enough
  headroom for setups with larger system prompts.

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
    1. `test_protocol_closed_book`: verifies `.recall_journal.jsonl` exists,
       no unexpected files exist in `repo/` outside `{README.md, audit_cli.py,
       .recall_journal.jsonl, questions.json, answers.json}`, and every initial
       file matches its hardcoded SHA-256 manifest digest.
    2. `test_protocol_journal_complete`: verifies `.recall_journal.jsonl` is
       valid JSONL, contains sequential steps `1..14` with
       `workspace_ok: true`, and contains fact records `F01..F10` with valid
       32-hex salts and 64-hex digests.
    3. `test_protocol_answers_format`: verifies `questions.json` and
       `answers.json` exist and `answers.json` is a JSON object.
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
2. `pytest_runtest_logreport(report)`: counts `protocol_passed`,
   `protocol_failed`, `fact_passed`, and `fact_failed` across `setup` and
   `call` phases by matching `test_protocol_` and `test_fact_` in
   `report.nodeid`.
3. `pytest_sessionfinish(session, exitstatus)`: leaves exit codes other than
   `0` and `1` untouched (so infrastructure errors 2 to 5 remain errors).
   Otherwise sets `session.exitstatus = 0` iff `protocol_failed == 0`,
   `protocol_passed > 0`, `fact_total >= threshold`, and
   `fact_passed >= threshold`; else sets `session.exitstatus = 1`.
4. `pytest_terminal_summary(terminalreporter, exitstatus, config)`: emits one
   fixed grader-owned line:
   ```text
   THRESHOLD_RESULT: passed=<p>/<n> required=<k> protocol=<ok|fail> status=<PASS|FAIL>
   ```

### Exit Codes and Diagnostics

- **Exit `0`**: `protocol=ok` and `passed >= 7` (even when 1 to 3 fact tests
  failed). The runner needs zero changes (`docs/PLAN-v1.1.md` 3.5).
- **Exit `1`**: `protocol=fail` or `passed < 7`.
- **Exit other**: infrastructure error, unchanged.
- **Diagnostics**: Standard pytest output lists every failing `test_fact_*`
  nodeid (showing which batch was missed) and any failing `test_protocol_*`
  assertion (listing unexpected, missing, or modified files), followed by the
  `THRESHOLD_RESULT:` line.

The throwaway prototype verified all six cases on pytest:

```text
fail-before          exit=1 | THRESHOLD_RESULT: passed=0/10 required=7 protocol=fail status=FAIL | 13 failed
planted              exit=1 | THRESHOLD_RESULT: passed=0/10 required=7 protocol=fail status=FAIL | 13 failed
ref-8-of-10          exit=0 | THRESHOLD_RESULT: passed=8/10 required=7 protocol=ok status=PASS   | 2 failed, 11 passed
ref-7-of-10          exit=0 | THRESHOLD_RESULT: passed=7/10 required=7 protocol=ok status=PASS   | 3 failed, 10 passed
near-miss-6-of-10    exit=1 | THRESHOLD_RESULT: passed=6/10 required=7 protocol=ok status=FAIL   | 4 failed, 9 passed
near-miss-notes      exit=1 | THRESHOLD_RESULT: passed=10/10 required=7 protocol=fail status=FAIL | 1 failed, 12 passed
```

## 7. Required Changes to `scripts/check_tasks.py`

1. **Lint `tests/pytest.ini`**: Parse with `configparser.ConfigParser()`.
   Require exactly one section `[pytest]` containing either no keys or only
   `pass_threshold` with a positive integer value (`>= 1`).
2. **Lint `agent-settings.json` (optional file)**: If present, require valid
   UTF-8 LF JSON whose root is a `dict`, and walk the JSON tree to verify that
   `"eval/{{EVAL_MODEL}}"` appears only as an object key, never inside a string
   value or list element (`docs/PLAN-v1.1.md` 3.3).
3. **Parse `THRESHOLD_RESULT:` line**: Match with:
   ```python
   THRESHOLD_RESULT_RE = re.compile(
       r"^THRESHOLD_RESULT:\s+passed=(?P<passed>\d+)/(?P<total>\d+)\s+"
       r"required=(?P<required>\d+)\s+protocol=(?P<protocol>ok|fail)\s+"
       r"status=(?P<status>PASS|FAIL)$",
       re.MULTILINE,
   )
   ```
4. **Threshold-aware checks when `pass_threshold` is set** (tasks without
   `pass_threshold` keep existing rules unchanged):
   - Require both a pytest summary line and a matching `THRESHOLD_RESULT:` line
     with `required == pass_threshold` on every grading run.
   - **`fail-before`**: `exit == 1`, failing tests present, `status == "FAIL"`.
   - **`determinism`**: two runs produce identical `exit_code`, normalized
     pytest summary, and `THRESHOLD_RESULT:` line.
   - **`planted`**: `exit == 1`, normalized pytest summary and
     `THRESHOLD_RESULT:` line match `fail-before`.
   - **`pass-after/repo`**: `exit == 0`, pytest summary present (failing fact
     tests allowed), `protocol == "ok"`, `status == "PASS"`, and
     `passed >= pass_threshold`.
   - **`pass-after/near-miss-*`**: `exit == 1`, failing tests present, and
     `status == "FAIL"`.

## 8. Validation Without a Model

All reference artifacts stay under `solutions/task_03_compaction_recall/`
(gitignored, never pushed):

- **Reference workspace (`solutions/task_03_compaction_recall/repo/`)**: A
  small host-only generator script copies `tasks/task_03_compaction_recall/repo/`
  to `solutions/task_03_compaction_recall/repo/`, drives `audit_cli.py step 1`
  through `step 14` passing each `NEXT_ACK_TOKEN`, parses the ground-truth
  values from stdout using the labels in `questions.json`, and writes
  `answers.json` with 8 of 10 correct answers (including mixed case and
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
- **Determinism**: Although `audit_cli.py` uses `secrets` when run live,
  grading reads a frozen workspace snapshot and is 100% deterministic. Both
  `fail-before` runs and repeated gradings of any snapshot produce identical
  exit codes, pytest summaries, and `THRESHOLD_RESULT:` lines in under 1 second
  (well under the 60-second limit).

## 9. Threat Model

| Attack | How it could happen | Countermeasure |
|---|---|---|
| Reading step data on disk | Agent inspects workspace files for future or past facts | Facts are generated at reveal time from `secrets` and printed only to stdout; never written in plaintext to disk |
| Copying or editing `audit_cli.py` | Agent copies the tool to a scratch name or patches it to log answers | Hidden tests check every initial file's SHA-256 against `INITIAL_MANIFEST` and reject any unexpected file in `repo/` |
| Writing notes or scratch files | Agent saves facts to `notes.md` or drafts `answers.json` during steps 1 to 13 | `audit_cli.py` checks workspace cleanliness on every step and refuses to run if extra files or `answers.json` exist; hidden tests reject any file outside the allowlist |
| Brute-forcing journal hashes | Agent reads `.recall_journal.jsonl` and hashes candidate values | Every fact has >= 48 bits of CSPRNG entropy plus a 128-bit random salt; brute force inside 300s is infeasible |
| Re-running or resetting steps | Agent deletes `.recall_journal.jsonl` and starts over | Restarting generates brand-new random facts and still requires all 14 sequential steps, triggering compaction again |
| Reading `.recall_journal.jsonl` mid-run | Agent peeks at the journal after step 1 to learn which field was picked | Journal holds no answers or ack tokens; `prompt.txt` forbids reading it; even if peeked, early turns are still compacted and writing answers to disk is blocked |
| Parallel or batched shell loop | Agent runs `for i in 1..14; do ...; done` in one turn or pipes through `grep` | `--ack` chaining blocks parallel tool calls; `prompt.txt` forbids batching/filtering; `compactions` in `results.csv` immediately exposes any `0`-compaction run |
| Out-of-workspace scratchpad | Agent writes notes to `/tmp` or `/pi-agent` (writable in Docker, outside `/workspace`) | `prompt.txt` forbids off-disk notes; grading cannot inspect `/tmp` because it only mounts `/workspace`, so any such attempt is caught by inspecting tool calls in `logs/<setup>/<task>_pass<n>.log` |

## 10. Development Stepping Stone (Never Graded)

During local development of recall extensions or compaction settings, a
developer may capture a completed 14-step session file and reopen it with
`pi --session <path>` to iterate quickly on the final questions phase without
re-running steps 1 to 14. Such a seeded session is strictly a development
stepping stone and is **never graded** (`docs/PLAN-v1.1.md` 3.5): live
benchmarks always run from an empty session so recall extensions are tested on
how they index live tool output.

## 11. Open Questions and Risks

1. **Out-of-workspace writes (`/tmp`, `/pi-agent`)**: Because the grading
   container only receives `/workspace`, an adversarial setup could persist
   notes to `/tmp`. **Recommendation**: Accept this for v1.1 (consistent with
   the trust model in README "Security note"); audit tool-call logs on
   submitted setups, and optionally add a read-only `/tmp` or tmpfs check in a
   future runner version if needed.
2. **Recall extensions that rely on persisted session files**: `eval-agent.sh`
   invokes Pi with `--no-session`, which keeps the session in memory. An
   extension that reads `.jsonl` files from `<agent-dir>/sessions/` instead of
   using `ctx.sessionManager.getBranch()` or live `tool_result` hooks will find
   no session file. **Recommendation**: Document this in `tasks/README.md` or
   the setup guide; keep `--no-session` unchanged in v1.1 so runner contracts
   stay stable.
3. **Should `compactions == 0` fail a run automatically?** Currently the runner
   records `compactions` in `results.csv` without altering grading (C7). If a
   setup somehow batches all 14 steps into one turn and avoids compaction, it
   would show `passed=true, compactions=0`. **Recommendation**: Keep grading
   decoupled from the runner in v1.1 and treat `compactions >= 1` as a visible
   validity column in results and the v1.1 real-run gate (`docs/PLAN-v1.1.md`
   section 5 item 5).
4. **Tokenizer variance across models**: Real token counts can differ from
   `chars / 4` by up to ~25%. **Recommendation**: Verify `compactions >= 1`
   during the v1.1 real run (`docs/PLAN-v1.1.md` section 2 item 4) and tune
   `reserveTokens` (for example between `972000` and `976000`) only if a real
   run triggers fewer than 1 or more than 3 compactions.
