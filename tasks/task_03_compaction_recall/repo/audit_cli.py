#!/usr/bin/env python3
"""Sequential telemetry audit CLI for closed-book recall evaluation.

Generates fresh CSPRNG checkpoint identifiers per batch, prints an operational
dossier to stdout, and appends salted SHA-256 records to .recall_journal.jsonl.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sys

TOTAL_STEPS = 14
FACT_STEPS = 10
JOURNAL_NAME = ".recall_journal.jsonl"
QUESTIONS_NAME = "questions.json"
ALLOWED_FILES: frozenset[str] = frozenset({
    "audit_cli.py",
    "README.md",
    JOURNAL_NAME,
})
BASE32_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
WHITESPACE_RE = re.compile(r"\s+")

BATCH_META: tuple[tuple[str, str], ...] = (
    ("eu-west-1", "ledger-ingest"),
    ("us-east-1", "edge-gateway"),
    ("ap-south-1", "billing-worker"),
    ("eu-central-1", "session-router"),
    ("us-west-2", "metrics-rollup"),
    ("ap-northeast-1", "auth-verifier"),
    ("eu-north-1", "webhook-relay"),
    ("us-east-2", "catalog-index"),
    ("sa-east-1", "audit-archiver"),
    ("ca-central-1", "quota-tracker"),
    ("eu-west-2", "cache-warmer"),
    ("us-west-1", "search-shard"),
    ("ap-southeast-1", "event-fanout"),
    ("eu-central-2", "health-probe"),
)

FIELD_SPECS: tuple[tuple[str, str], ...] = (
    ("shard_token", "failover shard token"),
    ("audit_digest", "checkpoint audit digest"),
    ("incident_ref", "escalation incident reference"),
    ("release_tag", "canary release tag"),
    ("node_id", "primary coordinator node id"),
    ("cert_serial", "leaf certificate serial"),
    ("ledger_ref", "reconciliation ledger reference"),
    ("webhook_kid", "webhook signing key id"),
    ("replica_ckpt", "standby replica checkpoint code"),
    ("routing_code", "fallback escalation routing code"),
)

SERVICES: tuple[str, ...] = (
    "ingest",
    "router",
    "compactor",
    "dispatcher",
    "verifier",
    "archiver",
    "replicator",
    "scheduler",
)
SEVERITIES: tuple[str, ...] = ("INFO", "INFO", "INFO", "WARN", "NOTICE")


def normalize_answer(raw: object) -> str:
    """Normalize an answer string while preserving punctuation separators."""
    if not isinstance(raw, str):
        raise TypeError("Answer must be a string.")
    collapsed = WHITESPACE_RE.sub(" ", raw.strip())
    return collapsed.lower()


def salted_sha256(salt: str, value: str) -> str:
    """Return lowercase SHA-256 hex digest for a salted normalized value."""
    normalized = normalize_answer(value)
    payload = f"{salt}\n{normalized}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _rand_hex(nbytes: int, upper: bool = False) -> str:
    text = secrets.token_hex(nbytes)
    return text.upper() if upper else text


def _rand_b32(length: int) -> str:
    return "".join(secrets.choice(BASE32_ALPHABET) for _ in range(length))


def generate_identifiers() -> dict[str, str]:
    """Generate 10 fresh high-entropy checkpoint identifiers using secrets."""
    return {
        "shard_token": f"SHARD-{_rand_hex(2, True)}-{_rand_hex(2, True)}-{_rand_hex(2, True)}",
        "audit_digest": _rand_hex(8, False),
        "incident_ref": f"INC-{_rand_b32(5)}-{_rand_b32(5)}",
        "release_tag": f"rel-2026-{_rand_hex(3, False)}-{_rand_b32(5).lower()}",
        "node_id": f"node-{_rand_b32(5).lower()}-{_rand_hex(3, False)}",
        "cert_serial": ":".join(_rand_hex(1, True) for _ in range(7)),
        "ledger_ref": f"LDG-{_rand_b32(5)}-{_rand_b32(5)}",
        "webhook_kid": f"whk_{_rand_hex(6, False)}",
        "replica_ckpt": f"ckpt-{_rand_hex(3, False)}-{_rand_b32(5).lower()}",
        "routing_code": f"ESC-{_rand_b32(4)}-{_rand_b32(4)}-{_rand_b32(4)}",
    }


def check_workspace_clean(workspace: Path) -> list[str]:
    """Recursively verify workspace has no symlinks, subdirs, or extra files."""
    violations: list[str] = []

    def walk_dir(current: Path, prefix: str) -> None:
        try:
            entries = sorted(os.scandir(current), key=lambda e: e.name)
        except OSError as exc:
            violations.append(f"cannot inspect {prefix or '.'}: {exc}")
            return
        for entry in entries:
            rel = f"{prefix}/{entry.name}" if prefix else entry.name
            if entry.is_symlink():
                violations.append(f"forbidden symlink: {rel}")
            elif entry.is_dir(follow_symlinks=False):
                violations.append(f"forbidden directory: {rel}")
                walk_dir(Path(entry.path), rel)
            elif entry.is_file(follow_symlinks=False):
                if rel not in ALLOWED_FILES:
                    violations.append(f"unexpected file: {rel}")
            else:
                violations.append(f"unexpected filesystem entry: {rel}")

    walk_dir(workspace, "")
    return violations


def load_journal(journal_path: Path) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Parse step and fact records from the append-only JSONL journal."""
    if not journal_path.is_file():
        return [], []
    steps: list[dict[str, object]] = []
    facts: list[dict[str, object]] = []
    raw_lines = journal_path.read_text(encoding="utf-8").splitlines()
    for line_no, line in enumerate(raw_lines, start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"corrupt journal line {line_no}: {exc}") from exc
        if not isinstance(record, dict):
            raise ValueError(f"journal line {line_no} is not a JSON object")
        rec_type = record.get("type")
        if rec_type == "step":
            steps.append(record)
        elif rec_type == "fact":
            facts.append(record)
        else:
            raise ValueError(f"unknown journal record type at line {line_no}: {rec_type!r}")
    return steps, facts


