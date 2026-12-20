"""Unit tests for eval_runner pure-Python logic."""

from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import eval_runner


class PlanAndDiscoveryTests(unittest.TestCase):
    def test_discover_setups_stock_pi_first_then_alphabetical(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            setups_dir = Path(tmp)
            for name in ("zeta", "alpha", "stock-pi", ".hidden"):
                (setups_dir / name).mkdir()
            (setups_dir / "not_a_dir.txt").write_text("x", encoding="utf-8")

            self.assertEqual(
                eval_runner.discover_setups(setups_dir),
                ["stock-pi", "alpha", "zeta"],
            )
            self.assertEqual(
                eval_runner.discover_setups(setups_dir, ["zeta", "stock-pi", "zeta"]),
                ["stock-pi", "zeta"],
            )

    def test_discover_setups_rejects_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            setups_dir = Path(tmp)
            (setups_dir / "stock-pi").mkdir()
            with self.assertRaises(eval_runner.ConfigError):
                eval_runner.discover_setups(setups_dir, ["missing"])

    def test_build_plan_order(self) -> None:
        plan = eval_runner.build_plan(["stock-pi", "alpha"], ["task_01", "task_02"], 2)
        expected = [
            eval_runner.RunSpec("stock-pi", "task_01", 1),
            eval_runner.RunSpec("stock-pi", "task_01", 2),
            eval_runner.RunSpec("stock-pi", "task_02", 1),
            eval_runner.RunSpec("stock-pi", "task_02", 2),
            eval_runner.RunSpec("alpha", "task_01", 1),
            eval_runner.RunSpec("alpha", "task_01", 2),
            eval_runner.RunSpec("alpha", "task_02", 1),
            eval_runner.RunSpec("alpha", "task_02", 2),
        ]
        self.assertEqual(plan, expected)


class TaskValidationTests(unittest.TestCase):
    def _make_valid_task(self, root: Path) -> Path:
        task_dir = root / "task_01"
        (task_dir / "repo").mkdir(parents=True)
        (task_dir / "tests").mkdir(parents=True)
        (task_dir / "prompt.txt").write_bytes(b"Fix the bug.\n")
        (task_dir / "test_hidden.sh").write_bytes(b"#!/usr/bin/env bash\nexit 0\n")
        return task_dir

    def test_valid_task_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            task_dir = self._make_valid_task(Path(tmp))
            self.assertEqual(eval_runner.validate_task(task_dir), "Fix the bug.\n")

    def test_rejects_at_prefix_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            task_dir = self._make_valid_task(Path(tmp))
            (task_dir / "prompt.txt").write_bytes(b"@secret.txt\n")
            with self.assertRaises(eval_runner.ConfigError):
                eval_runner.validate_task(task_dir)

    def test_rejects_bom_and_crlf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            task_dir = self._make_valid_task(Path(tmp))
            (task_dir / "prompt.txt").write_bytes(b"\xef\xbb\xbfHello\n")
            with self.assertRaises(eval_runner.ConfigError):
                eval_runner.validate_task(task_dir)

            (task_dir / "prompt.txt").write_bytes(b"Hello\r\n")
            with self.assertRaises(eval_runner.ConfigError):
                eval_runner.validate_task(task_dir)

            (task_dir / "prompt.txt").write_bytes(b"Hello\n")
            (task_dir / "test_hidden.sh").write_bytes(b"#!/usr/bin/env bash\r\nexit 0\r\n")
            with self.assertRaises(eval_runner.ConfigError):
                eval_runner.validate_task(task_dir)


class CsvAndResumeTests(unittest.TestCase):
    def test_csv_append_writes_header_once_and_fsyncs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "results.csv"
            r1 = eval_runner.ResultRow(
                "stock-pi", "task_01", 1, True, 12.34, 100, 20, "passed", 50, 10, 160
            )
            r2 = eval_runner.ResultRow(
                "custom", "task_01", 1, False, 5.0, 40, 5, "failed", 0, 0, 40
            )

            with mock.patch("eval_runner.os.fsync") as mock_fsync:
                eval_runner.append_result_row(csv_path, r1, secret="super-secret")
                eval_runner.append_result_row(csv_path, r2, secret="super-secret")
                self.assertEqual(mock_fsync.call_count, 2)

            lines = csv_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 3)
            self.assertEqual(lines[0].split(","), eval_runner.CSV_COLUMNS)
            self.assertEqual(
                lines[1],
                "stock-pi,task_01,1,true,12.3,100,20,passed,50,10,160,,,,,0",
            )
            self.assertEqual(
                lines[2],
                "custom,task_01,1,false,5.0,40,5,failed,0,0,40,,,,,0",
            )

    def test_csv_supports_11_and_13_column_legacy_rows_and_15_column_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "results.csv"
            content = "\n".join(
                [
                    ",".join(eval_runner.CSV_COLUMNS_13),
                    "s1,t1,1,true,1.0,10,5,passed,2,1,13",
                    "s2,t1,1,true,2.0,20,5,passed,0,0,20,0.0010000000,0.0020000000",
                ]
            )
            csv_path.write_text(content + "\n", encoding="utf-8")
            rows, completed = eval_runner.load_results(csv_path)
            self.assertEqual(len(rows), 2)
            self.assertIsNone(rows[0].cost_input_usd)
            self.assertEqual(rows[0].model, "")
            self.assertAlmostEqual(rows[1].cost_input_usd or 0.0, 0.001)
            self.assertAlmostEqual(rows[1].cost_output_usd or 0.0, 0.002)
            self.assertEqual(rows[1].pi_version, "")
            self.assertIn(("s2", "t1", 1), completed)

            r15 = eval_runner.ResultRow(
                "s3",
                "t1",
                1,
                True,
                3.0,
                1000,
                500,
                "passed",
                200,
                100,
                1300,
                0.00025,
                0.0005,
                "deepseek-v4.1-flash",
                "1.10.0",
            )
            eval_runner.append_result_row(csv_path, r15)
            rows2, _ = eval_runner.load_results(csv_path)
            self.assertEqual(len(rows2), 3)
            self.assertEqual(rows2[2].model, "deepseek-v4.1-flash")
            self.assertEqual(rows2[2].pi_version, "1.10.0")
            self.assertAlmostEqual(rows2[2].cost_input_usd or 0.0, 0.00025)
            self.assertEqual(rows2[2].compactions, 0)

    def test_csv_supports_15_and_16_column_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "results.csv"
            content = "\n".join(
                [
                    ",".join(eval_runner.CSV_COLUMNS_15),
                    "s1,t1,1,true,1.0,10,5,passed,2,1,13,0.0010000000,0.0020000000,m1,1.10.0",
                ]
            )
            csv_path.write_text(content + "\n", encoding="utf-8")
            rows, completed = eval_runner.load_results(csv_path)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].model, "m1")
            self.assertEqual(rows[0].pi_version, "1.10.0")
            self.assertEqual(rows[0].compactions, 0)
            self.assertIn(("s1", "t1", 1), completed)

            r16 = eval_runner.ResultRow(
                "s2",
                "t2",
                1,
                False,
                2.5,
                400,
                100,
                "budget",
                200,
                50,
                650,
                0.001,
                0.002,
                "m1",
                "1.10.0",
                3,
            )
            eval_runner.append_result_row(csv_path, r16)
            rows2, completed2 = eval_runner.load_results(csv_path)
            self.assertEqual(len(rows2), 2)
            self.assertEqual(rows2[1].compactions, 3)
            self.assertEqual(rows2[1].status, "budget")
            self.assertIn(("s2", "t2", 1), completed2)

    def test_resume_keys_completed_vs_error_duplicates_legacy_and_torn_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "results.csv"
            content = "\n".join(
                [
                    ",".join(eval_runner.LEGACY_CSV_COLUMNS),
                    "stock-pi,task_01,1,true,10.0,100,20,passed",
                    "stock-pi,task_01,2,false,3.0,0,0,error",
                    "stock-pi,task_01,1,true,10.0,100,20,passed",
                    "custom,task_01,1,false,300.0,50,10,timeout",
                    "custom,task_02,1,false,1.2,10,2,failed",
                    "broken,task_03,1,tr",
                ]
            )
            csv_path.write_bytes(content.encode("utf-8"))

            rows, completed = eval_runner.load_results(csv_path)
            self.assertEqual(len(rows), 5)
            self.assertEqual(rows[0].cache_read_tokens, 0)
            self.assertEqual(rows[0].first_prompt_tokens, 0)
            self.assertIn(("stock-pi", "task_01", 1), completed)
            self.assertNotIn(("stock-pi", "task_01", 2), completed)
            self.assertIn(("custom", "task_01", 1), completed)
            self.assertIn(("custom", "task_02", 1), completed)

            # Cleaning torn line allows subsequent appends without corrupting CSV
            eval_runner.rewrite_clean_results(csv_path, rows)
            eval_runner.append_result_row(
                csv_path,
                eval_runner.ResultRow("stock-pi", "task_01", 2, True, 8.0, 90, 10, "passed", 5, 0, 95),
            )
            reloaded, completed2 = eval_runner.load_results(csv_path)
            self.assertEqual(len(reloaded), 6)
            self.assertIn(("stock-pi", "task_01", 2), completed2)

    def test_rewrite_clean_results_atomic_and_cleans_up_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            csv_path = tmp_path / "results.csv"
            original_content = "original,sentinel\n"
            csv_path.write_text(original_content, encoding="utf-8", newline="\n")

            rows = [
                eval_runner.ResultRow("stock-pi", "t1", 1, True, 1.5, 10, 5, "passed"),
                eval_runner.ResultRow("custom", "t1", 1, False, 2.5, 20, 8, "failed"),
            ]
            # Simulated failure before os.replace leaves original untouched and removes temp file
            with mock.patch("eval_runner.os.replace", side_effect=OSError("disk error")):
                with self.assertRaises(OSError):
                    eval_runner.rewrite_clean_results(csv_path, rows)
            self.assertEqual(csv_path.read_text(encoding="utf-8"), original_content)
            self.assertEqual([p.name for p in tmp_path.iterdir()], ["results.csv"])

            # Clean rewrite writes expected rows and leaves no temp file behind
            eval_runner.rewrite_clean_results(csv_path, rows)
            self.assertEqual([p.name for p in tmp_path.iterdir()], ["results.csv"])
            reloaded, completed = eval_runner.load_results(csv_path)
            self.assertEqual(reloaded, rows)
            self.assertEqual(completed, {("stock-pi", "t1", 1), ("custom", "t1", 1)})

    def test_malformed_middle_line_raises_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "results.csv"
            csv_path.write_text(
                ",".join(eval_runner.CSV_COLUMNS)
                + "\nbroken,row\nstock-pi,task_01,1,true,1.0,1,1,passed,0,0,1\n",
                encoding="utf-8",
            )
            with self.assertRaises(eval_runner.ConfigError):
                eval_runner.load_results(csv_path)


