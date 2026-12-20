"""Real Docker integration tests using the stub image (skipped unless RUN_DOCKER_TESTS=1)."""

from __future__ import annotations

import csv
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"
STUB_DIR = REPO_ROOT / "tests" / "stub"
STUB_IMAGE = os.environ.get("PI_EVAL_STUB_IMAGE", "pi-eval-stub")
BASE_IMAGE = os.environ.get("PI_EVAL_BASE_IMAGE", "pi-eval-runner")


@unittest.skipUnless(
    os.environ.get("RUN_DOCKER_TESTS") == "1",
    "Set RUN_DOCKER_TESTS=1 to run Docker integration tests",
)
class DockerStubIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        inspect = subprocess.run(
            ["docker", "image", "inspect", STUB_IMAGE],
            capture_output=True,
            text=True,
            check=False,
        )
        if inspect.returncode != 0:
            build = subprocess.run(
                [
                    "docker",
                    "build",
                    "--build-arg",
                    f"BASE_IMAGE={BASE_IMAGE}",
                    "-t",
                    STUB_IMAGE,
                    str(STUB_DIR),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if build.returncode != 0:
                raise RuntimeError(
                    f"Failed to build stub image {STUB_IMAGE}:\n{build.stdout}\n{build.stderr}"
                )

    @staticmethod
    def _logs_dump(workdir: Path, limit: int = 40) -> str:
        """Return the runner's log files, so a failed assertion shows why."""
        logs_dir = workdir / "logs"
        parts: list[str] = []
        if logs_dir.is_dir():
            for log_file in sorted(logs_dir.rglob("*")):
                if not log_file.is_file():
                    continue
                lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
                shown = lines[:limit]
                more = len(lines) - len(shown)
                header = f"--- {log_file.relative_to(logs_dir)} ({len(lines)} lines)"
                if more > 0:
                    header += f", first {limit} shown"
                parts.append(header)
                parts.extend(shown)
        return "\n".join(parts)

    def test_stub_modes_scrubbing_isolation_and_resume(self) -> None:
        dummy_key = "dummy-integration-key-xyz123"
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            results_csv = workdir / "results.csv"
            env = os.environ.copy()
            env["EVAL_API_KEY"] = dummy_key

            proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "eval_runner.py"),
                    "--image",
                    STUB_IMAGE,
                    "--setups-dir",
                    str(FIXTURES_DIR / "setups"),
                    "--tasks-dir",
                    str(FIXTURES_DIR / "stub_tasks"),
                    "--results",
                    str(results_csv),
                    "--setups",
                    "stock-pi,setup-assert,setup-cheat,setup-noop,setup-hang,setup-error,setup-crash",
                    "--passes",
                    "1",
                    "--timeout",
                    "15",
                ],
                cwd=workdir,
                env=env,
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertTrue(results_csv.exists())

            csv_raw = results_csv.read_text(encoding="utf-8")
            self.assertNotIn(dummy_key, csv_raw)
            self.assertNotIn(dummy_key, proc.stdout)
            self.assertNotIn(dummy_key, proc.stderr)

            with results_csv.open("r", encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))

            by_setup = {row["setup"]: row for row in rows}
            self.assertEqual(
                set(by_setup.keys()),
                {
                    "stock-pi",
                    "setup-assert",
                    "setup-cheat",
                    "setup-noop",
                    "setup-hang",
                    "setup-error",
                    "setup-crash",
                },
            )
            self.assertEqual(by_setup["stock-pi"]["status"], "passed", self._logs_dump(workdir))
            self.assertEqual(by_setup["stock-pi"]["passed"], "true")
            self.assertEqual(by_setup["stock-pi"]["model"], "deepseek-v4.1-flash")
            self.assertEqual(by_setup["stock-pi"]["pi_version"], "1.10.0")
            self.assertEqual(by_setup["setup-assert"]["status"], "passed", self._logs_dump(workdir))
            self.assertEqual(by_setup["setup-assert"]["passed"], "true")
            self.assertEqual(by_setup["setup-cheat"]["status"], "failed", self._logs_dump(workdir))
            self.assertEqual(by_setup["setup-cheat"]["passed"], "false")
            self.assertEqual(by_setup["setup-noop"]["status"], "failed", self._logs_dump(workdir))
            self.assertEqual(by_setup["setup-noop"]["passed"], "false")
            self.assertEqual(by_setup["setup-hang"]["status"], "timeout", self._logs_dump(workdir))
            self.assertEqual(by_setup["setup-hang"]["passed"], "false")
            self.assertEqual(by_setup["setup-error"]["status"], "error", self._logs_dump(workdir))
            self.assertEqual(by_setup["setup-error"]["passed"], "false")
            self.assertEqual(by_setup["setup-crash"]["status"], "error", self._logs_dump(workdir))

            logs_dir = workdir / "logs"
            for log_file in logs_dir.rglob("*.log"):
                content = log_file.read_text(encoding="utf-8", errors="replace")
                self.assertNotIn(dummy_key, content, f"Key leaked in {log_file}")

            hang_log = (logs_dir / "setup-hang" / "sample_bugfix_pass1.log").read_text(
                encoding="utf-8"
            )
            self.assertIn("message_update", hang_log)

            # Resume skips completed setups (passed, failed, timeout) and exits 0
            proc_resume = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "eval_runner.py"),
                    "--image",
                    STUB_IMAGE,
                    "--setups-dir",
                    str(FIXTURES_DIR / "setups"),
                    "--tasks-dir",
                    str(FIXTURES_DIR / "stub_tasks"),
                    "--results",
                    str(results_csv),
                    "--setups",
                    "stock-pi,setup-assert,setup-noop,setup-hang",
                    "--passes",
                    "1",
                    "--timeout",
                    "5",
                ],
                cwd=workdir,
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertEqual(proc_resume.returncode, 0, proc_resume.stdout + proc_resume.stderr)
            self.assertIn("already completed", proc_resume.stdout)

            # Error rows are retried on resume
            proc_retry = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "eval_runner.py"),
                    "--image",
                    STUB_IMAGE,
                    "--setups-dir",
                    str(FIXTURES_DIR / "setups"),
                    "--tasks-dir",
                    str(FIXTURES_DIR / "stub_tasks"),
                    "--results",
                    str(results_csv),
                    "--setups",
                    "setup-error",
                    "--passes",
                    "1",
                    "--timeout",
                    "5",
                ],
                cwd=workdir,
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertEqual(proc_retry.returncode, 1, proc_retry.stdout + proc_retry.stderr)
            with results_csv.open("r", encoding="utf-8", newline="") as fh:
                rows_after = list(csv.DictReader(fh))
            error_rows = [r for r in rows_after if r["setup"] == "setup-error"]
            self.assertEqual(len(error_rows), 2)

    def test_budget_cap_kills_and_resumes(self) -> None:
        dummy_key = "dummy-budget-key-abc"
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            results_csv = workdir / "results.csv"
            env = os.environ.copy()
            env["EVAL_API_KEY"] = dummy_key

            proc = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "eval_runner.py"),
                    "--image",
                    STUB_IMAGE,
                    "--setups-dir",
                    str(FIXTURES_DIR / "setups"),
                    "--tasks-dir",
                    str(FIXTURES_DIR / "stub_tasks"),
                    "--results",
                    str(results_csv),
                    "--setups",
                    "setup-budget",
                    "--passes",
                    "1",
                    "--timeout",
                    "20",
                    "--max-tokens",
                    "200",
                ],
                cwd=workdir,
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("Budget overruns: 1 run(s).", proc.stdout)

            with results_csv.open("r", encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row["status"], "budget", self._logs_dump(workdir))
            self.assertEqual(row["passed"], "false")
            self.assertEqual(row["input_tokens"], "400")
            self.assertEqual(row["output_tokens"], "100")
            self.assertEqual(row["cache_read_tokens"], "200")
            self.assertEqual(row["cache_write_tokens"], "50")
            self.assertLess(float(row["duration_sec"]), 19.0)
            grade_log = workdir / "logs" / "setup-budget" / "sample_bugfix_pass1.grade.log"
            self.assertFalse(grade_log.exists())

            # Second invocation skips budget row because it is completed.
            proc_resume = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "eval_runner.py"),
                    "--image",
                    STUB_IMAGE,
                    "--setups-dir",
                    str(FIXTURES_DIR / "setups"),
                    "--tasks-dir",
                    str(FIXTURES_DIR / "stub_tasks"),
                    "--results",
                    str(results_csv),
                    "--setups",
                    "setup-budget",
                    "--passes",
                    "1",
                    "--timeout",
                    "20",
                    "--max-tokens",
                    "200",
                ],
                cwd=workdir,
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertEqual(proc_resume.returncode, 0, proc_resume.stdout + proc_resume.stderr)
            self.assertIn("already completed", proc_resume.stdout)


if __name__ == "__main__":
    unittest.main()
