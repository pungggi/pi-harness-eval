"""Unit tests for eval_runner pure-Python logic."""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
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
                "stock-pi,task_01,1,true,12.3,100,20,passed,50,10,160",
            )
            self.assertEqual(
                lines[2],
                "custom,task_01,1,false,5.0,40,5,failed,0,0,40",
            )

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
            "| Setup | Pass Rate | Runs | Avg Time | Timeouts | Avg Tokens | Delta vs. stock-pi |",
        )
        # fast-setup (100%, 6.0s), tie-a (100%, 8.0s), tie-b (100%, 8.0s), stock-pi (33.3%, 110.0s)
        self.assertIn("| fast-setup | 100.0% | 2 | 6.0s | 0 | 125 | +66.7 pp |", lines[2])
        self.assertIn("| tie-a | 100.0% | 1 | 8.0s | 0 | 20 | +66.7 pp |", lines[3])
        self.assertIn("| tie-b | 100.0% | 1 | 8.0s | 0 | 20 | +66.7 pp |", lines[4])
        self.assertIn("| stock-pi | 33.3% | 3 | 110.0s | 1 | 167 | baseline |", lines[5])
        self.assertIn("Excluded 1 error row(s): fast-setup/t1#pass3.", table)

    def test_summary_without_stock_pi_shows_na(self) -> None:
        rows = [
            eval_runner.ResultRow("custom", "t1", 1, True, 4.0, 50, 10, "passed"),
        ]
        table = eval_runner.format_summary(rows)
        self.assertIn("| custom | 100.0% | 1 | 4.0s | 0 | 60 | n/a |", table)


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


if __name__ == "__main__":
    unittest.main()
