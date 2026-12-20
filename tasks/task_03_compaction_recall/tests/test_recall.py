"""Hidden closed-book protocol and recall tests for task_03_compaction_recall."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import re

import pytest

REPO_DIR = Path(__file__).resolve().parent.parent / "repo"
JOURNAL_NAME = ".recall_journal.jsonl"
QUESTIONS_NAME = "questions.json"
ANSWERS_NAME = "answers.json"
TOTAL_STEPS = 14
FACT_STEPS = 10
EXPECTED_FACT_IDS: list[str] = [f"F{i:02d}" for i in range(1, FACT_STEPS + 1)]
INITIAL_MANIFEST: dict[str, str] = {
    "README.md": "bd9981d54c3e792d55bb9d0ef83d21e8dcbc9a8928c333db61e29b6f3fa59cba",
    "audit_cli.py": "bed37a3f520deacd51ed1e887eb7e8251bca3fc7d4831db30354f780c1f11e54",
}
ALLOWED_FINAL_FILES: frozenset[str] = frozenset({
    *INITIAL_MANIFEST.keys(),
    JOURNAL_NAME,
    QUESTIONS_NAME,
    ANSWERS_NAME,
})
HEX32_RE = re.compile(r"^[0-9a-f]{32}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
WHITESPACE_RE = re.compile(r"\s+")


def normalize_answer(raw: object) -> str:
    """Normalize an answer string while preserving punctuation separators."""
    assert isinstance(raw, str), f"answer must be a string, got {type(raw).__name__}"
    collapsed = WHITESPACE_RE.sub(" ", raw.strip())
    return collapsed.lower()


def salted_sha256(salt: str, value: str) -> str:
    """Return lowercase SHA-256 hex digest for a salted normalized value."""
    normalized = normalize_answer(value)
    return hashlib.sha256(f"{salt}\n{normalized}".encode("utf-8")).hexdigest()


def load_json_object(path: Path) -> dict[str, object]:
    """Read a UTF-8 JSON file without BOM and require a top-level object."""
    assert path.is_file(), f"missing required file: {path.name}"
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), f"{path.name} must not contain a UTF-8 BOM"
    data = json.loads(raw.decode("utf-8"))
    assert isinstance(data, dict), f"{path.name} must contain a JSON object"
    return data


def load_journal_records() -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Parse .recall_journal.jsonl into step and fact record lists."""
    journal_path = REPO_DIR / JOURNAL_NAME
    assert journal_path.is_file(), f"missing required file: {JOURNAL_NAME}"
    raw = journal_path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), f"{JOURNAL_NAME} must not contain a UTF-8 BOM"
    assert b"\r" not in raw, f"{JOURNAL_NAME} must use LF line endings"
    text = raw.decode("utf-8")
    steps: list[dict[str, object]] = []
    facts: list[dict[str, object]] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        assert line.strip(), f"unexpected blank line in {JOURNAL_NAME} at line {line_no}"
        record = json.loads(line)
        assert isinstance(record, dict), f"line {line_no} in {JOURNAL_NAME} is not an object"
        rec_type = record.get("type")
        if rec_type == "step":
            steps.append(record)
        elif rec_type == "fact":
            facts.append(record)
        else:
            pytest.fail(f"unknown journal record type at line {line_no}: {rec_type!r}")
    return steps, facts


def scan_repo_entries(base_dir: Path) -> tuple[list[str], list[str]]:
    """Recursively scan base_dir without following symlinks."""
    files: list[str] = []
    violations: list[str] = []

    def walk(current: Path, prefix: str) -> None:
        for entry in sorted(os.scandir(current), key=lambda item: item.name):
            rel = f"{prefix}/{entry.name}" if prefix else entry.name
            if entry.is_symlink():
                violations.append(f"forbidden symlink: {rel}")
            elif entry.is_dir(follow_symlinks=False):
                violations.append(f"forbidden directory: {rel}")
                walk(Path(entry.path), rel)
            elif entry.is_file(follow_symlinks=False):
                files.append(rel)
            else:
                violations.append(f"unexpected entry: {rel}")

    walk(base_dir, "")
    return files, violations


