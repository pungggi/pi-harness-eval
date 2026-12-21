"""Real Docker integration test for --report-setups (skipped unless RUN_DOCKER_TESTS=1)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_SETUPS = REPO_ROOT / "tests" / "fixtures" / "setups"
BASE_IMAGE = os.environ.get("PI_EVAL_BASE_IMAGE", "pi-eval-runner")


@unittest.skipUnless(
    os.environ.get("RUN_DOCKER_TESTS") == "1",
    "Set RUN_DOCKER_TESTS=1 to run Docker integration tests",
)
class DockerSetupReportTests(unittest.TestCase):
    def test_report_setups_with_real_image_and_no_api_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report_json = Path(tmp) / "report.json"
            env = os.environ.copy()
            env.pop("EVAL_API_KEY", None)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "eval_runner.py"),
                    "--report-setups",
                    "--report-json",
                    str(report_json),
                    "--image",
                    BASE_IMAGE,
                    "--setups-dir",
                    str(FIXTURES_SETUPS),
                    "--setups",
                    "stock-pi,report-setup",
                ],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("stock-pi", proc.stdout)
            self.assertIn("report-setup", proc.stdout)
            self.assertTrue(report_json.is_file())

            raw_json = report_json.read_text(encoding="utf-8")
            self.assertNotIn("Authorization", raw_json)
            self.assertNotIn("report-dummy", raw_json)

            data = json.loads(raw_json)
            by_setup = {entry["setup"]: entry for entry in data["setups"]}
            self.assertEqual(set(by_setup.keys()), {"stock-pi", "report-setup"})

            stock = by_setup["stock-pi"]
            custom = by_setup["report-setup"]
            self.assertEqual(stock["tools"], 4)
            self.assertTrue(stock["system_prompt_text"].strip())
            self.assertGreater(stock["system_prompt_chars"], 0)
            self.assertEqual(len(stock["tool_names"]), 4)
            self.assertEqual(stock["skills"], 0)

            self.assertEqual(custom["tools"], 4)
            self.assertGreater(
                custom["system_prompt_chars"], stock["system_prompt_chars"]
            )
            self.assertEqual(custom["skills"], 1)
            self.assertEqual(custom["skills_source"], "prompt")

            leftover_c = subprocess.run(
                ["docker", "ps", "-a", "--filter", "name=pi-eval-", "--format", "{{.Names}}"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(leftover_c.stdout.strip(), "", f"Leftover containers: {leftover_c.stdout}")
            leftover_n = subprocess.run(
                ["docker", "network", "ls", "--filter", "name=pi-eval-net-", "--format", "{{.Name}}"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(leftover_n.stdout.strip(), "", f"Leftover networks: {leftover_n.stdout}")

    def test_report_setups_thinking_mode_capture(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env.pop("EVAL_API_KEY", None)

            for label, extra_args, expected_cell, expected_thinking in (
                ("default", [], "| - |", None),
                ("enabled", ["--thinking-mode", "enabled"], "| enabled |", {"type": "enabled"}),
                ("disabled", ["--thinking-mode", "disabled"], "| disabled |", {"type": "disabled"}),
            ):
                with self.subTest(thinking_mode=label):
                    report_json = Path(tmp) / f"report_{label}.json"
                    proc = subprocess.run(
                        [
                            sys.executable,
                            str(REPO_ROOT / "eval_runner.py"),
                            "--report-setups",
                            "--report-json",
                            str(report_json),
                            "--image",
                            BASE_IMAGE,
                            "--setups-dir",
                            str(FIXTURES_SETUPS),
                            "--setups",
                            "stock-pi",
                            *extra_args,
                        ],
                        cwd=tmp,
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=180,
                        check=False,
                    )
                    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                    self.assertIn("| Thinking |", proc.stdout)
                    self.assertIn(expected_cell, proc.stdout)
                    data = json.loads(report_json.read_text(encoding="utf-8"))
                    entry = data["setups"][0]
                    if expected_thinking is None:
                        self.assertNotIn("thinking", entry)
                    else:
                        self.assertEqual(entry.get("thinking"), expected_thinking)

            leftover_c = subprocess.run(
                ["docker", "ps", "-a", "--filter", "name=pi-eval-", "--format", "{{.Names}}"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(leftover_c.stdout.strip(), "", f"Leftover containers: {leftover_c.stdout}")
            leftover_n = subprocess.run(
                ["docker", "network", "ls", "--filter", "name=pi-eval-net-", "--format", "{{.Name}}"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(leftover_n.stdout.strip(), "", f"Leftover networks: {leftover_n.stdout}")


if __name__ == "__main__":
    unittest.main()