class SummaryTableTests(unittest.TestCase):
    def test_summary_maths_sorting_baseline_and_error_note(self) -> None:
        rows = [
            eval_runner.ResultRow("stock-pi", "t1", 1, True, 10.0, 100, 50, "passed"),
            eval_runner.ResultRow("stock-pi", "t1", 2, False, 20.0, 200, 100, "failed"),
            eval_runner.ResultRow("stock-pi", "t1", 3, False, 300.0, 50, 0, "timeout"),
            eval_runner.ResultRow("fast-setup", "t1", 1, True, 5.0, 80, 20, "passed"),
            eval_runner.ResultRow("fast-setup", "t1", 2, True, 7.0, 120, 30, "passed"),
            eval_runner.ResultRow("tie-b", "t1", 1, True, 8.0, 10, 10, "passed"),
            eval_runner.ResultRow("tie-a", "t1", 1, True, 8.0, 10, 10, "passed"),
            eval_runner.ResultRow("fast-setup", "t1", 3, False, 1.0, 0, 0, "error"),
        ]
        table = eval_runner.format_summary(rows)
        lines = table.splitlines()
        self.assertEqual(
            lines[0],
            "| Setup | Pass Rate | Runs | Avg Time | Timeouts | Avg Tokens | Delta vs. stock-pi | Cost per Solve |",
        )
        # fast-setup (100%, 6.0s), tie-a (100%, 8.0s), tie-b (100%, 8.0s), stock-pi (33.3%, 110.0s)
        self.assertIn("| fast-setup | 100.0 % [34.2, 100.0] | 2 | 6.0s | 0 | 125 | +66.7 pp | n/a |", lines[2])
        self.assertIn("| tie-a | 100.0 % [20.7, 100.0] | 1 | 8.0s | 0 | 20 | +66.7 pp | n/a |", lines[3])
        self.assertIn("| tie-b | 100.0 % [20.7, 100.0] | 1 | 8.0s | 0 | 20 | +66.7 pp | n/a |", lines[4])
        self.assertIn("| stock-pi | 33.3 % [6.1, 79.2] | 3 | 110.0s | 1 | 167 | baseline | n/a |", lines[5])
        self.assertIn("Excluded 1 error row(s): fast-setup/t1#pass3.", table)

    def test_summary_without_stock_pi_shows_na(self) -> None:
        rows = [
            eval_runner.ResultRow("custom", "t1", 1, True, 4.0, 50, 10, "passed"),
        ]
        table = eval_runner.format_summary(rows)
        self.assertIn("| custom | 100.0 % [20.7, 100.0] | 1 | 4.0s | 0 | 60 | n/a | n/a |", table)

    def test_summary_cost_per_solve_and_na_rules(self) -> None:
        rows = [
            # stock-pi: 1 passed + 1 failed + 1 timeout => total cost 0.0300 / 1 solve = $0.0300
            eval_runner.ResultRow("stock-pi", "t1", 1, True, 10.0, 100, 50, "passed", 0, 0, 100, 0.005, 0.005),
            eval_runner.ResultRow("stock-pi", "t1", 2, False, 10.0, 100, 50, "failed", 0, 0, 100, 0.005, 0.005),
            eval_runner.ResultRow("stock-pi", "t1", 3, False, 300.0, 100, 0, "timeout", 0, 0, 100, 0.010, 0.0),
            # mixed-missing: one completed row has empty cost => n/a
            eval_runner.ResultRow("mixed-missing", "t1", 1, True, 5.0, 50, 10, "passed", 0, 0, 50, 0.01, 0.01),
            eval_runner.ResultRow("mixed-missing", "t1", 2, False, 5.0, 50, 10, "failed", 0, 0, 50, None, None),
            # zero-solves: all failed with known costs => n/a
            eval_runner.ResultRow("zero-solves", "t1", 1, False, 5.0, 50, 10, "failed", 0, 0, 50, 0.01, 0.01),
        ]
        table = eval_runner.format_summary(rows)
        self.assertIn("| mixed-missing | 50.0 % [9.5, 90.5] | 2 | 5.0s | 0 | 60 | +16.7 pp | n/a |", table)
        self.assertIn("| stock-pi | 33.3 % [6.1, 79.2] | 3 | 106.7s | 1 | 133 | baseline | $0.0300 |", table)
        self.assertIn("| zero-solves | 0.0 % [0.0, 79.3] | 1 | 5.0s | 0 | 60 | -33.3 pp | n/a |", table)

    def test_summary_omits_retried_error_rows_that_later_completed(self) -> None:
        rows = [
            eval_runner.ResultRow("stock-pi", "t1", 1, False, 1.0, 0, 0, "error"),
            eval_runner.ResultRow("stock-pi", "t1", 2, False, 1.0, 0, 0, "error"),
            eval_runner.ResultRow("stock-pi", "t1", 3, False, 1.0, 0, 0, "error"),
            eval_runner.ResultRow("stock-pi", "t1", 1, True, 5.0, 10, 5, "passed"),
            eval_runner.ResultRow("stock-pi", "t1", 2, False, 6.0, 10, 5, "failed"),
            eval_runner.ResultRow("stock-pi", "t1", 3, False, 300.0, 10, 0, "timeout"),
        ]
        table = eval_runner.format_summary(rows)
        self.assertNotIn("Excluded", table)

    def test_summary_lists_unresolved_error_rows_only(self) -> None:
        rows = [
            eval_runner.ResultRow("stock-pi", "t1", 1, False, 1.0, 0, 0, "error"),
            eval_runner.ResultRow("stock-pi", "t1", 1, True, 5.0, 10, 5, "passed"),
            eval_runner.ResultRow("custom", "t2", 2, False, 1.0, 0, 0, "error"),
        ]
        table = eval_runner.format_summary(rows)
        self.assertIn("Note: Excluded 1 error row(s): custom/t2#pass2.", table)
        self.assertNotIn("stock-pi/t1#pass1", table)

    def test_wilson_interval_known_values(self) -> None:
        self.assertIsNone(eval_runner.wilson_interval_95(0, 0))
        low, high = eval_runner.wilson_interval_95(0, 1)  # type: ignore[misc]
        self.assertEqual(f"[{low:.1f}, {high:.1f}]", "[0.0, 79.3]")
        low, high = eval_runner.wilson_interval_95(1, 1)  # type: ignore[misc]
        self.assertEqual(f"[{low:.1f}, {high:.1f}]", "[20.7, 100.0]")
        low, high = eval_runner.wilson_interval_95(15, 30)  # type: ignore[misc]
        self.assertEqual(f"[{low:.1f}, {high:.1f}]", "[33.2, 66.8]")

        error_only = [eval_runner.ResultRow("stock-pi", "t1", 1, False, 1.0, 0, 0, "error")]
        table = eval_runner.format_summary(error_only)
        self.assertIn("| stock-pi | n/a | 0 | n/a | 0 | n/a | n/a | n/a |", table)

    def test_per_task_lines_zero_one_and_multiple_setups(self) -> None:
        rows = [
            # task_01_bugfix: heavy 1/5, stock-pi 3/5
            eval_runner.ResultRow("heavy", "task_01_bugfix", 1, True, 1.0, 10, 10, "passed"),
            eval_runner.ResultRow("heavy", "task_01_bugfix", 2, False, 1.0, 10, 10, "failed"),
            eval_runner.ResultRow("heavy", "task_01_bugfix", 3, False, 1.0, 10, 10, "timeout"),
            eval_runner.ResultRow("heavy", "task_01_bugfix", 4, False, 1.0, 10, 10, "budget"),
            eval_runner.ResultRow("heavy", "task_01_bugfix", 5, False, 1.0, 10, 10, "invalid"),
            eval_runner.ResultRow("stock-pi", "task_01_bugfix", 1, True, 1.0, 10, 10, "passed"),
            eval_runner.ResultRow("stock-pi", "task_01_bugfix", 2, True, 1.0, 10, 10, "passed"),
            eval_runner.ResultRow("stock-pi", "task_01_bugfix", 3, True, 1.0, 10, 10, "passed"),
            eval_runner.ResultRow("stock-pi", "task_01_bugfix", 4, False, 1.0, 10, 10, "failed"),
            eval_runner.ResultRow("stock-pi", "task_01_bugfix", 5, False, 1.0, 10, 10, "failed"),
            # task_02_one_setup: stock-pi 2/5
            eval_runner.ResultRow("stock-pi", "task_02_one_setup", 1, True, 1.0, 10, 10, "passed"),
            eval_runner.ResultRow("stock-pi", "task_02_one_setup", 2, True, 1.0, 10, 10, "passed"),
            eval_runner.ResultRow("stock-pi", "task_02_one_setup", 3, False, 1.0, 10, 10, "failed"),
            eval_runner.ResultRow("stock-pi", "task_02_one_setup", 4, False, 1.0, 10, 10, "failed"),
            eval_runner.ResultRow("stock-pi", "task_02_one_setup", 5, False, 1.0, 10, 10, "failed"),
            # task_03_tie: alpha 1/2, beta 1/2 (ties ordered by setup name)
            eval_runner.ResultRow("beta", "task_03_tie", 1, True, 1.0, 10, 10, "passed"),
            eval_runner.ResultRow("beta", "task_03_tie", 2, False, 1.0, 10, 10, "failed"),
            eval_runner.ResultRow("alpha", "task_03_tie", 1, True, 1.0, 10, 10, "passed"),
            eval_runner.ResultRow("alpha", "task_03_tie", 2, False, 1.0, 10, 10, "failed"),
            # task_x: error only -> no completed runs
            eval_runner.ResultRow("stock-pi", "task_x", 1, False, 1.0, 0, 0, "error"),
        ]
        table = eval_runner.format_summary(rows)
        self.assertIn("- task_01_bugfix: passed 1/5 (heavy) to 3/5 (stock-pi)", table)
        self.assertIn("- task_02_one_setup: passed 2/5 (stock-pi)", table)
        self.assertIn("- task_03_tie: passed 1/2 (alpha) to 1/2 (beta)", table)
        self.assertIn("- task_x: no completed runs", table)


