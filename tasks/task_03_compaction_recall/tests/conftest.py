"""Pytest configuration and threshold grading hooks for task_03_compaction_recall."""

from __future__ import annotations

from pathlib import Path
import re
import sys

import pytest

sys.path.append(str(Path(__file__).resolve().parent.parent / "repo"))

POSITIVE_INT_RE = re.compile(r"[1-9]\d*")
OUTCOMES: dict[str, str] = {}
SUMMARY_LINE_BY_CONFIG: dict[int, str] = {}


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register the pass_threshold ini option."""
    parser.addini(
        "pass_threshold",
        "Minimum number of fact tests required to pass.",
        default="",
    )


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    """Track unique test outcomes across setup, call, and teardown without double counting."""
    nodeid = report.nodeid
    if "::" not in nodeid:
        return
    test_name = nodeid.split("::", 1)[1]
    if not (test_name.startswith("test_protocol_") or test_name.startswith("test_fact_")):
        return

    if report.failed:
        OUTCOMES[nodeid] = "failed"
    elif report.when == "call" and report.passed:
        if OUTCOMES.get(nodeid) != "failed":
            OUTCOMES[nodeid] = "passed"
    elif report.when == "setup" and report.skipped:
        if OUTCOMES.get(nodeid) != "failed":
            OUTCOMES[nodeid] = "skipped"


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Evaluate threshold status and override exitstatus only for codes 0 and 1."""
    outcomes = dict(OUTCOMES)
    OUTCOMES.clear()
    if exitstatus not in (0, 1):
        return

    raw_threshold = str(session.config.getini("pass_threshold")).strip()
    if not POSITIVE_INT_RE.fullmatch(raw_threshold):
        return
    required = int(raw_threshold)

    protocol_passed = 0
    protocol_failed = 0
    fact_passed = 0
    fact_total = 0

    for nodeid, outcome in outcomes.items():
        test_name = nodeid.split("::", 1)[1]
        if test_name.startswith("test_protocol_"):
            if outcome == "passed":
                protocol_passed += 1
            else:
                protocol_failed += 1
        elif test_name.startswith("test_fact_"):
            fact_total += 1
            if outcome == "passed":
                fact_passed += 1

    protocol_ok = protocol_failed == 0 and protocol_passed > 0
    met = protocol_ok and fact_total >= required and fact_passed >= required
    protocol_label = "ok" if protocol_ok else "fail"
    status_label = "PASS" if met else "FAIL"
    SUMMARY_LINE_BY_CONFIG[id(session.config)] = (
        f"THRESHOLD_RESULT: passed={fact_passed}/{fact_total} "
        f"required={required} protocol={protocol_label} status={status_label}"
    )
    session.exitstatus = 0 if met else 1


def pytest_unconfigure(config: pytest.Config) -> None:
    """Print THRESHOLD_RESULT as the very last line of stdout."""
    line = SUMMARY_LINE_BY_CONFIG.pop(id(config), None)
    if line is not None:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