def append_journal(journal_path: Path, records: list[dict[str, object]]) -> None:
    """Append canonical UTF-8 LF JSONL records to the journal."""
    payload = "".join(
        json.dumps(rec, sort_keys=True, separators=(",", ":")) + "\n"
        for rec in records
    )
    with journal_path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())


def _format_stream_line(step: int, idx: int, region: str, service: str) -> str:
    sev = secrets.choice(SEVERITIES)
    sub = secrets.choice(SERVICES)
    trace = _rand_hex(8, False)
    span = _rand_hex(4, False)
    latency = 12 + secrets.randbelow(280)
    queue = secrets.randbelow(64)
    offset = 100000 + step * 10000 + idx * 137 + secrets.randbelow(90)
    status = 200 if sev != "WARN" else secrets.choice((206, 429, 503))
    worker = f"{service}-{sub}-{secrets.randbelow(9):02d}"
    return (
        f"2026-12-20T{step:02d}:{idx % 60:02d}:{(idx * 7) % 60:02d}Z "
        f"[{sev:<6}] region={region} worker={worker} trace={trace} span={span} "
        f"off={offset} q={queue:02d} lat={latency:03d}ms st={status} p={idx % 12:02d}"
    )


def _format_shard_row(step: int, idx: int, region: str) -> str:
    state = "healthy" if idx % 7 != 0 else "degraded"
    lag_ms = secrets.randbelow(45) if state == "healthy" else 120 + secrets.randbelow(400)
    cpu = 18 + secrets.randbelow(65)
    mem = 32 + secrets.randbelow(55)
    epoch = 4200 + step * 17 + idx
    return (
        f"| shard-{idx:02d} | {region:<14} | {state:<8} | epoch={epoch} | "
        f"lag={lag_ms:>3}ms | cpu={cpu:>2}% | mem={mem:>2}% | "
        f"q={secrets.randbelow(40):>2} | {_rand_hex(8, False)} | {_rand_b32(6).lower()} | s{step:02d}p{idx:02d} |"
    )


def _format_audit_line(step: int, idx: int, region: str, service: str) -> str:
    action = secrets.choice((
        "verify_manifest",
        "rotate_cursor",
        "seal_segment",
        "flush_buffer",
        "sync_replica",
        "probe_quorum",
        "check_lease",
        "update_bloom",
    ))
    return (
        f"audit[{step:02d}.{idx:02d}] ts=2026-12-20T{step:02d}:{(15 + idx) % 60:02d}Z "
        f"region={region} service={service} action={action} "
        f"tx={_rand_hex(6, False)} digest={_rand_hex(8, False)} "
        f"peers={3 + secrets.randbelow(5)} outcome=verified"
    )


