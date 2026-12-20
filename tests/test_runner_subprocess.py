"""Subprocess and fake-docker tests for eval_runner CLI."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

import eval_runner

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_TASK = REPO_ROOT / "tests" / "fixtures" / "stub_tasks" / "sample_bugfix"


FAKE_DOCKER_SCRIPT = r'''#!/usr/bin/env python3
import json
import os
import sys
import time
from pathlib import Path

args = sys.argv[1:]
log_path = os.environ.get("FAKE_DOCKER_LOG")
if log_path:
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"args": args, "has_key": "EVAL_API_KEY" in os.environ}) + "\n")

mode = os.environ.get("FAKE_DOCKER_MODE", "normal")

if not args:
    sys.exit(1)

sub = args[0]
if sub == "info":
    if mode == "no_docker":
        sys.stderr.write("Cannot connect to Docker daemon\n")
        sys.exit(1)
    sys.exit(0)

if sub == "image" and len(args) >= 2 and args[1] == "inspect":
    if mode == "no_image":
        sys.exit(1)
    sys.exit(0)

if sub == "ps":
    if mode == "running_container":
        print("pi-eval-existing-run")
    sys.exit(0)

if sub == "kill":
    pid_dir = os.environ.get("FAKE_DOCKER_PID_DIR")
    if pid_dir and len(args) >= 2:
        pid_file = Path(pid_dir) / f"{args[1]}.pid"
        if pid_file.exists():
            try:
                pid = int(pid_file.read_text(encoding="utf-8").strip())
                os.kill(pid, 15)
            except (OSError, ValueError):
                pass
    sys.exit(0)

if sub == "run":
    pid_dir = os.environ.get("FAKE_DOCKER_PID_DIR")
    if pid_dir and "--name" in args:
        name_idx = args.index("--name") + 1
        if name_idx < len(args):
            cname = args[name_idx]
            (Path(pid_dir) / f"{cname}.pid").write_text(str(os.getpid()), encoding="utf-8")
    if "--version" in args:
        print("1.10.0")
        sys.exit(0)

    if "--list-models" in args:
        if mode == "preflight_sleep":
            time.sleep(30)
            sys.exit(0)
        if mode == "no_model":
            print("provider  model  context  max-out  thinking  images")
            sys.exit(0)
        print("provider  model                context  max-out  thinking  images")
        print("eval      deepseek-v4.1-flash  1M       65.5K    yes       yes")
        sys.exit(0)

    if "/pi-setup/hooks/setup.sh" in args:
        if "EVAL_API_KEY" in os.environ and "-e" in args:
            # Verify caller did not pass -e EVAL_API_KEY to hook
            for idx, item in enumerate(args):
                if item == "-e" and idx + 1 < len(args) and args[idx + 1] == "EVAL_API_KEY":
                    sys.stderr.write("HOOK RECEIVED EVAL_API_KEY\n")
                    sys.exit(9)
        if mode == "hook_fail":
            sys.stderr.write("hook failed\n")
            sys.exit(2)
        sys.exit(0)

    if "/grade/test_hidden.sh" in args:
        if mode == "grade_timeout":
            print("grading starting", flush=True)
            time.sleep(30)
            sys.exit(0)
        if mode == "grade_error":
            sys.stderr.write("pytest internal error\n")
            sys.exit(3)
        # Check container name / setup from earlier args or workspace file
        grade_mount = next((a for a in args if "target=/grade" in a), "")
        src_part = grade_mount.split("src=", 1)[1].split(",", 1)[0]
        app_text = (Path(src_part) / "repo" / "app.py").read_text(encoding="utf-8")
        if "return a + b" in app_text:
            print("2 passed")
            sys.exit(0)
        print("2 failed")
        sys.exit(1)

    if "/usr/local/bin/eval-agent" in args:
        secret = os.environ.get("EVAL_API_KEY", "")
        ws_mount = next((a for a in args if "target=/workspace" in a), "")
        ws_src = Path(ws_mount.split("src=", 1)[1].split(",", 1)[0])
        setup_mount = next((a for a in args if "target=/pi-setup" in a), "")
        setup_name = Path(setup_mount.split("src=", 1)[1].split(",", 1)[0]).name

        if mode == "agent_timeout":
            print(json.dumps({"type": "session", "version": 3}), flush=True)
            print(
                json.dumps(
                    {
                        "type": "message_update",
                        "usage": {"input": 11, "output": 2, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 13},
                    }
                ),
                flush=True,
            )
            time.sleep(30)
            sys.exit(0)

        if mode == "agent_error_exit0" and setup_name != "stock-pi":
            print(json.dumps({"type": "session", "version": 3}))
            print(
                json.dumps(
                    {
                        "type": "message_end",
                        "message": {
                            "role": "assistant",
                            "stopReason": "error",
                            "usage": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 0},
                        },
                    }
                )
            )
            print(json.dumps({"type": "auto_retry_end", "success": False}))
            print(json.dumps({"type": "agent_settled", "aborted": False}))
            sys.exit(0)

        sys.stderr.write(f"debug secret={secret}\n")
        if setup_name == "stock-pi":
            app = ws_src / "app.py"
            app.write_text(app.read_text(encoding="utf-8").replace("return a - b", "return a + b"), encoding="utf-8")

        events = [
            {"type": "session", "version": 3},
            {"type": "message_start", "message": {"role": "system", "content": ""}},
            {"type": "message_end", "message": {"role": "system", "content": ""}},
            {"type": "message_start", "message": {"role": "user", "content": f"key={secret}"}},
            {"type": "message_end", "message": {"role": "user", "content": f"key={secret}"}},
            {"type": "message_start", "message": {"role": "assistant", "stopReason": "pending"}},
            {
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "stopReason": "stop",
                    "usage": {"input": 100, "output": 25, "cacheRead": 20, "cacheWrite": 5, "totalTokens": 150},
                },
            },
            {"type": "agent_settled", "aborted": False},
        ]
        for ev in events:
            print(json.dumps(ev))
        sys.exit(0)

sys.exit(1)
'''


def _install_fake_docker(bin_dir: Path) -> None:
    script = bin_dir / "fake_docker.py"
    script.write_text(FAKE_DOCKER_SCRIPT, encoding="utf-8", newline="\n")
    if sys.platform == "win32":
        cmd_path = bin_dir / "docker.cmd"
        cmd_path.write_text(
            f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n',
            encoding="utf-8",
        )
    else:
        exe_path = bin_dir / "docker"
        exe_path.write_text(
            f'#!/usr/bin/env sh\nexec "{sys.executable}" "{script}" "$@"\n',
            encoding="utf-8",
            newline="\n",
        )
        exe_path.chmod(0o755)


def _create_workspace_fixtures(root: Path) -> tuple[Path, Path]:
    setups_dir = root / "setups"
    tasks_dir = root / "tasks"
    (setups_dir / "stock-pi").mkdir(parents=True)
    (setups_dir / "custom" / "hooks").mkdir(parents=True)
    (setups_dir / "custom" / "hooks" / "setup.sh").write_text(
        "#!/usr/bin/env bash\nexit 0\n", encoding="utf-8", newline="\n"
    )
    shutil.copytree(FIXTURE_TASK, tasks_dir / "sample_bugfix")
    return setups_dir, tasks_dir


class RunnerSubprocessTests(unittest.TestCase):
    def _run_cli(
        self,
        args: list[str],
        cwd: Path,
        env_overrides: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env.pop("EVAL_API_KEY", None)
        pid_dir = cwd / ".fake_docker_pids"
        pid_dir.mkdir(exist_ok=True)
        env["FAKE_DOCKER_PID_DIR"] = str(pid_dir)
        if env_overrides:
            env.update(env_overrides)
        return subprocess.run(
            [sys.executable, str(REPO_ROOT / "eval_runner.py"), *args],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    def test_summary_only_without_results_exits_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proc = self._run_cli(["--summary-only"], Path(tmp))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("No results found", proc.stdout)

    def test_summary_only_prints_wilson_interval_and_per_task_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "results.csv"
            rows = [
                eval_runner.ResultRow("stock-pi", "task_01_bugfix", 1, True, 5.0, 10, 5, "passed"),
                eval_runner.ResultRow("stock-pi", "task_01_bugfix", 2, True, 6.0, 10, 5, "passed"),
                eval_runner.ResultRow("stock-pi", "task_01_bugfix", 3, False, 7.0, 10, 5, "failed"),
                eval_runner.ResultRow("heavy", "task_01_bugfix", 1, False, 8.0, 20, 5, "failed"),
            ]
            eval_runner.rewrite_clean_results(csv_path, rows)
            proc = self._run_cli(["--summary-only", "--results", str(csv_path)], Path(tmp))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("| stock-pi | 66.7 % [20.8, 93.9] |", proc.stdout)
            self.assertIn("- task_01_bugfix: passed 0/1 (heavy) to 2/3 (stock-pi)", proc.stdout)

    def test_missing_api_key_exits_two(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            proc = self._run_cli(
                ["--setups-dir", str(setups_dir), "--tasks-dir", str(tasks_dir)],
                root,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("EVAL_API_KEY", proc.stderr)

    def test_dry_run_without_key_exits_zero_and_prints_plan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            proc = self._run_cli(
                [
                    "--dry-run",
                    "--passes",
                    "2",
                    "--setups-dir",
                    str(setups_dir),
                    "--tasks-dir",
                    str(tasks_dir),
                ],
                root,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("Planned runs: 4 total (0 already completed, 4 to run)", proc.stdout)
            self.assertIn("hook:", proc.stdout)
            self.assertIn("agent:", proc.stdout)
            self.assertIn("grade:", proc.stdout)
            self.assertIn("src=<workspace-copy>", proc.stdout)
            self.assertIn("src=<fresh-agent-dir>", proc.stdout)
            self.assertIn("src=<grade-staging>", proc.stdout)

    def test_preflight_failures_exit_two(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            _install_fake_docker(bin_dir)
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            for mode in ("no_docker", "no_image", "running_container", "no_model"):
                with self.subTest(mode=mode):
                    proc = self._run_cli(
                        ["--passes", "1", "--setups-dir", str(setups_dir), "--tasks-dir", str(tasks_dir)],
                        root,
                        env_overrides={
                            "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                            "EVAL_API_KEY": "dummy-secret-key",
                            "FAKE_DOCKER_MODE": mode,
                        },
                    )
                    self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)

    def test_full_run_scrubbing_and_resume_with_fake_docker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            _install_fake_docker(bin_dir)
            docker_log = root / "docker_calls.jsonl"
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            secret = "super-secret-eval-key-999"

            env = {
                "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                "EVAL_API_KEY": secret,
                "EVAL_PRICE_INPUT": "1.0",
                "EVAL_PRICE_OUTPUT": "2.0",
                "FAKE_DOCKER_MODE": "agent_error_exit0",
                "FAKE_DOCKER_LOG": str(docker_log),
            }
            proc1 = self._run_cli(
                ["--passes", "1", "--setups-dir", str(setups_dir), "--tasks-dir", str(tasks_dir)],
                root,
                env_overrides=env,
            )
            # custom ended with error (exit 0 + stopReason error) -> runner exits 1
            self.assertEqual(proc1.returncode, 1, proc1.stdout + proc1.stderr)
            csv_text = (root / "results.csv").read_text(encoding="utf-8")
            self.assertNotIn(secret, csv_text)
            self.assertIn("stock-pi,sample_bugfix,1,true,", csv_text)
            self.assertIn(",passed,20,5,125,0.0001250000,0.0000500000,deepseek-v4.1-flash,1.10.0", csv_text)
            self.assertIn("custom,sample_bugfix,1,false,", csv_text)
            self.assertIn(",error,", csv_text)

            for log_file in (root / "logs").rglob("*.log"):
                self.assertNotIn(secret, log_file.read_text(encoding="utf-8"))

            # Resume in normal mode: stock-pi is skipped, custom (error) is retried
            docker_log.unlink()
            env["FAKE_DOCKER_MODE"] = "normal"
            proc2 = self._run_cli(
                ["--passes", "1", "--setups-dir", str(setups_dir), "--tasks-dir", str(tasks_dir)],
                root,
                env_overrides=env,
            )
            self.assertEqual(proc2.returncode, 0, proc2.stdout + proc2.stderr)
            calls = [json.loads(line)["args"] for line in docker_log.read_text(encoding="utf-8").splitlines()]
            agent_calls = [c for c in calls if "/usr/local/bin/eval-agent" in c]
            self.assertEqual(len(agent_calls), 1)
            self.assertIn("custom", " ".join(agent_calls[0]))

    def test_agent_timeout_kills_container_keeps_partial_log_and_skips_grading(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            _install_fake_docker(bin_dir)
            docker_log = root / "docker_calls.jsonl"
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            shutil.rmtree(setups_dir / "custom")

            proc = self._run_cli(
                [
                    "--passes",
                    "1",
                    "--timeout",
                    "1",
                    "--setups-dir",
                    str(setups_dir),
                    "--tasks-dir",
                    str(tasks_dir),
                ],
                root,
                env_overrides={
                    "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                    "EVAL_API_KEY": "dummy-secret",
                    "FAKE_DOCKER_MODE": "agent_timeout",
                    "FAKE_DOCKER_LOG": str(docker_log),
                },
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            csv_text = (root / "results.csv").read_text(encoding="utf-8")
            self.assertIn("stock-pi,sample_bugfix,1,false,", csv_text)
            self.assertIn(",timeout,", csv_text)

            partial_log = (root / "logs" / "stock-pi" / "sample_bugfix_pass1.log").read_text(encoding="utf-8")
            self.assertIn("message_update", partial_log)
            self.assertFalse((root / "logs" / "stock-pi" / "sample_bugfix_pass1.grade.log").exists())

            calls = [json.loads(line)["args"] for line in docker_log.read_text(encoding="utf-8").splitlines()]
            self.assertTrue(any(c[0] == "kill" and c[1].startswith("pi-eval-") for c in calls))
            self.assertFalse(any("/grade/test_hidden.sh" in c for c in calls))

    def test_grade_timeout_marks_failed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            _install_fake_docker(bin_dir)
            docker_log = root / "docker_calls.jsonl"
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            shutil.rmtree(setups_dir / "custom")

            proc = self._run_cli(
                [
                    "--passes",
                    "1",
                    "--grade-timeout",
                    "1",
                    "--setups-dir",
                    str(setups_dir),
                    "--tasks-dir",
                    str(tasks_dir),
                ],
                root,
                env_overrides={
                    "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                    "EVAL_API_KEY": "dummy-secret",
                    "FAKE_DOCKER_MODE": "grade_timeout",
                    "FAKE_DOCKER_LOG": str(docker_log),
                },
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            csv_text = (root / "results.csv").read_text(encoding="utf-8")
            self.assertIn(",failed,", csv_text)
            calls = [json.loads(line)["args"] for line in docker_log.read_text(encoding="utf-8").splitlines()]
            self.assertTrue(any(c[0] == "kill" and "grade" in c[1] for c in calls))

    def test_ctrl_c_cleanup_kills_active_container_and_returns_130(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            shutil.rmtree(setups_dir / "custom")
            results_csv = root / "results.csv"

            orig_cwd = Path.cwd()
            try:
                os.chdir(root)
                with (
                    mock.patch.dict(os.environ, {"EVAL_API_KEY": "dummy-key"}),
                    mock.patch("eval_runner.run_preflight"),
                    mock.patch("eval_runner.docker_kill_container") as mock_kill,
                    mock.patch("eval_runner._run_container_streaming", side_effect=KeyboardInterrupt()),
                ):
                    code = eval_runner.main(
                        [
                            "--passes",
                            "1",
                            "--setups-dir",
                            str(setups_dir),
                            "--tasks-dir",
                            str(tasks_dir),
                            "--results",
                            str(results_csv),
                        ]
                    )
                    self.assertEqual(code, 130)
                    self.assertFalse(results_csv.exists())
                    # Also verify tracker cleanup kills an active container when interrupted mid-wait
                    tracker = eval_runner.ActiveContainerTracker()
                    fake_proc = mock.MagicMock()
                    fake_proc.poll.return_value = None
                    tracker.set("pi-eval-active-123", fake_proc)
                    tracker.cleanup()
                    mock_kill.assert_called_with("pi-eval-active-123")
                    fake_proc.kill.assert_called_once()
            finally:
                os.chdir(orig_cwd)


    def test_invalid_price_env_exits_two(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            proc = self._run_cli(
                ["--dry-run", "--setups-dir", str(setups_dir), "--tasks-dir", str(tasks_dir)],
                root,
                env_overrides={"EVAL_PRICE_INPUT": "-1.5"},
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("EVAL_PRICE_INPUT", proc.stderr)

    def test_ctrl_c_during_preflight_kills_container_and_returns_130(self) -> None:
        import _thread
        import threading
        import time

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            _install_fake_docker(bin_dir)
            docker_log = root / "docker_calls.jsonl"
            pid_dir = root / ".fake_docker_pids"
            pid_dir.mkdir()
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            shutil.rmtree(setups_dir / "custom")
            results_csv = root / "results.csv"

            def _interrupt_once_preflight_starts() -> None:
                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline:
                    if list(pid_dir.glob("pi-eval-preflight-*.pid")):
                        time.sleep(0.1)
                        _thread.interrupt_main()
                        return
                    time.sleep(0.02)

            interrupter = threading.Thread(target=_interrupt_once_preflight_starts, daemon=True)
            orig_cwd = Path.cwd()
            try:
                os.chdir(root)
                with mock.patch.dict(
                    os.environ,
                    {
                        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                        "EVAL_API_KEY": "dummy-key",
                        "FAKE_DOCKER_MODE": "preflight_sleep",
                        "FAKE_DOCKER_LOG": str(docker_log),
                        "FAKE_DOCKER_PID_DIR": str(pid_dir),
                    },
                ):
                    interrupter.start()
                    code = eval_runner.main(
                        [
                            "--passes",
                            "1",
                            "--setups-dir",
                            str(setups_dir),
                            "--tasks-dir",
                            str(tasks_dir),
                            "--results",
                            str(results_csv),
                        ]
                    )
                    interrupter.join(timeout=5)
            finally:
                os.chdir(orig_cwd)

            self.assertEqual(code, 130)
            calls = [
                json.loads(line)["args"]
                for line in docker_log.read_text(encoding="utf-8").splitlines()
            ]
            preflight_runs = [
                c for c in calls if c[0] == "run" and "--list-models" in c
            ]
            self.assertTrue(preflight_runs, calls)
            name_idx = preflight_runs[0].index("--name") + 1
            cname = preflight_runs[0][name_idx]
            self.assertTrue(cname.startswith("pi-eval-preflight-"))
            self.assertTrue(
                any(c[0] == "kill" and c[1] == cname for c in calls),
                f"Expected docker kill {cname} in {calls}",
            )

    def test_execute_single_run_preserves_symlinks_when_staging_grade_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            shutil.rmtree(setups_dir / "custom")
            outside_file = root / "host_secret.txt"
            outside_file.write_text("do-not-copy", encoding="utf-8")
            logs_dir = root / "logs"

            # Verify symlink support on this OS before running the test.
            probe = root / "probe_link"
            try:
                os.symlink(outside_file, probe)
            except OSError as exc:
                self.skipTest(f"symlinks not supported on this host: {exc}")
            probe.unlink()

            staged_checks: dict[str, bool] = {}

            def fake_stream(cmd, cname, stdout_log, stderr_log, timeout_sec, secret, tracker, collect_stdout=False):
                if "/usr/local/bin/eval-agent" in cmd:
                    ws_mount = next(a for a in cmd if "target=/workspace" in a)
                    ws_src = Path(ws_mount.split("src=", 1)[1].split(",", 1)[0])
                    os.symlink(outside_file, ws_src / "link_to_host")
                    os.symlink(root / "does_not_exist_target", ws_src / "dangling_link")
                    lines = [
                        json.dumps({"type": "message_end", "message": {"role": "assistant", "stopReason": "stop", "usage": {"input": 1, "output": 1, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 2}}}) + "\n",
                        json.dumps({"type": "agent_settled", "aborted": False}) + "\n",
                    ]
                    return 0, False, 0.1, lines
                if "/grade/test_hidden.sh" in cmd:
                    grade_mount = next(a for a in cmd if "target=/grade" in a)
                    grade_src = Path(grade_mount.split("src=", 1)[1].split(",", 1)[0])
                    staged_checks["valid_is_link"] = (grade_src / "repo" / "link_to_host").is_symlink()
                    staged_checks["dangling_is_link"] = (grade_src / "repo" / "dangling_link").is_symlink()
                    return 0, False, 0.1, []
                raise AssertionError(f"unexpected command: {cmd}")

            tracker = eval_runner.ActiveContainerTracker()
            with mock.patch("eval_runner._run_container_streaming", side_effect=fake_stream):
                row = eval_runner.execute_single_run(
                    eval_runner.RunSpec("stock-pi", "sample_bugfix", 1),
                    setups_dir=setups_dir,
                    tasks_dir=tasks_dir,
                    logs_dir=logs_dir,
                    image="pi-eval-runner",
                    base_url="http://localhost",
                    model_id="m",
                    thinking=None,
                    timeout_sec=10,
                    grade_timeout_sec=10,
                    template_path=None,
                    keep_workdirs=False,
                    api_key="k",
                    tracker=tracker,
                )
            self.assertEqual(row.status, "passed")
            self.assertTrue(staged_checks.get("valid_is_link"))
            self.assertTrue(staged_checks.get("dangling_is_link"))

    def test_execute_single_run_staging_failure_returns_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            shutil.rmtree(setups_dir / "custom")
            logs_dir = root / "logs"
            real_copytree = shutil.copytree
            call_count = 0

            def fail_on_grade(src, dst, *args, **kwargs):
                nonlocal call_count
                call_count += 1
                if call_count >= 2:
                    raise shutil.Error("simulated staging copy error")
                return real_copytree(src, dst, *args, **kwargs)

            def fake_stream(cmd, cname, stdout_log, stderr_log, timeout_sec, secret, tracker, collect_stdout=False):
                lines = [
                    json.dumps({"type": "message_end", "message": {"role": "assistant", "stopReason": "stop", "usage": {"input": 5, "output": 3, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 8}}}) + "\n",
                    json.dumps({"type": "agent_settled", "aborted": False}) + "\n",
                ]
                return 0, False, 0.2, lines

            tracker = eval_runner.ActiveContainerTracker()
            with (
                mock.patch("eval_runner._run_container_streaming", side_effect=fake_stream),
                mock.patch("eval_runner.shutil.copytree", side_effect=fail_on_grade),
            ):
                row = eval_runner.execute_single_run(
                    eval_runner.RunSpec("stock-pi", "sample_bugfix", 1),
                    setups_dir=setups_dir,
                    tasks_dir=tasks_dir,
                    logs_dir=logs_dir,
                    image="pi-eval-runner",
                    base_url="http://localhost",
                    model_id="m",
                    thinking=None,
                    timeout_sec=10,
                    grade_timeout_sec=10,
                    template_path=None,
                    keep_workdirs=False,
                    api_key="k",
                    tracker=tracker,
                )
            self.assertEqual(row.status, "error")
            self.assertFalse(row.passed)
            grade_log = (logs_dir / "stock-pi" / "sample_bugfix_pass1.grade.log").read_text(encoding="utf-8")
            self.assertIn("Failed to stage grading directory", grade_log)
            self.assertIn("simulated staging copy error", grade_log)

    def test_invalid_max_tokens_and_report_json_flags_exit_two(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            for bad in ("-1", "abc"):
                with self.subTest(max_tokens=bad):
                    proc = self._run_cli(
                        [
                            "--dry-run",
                            "--max-tokens",
                            bad,
                            "--setups-dir",
                            str(setups_dir),
                            "--tasks-dir",
                            str(tasks_dir),
                        ],
                        root,
                    )
                    self.assertEqual(proc.returncode, 2)

            proc_rj = self._run_cli(
                ["--report-json", str(root / "report.json")],
                root,
            )
            self.assertEqual(proc_rj.returncode, 2)
            self.assertIn("--report-setups", proc_rj.stderr)

    def test_execute_single_run_marks_invalid_when_below_min_compactions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            shutil.rmtree(setups_dir / "custom")
            task_dir = tasks_dir / "sample_bugfix"
            (task_dir / "requirements.json").write_text('{"min_compactions": 1}\n', encoding="utf-8")
            logs_dir = root / "logs"

            def fake_stream(cmd, cname, stdout_log, stderr_log, timeout_sec, secret, tracker, collect_stdout=False):
                if "/grade/test_hidden.sh" in cmd:
                    raise AssertionError("invalid run must not be graded")
                lines = [
                    json.dumps({"type": "compaction_start", "reason": "threshold"}) + "\n",
                    json.dumps({"type": "compaction_end", "reason": "threshold", "aborted": True, "willRetry": False}) + "\n",
                    json.dumps({"type": "message_end", "message": {"role": "assistant", "stopReason": "stop", "usage": {"input": 10, "output": 5, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 15}}}) + "\n",
                    json.dumps({"type": "agent_settled", "aborted": False}) + "\n",
                ]
                return 0, False, 0.2, lines

            tracker = eval_runner.ActiveContainerTracker()
            with mock.patch("eval_runner._run_container_streaming", side_effect=fake_stream):
                row = eval_runner.execute_single_run(
                    eval_runner.RunSpec("stock-pi", "sample_bugfix", 1),
                    setups_dir=setups_dir,
                    tasks_dir=tasks_dir,
                    logs_dir=logs_dir,
                    image="pi-eval-runner",
                    base_url="http://localhost",
                    model_id="m",
                    thinking=None,
                    timeout_sec=10,
                    grade_timeout_sec=10,
                    template_path=None,
                    keep_workdirs=False,
                    api_key="dummy-key-123",
                    tracker=tracker,
                )
            self.assertEqual(row.status, "invalid")
            self.assertFalse(row.passed)
            self.assertEqual(row.compactions, 0)

    def test_budget_kill_records_usage_seen_up_to_kill(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            shutil.rmtree(setups_dir / "custom")
            logs_dir = root / "logs"

            stream_lines = [
                json.dumps({"type": "session", "version": 3}) + "\n",
                json.dumps({"type": "message_start", "message": {"role": "assistant", "stopReason": "pending"}}) + "\n",
                json.dumps({
                    "type": "message_update",
                    "usage": {"input": 420, "output": 80, "cacheRead": 300, "cacheWrite": 40, "totalTokens": 840},
                }) + "\n",
            ]

            killed = threading.Event()
            kill_threads: list[threading.Thread] = []

            class _BudgetFakeProc:
                def __init__(self) -> None:
                    self.stdout = mock.MagicMock()
                    self._lines = list(stream_lines)
                    self.stderr = mock.MagicMock()
                    self.stderr.readline.return_value = b""
                    self.returncode: int | None = None

                def wait(self, timeout: float | None = None) -> int:
                    if not killed.wait(timeout=timeout):
                        raise subprocess.TimeoutExpired(["docker"], timeout or 0)
                    self.returncode = -9
                    return -9

                def kill(self) -> None:
                    killed.set()
                    self.returncode = -9

                def poll(self) -> int | None:
                    return self.returncode

            def _fake_readline() -> bytes:
                if proc._lines:
                    return proc._lines.pop(0).encode("utf-8")
                # Stay open until the container is killed, matching a live run.
                killed.wait(timeout=5.0)
                return b""

            def _fake_kill(container_name: str) -> None:
                kill_threads.append(threading.current_thread())
                killed.set()

            proc = _BudgetFakeProc()
            proc.stdout.readline.side_effect = _fake_readline

            threads_before = set(threading.enumerate())
            tracker = eval_runner.ActiveContainerTracker()
            with (
                mock.patch("eval_runner.subprocess.Popen", return_value=proc),
                mock.patch("eval_runner.docker_kill_container", side_effect=_fake_kill) as mock_kill,
            ):
                row = eval_runner.execute_single_run(
                    eval_runner.RunSpec("stock-pi", "sample_bugfix", 1),
                    setups_dir=setups_dir,
                    tasks_dir=tasks_dir,
                    logs_dir=logs_dir,
                    image="pi-eval-runner",
                    base_url="http://localhost",
                    model_id="m",
                    thinking=None,
                    timeout_sec=30,
                    grade_timeout_sec=10,
                    template_path=None,
                    keep_workdirs=False,
                    api_key="dummy-budget-secret-123",
                    tracker=tracker,
                    max_tokens=500,
                )
            lingering = [
                t for t in threading.enumerate()
                if t not in threads_before and t.is_alive()
            ]
            self.assertEqual(lingering, [])
            mock_kill.assert_called_once()
            self.assertEqual(kill_threads, [threading.main_thread()])
            self.assertEqual(row.status, "budget")
            self.assertFalse(row.passed)
            self.assertEqual(row.input_tokens, 420)
            self.assertEqual(row.output_tokens, 80)
            self.assertEqual(row.cache_read_tokens, 300)
            self.assertEqual(row.cache_write_tokens, 40)

    def test_report_setups_without_docker_exits_two_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            _install_fake_docker(bin_dir)
            setups_dir, _ = _create_workspace_fixtures(root)
            proc = self._run_cli(
                ["--report-setups", "--setups-dir", str(setups_dir)],
                root,
                env_overrides={
                    "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                    "FAKE_DOCKER_MODE": "no_docker",
                },
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("Configuration error:", proc.stderr)
            self.assertNotIn("Traceback", proc.stderr)


if __name__ == "__main__":
    unittest.main()