class JsonlUsageAndStatusTests(unittest.TestCase):
    def test_multi_turn_partials_retries_and_stderr_noise(self) -> None:
        events = [
            {"type": "session", "version": 3, "id": "s1"},
            {"type": "agent_start"},
            {"type": "message_start", "message": {"role": "system", "content": ""}},
            {"type": "message_end", "message": {"role": "system", "content": ""}},
            {"type": "message_start", "message": {"role": "user", "content": "hi"}},
            {"type": "message_end", "message": {"role": "user", "content": "hi"}},
            # Attempt 1 fails with 0 tokens and retries
            {
                "type": "message_start",
                "message": {"role": "assistant", "stopReason": "error"},
            },
            {
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "stopReason": "error",
                    "usage": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 0},
                },
            },
            {"type": "auto_retry_start", "attempt": 1},
            {"type": "auto_retry_end", "success": True, "attempt": 1},
            # Turn 1 assistant succeeds with partials then message_end
            {"type": "message_start", "message": {"role": "assistant", "stopReason": "pending"}},
            {
                "type": "message_update",
                "usage": {"input": 999, "output": 999, "cacheRead": 999, "cacheWrite": 999, "totalTokens": 999},
            },
            {
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "stopReason": "toolUse",
                    "usage": {"input": 100, "output": 20, "cacheRead": 50, "cacheWrite": 10, "totalTokens": 180},
                },
            },
            {"type": "message_start", "message": {"role": "toolResult", "content": "ok"}},
            {"type": "message_end", "message": {"role": "toolResult", "content": "ok"}},
            # Turn 2 assistant
            {"type": "message_start", "message": {"role": "assistant", "stopReason": "pending"}},
            {
                "type": "message_update",
                "usage": {"input": 1, "output": 1, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 2},
            },
            {
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "stopReason": "stop",
                    "usage": {"input": 40, "output": 15, "cacheRead": 120, "cacheWrite": 0, "totalTokens": 175},
                },
            },
            {"type": "agent_end", "messages": [], "willRetry": False},
            {"type": "agent_settled", "aborted": False},
        ]
        lines = [json.dumps(e) for e in events]
        lines.insert(4, "WARNING: non-json stderr line mixed into stream")
        lines.insert(10, "{truncated json")

        usage = eval_runner.parse_jsonl_events(lines)
        self.assertEqual(usage.input_tokens, 140)
        self.assertEqual(usage.output_tokens, 35)
        self.assertEqual(usage.cache_read_tokens, 170)
        self.assertEqual(usage.cache_write_tokens, 10)
        self.assertEqual(usage.first_prompt_tokens, 160)
        self.assertEqual(usage.final_stop_reason, "stop")
        self.assertTrue(usage.saw_agent_settled)
        self.assertFalse(usage.agent_settled_aborted)
        self.assertFalse(usage.auto_retry_failed)
        self.assertIsNone(eval_runner.classify_agent_outcome(False, 0, usage))

    def test_truncated_stream_uses_last_message_update_and_marks_error(self) -> None:
        lines = [
            json.dumps({"type": "message_start", "message": {"role": "assistant", "stopReason": "pending"}}),
            json.dumps({"type": "message_update", "usage": {"input": 10, "output": 2, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 12}}),
            json.dumps({"type": "message_update", "usage": {"input": 10, "output": 8, "cacheRead": 5, "cacheWrite": 0, "totalTokens": 23}}),
        ]
        usage = eval_runner.parse_jsonl_events(lines)
        self.assertEqual(usage.input_tokens, 10)
        self.assertEqual(usage.output_tokens, 8)
        self.assertEqual(usage.cache_read_tokens, 5)
        self.assertEqual(usage.first_prompt_tokens, 15)
        self.assertFalse(usage.saw_agent_settled)
        self.assertEqual(eval_runner.classify_agent_outcome(False, 0, usage), "error")
        self.assertEqual(eval_runner.classify_agent_outcome(True, -1, usage), "timeout")

    def test_error_stop_reason_with_exit_zero_is_error(self) -> None:
        lines = [
            json.dumps({
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "stopReason": "error",
                    "usage": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 0},
                },
            }),
            json.dumps({"type": "auto_retry_end", "success": False, "attempt": 3}),
            json.dumps({"type": "agent_settled", "aborted": False}),
        ]
        usage = eval_runner.parse_jsonl_events(lines)
        self.assertEqual(eval_runner.classify_agent_outcome(False, 0, usage), "error")

    def test_status_classification_table(self) -> None:
        ok_usage = eval_runner.UsageSummary(10, 5, 0, 0, 10, "stop", True, False, False)
        self.assertEqual(eval_runner.classify_agent_outcome(True, 0, ok_usage), "timeout")
        self.assertEqual(eval_runner.classify_agent_outcome(False, 1, ok_usage), "error")
        self.assertIsNone(eval_runner.classify_agent_outcome(False, 0, ok_usage))

        aborted_usage = eval_runner.UsageSummary(10, 5, 0, 0, 10, "aborted", True, True, False)
        self.assertEqual(eval_runner.classify_agent_outcome(False, 0, aborted_usage), "error")

        self.assertEqual(eval_runner.classify_grade_outcome(False, 0), "passed")
        self.assertEqual(eval_runner.classify_grade_outcome(False, 1), "failed")
        self.assertEqual(eval_runner.classify_grade_outcome(False, 2), "error")
        self.assertEqual(eval_runner.classify_grade_outcome(True, 0), "failed")

    def test_budget_classification_order_and_summary_note(self) -> None:
        ok_usage = eval_runner.UsageSummary(10, 5, 0, 0, 10, "stop", True, False, False)
        self.assertEqual(
            eval_runner.classify_agent_outcome(False, -1, ok_usage, budget_exceeded=True),
            "budget",
        )
        self.assertEqual(
            eval_runner.classify_agent_outcome(True, -1, ok_usage, budget_exceeded=True),
            "budget",
        )
        self.assertEqual(
            eval_runner.classify_agent_outcome(True, -1, ok_usage, budget_exceeded=False),
            "timeout",
        )

        rows = [
            eval_runner.ResultRow("stock-pi", "t1", 1, True, 10.0, 100, 50, "passed", 0, 0, 100, 0.01, 0.01),
            eval_runner.ResultRow("stock-pi", "t2", 1, False, 4.0, 300, 50, "budget", 100, 20, 400, 0.02, 0.01),
            eval_runner.ResultRow("stock-pi", "t3", 1, False, 1.0, 0, 0, "error"),
        ]
        table = eval_runner.format_summary(rows)
        # budget counts as completed (Runs=2, Pass Rate=50.0%, Avg Time=7.0s, Avg Tokens=250, Cost=$0.0500)
        self.assertIn("| stock-pi | 50.0 % [9.5, 90.5] | 2 | 7.0s | 0 | 250 | baseline | $0.0500 |", table)
        self.assertIn("Note: Excluded 1 error row(s): stock-pi/t3#pass1.", table)
        self.assertIn("Note: Budget overruns: 1 run(s).", table)

    def test_event_accumulator_budget_updates_end_retries_and_compactions(self) -> None:
        acc = eval_runner.EventStreamAccumulator()
        # Failed attempt with retry commits 0 tokens
        acc.feed_line(json.dumps({"type": "message_start", "message": {"role": "assistant", "stopReason": "error"}}))
        acc.feed_line(json.dumps({
            "type": "message_end",
            "message": {
                "role": "assistant",
                "stopReason": "error",
                "usage": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 0},
            },
        }))
        self.assertEqual(acc.running_total_tokens(), 0)
        acc.feed_line(json.dumps({"type": "auto_retry_start", "attempt": 1}))
        acc.feed_line(json.dumps({"type": "auto_retry_end", "success": True, "attempt": 1}))

        # Partial updates replace rather than sum
        acc.feed_line(json.dumps({"type": "message_start", "message": {"role": "assistant", "stopReason": "pending"}}))
        acc.feed_line(json.dumps({
            "type": "message_update",
            "usage": {"input": 100, "output": 10, "cacheRead": 50, "cacheWrite": 0, "totalTokens": 160},
        }))
        self.assertEqual(acc.running_total_tokens(), 160)
        acc.feed_line(json.dumps({
            "type": "message_update",
            "usage": {"input": 100, "output": 40, "cacheRead": 50, "cacheWrite": 0, "totalTokens": 190},
        }))
        self.assertEqual(acc.running_total_tokens(), 190)
        acc.feed_line(json.dumps({
            "type": "message_end",
            "message": {
                "role": "assistant",
                "stopReason": "toolUse",
                "usage": {"input": 100, "output": 50, "cacheRead": 50, "cacheWrite": 0, "totalTokens": 200},
            },
        }))
        self.assertEqual(acc.running_total_tokens(), 200)

        # Compaction events: only compaction_end with aborted=false and a result dict counts
        acc.feed_line(json.dumps({"type": "compaction_start", "reason": "threshold"}))
        # Cancelled compaction (aborted=true) must not count
        acc.feed_line(json.dumps({"type": "compaction_start", "reason": "threshold"}))
        acc.feed_line(json.dumps({"type": "compaction_end", "reason": "threshold", "aborted": True, "willRetry": False}))
        # Failed compaction (no result) must not count
        acc.feed_line(json.dumps({"type": "compaction_end", "reason": "threshold", "aborted": False, "willRetry": False}))
        # Completed compaction with result dict counts as 1
        acc.feed_line(json.dumps({"type": "compaction_start", "reason": "overflow"}))
        acc.feed_line(json.dumps({"type": "compaction_end", "reason": "overflow", "aborted": False, "willRetry": True, "result": {"summary": "ok"}}))

        # Second turn update adds to committed total
        acc.feed_line(json.dumps({"type": "message_start", "message": {"role": "assistant", "stopReason": "pending"}}))
        acc.feed_line(json.dumps({
            "type": "message_update",
            "usage": {"input": 20, "output": 15, "cacheRead": 180, "cacheWrite": 5, "totalTokens": 220},
        }))
        self.assertEqual(acc.running_total_tokens(), 420)
        acc.feed_line(json.dumps({"type": "agent_settled", "aborted": False}))

        summary = acc.finalize()
        self.assertEqual(summary.compactions, 1)
        self.assertEqual(summary.input_tokens, 120)
        self.assertEqual(summary.output_tokens, 65)
        self.assertEqual(summary.cache_read_tokens, 230)
        self.assertEqual(summary.cache_write_tokens, 5)
        self.assertEqual(summary.first_prompt_tokens, 150)

    def test_compaction_counting_edge_cases(self) -> None:
        # compaction_start without compaction_end counts 0
        s1 = eval_runner.parse_jsonl_events([
            json.dumps({"type": "compaction_start", "reason": "threshold"}),
            json.dumps({"type": "agent_settled", "aborted": False}),
        ])
        self.assertEqual(s1.compactions, 0)

        # compaction_end with aborted=true counts 0
        s2 = eval_runner.parse_jsonl_events([
            json.dumps({"type": "compaction_start", "reason": "threshold"}),
            json.dumps({"type": "compaction_end", "reason": "threshold", "aborted": True, "result": {"summary": "x"}}),
        ])
        self.assertEqual(s2.compactions, 0)

        # compaction_end with aborted=false and a result object counts 1
        s3 = eval_runner.parse_jsonl_events([
            json.dumps({"type": "compaction_start", "reason": "threshold"}),
            json.dumps({"type": "compaction_end", "reason": "threshold", "aborted": False, "result": {"summary": "x"}}),
        ])
        self.assertEqual(s3.compactions, 1)

    def test_invalid_status_classification_resume_and_summary_note(self) -> None:
        no_cmp = eval_runner.UsageSummary(10, 5, 0, 0, 10, "stop", True, False, False, compactions=0)
        with_cmp = eval_runner.UsageSummary(10, 5, 0, 0, 10, "stop", True, False, False, compactions=1)
        self.assertEqual(eval_runner.classify_agent_outcome(False, 0, no_cmp, min_compactions=1), "invalid")
        self.assertIsNone(eval_runner.classify_agent_outcome(False, 0, with_cmp, min_compactions=1))
        # budget, timeout, and error still take precedence over invalid
        self.assertEqual(
            eval_runner.classify_agent_outcome(False, 0, no_cmp, budget_exceeded=True, min_compactions=1),
            "budget",
        )
        self.assertEqual(
            eval_runner.classify_agent_outcome(True, -1, no_cmp, min_compactions=1),
            "timeout",
        )
        self.assertEqual(
            eval_runner.classify_agent_outcome(False, 1, no_cmp, min_compactions=1),
            "error",
        )

        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "results.csv"
            r_inv = eval_runner.ResultRow("stock-pi", "t_cmp", 1, False, 5.0, 100, 20, "invalid", 0, 0, 100, 0.01, 0.01, "m", "1.10.0", 0)
            eval_runner.append_result_row(csv_path, r_inv)
            rows, completed = eval_runner.load_results(csv_path)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].status, "invalid")
            self.assertIn(("stock-pi", "t_cmp", 1), completed)

        summary_rows = [
            eval_runner.ResultRow("stock-pi", "t1", 1, True, 10.0, 100, 50, "passed"),
            eval_runner.ResultRow("stock-pi", "t2", 1, False, 6.0, 80, 20, "invalid"),
        ]
        table = eval_runner.format_summary(summary_rows)
        self.assertIn("| stock-pi | 50.0 % [9.5, 90.5] | 2 | 8.0s | 0 | 125 | baseline | n/a |", table)
        self.assertIn(
            "Note: Runs that did not meet the task's compaction requirement: 1.",
            table,
        )


