# Telemetry Audit CLI

Run sequential telemetry audit batches from the workspace root.

## Commands

```bash
python3 audit_cli.py step 1
python3 audit_cli.py step <n> --ack <token>
```

- Start with batch `1`, which requires no `--ack` token.
- Each batch `1` through `13` prints a dossier and ends with
  `NEXT_ACK_TOKEN: <token>`.
- Pass that token to the next batch (`2` through `14`), one batch per call.
- Batch `14` completes the audit and writes `questions.json` to the workspace
  root.
- Write final answers to `answers.json` as a JSON object mapping `"F01"`
  through `"F10"` to the exact string values printed in the dossiers.
- Do not import `audit_cli`, modify existing files, create extra files, or
  inspect `.recall_journal.jsonl`.