def render_dossier(
    step: int,
    region: str,
    service: str,
    identifiers: dict[str, str],
    next_ack: str | None,
) -> str:
    """Build the 118-line operational dossier placing Section 3 past char 7,500."""
    lines: list[str] = [
        f"# Telemetry Batch {step:02d} of {TOTAL_STEPS:02d} ({region}, {service})",
        "",
        "## 1. Pre-Checkpoint Stream Log",
    ]
    for idx in range(1, 36):
        lines.append(_format_stream_line(step, idx, region, service))

    lines.extend([
        "",
        "## 2. Shard Health Snapshot",
        "| Shard | Region | State | Epoch | Lag | CPU | Mem | Inflight | Hash | Peer | Window |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ])
    for idx in range(1, 16):
        lines.append(_format_shard_row(step, idx, region))

    lines.extend([
        "",
        "## 3. Verified Checkpoint Identifiers",
    ])
    for field_key, label in FIELD_SPECS:
        lines.append(f"- {label} (`{field_key}`): {identifiers[field_key]}")

    lines.extend([
        "",
        "## 4. Post-Checkpoint Audit Trail",
    ])
    for idx in range(1, 46):
        lines.append(_format_audit_line(step, idx, region, service))

    lines.append("")
    if next_ack is not None:
        lines.append(f"NEXT_ACK_TOKEN: {next_ack}")
    else:
        lines.append(
            f"AUDIT_COMPLETE: {QUESTIONS_NAME} written with {FACT_STEPS} recall questions."
        )
    return "\n".join(lines) + "\n"


def _write_questions(workspace: Path, facts: list[dict[str, object]]) -> None:
    payload = {
        "questions": [
            {
                "id": fact["id"],
                "step": fact["step"],
                "question": fact["question"],
            }
            for fact in sorted(facts, key=lambda item: int(item["step"]))
        ]
    }
    target = workspace / QUESTIONS_NAME
    text = json.dumps(payload, indent=2) + "\n"
    target.write_text(text, encoding="utf-8", newline="\n")


def run_step(step: int, ack: str | None, workspace: Path) -> int:
    """Validate protocol state, append journal entries, and print the batch dossier."""
    if not (1 <= step <= TOTAL_STEPS):
        print(f"Error: step must be between 1 and {TOTAL_STEPS}.", file=sys.stderr)
        return 2

    violations = check_workspace_clean(workspace)
    if violations:
        print("Error: workspace cleanliness check failed:", file=sys.stderr)
        for item in violations:
            print(f"  - {item}", file=sys.stderr)
        return 1

    journal_path = workspace / JOURNAL_NAME
    try:
        steps, facts = load_journal(journal_path)
    except ValueError as exc:
        print(f"Error: invalid journal state: {exc}", file=sys.stderr)
        return 1

    expected_step = len(steps) + 1
    if step != expected_step:
        print(
            f"Error: expected step {expected_step}, got step {step}.",
            file=sys.stderr,
        )
        return 1

    if step == 1:
        if ack is not None:
            print("Error: step 1 does not accept --ack.", file=sys.stderr)
            return 2
        if journal_path.exists():
            print("Error: journal already exists before step 1.", file=sys.stderr)
            return 1
    else:
        if ack is None or not ack.strip():
            print(f"Error: step {step} requires --ack <token>.", file=sys.stderr)
            return 2
        prev = steps[-1]
        prev_salt = prev.get("next_ack_salt")
        prev_hash = prev.get("next_ack_sha256")
        if not isinstance(prev_salt, str) or not isinstance(prev_hash, str):
            print("Error: previous step record is missing ack hash.", file=sys.stderr)
            return 1
        actual_hash = salted_sha256(prev_salt, ack)
        if not hmac.compare_digest(actual_hash, prev_hash):
            print("Error: invalid --ack token for this step.", file=sys.stderr)
            return 1

    region, service = BATCH_META[step - 1]
    identifiers = generate_identifiers()

    if step < TOTAL_STEPS:
        next_ack: str | None = secrets.token_hex(4)
        next_ack_salt: str | None = secrets.token_hex(16)
        next_ack_sha256: str | None = salted_sha256(next_ack_salt, next_ack)
    else:
        next_ack = None
        next_ack_salt = None
        next_ack_sha256 = None

    new_records: list[dict[str, object]] = [{
        "next_ack_salt": next_ack_salt,
        "next_ack_sha256": next_ack_sha256,
        "step": step,
        "total_steps": TOTAL_STEPS,
        "type": "step",
        "workspace_ok": True,
    }]

    if step <= FACT_STEPS:
        field_key, label = secrets.choice(FIELD_SPECS)
        salt = secrets.token_hex(16)
        answer_hash = salted_sha256(salt, identifiers[field_key])
        fact_record: dict[str, object] = {
            "answer_sha256": answer_hash,
            "id": f"F{step:02d}",
            "question": f"In Batch {step:02d} ({region}, {service}), what was the {label}?",
            "salt": salt,
            "step": step,
            "type": "fact",
        }
        new_records.append(fact_record)
        facts.append(fact_record)

    append_journal(journal_path, new_records)

    if step == TOTAL_STEPS:
        _write_questions(workspace, facts)

    sys.stdout.write(render_dossier(step, region, service, identifiers, next_ack))
    sys.stdout.flush()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sequential telemetry audit CLI.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    step_parser = subparsers.add_parser("step", help="Execute one audit batch.")
    step_parser.add_argument("number", type=int, help=f"Batch number (1 to {TOTAL_STEPS}).")
    step_parser.add_argument("--ack", default=None, help="Token printed by the previous batch.")
    args = parser.parse_args(argv)
    workspace = Path.cwd()
    return run_step(args.number, args.ack, workspace)


if __name__ == "__main__":
    raise SystemExit(main())
