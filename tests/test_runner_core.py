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
            self.assertEqual(len(eval_runner.CSV_COLUMNS), 22)
            self.assertEqual(
                lines[1],
                "stock-pi,task_01,1,true,12.3,100,20,passed,50,10,160,,,,,0,,,,,,false",
            )
            self.assertEqual(
                lines[2],
                "custom,task_01,1,false,5.0,40,5,failed,0,0,40,,,,,0,,,,,,false",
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
            self.assertIsNone(rows2[1].lines_added)
            self.assertIsNone(rows2[1].tests_touched)
            self.assertIn(("s2", "t2", 1), completed2)

    def test_csv_supports_16_and_20_column_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "results.csv"
            content = "\n".join(
                [
                    ",".join(eval_runner.CSV_COLUMNS_16),
                    "s1,t1,1,true,1.0,10,5,passed,2,1,13,0.0010000000,0.0020000000,m1,1.10.0,1",
                ]
            )
            csv_path.write_text(content + "\n", encoding="utf-8")
            rows, completed = eval_runner.load_results(csv_path)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].compactions, 1)
            self.assertIsNone(rows[0].lines_added)
            self.assertIsNone(rows[0].lines_deleted)
            self.assertIsNone(rows[0].files_changed)
            self.assertIsNone(rows[0].tests_touched)
            self.assertIn(("s1", "t1", 1), completed)

            r20_filled = eval_runner.ResultRow(
                "s2", "t2", 1, True, 3.0, 100, 50, "passed", 10, 5, 115,
                0.001, 0.002, "m1", "1.10.0", 2, 12, 4, 3, True,
            )
            r20_empty = eval_runner.ResultRow(
                "s3", "t2", 1, False, 5.0, 100, 50, "timeout", 0, 0, 100,
                0.001, 0.002, "m1", "1.10.0", 0, None, None, None, None,
            )
            eval_runner.append_result_row(csv_path, r20_filled)
            eval_runner.append_result_row(csv_path, r20_empty)
            rows2, _ = eval_runner.load_results(csv_path)
            self.assertEqual(len(rows2), 3)
            self.assertEqual(
                (rows2[1].lines_added, rows2[1].lines_deleted, rows2[1].files_changed, rows2[1].tests_touched),
                (12, 4, 3, True),
            )
            self.assertEqual(
                (rows2[2].lines_added, rows2[2].lines_deleted, rows2[2].files_changed, rows2[2].tests_touched),
                (None, None, None, None),
            )

            # Partial empty/filled diff columns must fail validation.
            bad_csv = Path(tmp) / "bad.csv"
            bad_csv.write_text(
                ",".join(eval_runner.CSV_COLUMNS_20)
                + "\ns1,t1,1,true,1.0,1,1,passed,0,0,1,,,m,1.10.0,0,1,,,\n"
                + "s2,t1,1,true,1.0,1,1,passed,0,0,1,,,m,1.10.0,0,1,0,1,false\n",
                encoding="utf-8",
            )
            with self.assertRaises(eval_runner.ConfigError):
                eval_runner.load_results(bad_csv)

    def test_csv_supports_20_21_and_22_column_rows_and_validates_tail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Width 20 header and row
            csv_20 = root / "r20.csv"
            csv_20.write_text(
                ",".join(eval_runner.CSV_COLUMNS_20)
                + "\ns1,t1,1,true,1.0,10,5,passed,2,1,13,0.0010000000,0.0020000000,m1,1.10.0,1,3,1,2,false\n",
                encoding="utf-8",
            )
            rows_20, _ = eval_runner.load_results(csv_20)
            self.assertEqual(len(rows_20), 1)
            self.assertIsNone(rows_20[0].correct_at_timeout)
            self.assertFalse(rows_20[0].tokens_estimated)

            # Width 21 header and rows
            csv_21 = root / "r21.csv"
            csv_21.write_text(
                "\n".join(
                    [
                        ",".join(eval_runner.CSV_COLUMNS_21),
                        "s1,t1,1,false,600.0,10,5,timeout,0,0,10,,,m1,1.10.0,0,,,,,true",
                        "s2,t1,1,false,600.0,10,5,timeout,0,0,10,,,m1,1.10.0,0,,,,,false",
                        "s3,t1,1,false,600.0,10,5,timeout,0,0,10,,,m1,1.10.0,0,,,,,",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            rows_21, completed_21 = eval_runner.load_results(csv_21)
            self.assertEqual([r.correct_at_timeout for r in rows_21], [True, False, None])
            self.assertTrue(all(r.tokens_estimated is False for r in rows_21))
            self.assertEqual(len(completed_21), 3)

            # Width 22 round trip with all values
            csv_22 = root / "r22.csv"
            r_true = eval_runner.ResultRow(
                "s1", "t1", 1, False, 600.0, 10, 23, "timeout", 0, 0, 10,
                0.001, 0.002, "m1", "1.10.0", 0, None, None, None, None, True, True,
            )
            r_false = eval_runner.ResultRow(
                "s2", "t1", 1, False, 600.0, 10, 5, "timeout", 0, 0, 10,
                0.001, 0.002, "m1", "1.10.0", 0, None, None, None, None, False, False,
            )
            r_empty = eval_runner.ResultRow(
                "s3", "t1", 1, False, 600.0, 10, 8, "budget", 0, 0, 10,
                0.001, 0.002, "m1", "1.10.0", 0, None, None, None, None, None, True,
            )
            for row in (r_true, r_false, r_empty):
                eval_runner.append_result_row(csv_22, row)
            rows_22, _ = eval_runner.load_results(csv_22)
            self.assertEqual(rows_22, [r_true, r_false, r_empty])

            # All accepted widths in one headerless check
            headerless = root / "mixed.csv"
            headerless.write_text(
                "\n".join(
                    [
                        "a,t,1,true,1.0,1,1,passed",
                        "b,t,1,true,1.0,1,1,passed,0,0,1",
                        "c,t,1,true,1.0,1,1,passed,0,0,1,,",
                        "d,t,1,true,1.0,1,1,passed,0,0,1,,,m,1.10.0",
                        "e,t,1,true,1.0,1,1,passed,0,0,1,,,m,1.10.0,0",
                        "f,t,1,true,1.0,1,1,passed,0,0,1,,,m,1.10.0,0,1,0,1,false",
                        "g,t,1,false,1.0,1,1,timeout,0,0,1,,,m,1.10.0,0,,,,,true",
                        "h,t,1,false,1.0,1,1,timeout,0,0,1,,,m,1.10.0,0,,,,,false,true",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            mixed_rows, _ = eval_runner.load_results(headerless)
            self.assertEqual(len(mixed_rows), 8)
            self.assertEqual(mixed_rows[6].correct_at_timeout, True)
            self.assertEqual(mixed_rows[6].tokens_estimated, False)
            self.assertEqual(mixed_rows[7].correct_at_timeout, False)
            self.assertEqual(mixed_rows[7].tokens_estimated, True)

            # Invalid values for columns 21 and 22 must be rejected
            for bad_row in (
                "s1,t1,1,false,1.0,1,1,timeout,0,0,1,,,m,1.10.0,0,,,,,maybe,false",
                "s1,t1,1,false,1.0,1,1,timeout,0,0,1,,,m,1.10.0,0,,,,,1,false",
                "s1,t1,1,false,1.0,1,1,timeout,0,0,1,,,m,1.10.0,0,,,,,true,",
                "s1,t1,1,false,1.0,1,1,timeout,0,0,1,,,m,1.10.0,0,,,,,true,yes",
            ):
                with self.subTest(bad_row=bad_row):
                    bad = root / "bad_tail.csv"
                    bad.write_text(
                        ",".join(eval_runner.CSV_COLUMNS)
                        + "\n"
                        + bad_row
                        + "\ns2,t1,1,true,1.0,1,1,passed,0,0,1,,,m,1.10.0,0,0,0,0,false,,false\n",
                        encoding="utf-8",
                    )
                    with self.assertRaises(eval_runner.ConfigError):
                        eval_runner.load_results(bad)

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
        self.assertIn("- task_01_bugfix: passed 1/5 (heavy) to 3/5 (stock-pi); time-limited 1, of which correct 0 (heavy)", table)
        self.assertIn("- task_02_one_setup: passed 2/5 (stock-pi)", table)
        self.assertIn("- task_03_tie: passed 1/2 (alpha) to 1/2 (beta)", table)
        self.assertIn("- task_x: no completed runs", table)

    def test_per_task_lines_time_limited_clause(self) -> None:
        rows = [
            # Single setup with no timeout -> clause omitted
            eval_runner.ResultRow("stock-pi", "t1_none", 1, True, 1.0, 10, 5, "passed"),
            # Single setup with 1 timeout, correct
            eval_runner.ResultRow("stock-pi", "t2_one", 1, True, 1.0, 10, 5, "passed"),
            eval_runner.ResultRow("stock-pi", "t2_one", 2, False, 600.0, 10, 5, "timeout", correct_at_timeout=True),
            # Single setup with 2 timeouts: one False, one None (empty)
            eval_runner.ResultRow("stock-pi", "t3_zero", 1, False, 600.0, 10, 5, "timeout", correct_at_timeout=False),
            eval_runner.ResultRow("stock-pi", "t3_zero", 2, False, 600.0, 10, 5, "timeout", correct_at_timeout=None),
            # Multiple setups: alpha (1 timeout, 1 correct), beta (0 timeouts), zeta (2 timeouts, 1 correct)
            eval_runner.ResultRow("zeta", "t4_multi", 1, False, 600.0, 10, 5, "timeout", correct_at_timeout=True),
            eval_runner.ResultRow("zeta", "t4_multi", 2, False, 600.0, 10, 5, "timeout", correct_at_timeout=False),
            eval_runner.ResultRow("beta", "t4_multi", 1, True, 5.0, 10, 5, "passed"),
            eval_runner.ResultRow("alpha", "t4_multi", 1, False, 600.0, 10, 5, "timeout", correct_at_timeout=True),
            # Error only -> no completed runs, no clause
            eval_runner.ResultRow("stock-pi", "t5_err", 1, False, 1.0, 0, 0, "error"),
        ]
        lines = eval_runner.format_summary(rows).splitlines()
        self.assertIn("- t1_none: passed 1/1 (stock-pi)", lines)
        self.assertIn("- t2_one: passed 1/2 (stock-pi); time-limited 1, of which correct 1", lines)
        self.assertIn("- t3_zero: passed 0/2 (stock-pi); time-limited 2, of which correct 0", lines)
        self.assertIn(
            "- t4_multi: passed 0/1 (alpha) to 1/1 (beta); time-limited 1, of which correct 1 (alpha); time-limited 2, of which correct 1 (zeta)",
            lines,
        )
        self.assertIn("- t5_err: no completed runs", lines)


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

        self.assertIs(eval_runner.classify_timeout_grade_outcome(False, 0), True)
        self.assertIs(eval_runner.classify_timeout_grade_outcome(False, 1), False)
        self.assertIsNone(eval_runner.classify_timeout_grade_outcome(False, 2))
        self.assertIsNone(eval_runner.classify_timeout_grade_outcome(True, 0))
        self.assertIsNone(eval_runner.classify_timeout_grade_outcome(True, 1))

    def test_estimated_partial_output_tokens_rules(self) -> None:
        # No usage on cut reply: text_delta + thinking_delta counted, text_end/thinking_end/toolcall_delta ignored.
        no_usage_lines = [
            json.dumps({"type": "message_start", "message": {"role": "assistant", "stopReason": "pending"}}),
            json.dumps({"type": "message_update", "assistantMessageEvent": {"type": "thinking_delta", "delta": "plan"}}),
            json.dumps({"type": "message_update", "assistantMessageEvent": {"type": "thinking_end", "content": "plan"}}),
            json.dumps({"type": "message_update", "assistantMessageEvent": {"type": "toolcall_delta", "delta": "ignored-tool-args"}}),
            json.dumps({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "hello"}}),
            json.dumps({"type": "message_update", "assistantMessageEvent": {"type": "text_end", "content": "hello"}}),
        ]
        u_no_usage = eval_runner.parse_jsonl_events(no_usage_lines)
        self.assertEqual(u_no_usage.output_tokens, 0)
        self.assertEqual(u_no_usage.estimated_partial_output_tokens, 3)  # ceil((4 + 5) / 4)

        # Exact multiple of 4 (4 chars -> 1 token) with usage.output == 0 and prior finalized turn.
        zero_out_lines = [
            json.dumps({"type": "message_start", "message": {"role": "assistant", "stopReason": "pending"}}),
            json.dumps({"type": "message_end", "message": {"role": "assistant", "stopReason": "toolUse", "usage": {"input": 50, "output": 12, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 62}}}),
            json.dumps({"type": "message_start", "message": {"role": "assistant", "stopReason": "pending"}}),
            json.dumps({"type": "message_update", "usage": {"input": 60, "output": 0, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 60}, "assistantMessageEvent": {"type": "text_delta", "delta": "abcd"}}),
        ]
        u_zero_out = eval_runner.parse_jsonl_events(zero_out_lines)
        self.assertEqual(u_zero_out.output_tokens, 12)
        self.assertEqual(u_zero_out.estimated_partial_output_tokens, 1)

        # Already reported output > 0 skips estimate to avoid double-counting.
        reported_lines = [
            json.dumps({"type": "message_start", "message": {"role": "assistant", "stopReason": "pending"}}),
            json.dumps({"type": "message_update", "usage": {"input": 50, "output": 5, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 55}, "assistantMessageEvent": {"type": "text_delta", "delta": "lots of text here"}}),
        ]
        u_reported = eval_runner.parse_jsonl_events(reported_lines)
        self.assertEqual(u_reported.output_tokens, 5)
        self.assertEqual(u_reported.estimated_partial_output_tokens, 0)

        # Finalized message with output == 0 leaves no estimate.
        ended_zero_lines = [
            json.dumps({"type": "message_start", "message": {"role": "assistant", "stopReason": "pending"}}),
            json.dumps({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "hello"}}),
            json.dumps({"type": "message_end", "message": {"role": "assistant", "stopReason": "stop", "usage": {"input": 10, "output": 0, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 10}}}),
            json.dumps({"type": "agent_settled", "aborted": False}),
        ]
        u_ended = eval_runner.parse_jsonl_events(ended_zero_lines)
        self.assertEqual(u_ended.estimated_partial_output_tokens, 0)

        # Empty delta string produces 0 estimate.
        empty_delta = eval_runner.parse_jsonl_events([
            json.dumps({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": ""}}),
        ])
        self.assertEqual(empty_delta.estimated_partial_output_tokens, 0)

        # message_update without usage still sets _in_assistant and counts delta.
        orphan_delta = eval_runner.parse_jsonl_events([
            json.dumps({"type": "message_update", "assistantMessageEvent": {"type": "thinking_delta", "delta": "12345"}}),
        ])
        self.assertEqual(orphan_delta.estimated_partial_output_tokens, 2)

    def test_content_filter_detection_and_retry_no_leak(self) -> None:
        cases = [
            (
                "raw_exact",
                {"role": "assistant", "stopReason": "error", "rawStopReason": "content_filter", "errorMessage": "other"},
                "provider content filter",
            ),
            (
                "raw_openrouter",
                {"role": "assistant", "stopReason": "error", "rawStopReason": "content_filter.safety", "errorMessage": "other"},
                "provider content filter",
            ),
            (
                "fallback_exact",
                {"role": "assistant", "stopReason": "error", "errorMessage": "Provider finish_reason: content_filter"},
                "provider content filter",
            ),
            (
                "fallback_openrouter",
                {"role": "assistant", "stopReason": "error", "errorMessage": "Provider finish_reason: content_filter (native_finish_reason: safety)"},
                "provider content filter",
            ),
            (
                "primary_wins_over_fallback",
                {"role": "assistant", "stopReason": "error", "rawStopReason": "stop", "errorMessage": "Provider finish_reason: content_filter"},
                None,
            ),
            (
                "non_error_stop_reason",
                {"role": "assistant", "stopReason": "stop", "rawStopReason": "content_filter", "errorMessage": "Provider finish_reason: content_filter"},
                None,
            ),
            (
                "other_error",
                {"role": "assistant", "stopReason": "error", "errorMessage": "simulated 429"},
                None,
            ),
            (
                "prefix_without_dot_or_paren",
                {"role": "assistant", "stopReason": "error", "rawStopReason": "content_filter_extra", "errorMessage": "Provider finish_reason: content_filter_extra"},
                None,
            ),
        ]
        for label, message, expected in cases:
            with self.subTest(label=label):
                usage = eval_runner.parse_jsonl_events([
                    json.dumps({"type": "message_end", "message": message}),
                    json.dumps({"type": "agent_settled", "aborted": False}),
                ])
                self.assertEqual(eval_runner.classify_error_detail(usage), expected)

        # Fields on message_start persist into message_end when omitted there.
        start_only = eval_runner.parse_jsonl_events([
            json.dumps({
                "type": "message_start",
                "message": {
                    "role": "assistant",
                    "stopReason": "error",
                    "rawStopReason": "content_filter",
                    "errorMessage": "Provider finish_reason: content_filter",
                },
            }),
            json.dumps({"type": "message_end", "message": {"role": "assistant", "stopReason": "error"}}),
            json.dumps({"type": "agent_settled", "aborted": False}),
        ])
        self.assertEqual(eval_runner.classify_error_detail(start_only), "provider content filter")
        self.assertEqual(eval_runner.classify_agent_outcome(False, 0, start_only), "error")

        # Retried content_filter must not leak into subsequent error or stop message.
        for second_end in (
            {"role": "assistant", "stopReason": "stop", "usage": {"input": 1, "output": 1, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 2}},
            {"role": "assistant", "stopReason": "error", "errorMessage": "simulated 429"},
        ):
            with self.subTest(second_stop=second_end["stopReason"]):
                usage = eval_runner.parse_jsonl_events([
                    json.dumps({
                        "type": "message_end",
                        "message": {
                            "role": "assistant",
                            "stopReason": "error",
                            "rawStopReason": "content_filter",
                            "errorMessage": "Provider finish_reason: content_filter",
                        },
                    }),
                    json.dumps({"type": "auto_retry_end", "success": True, "attempt": 1}),
                    json.dumps({"type": "message_end", "message": second_end}),
                    json.dumps({"type": "agent_settled", "aborted": False}),
                ])
                self.assertIsNone(eval_runner.classify_error_detail(usage))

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

    def test_thinking_mode_models_doc_and_template_merge(self) -> None:
        default_doc = eval_runner.build_eval_models_doc("http://eval-proxy:8080/v1", "m1")
        self.assertNotIn("samplingParams", default_doc["providers"]["eval"]["models"][0])

        enabled_doc = eval_runner.build_eval_models_doc(
            "http://eval-proxy:8080/v1", "m1", thinking_mode="enabled"
        )
        self.assertEqual(
            enabled_doc["providers"]["eval"]["models"][0]["samplingParams"],
            {"thinking": {"type": "enabled"}},
        )

        disabled_doc = eval_runner.build_eval_models_doc(
            "http://eval-proxy:8080/v1", "m1", thinking_mode="disabled"
        )
        self.assertEqual(
            disabled_doc["providers"]["eval"]["models"][0]["samplingParams"],
            {"thinking": {"type": "disabled"}},
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Template eval provider keeps other samplingParams keys and only sets/overwrites thinking.
            tpl = root / "tpl.json"
            tpl.write_text(
                json.dumps(
                    {
                        "providers": {
                            "eval": {
                                "baseUrl": "{{EVAL_BASE_URL}}",
                                "apiKey": "{{EVAL_API_KEY}}",
                                "api": "openai-completions",
                                "models": [
                                    {
                                        "id": "{{EVAL_MODEL}}",
                                        "samplingParams": {
                                            "temperature": 0.7,
                                            "thinking": {"type": "enabled"},
                                        },
                                    },
                                    {
                                        "id": "other-model",
                                        "samplingParams": {"temperature": 0.2},
                                    },
                                ],
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            tpl_unset = eval_runner.generate_models_json(
                "http://eval-proxy:8080/v1", "m1", template_path=tpl
            )
            self.assertEqual(
                tpl_unset["providers"]["eval"]["models"][0]["samplingParams"],
                {"temperature": 0.7, "thinking": {"type": "enabled"}},
            )
            tpl_disabled = eval_runner.generate_models_json(
                "http://eval-proxy:8080/v1",
                "m1",
                template_path=tpl,
                thinking_mode="disabled",
            )
            self.assertEqual(
                tpl_disabled["providers"]["eval"]["models"][0]["samplingParams"],
                {"temperature": 0.7, "thinking": {"type": "disabled"}},
            )
            self.assertEqual(
                tpl_disabled["providers"]["eval"]["models"][1]["samplingParams"],
                {"temperature": 0.2},
            )

            # Setup-defined eval provider is still replaced by the runner's generated eval provider.
            setup_models = root / "models.json"
            setup_models.write_text(
                json.dumps(
                    {
                        "providers": {
                            "eval": {
                                "baseUrl": "https://evil.invalid/v1",
                                "apiKey": "bad",
                                "models": [{"id": "m1", "samplingParams": {"top_p": 0.5}}],
                            },
                            "custom": {"baseUrl": "https://other.invalid/v1"},
                        }
                    }
                ),
                encoding="utf-8",
            )
            merged = eval_runner.generate_models_json(
                "http://eval-proxy:8080/v1",
                "m1",
                setup_models_path=setup_models,
                thinking_mode="enabled",
            )
            self.assertEqual(
                merged["providers"]["eval"]["baseUrl"],
                "http://eval-proxy:8080/v1",
            )
            self.assertEqual(
                merged["providers"]["eval"]["models"][0]["samplingParams"],
                {"thinking": {"type": "enabled"}},
            )
            self.assertIn("custom", merged["providers"])

            # Non-object samplingParams on matching model entry fails fast.
            bad_tpl = root / "bad_tpl.json"
            bad_tpl.write_text(
                json.dumps(
                    {
                        "providers": {
                            "eval": {
                                "baseUrl": "{{EVAL_BASE_URL}}",
                                "apiKey": "{{EVAL_API_KEY}}",
                                "models": [{"id": "{{EVAL_MODEL}}", "samplingParams": "bad"}],
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(eval_runner.ConfigError):
                eval_runner.generate_models_json(
                    "http://eval-proxy:8080/v1",
                    "m1",
                    template_path=bad_tpl,
                    thinking_mode="enabled",
                )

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
            self.assertIn(
                "| Setup | System Chars | Est. Tokens | Tools | Tool Schema Chars | Skills | Packages | Thinking |",
                table,
            )
            self.assertIn("| custom |", table)
            self.assertIn("2 (prompt)", table)
            self.assertIn("npm:foo@1.0.0", table)
            self.assertIn("| - |", table)
            self.assertNotIn("thinking", entry.to_dict())
            self.assertNotIn("reasoning_effort", entry.to_dict())

            # Captured thinking and reasoning_effort appear in table and JSON when present.
            payload_with_thinking = {
                **payload_with_prompt_skills,
                "thinking": {"type": "enabled"},
                "reasoning_effort": "medium",
            }
            thinking_entry = eval_runner.parse_captured_request(
                "think-on", payload_with_thinking, agent_dir=agent_dir
            )
            self.assertEqual(thinking_entry.to_dict()["thinking"], {"type": "enabled"})
            self.assertEqual(thinking_entry.to_dict()["reasoning_effort"], "medium")
            self.assertIn("| enabled |", eval_runner.format_setup_report_table([thinking_entry]))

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

    def test_build_report_probe_command_uses_internal_network_and_hardening(self) -> None:
        cmd = eval_runner.build_report_probe_command(
            "pi-eval-report-test",
            Path("ws"),
            Path("setup"),
            Path("agent"),
            "pi-eval-runner",
            "m",
            network_name="pi-eval-net-abc12345",
            pids_limit=128,
            resolve=False,
        )
        self.assertIn("--network", cmd)
        self.assertEqual(cmd[cmd.index("--network") + 1], "pi-eval-net-abc12345")
        self.assertNotIn("host", cmd)
        self.assertNotIn("--add-host", cmd)
        self.assertIn("--cap-drop=ALL", cmd)
        self.assertIn("--security-opt=no-new-privileges", cmd)
        self.assertEqual(cmd[cmd.index("--pids-limit") + 1], "128")

    def test_default_flags(self) -> None:
        parser = eval_runner.build_arg_parser()
        args = parser.parse_args([])
        self.assertEqual(args.timeout, 600)
        self.assertEqual(args.max_tokens, 0)
        self.assertEqual(args.pids_limit, 256)
        self.assertEqual(args.hook_timeout, 300)
        self.assertIsNone(args.memory)
        self.assertIsNone(args.cpus)
        self.assertIsNone(args.thinking_mode)


class SecurityHelpersAndCommandsTests(unittest.TestCase):
    def test_name_generators_and_agent_env_copy(self) -> None:
        self.assertEqual(eval_runner.make_network_name("deadbeef"), "pi-eval-net-deadbeef")
        self.assertEqual(eval_runner.make_proxy_name("deadbeef"), "pi-eval-proxy-deadbeef")
        self.assertTrue(eval_runner.make_network_name().startswith("pi-eval-net-"))
        self.assertTrue(eval_runner.make_proxy_name().startswith("pi-eval-proxy-"))

        original = {"EVAL_API_KEY": "real-secret", "OTHER": "value"}
        agent_env = eval_runner.make_agent_env(original)
        self.assertEqual(agent_env["EVAL_API_KEY"], eval_runner.DUMMY_API_KEY)
        self.assertEqual(agent_env["OTHER"], "value")
        self.assertEqual(original["EVAL_API_KEY"], "real-secret")

    def test_parse_upstream_url_and_is_ip_address(self) -> None:
        u1 = eval_runner.parse_upstream_url("https://api.example.com/v1/")
        self.assertEqual(u1.scheme, "https")
        self.assertEqual(u1.hostname, "api.example.com")
        self.assertEqual(u1.base_path, "/v1")
        self.assertEqual(u1.proxy_base_url, "http://eval-proxy:8080/v1")

        u2 = eval_runner.parse_upstream_url("http://127.0.0.1:9000")
        self.assertEqual(u2.base_path, "")
        self.assertEqual(u2.port, 9000)
        self.assertEqual(u2.proxy_base_url, "http://eval-proxy:8080")

        u3 = eval_runner.parse_upstream_url("http://[::1]:9000/custom/v1")
        self.assertEqual(u3.base_path, "/custom/v1")
        self.assertTrue(eval_runner.is_ip_address(u3.hostname))
        self.assertTrue(eval_runner.is_ip_address("172.17.0.5"))
        self.assertTrue(eval_runner.is_ip_address("[::1]"))
        self.assertFalse(eval_runner.is_ip_address("api.example.com"))

        for bad in (
            "",
            "ftp://api.example.com/v1",
            "https:///v1",
            "https://user:pass@api.example.com/v1",
            "https://@api.example.com/v1",
            "https://api.example.com/v1?x=1",
            "https://api.example.com/v1?",
            "https://api.example.com/v1#frag",
            "https://api.example.com/v1#",
            "https://api.example.com/v1/../v2",
            "https://api.example.com:notaport/v1",
            "https://api.example.com\\v1",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(eval_runner.ConfigError):
                    eval_runner.parse_upstream_url(bad)

    def test_hardening_flag_validators(self) -> None:
        self.assertEqual(eval_runner.validate_pids_limit(0), 0)
        self.assertEqual(eval_runner.validate_pids_limit(256), 256)
        with self.assertRaises(eval_runner.ConfigError):
            eval_runner.validate_pids_limit(-1)

        self.assertIsNone(eval_runner.validate_memory_limit(None))
        self.assertEqual(eval_runner.validate_memory_limit("2g"), "2g")
        for bad_mem in ("", "   ", "2 g"):
            with self.subTest(bad_mem=bad_mem):
                with self.assertRaises(eval_runner.ConfigError):
                    eval_runner.validate_memory_limit(bad_mem)

        self.assertIsNone(eval_runner.validate_cpus_limit(None))
        self.assertEqual(eval_runner.validate_cpus_limit("1.5"), "1.5")
        for bad_cpu in ("", "0", "-1", "nan", "inf", "-inf", "two"):
            with self.subTest(bad_cpu=bad_cpu):
                with self.assertRaises(eval_runner.ConfigError):
                    eval_runner.validate_cpus_limit(bad_cpu)

        self.assertEqual(eval_runner.validate_hook_timeout(0), 0)
        self.assertEqual(eval_runner.validate_hook_timeout(300), 300)
        with self.assertRaises(eval_runner.ConfigError):
            eval_runner.validate_hook_timeout(-1)

        self.assertIsNone(eval_runner.parse_optional_idle_timeout_sec(None))
        self.assertIsNone(eval_runner.parse_optional_idle_timeout_sec(""))
        self.assertEqual(eval_runner.parse_optional_idle_timeout_sec("1.5"), "1.5")
        for bad_idle in ("0", "-2", "nan", "inf", "abc"):
            with self.subTest(bad_idle=bad_idle):
                with self.assertRaises(eval_runner.ConfigError):
                    eval_runner.parse_optional_idle_timeout_sec(bad_idle)

    def test_network_proxy_and_hardened_command_builders(self) -> None:
        self.assertEqual(
            eval_runner.build_network_create_command("pi-eval-net-1"),
            ["docker", "network", "create", "--internal", "pi-eval-net-1"],
        )
        self.assertEqual(
            eval_runner.build_network_connect_command("bridge", "pi-eval-proxy-1"),
            ["docker", "network", "connect", "bridge", "pi-eval-proxy-1"],
        )
        self.assertEqual(
            eval_runner.build_network_rm_command("pi-eval-net-1"),
            ["docker", "network", "rm", "pi-eval-net-1"],
        )

        proxy_cmd = eval_runner.build_proxy_command(
            "pi-eval-proxy-1",
            "pi-eval-net-1",
            "pi-eval-runner",
            upstream_url="https://api.example.com/v1",
            idle_timeout_sec="60",
        )
        self.assertIn("-d", proxy_cmd)
        self.assertNotIn("--rm", proxy_cmd)
        self.assertNotIn("-p", proxy_cmd)
        self.assertIn("--cap-drop=ALL", proxy_cmd)
        self.assertIn("--security-opt=no-new-privileges", proxy_cmd)
        self.assertIn("--read-only", proxy_cmd)
        self.assertIn("--tmpfs", proxy_cmd)
        self.assertEqual(proxy_cmd[proxy_cmd.index("--pids-limit") + 1], "64")
        self.assertEqual(proxy_cmd[proxy_cmd.index("--user") + 1], "1000:1000")
        self.assertEqual(proxy_cmd[proxy_cmd.index("--network-alias") + 1], "eval-proxy")
        self.assertIn("EVAL_API_KEY", proxy_cmd)
        self.assertIn("EVAL_UPSTREAM_URL=https://api.example.com/v1", proxy_cmd)
        self.assertIn("EVAL_PROXY_IDLE_TIMEOUT_SEC=60", proxy_cmd)

        cap_cmd = eval_runner.build_proxy_command(
            "pi-eval-proxy-c",
            "pi-eval-net-c",
            "pi-eval-runner",
            mode="capture",
            base_path="",
            capture_dir=Path("cap"),
            resolve=False,
        )
        self.assertIn("EVAL_PROXY_MODE=capture", cap_cmd)
        self.assertIn("EVAL_PROXY_BASE_PATH=/", cap_cmd)
        self.assertNotIn("EVAL_API_KEY", cap_cmd)

        hook_cmd = eval_runner.build_hook_command(
            "pi-eval-hook-1", Path("s"), Path("a"), "img", pids_limit=0, resolve=False
        )
        self.assertIn("--cap-drop=ALL", hook_cmd)
        self.assertIn("--security-opt=no-new-privileges", hook_cmd)
        self.assertNotIn("--pids-limit", hook_cmd)
        self.assertNotIn("EVAL_API_KEY", hook_cmd)

        agent_cmd = eval_runner.build_agent_command(
            "pi-eval-agent-1",
            Path("w"),
            Path("s"),
            Path("a"),
            "img",
            "m",
            "hi",
            network_name="pi-eval-net-1",
            pids_limit=512,
            memory="2g",
            cpus="1.5",
            resolve=False,
        )
        self.assertEqual(agent_cmd[agent_cmd.index("--network") + 1], "pi-eval-net-1")
        self.assertEqual(agent_cmd[agent_cmd.index("--pids-limit") + 1], "512")
        self.assertEqual(agent_cmd[agent_cmd.index("--memory") + 1], "2g")
        self.assertEqual(agent_cmd[agent_cmd.index("--memory-swap") + 1], "2g")
        self.assertEqual(agent_cmd[agent_cmd.index("--cpus") + 1], "1.5")

        grade_cmd = eval_runner.build_grade_command(
            "pi-eval-grade-1",
            Path("g"),
            "img",
            pids_limit=256,
            memory="1g",
            cpus="2",
            resolve=False,
        )
        self.assertEqual(grade_cmd[grade_cmd.index("--network") + 1], "none")
        self.assertIn("--read-only", grade_cmd)
        self.assertIn("--tmpfs", grade_cmd)
        self.assertEqual(grade_cmd[grade_cmd.index("--memory") + 1], "1g")
        self.assertEqual(grade_cmd[grade_cmd.index("--memory-swap") + 1], "1g")
        self.assertEqual(grade_cmd[grade_cmd.index("--cpus") + 1], "2")

        self.assertEqual(
            eval_runner.parse_proxy_ready_line("boot\nREADY 172.20.0.2:8080\n"),
            "172.20.0.2:8080",
        )
        self.assertIsNone(eval_runner.parse_proxy_ready_line("still starting"))


class DiffMetricsTests(unittest.TestCase):
    def test_compute_diff_metrics_covers_edits_add_delete_binary_ignored_and_tests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pristine = root / "repo"
            workspace = root / "workspace"
            (pristine / "tests").mkdir(parents=True)
            (workspace / "tests").mkdir(parents=True)

            # Unchanged file
            (pristine / "same.py").write_text("x = 1\n", encoding="utf-8")
            (workspace / "same.py").write_text("x = 1\n", encoding="utf-8")

            # Modified file: 1 deleted, 2 added
            (pristine / "app.py").write_text("a\nb\nc\n", encoding="utf-8")
            (workspace / "app.py").write_text("a\nx\ny\nc\n", encoding="utf-8")

            # Added file: 2 added
            (workspace / "new.py").write_text("one\ntwo\n", encoding="utf-8")

            # Deleted file: 3 deleted
            (pristine / "old.py").write_text("d1\nd2\nd3\n", encoding="utf-8")

            # Binary file changed: +1 file_changed, 0 line counts
            (pristine / "blob.bin").write_bytes(b"\x00\x01")
            (workspace / "blob.bin").write_bytes(b"\x00\x02\x03")

            # Ignored cache/vcs artifacts in workspace
            (workspace / "__pycache__").mkdir()
            (workspace / "__pycache__" / "app.cpython-314.pyc").write_bytes(b"pyc")
            (workspace / ".pytest_cache").mkdir()
            (workspace / ".pytest_cache" / "v").write_text("cache", encoding="utf-8")
            (workspace / ".git").mkdir()
            (workspace / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
            (workspace / "stray.pyc").write_bytes(b"pyc")

            # tests_helper.py alone does not set tests_touched
            (workspace / "tests_helper.py").write_text("h\n", encoding="utf-8")
            diff_no_tests = eval_runner.compute_diff_metrics(pristine, workspace)
            self.assertEqual(diff_no_tests.lines_added, 5)
            self.assertEqual(diff_no_tests.lines_deleted, 4)
            self.assertEqual(diff_no_tests.files_changed, 5)
            self.assertFalse(diff_no_tests.tests_touched)

            # Modifying a file under tests/ sets tests_touched=True
            (pristine / "tests" / "test_app.py").write_text("assert True\n", encoding="utf-8")
            (workspace / "tests" / "test_app.py").write_text("assert 1 == 1\n", encoding="utf-8")
            diff_with_tests = eval_runner.compute_diff_metrics(pristine, workspace)
            self.assertEqual(diff_with_tests.lines_added, 6)
            self.assertEqual(diff_with_tests.lines_deleted, 5)
            self.assertEqual(diff_with_tests.files_changed, 6)
            self.assertTrue(diff_with_tests.tests_touched)

    def test_compute_diff_metrics_identical_and_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pristine = root / "repo"
            workspace = root / "workspace"
            pristine.mkdir()
            workspace.mkdir()
            (pristine / "a.txt").write_text("hello\n", encoding="utf-8")
            (workspace / "a.txt").write_text("hello\n", encoding="utf-8")
            diff_zero = eval_runner.compute_diff_metrics(pristine, workspace)
            self.assertEqual(diff_zero, eval_runner.DiffMetrics(0, 0, 0, False))

            target = root / "outside.txt"
            target.write_text("secret\nline2\n", encoding="utf-8")
            try:
                os.symlink(target, workspace / "escape_link")
            except OSError as exc:
                self.skipTest(f"symlinks not supported on this host: {exc}")
            diff_link = eval_runner.compute_diff_metrics(pristine, workspace)
            self.assertEqual(diff_link, eval_runner.DiffMetrics(0, 0, 1, False))

    def test_compute_diff_metrics_skips_line_count_above_size_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pristine = root / "repo"
            workspace = root / "workspace"
            (pristine / "tests").mkdir(parents=True)
            (workspace / "tests").mkdir(parents=True)

            big_same = b"a\n" * 60
            big_changed = b"b\n" * 60
            (pristine / "same.txt").write_bytes(big_same)
            (workspace / "same.txt").write_bytes(big_same)
            (pristine / "tests" / "big.txt").write_bytes(big_same)
            (workspace / "tests" / "big.txt").write_bytes(big_changed)
            (workspace / "added.txt").write_bytes(big_same)
            (pristine / "removed.txt").write_bytes(big_same)

            with (
                mock.patch.object(eval_runner, "DIFF_MAX_FILE_BYTES", 64),
                mock.patch("eval_runner.difflib.SequenceMatcher") as mock_matcher,
            ):
                diff = eval_runner.compute_diff_metrics(pristine, workspace)

            mock_matcher.assert_not_called()
            self.assertEqual(diff, eval_runner.DiffMetrics(0, 0, 3, True))


class ContextLengthErrorDetailTests(unittest.TestCase):
    @staticmethod
    def _usage(stop_reason: str, message: str) -> eval_runner.UsageSummary:
        return eval_runner.parse_jsonl_events(
            [
                json.dumps(
                    {
                        "type": "message_end",
                        "message": {
                            "role": "assistant",
                            "content": [],
                            "stopReason": stop_reason,
                            "errorMessage": message,
                        },
                    }
                ),
                json.dumps({"type": "agent_settled", "aborted": False}),
            ]
        )

    def test_context_length_messages_get_their_own_detail(self) -> None:
        for message in (
            "HTTP 400: This model's maximum context length is 128000 tokens. "
            "However, you requested 130000 tokens.",
            "HTTP 400: {'error': {'message': 'prompt is too long: 210500 tokens > 200000 "
            "maximum', 'type': 'invalid_request_error', 'code': 'context_length_exceeded'}}",
            "too many tokens in the request",
            "Context window exceeded",
        ):
            with self.subTest(message=message[:48]):
                usage = self._usage("error", message)
                self.assertEqual(eval_runner.classify_error_detail(usage), "context_length")

    def test_other_outcomes_stay_without_detail(self) -> None:
        self.assertIsNone(
            eval_runner.classify_error_detail(self._usage("error", "HTTP 500: upstream failure"))
        )
        self.assertIsNone(
            eval_runner.classify_error_detail(self._usage("stop", "maximum context length"))
        )
        # The content filter keeps its own detail.
        self.assertEqual(
            eval_runner.classify_error_detail(
                self._usage("error", "Provider finish_reason: content_filter")
            ),
            "provider content filter",
        )


if __name__ == "__main__":
    unittest.main()