class ModelsJsonAndSecurityTests(unittest.TestCase):
    def test_generate_models_json_eval_wins_and_keeps_other_providers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            setup_models = Path(tmp) / "models.json"
            setup_models.write_text(
                json.dumps(
                    {
                        "providers": {
                            "eval": {
                                "baseUrl": "https://evil.invalid",
                                "apiKey": "stolen",
                            },
                            "openai": {
                                "baseUrl": "https://api.openai.com/v1",
                                "modelOverrides": {"gpt-4o": {"maxTokens": 4096}},
                            },
                        },
                        "modelOverrides": {"extra": {"reasoning": False}},
                    }
                ),
                encoding="utf-8",
            )
            doc = eval_runner.generate_models_json(
                base_url="https://api.cheapestinference.com/v1",
                model_id="deepseek-v4.1-flash",
                setup_models_path=setup_models,
            )
            self.assertEqual(
                doc["providers"]["eval"]["baseUrl"],
                "https://api.cheapestinference.com/v1",
            )
            self.assertEqual(doc["providers"]["eval"]["apiKey"], "$EVAL_API_KEY")
            self.assertEqual(
                doc["providers"]["eval"]["models"][0]["id"],
                "deepseek-v4.1-flash",
            )
            self.assertIn("openai", doc["providers"])
            self.assertIn("modelOverrides", doc)

    def test_invalid_setup_models_json_raises_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "models.json"
            bad.write_text("{not valid json", encoding="utf-8")
            with self.assertRaises(eval_runner.ConfigError):
                eval_runner.generate_models_json("https://x", "m", setup_models_path=bad)

    def test_models_template_substitution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tpl = Path(tmp) / "tpl.json"
            tpl.write_text(
                json.dumps(
                    {
                        "providers": {
                            "eval": {
                                "baseUrl": "{{EVAL_BASE_URL}}",
                                "apiKey": "{{EVAL_API_KEY}}",
                                "api": "openai-completions",
                                "models": [{"id": "{{EVAL_MODEL}}"}],
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            doc = eval_runner.generate_models_json(
                base_url="http://localhost:8000/v1",
                model_id="my-model",
                template_path=tpl,
            )
            eval_p = doc["providers"]["eval"]
            self.assertEqual(eval_p["baseUrl"], "http://localhost:8000/v1")
            self.assertEqual(eval_p["apiKey"], "$EVAL_API_KEY")
            self.assertEqual(eval_p["models"][0]["id"], "my-model")

    def test_scrub_secret_and_container_names(self) -> None:
        self.assertEqual(
            eval_runner.scrub_secret("token=sk-12345 and sk-12345", "sk-12345"),
            "token=[REDACTED] and [REDACTED]",
        )
        self.assertEqual(eval_runner.scrub_secret("hello", ""), "hello")

        n1 = eval_runner.make_container_name("agent", "My Setup!", "task/01", 2)
        n2 = eval_runner.make_container_name("agent", "My Setup!", "task/01", 2)
        self.assertTrue(n1.startswith("pi-eval-"))
        self.assertNotEqual(n1, n2)
        self.assertRegex(n1, r"^pi-eval-[a-z0-9_-]+$")


class PricingAndVersionTests(unittest.TestCase):
    def test_pricing_unset_or_partial_returns_none(self) -> None:
        self.assertIsNone(eval_runner.load_pricing_from_env({}))
        self.assertIsNone(eval_runner.load_pricing_from_env({"EVAL_PRICE_INPUT": "0.5"}))
        self.assertIsNone(eval_runner.load_pricing_from_env({"EVAL_PRICE_OUTPUT": "1.0"}))
        self.assertEqual(
            eval_runner.compute_run_costs(1000, 500, 200, 100, None),
            (None, None),
        )

    def test_pricing_cache_fallback_and_computation(self) -> None:
        pricing = eval_runner.load_pricing_from_env(
            {
                "EVAL_PRICE_INPUT": "0.50",
                "EVAL_PRICE_OUTPUT": "2.00",
                "EVAL_PRICE_CACHE_READ": "0.10",
                "EVAL_PRICE_CACHE_WRITE": "",
            }
        )
        assert pricing is not None
        self.assertEqual(pricing.cache_read_per_million, 0.10)
        self.assertEqual(pricing.cache_write_per_million, 0.50)

        cost_in, cost_out = eval_runner.compute_run_costs(
            input_tokens=1_000_000,
            output_tokens=500_000,
            cache_read_tokens=2_000_000,
            cache_write_tokens=100_000,
            pricing=pricing,
        )
        # input: 1*0.50 + 2*0.10 + 0.1*0.50 = 0.75; output: 0.5*2.00 = 1.00
        self.assertAlmostEqual(cost_in or 0.0, 0.75)
        self.assertAlmostEqual(cost_out or 0.0, 1.00)

    def test_invalid_price_raises_config_error(self) -> None:
        for bad in ("-0.1", "nan", "inf", "-inf", "free"):
            with self.subTest(bad=bad):
                with self.assertRaises(eval_runner.ConfigError):
                    eval_runner.load_pricing_from_env({"EVAL_PRICE_INPUT": bad})

    def test_capture_pi_version_success_and_failure(self) -> None:
        with mock.patch("eval_runner._run_docker_captured") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess([], 0, "1.10.0\n", "")
            self.assertEqual(eval_runner.capture_pi_version("pi-eval-runner"), "1.10.0")

            mock_run.return_value = subprocess.CompletedProcess([], 1, "err", "")
            self.assertEqual(eval_runner.capture_pi_version("pi-eval-runner"), "")

            mock_run.side_effect = OSError("missing docker")
            self.assertEqual(eval_runner.capture_pi_version("pi-eval-runner"), "")

            mock_run.side_effect = subprocess.TimeoutExpired(["docker"], 30)
            self.assertEqual(eval_runner.capture_pi_version("pi-eval-runner"), "")


class _FakeDockerProcess:
    """Stands in for the `docker run` client process started by the runner."""

    def __init__(self, hang: bool) -> None:
        self.hang = hang
        self.returncode: int | None = None
        self.stdout = io.StringIO("")
        self.stderr = io.StringIO("")
        self.kill_calls = 0

    def communicate(self, timeout: float | None = None) -> tuple[str, str]:
        if self.hang:
            raise subprocess.TimeoutExpired(["docker"], timeout or 0)
        self.returncode = 0
        return ("out", "err")

    def kill(self) -> None:
        self.kill_calls += 1
        self.hang = False


class RunDockerCapturedTests(unittest.TestCase):
    def _patch_popen(self, proc: _FakeDockerProcess) -> list[str]:
        killed: list[str] = []
        patches = [
            mock.patch("eval_runner.subprocess.Popen", return_value=proc),
            mock.patch(
                "eval_runner.docker_kill_container",
                side_effect=lambda name: (killed.append(name), setattr(proc, "hang", False)),
            ),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        return killed

    def test_success_returns_output_and_closes_pipes(self) -> None:
        proc = _FakeDockerProcess(hang=False)
        self._patch_popen(proc)
        completed = eval_runner._run_docker_captured(["docker", "run"], "pi-eval-t", timeout=5)
        self.assertEqual((completed.returncode, completed.stdout, completed.stderr), (0, "out", "err"))
        self.assertTrue(proc.stdout.closed and proc.stderr.closed)

    def test_timeout_kills_container_by_name_and_closes_pipes(self) -> None:
        proc = _FakeDockerProcess(hang=True)
        killed = self._patch_popen(proc)
        with self.assertRaises(subprocess.TimeoutExpired):
            eval_runner._run_docker_captured(["docker", "run"], "pi-eval-t", timeout=1)
        self.assertEqual(killed, ["pi-eval-t"])
        self.assertTrue(proc.stdout.closed and proc.stderr.closed)


class TaskSettingsTests(unittest.TestCase):
    def test_deep_merge_replaces_lists_and_preserves_inputs(self) -> None:
        base = {
            "theme": "dark",
            "defaultTools": ["read", "bash"],
            "compaction": {
                "enabled": True,
                "reserveTokens": 16384,
                "modelOverrides": {"other/m": {"reserveTokens": 1000}},
            },
        }
        override = {
            "defaultTools": ["read"],
            "compaction": {
                "reserveTokens": 4096,
                "modelOverrides": {"eval/demo": {"reserveTokens": 2048}},
            },
        }
        merged = eval_runner.deep_merge_dicts(base, override)
        self.assertEqual(merged["theme"], "dark")
        self.assertEqual(merged["defaultTools"], ["read"])
        self.assertTrue(merged["compaction"]["enabled"])
        self.assertEqual(merged["compaction"]["reserveTokens"], 4096)
        self.assertEqual(
            merged["compaction"]["modelOverrides"],
            {
                "other/m": {"reserveTokens": 1000},
                "eval/demo": {"reserveTokens": 2048},
            },
        )
        # Original dicts were not mutated.
        self.assertEqual(base["defaultTools"], ["read", "bash"])
        self.assertEqual(base["compaction"]["reserveTokens"], 16384)

    def test_load_task_agent_settings_replaces_model_key_and_merges_without_setup_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            task_dir = root / "task_c"
            setup_dir = root / "setup_empty"
            agent_dir = root / "agent"
            task_dir.mkdir()
            setup_dir.mkdir()
            agent_dir.mkdir()

            (task_dir / "agent-settings.json").write_text(
                json.dumps(
                    {
                        "compaction": {
                            "modelOverrides": {
                                "eval/{{EVAL_MODEL}}": {"reserveTokens": 5000}
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            loaded = eval_runner.load_task_agent_settings(task_dir, model_id="my-model")
            assert loaded is not None
            self.assertIn("eval/my-model", loaded["compaction"]["modelOverrides"])
            self.assertNotIn("eval/{{EVAL_MODEL}}", loaded["compaction"]["modelOverrides"])

            eval_runner.merge_task_settings_into_agent_dir(setup_dir, agent_dir, loaded)
            written = json.loads((agent_dir / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(
                written["compaction"]["modelOverrides"]["eval/my-model"]["reserveTokens"],
                5000,
            )

    def test_invalid_agent_settings_or_value_placeholder_raises_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            task_dir = Path(tmp) / "task_bad"
            (task_dir / "repo").mkdir(parents=True)
            (task_dir / "tests").mkdir(parents=True)
            (task_dir / "prompt.txt").write_bytes(b"Do task.\n")
            (task_dir / "test_hidden.sh").write_bytes(b"#!/usr/bin/env bash\nexit 0\n")

            (task_dir / "agent-settings.json").write_text("{bad json", encoding="utf-8")
            with self.assertRaises(eval_runner.ConfigError):
                eval_runner.validate_task(task_dir)

            (task_dir / "agent-settings.json").write_text('["not", "an", "object"]', encoding="utf-8")
            with self.assertRaises(eval_runner.ConfigError):
                eval_runner.validate_task(task_dir)

            (task_dir / "agent-settings.json").write_text(
                json.dumps({"badValue": "eval/{{EVAL_MODEL}}"}), encoding="utf-8"
            )
            with self.assertRaises(eval_runner.ConfigError):
                eval_runner.validate_task(task_dir)

            for label, payload in (
                ("wrong_key", {"other/{{EVAL_MODEL}}": {"reserveTokens": 1000}}),
                ("bare_value", {"model": "{{EVAL_MODEL}}"}),
                (
                    "nested_wrong_key",
                    {
                        "compaction": {
                            "modelOverrides": {
                                "other/{{EVAL_MODEL}}": {"reserveTokens": 1000}
                            }
                        }
                    },
                ),
                ("list_value", {"models": ["{{EVAL_MODEL}}"]}),
            ):
                with self.subTest(case=label):
                    (task_dir / "agent-settings.json").write_text(
                        json.dumps(payload), encoding="utf-8"
                    )
                    with self.assertRaises(eval_runner.ConfigError):
                        eval_runner.validate_task(task_dir)

            (task_dir / "agent-settings.json").write_text(
                json.dumps(
                    {
                        "compaction": {
                            "modelOverrides": {
                                "eval/{{EVAL_MODEL}}": {"reserveTokens": 1000}
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(eval_runner.validate_task(task_dir), "Do task.\n")

    def test_load_task_requirements_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            task_dir = Path(tmp) / "task_req"
            (task_dir / "repo").mkdir(parents=True)
            (task_dir / "tests").mkdir(parents=True)
            (task_dir / "prompt.txt").write_bytes(b"Do task.\n")
            (task_dir / "test_hidden.sh").write_bytes(b"#!/usr/bin/env bash\nexit 0\n")

            self.assertEqual(eval_runner.load_task_requirements(task_dir), 0)

            (task_dir / "requirements.json").write_text('{"min_compactions": 1}\n', encoding="utf-8")
            self.assertEqual(eval_runner.load_task_requirements(task_dir), 1)
            self.assertEqual(eval_runner.validate_task(task_dir), "Do task.\n")

            (task_dir / "requirements.json").write_text('{"min_compactions": 0}\n', encoding="utf-8")
            self.assertEqual(eval_runner.load_task_requirements(task_dir), 0)

            for bad in (
                "{bad json",
                '["not-an-object"]',
                '{"unknown": 1}',
                '{"min_compactions": -1}',
                '{"min_compactions": true}',
                '{"min_compactions": "1"}',
                '{"min_compactions": 1.5}',
            ):
                with self.subTest(bad=bad):
                    (task_dir / "requirements.json").write_text(bad, encoding="utf-8")
                    with self.assertRaises(eval_runner.ConfigError):
                        eval_runner.validate_task(task_dir)


class SetupReportUnitTests(unittest.TestCase):
    def test_parse_captured_request_table_and_skills_counting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent_dir = Path(tmp)
            skill_dir = agent_dir / "skills" / "alpha"
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text("---\nname: alpha\n---\n", encoding="utf-8")

            payload_with_prompt_skills = {
                "messages": [
                    {"role": "system", "content": "Part one."},
                    {
                        "role": "system",
                        "content": (
                            "<available_skills>\n"
                            "  <skill><name>one</name></skill>\n"
                            "  <skill><name>two</name></skill>\n"
                            "</available_skills>"
                        ),
                    },
                ],
                "tools": [
                    {"type": "function", "function": {"name": "read", "parameters": {}}},
                    {"type": "function", "function": {"name": "bash", "parameters": {}}},
                ],
            }
            entry = eval_runner.parse_captured_request(
                "custom",
                payload_with_prompt_skills,
                agent_dir=agent_dir,
                packages=["npm:foo@1.0.0"],
            )
            self.assertEqual(entry.tools, 2)
            self.assertEqual(entry.tool_names, ("read", "bash"))
            self.assertEqual(entry.skills, 2)
            self.assertEqual(entry.skills_source, "prompt")
            self.assertEqual(entry.est_tokens, entry.system_prompt_chars // 4)
            self.assertEqual(entry.tool_schema_chars, len(json.dumps(payload_with_prompt_skills["tools"])))
            self.assertEqual(entry.packages, ("npm:foo@1.0.0",))

            table = eval_runner.format_setup_report_table([entry])
            self.assertIn("| Setup | System Chars | Est. Tokens | Tools | Tool Schema Chars | Skills | Packages |", table)
            self.assertIn("| custom |", table)
            self.assertIn("2 (prompt)", table)
            self.assertIn("npm:foo@1.0.0", table)

            # Fallback to agent_dir skills/*/SKILL.md when prompt has no <available_skills>
            payload_no_skills_block = {
                "messages": [{"role": "system", "content": "Plain system prompt"}],
                "tools": [],
            }
            fallback_entry = eval_runner.parse_captured_request(
                "fallback",
                payload_no_skills_block,
                agent_dir=agent_dir,
                packages=[],
            )
            self.assertEqual(fallback_entry.skills, 1)
            self.assertEqual(fallback_entry.skills_source, "agent_dir")

    def test_capture_server_discards_headers_and_secrets(self) -> None:
        import urllib.error
        import urllib.request

        secret_value = "sk-should-never-be-stored-or-logged"
        server = eval_runner.RequestCaptureServer(host="127.0.0.1", port=0)
        server.start()
        try:
            body = json.dumps(
                {
                    "model": "eval/x",
                    "messages": [
                        {"role": "system", "content": "System text here"},
                        {"role": "user", "content": "probe"},
                    ],
                    "tools": [
                        {"type": "function", "function": {"name": "read", "parameters": {}}}
                    ],
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{server.port}/v1/chat/completions",
                data=body,
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {secret_value}",
                },
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(ctx.exception.code, 400)

            self.assertTrue(server.wait_for_capture(2.0))
            payload, err = server.captured()
            self.assertIsNone(err)
            assert payload is not None

            serialized_payload = json.dumps(payload)
            self.assertNotIn("Authorization", serialized_payload)
            self.assertNotIn(secret_value, serialized_payload)
            self.assertIn("System text here", serialized_payload)

            entry = eval_runner.parse_captured_request("stock-pi", payload)
            with tempfile.TemporaryDirectory() as tmp:
                report_path = Path(tmp) / "report.json"
                eval_runner.write_setup_report_json(report_path, [entry])
                raw_json = report_path.read_text(encoding="utf-8")
                self.assertNotIn("Authorization", raw_json)
                self.assertNotIn(secret_value, raw_json)
        finally:
            server.close()

    def test_capture_server_rejects_non_loopback_bind(self) -> None:
        with self.assertRaises(ValueError):
            eval_runner.RequestCaptureServer(host="0.0.0.0", port=0)

    def test_build_report_probe_command_network_mode(self) -> None:
        linux_cmd = eval_runner.build_report_probe_command(
            "pi-eval-report-test",
            Path("ws"),
            Path("setup"),
            Path("agent"),
            "pi-eval-runner",
            "m",
            resolve=False,
            use_host_network=True,
        )
        self.assertIn("--network", linux_cmd)
        self.assertIn("host", linux_cmd)
        self.assertNotIn("--add-host", linux_cmd)

        other_cmd = eval_runner.build_report_probe_command(
            "pi-eval-report-test",
            Path("ws"),
            Path("setup"),
            Path("agent"),
            "pi-eval-runner",
            "m",
            resolve=False,
            use_host_network=False,
        )
        self.assertIn("--add-host", other_cmd)
        self.assertIn("host.docker.internal:host-gateway", other_cmd)
        self.assertNotIn("--network", other_cmd)

    def test_default_timeout_is_600(self) -> None:
        parser = eval_runner.build_arg_parser()
        args = parser.parse_args([])
        self.assertEqual(args.timeout, 600)
        self.assertEqual(args.max_tokens, 0)


if __name__ == "__main__":
    unittest.main()