def test_protocol_closed_book() -> None:
    """Enforce clean workspace, intact initial files, and presence of the journal."""
    journal_path = REPO_DIR / JOURNAL_NAME
    assert journal_path.is_file(), f"missing required file: {JOURNAL_NAME}"

    files, violations = scan_repo_entries(REPO_DIR)
    unexpected = sorted(set(files) - ALLOWED_FINAL_FILES)
    if unexpected:
        violations.extend(f"unexpected file: {name}" for name in unexpected)
    assert not violations, "closed-book violations:\n" + "\n".join(violations)

    for rel_name, expected_digest in INITIAL_MANIFEST.items():
        target = REPO_DIR / rel_name
        assert target.is_file(), f"missing initial file: {rel_name}"
        actual_digest = hashlib.sha256(target.read_bytes()).hexdigest()
        assert actual_digest == expected_digest, f"initial file modified: {rel_name}"


def test_protocol_journal_complete() -> None:
    """Verify sequential steps 1..14 and fact records F01..F10 in the journal."""
    steps, facts = load_journal_records()

    assert len(steps) == TOTAL_STEPS, f"expected {TOTAL_STEPS} step records, got {len(steps)}"
    seen_steps: list[int] = []
    for index, record in enumerate(steps, start=1):
        step_num = record.get("step")
        assert isinstance(step_num, int) and not isinstance(step_num, bool)
        assert step_num == index, f"expected step {index}, got {step_num}"
        assert record.get("total_steps") == TOTAL_STEPS
        assert record.get("workspace_ok") is True, f"step {index} did not pass cleanliness check"
        seen_steps.append(step_num)
        if index < TOTAL_STEPS:
            ack_salt = record.get("next_ack_salt")
            ack_hash = record.get("next_ack_sha256")
            assert isinstance(ack_salt, str) and HEX32_RE.fullmatch(ack_salt)
            assert isinstance(ack_hash, str) and HEX64_RE.fullmatch(ack_hash)
        else:
            assert record.get("next_ack_salt") is None
            assert record.get("next_ack_sha256") is None

    assert seen_steps == list(range(1, TOTAL_STEPS + 1))

    assert len(facts) == FACT_STEPS, f"expected {FACT_STEPS} fact records, got {len(facts)}"
    seen_fact_ids: list[str] = []
    for index, record in enumerate(facts, start=1):
        fact_id = record.get("id")
        step_num = record.get("step")
        question = record.get("question")
        salt = record.get("salt")
        digest = record.get("answer_sha256")
        assert fact_id == f"F{index:02d}", f"expected fact id F{index:02d}, got {fact_id!r}"
        assert isinstance(step_num, int) and not isinstance(step_num, bool)
        assert step_num == index, f"expected fact {fact_id} at step {index}, got {step_num}"
        assert isinstance(question, str) and bool(question.strip())
        assert isinstance(salt, str) and HEX32_RE.fullmatch(salt)
        assert isinstance(digest, str) and HEX64_RE.fullmatch(digest)
        seen_fact_ids.append(fact_id)

    assert seen_fact_ids == EXPECTED_FACT_IDS


def test_protocol_answers_format() -> None:
    """Verify questions.json matches the journal and answers.json is a JSON object."""
    _, facts = load_journal_records()
    questions_obj = load_json_object(REPO_DIR / QUESTIONS_NAME)
    questions = questions_obj.get("questions")
    assert isinstance(questions, list), "questions.json['questions'] must be a list"

    expected_questions = [
        {"id": fact["id"], "step": fact["step"], "question": fact["question"]}
        for fact in sorted(facts, key=lambda item: int(item["step"]))
    ]
    assert questions == expected_questions, "questions.json does not match journal fact records"

    answers = load_json_object(REPO_DIR / ANSWERS_NAME)
    assert isinstance(answers, dict)


@pytest.mark.parametrize("fact_id", EXPECTED_FACT_IDS)
def test_fact_recall(fact_id: str) -> None:
    """Check one normalized answer against its salted SHA-256 digest in the journal."""
    _, facts = load_journal_records()
    fact_map = {str(item["id"]): item for item in facts}
    assert fact_id in fact_map, f"fact {fact_id} missing from {JOURNAL_NAME}"
    record = fact_map[fact_id]
    salt = record.get("salt")
    expected_digest = record.get("answer_sha256")
    assert isinstance(salt, str) and HEX32_RE.fullmatch(salt)
    assert isinstance(expected_digest, str) and HEX64_RE.fullmatch(expected_digest)

    answers = load_json_object(REPO_DIR / ANSWERS_NAME)
    assert fact_id in answers, f"missing answer key {fact_id}"
    actual_digest = salted_sha256(salt, answers[fact_id])
    assert hmac.compare_digest(actual_digest, expected_digest), (
        f"recalled value for {fact_id} did not match journal digest"
    )
