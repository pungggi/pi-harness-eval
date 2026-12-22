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
    record = {
        "args": args,
        "has_key": "EVAL_API_KEY" in os.environ,
        "eval_api_key": os.environ.get("EVAL_API_KEY"),
    }
    agent_mount = next((a for a in args if "target=/pi-agent" in a and "src=" in a), "")
    if agent_mount:
        src = next((part[4:] for part in agent_mount.split(",") if part.startswith("src=")), "")
        try:
            models = json.loads((Path(src) / "models.json").read_text(encoding="utf-8"))
            record["agent_eval_headers"] = models.get("providers", {}).get("eval", {}).get("headers")
        except (OSError, ValueError):
            record["agent_eval_headers"] = None
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")

mode = os.environ.get("FAKE_DOCKER_MODE", "normal")
state_dir = Path(os.environ.get("FAKE_DOCKER_PID_DIR", "."))
state_dir.mkdir(parents=True, exist_ok=True)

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

if sub == "network":
    if len(args) >= 2 and args[1] == "create":
        sys.exit(0)
    if len(args) >= 2 and args[1] == "connect":
        if mode == "proxy_connect_fail":
            sys.stderr.write("bridge connect failed\n")
            sys.exit(1)
        sys.exit(0)
    if len(args) >= 2 and args[1] == "rm":
        sys.exit(0)
    sys.exit(1)

if sub == "logs" and len(args) >= 2:
    cname = args[1]
    log_file = state_dir / f"{cname}.proxy.log"
    if log_file.exists():
        sys.stderr.write(log_file.read_text(encoding="utf-8"))
    sys.exit(0)

if sub == "inspect" and "-f" in args:
    cname = args[-1]
    running_file = state_dir / f"{cname}.running"
    if running_file.exists():
        print("true")
    else:
        print("false")
    sys.exit(0)

if sub == "rm":
    cname = args[-1]
    (state_dir / f"{cname}.running").unlink(missing_ok=True)
    sys.exit(0)

if sub == "exec":
    if mode == "proxy_dns_fail":
        sys.stderr.write("ENOTFOUND\n")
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
    cname = ""
    if "--name" in args:
        name_idx = args.index("--name") + 1
        if name_idx < len(args):
            cname = args[name_idx]
            if pid_dir:
                (Path(pid_dir) / f"{cname}.pid").write_text(str(os.getpid()), encoding="utf-8")

    if "-d" in args and "/usr/local/bin/eval-proxy.mjs" in args:
        if "EVAL_PROXY_MODE=capture" in args:
            cap_mount = next((a for a in args if "target=/capture" in a), "")
            cap_src = cap_mount.split("src=", 1)[1].split(",", 1)[0]
            (state_dir / "capture_dir.txt").write_text(cap_src, encoding="utf-8")
        if mode == "proxy_not_ready":
            (state_dir / f"{cname}.proxy.log").write_text("boot failure\n", encoding="utf-8")
            sys.exit(0)
        count_file = state_dir / f"{cname}.starts"
        starts = int(count_file.read_text(encoding="utf-8")) if count_file.exists() else 0
        starts += 1
        count_file.write_text(str(starts), encoding="utf-8")
        (state_dir / f"{cname}.running").write_text("true", encoding="utf-8")
        (state_dir / f"{cname}.proxy.log").write_text(
            "READY 172.20.0.2:8080\n2026-12-21T00:00:00.000Z POST /v1/chat/completions 200 10ms 50B\n",
            encoding="utf-8",
        )
        print("fake-proxy-container-id")
        sys.exit(0)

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
        if mode == "hook_timeout":
            time.sleep(30)
            sys.exit(0)
        if mode == "hook_fail":
            sys.stderr.write("hook failed\n")
            sys.exit(2)
        sys.exit(0)

    if "/grade/test_hidden.sh" in args:
        grade_mode = os.environ.get("FAKE_DOCKER_GRADE_MODE", mode)
        if grade_mode == "grade_timeout":
            print("grading starting", flush=True)
            time.sleep(30)
            sys.exit(0)
        if grade_mode == "grade_error":
            sys.stderr.write("pytest internal error\n")
            sys.exit(3)
        if grade_mode == "grade_exit_2":
            sys.stderr.write("usage error\n")
            sys.exit(2)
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
        if cname.startswith("pi-eval-report-"):
            cap_txt = state_dir / "capture_dir.txt"
            if cap_txt.exists():
                cap_dir = Path(cap_txt.read_text(encoding="utf-8"))
                (cap_dir / "request.json").write_text(
                    json.dumps(
                        {
                            "messages": [{"role": "system", "content": "sys prompt"}],
                            "tools": [{"type": "function", "function": {"name": "read"}}],
                        }
                    ),
                    encoding="utf-8",
                )
            time.sleep(2)
            sys.exit(0)
        secret = os.environ.get("EVAL_API_KEY", "")
        ws_mount = next((a for a in args if "target=/workspace" in a), "")
        ws_src = Path(ws_mount.split("src=", 1)[1].split(",", 1)[0])
        setup_mount = next((a for a in args if "target=/pi-setup" in a), "")
        setup_name = Path(setup_mount.split("src=", 1)[1].split(",", 1)[0]).name
        dump_models_path = os.environ.get("FAKE_DOCKER_DUMP_MODELS")
        if dump_models_path:
            agent_mount = next((a for a in args if "target=/pi-agent" in a), "")
            agent_src = Path(agent_mount.split("src=", 1)[1].split(",", 1)[0])
            Path(dump_models_path).write_text(
                (agent_src / "models.json").read_text(encoding="utf-8"),
                encoding="utf-8",
            )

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

        if mode == "agent_timeout_fix":
            app = ws_src / "app.py"
            app.write_text(app.read_text(encoding="utf-8").replace("return a - b", "return a + b"), encoding="utf-8")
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

        if mode in ("agent_timeout_stream_cut", "agent_timeout_stream_cut_zero", "agent_budget_stream_cut"):
            print(json.dumps({"type": "session", "version": 3}), flush=True)
            print(json.dumps({"type": "message_start", "message": {"role": "assistant", "stopReason": "pending"}}), flush=True)
            print(
                json.dumps(
                    {
                        "type": "message_end",
                        "message": {
                            "role": "assistant",
                            "stopReason": "toolUse",
                            "usage": {"input": 100, "output": 20, "cacheRead": 10, "cacheWrite": 0, "totalTokens": 130},
                        },
                    }
                ),
                flush=True,
            )
            print(json.dumps({"type": "message_start", "message": {"role": "assistant", "stopReason": "pending"}}), flush=True)
            if mode == "agent_timeout_stream_cut":
                print(json.dumps({"type": "message_update", "assistantMessageEvent": {"type": "thinking_delta", "delta": "plan"}}), flush=True)
                print(json.dumps({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "hello"}}), flush=True)
            elif mode == "agent_timeout_stream_cut_zero":
                usage_zero = {"input": 10, "output": 0, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 10}
                print(json.dumps({"type": "message_update", "usage": usage_zero, "assistantMessageEvent": {"type": "thinking_delta", "delta": "plan"}}), flush=True)
                print(json.dumps({"type": "message_update", "usage": usage_zero, "assistantMessageEvent": {"type": "text_delta", "delta": "hello"}}), flush=True)
            else:
                usage_over = {"input": 500, "output": 0, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 500}
                print(json.dumps({"type": "message_update", "usage": usage_over, "assistantMessageEvent": {"type": "thinking_delta", "delta": "plan"}}), flush=True)
                print(json.dumps({"type": "message_update", "usage": usage_over, "assistantMessageEvent": {"type": "text_delta", "delta": "hello"}}), flush=True)
            time.sleep(30)
            sys.exit(0)

        if mode in ("agent_content_filter", "agent_content_filter_openrouter", "agent_content_filter_fallback"):
            print(json.dumps({"type": "session", "version": 3}))
            msg = {
                "role": "assistant",
                "stopReason": "error",
                "usage": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 0},
            }
            if mode == "agent_content_filter":
                msg["rawStopReason"] = "content_filter"
                msg["errorMessage"] = "Provider finish_reason: content_filter"
            elif mode == "agent_content_filter_openrouter":
                msg["rawStopReason"] = "content_filter.safety"
                msg["errorMessage"] = "Provider finish_reason: content_filter (native_finish_reason: safety)"
            else:
                msg["errorMessage"] = "Provider finish_reason: content_filter"
            print(json.dumps({"type": "message_end", "message": msg}))
            print(json.dumps({"type": "auto_retry_end", "success": False}))
            print(json.dumps({"type": "agent_settled", "aborted": False}))
            sys.exit(0)

        if mode == "agent_error_stream_cut":
            print(json.dumps({"type": "session", "version": 3}))
            print(json.dumps({"type": "message_start", "message": {"role": "assistant", "stopReason": "pending"}}))
            print(json.dumps({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "partial text"}}))
            sys.exit(1)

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
            self.assertIn("network:", proc.stdout)
            self.assertIn("proxy:", proc.stdout)
            self.assertIn("request pin: {", proc.stdout)
            self.assertIn('"reasoning_effort": "medium"', proc.stdout)
            self.assertIn('"max_tokens": 65536', proc.stdout)
            self.assertIn("EVAL_PIN=", proc.stdout)
            self.assertIn("connect:", proc.stdout)
            self.assertIn("teardown:", proc.stdout)
            self.assertIn("--cap-drop=ALL", proc.stdout)
            self.assertIn("--security-opt=no-new-privileges", proc.stdout)
            self.assertIn("--pids-limit 256", proc.stdout)
            self.assertIn("--read-only", proc.stdout)
            self.assertIn("--tmpfs", proc.stdout)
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
            self.assertIn(
                ",passed,20,5,125,0.0001250000,0.0000500000,deepseek-v4.1-flash,1.10.0,0,1,1,1,false,,false",
                csv_text,
            )
            self.assertIn("custom,sample_bugfix,1,false,", csv_text)
            self.assertIn(",error,", csv_text)
            self.assertIn(",error,0,0,0,0.0000000000,0.0000000000,deepseek-v4.1-flash,1.10.0,0,,,,,,false", csv_text)

            call_records = [json.loads(line) for line in docker_log.read_text(encoding="utf-8").splitlines()]
            proxy_records = [r for r in call_records if "/usr/local/bin/eval-proxy.mjs" in r["args"]]
            agent_records = [r for r in call_records if "/usr/local/bin/eval-agent" in r["args"]]
            preflight_records = [r for r in call_records if "--list-models" in r["args"]]
            self.assertEqual(len(proxy_records), 1)
            pin_args = [a for a in proxy_records[0]["args"] if a.startswith("EVAL_PIN=")]
            self.assertEqual(len(pin_args), 1, proxy_records[0]["args"])
            request_pin = json.loads(pin_args[0][len("EVAL_PIN=") :])
            self.assertEqual(request_pin["model"], "deepseek-v4.1-flash")
            self.assertEqual(request_pin["reasoning_effort"], "medium")
            self.assertEqual(request_pin["max_tokens"], 65536)
            self.assertIsNone(request_pin["thinking"])
            self.assertEqual(proxy_records[0]["eval_api_key"], secret)
            self.assertTrue(all(r["eval_api_key"] == eval_runner.DUMMY_API_KEY for r in agent_records))
            labels = sorted((r.get("agent_eval_headers") or {}).get("X-Eval-Setup") for r in agent_records)
            self.assertEqual(labels, ["custom", "stock-pi"])
            self.assertTrue(all(r["eval_api_key"] == eval_runner.DUMMY_API_KEY for r in preflight_records))
            self.assertTrue(any(r["args"][:2] == ["rm", "-f"] for r in call_records))
            self.assertTrue(any(r["args"][:2] == ["network", "rm"] for r in call_records))
            proxy_log = (root / "logs" / "proxy.log").read_text(encoding="utf-8")
            self.assertIn("READY 172.20.0.2:8080", proxy_log)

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
            csv_after = (root / "results.csv").read_text(encoding="utf-8").splitlines()
            # custom finished normally without changing app.py: diff metrics filled with 0,0,0,false
            self.assertTrue(csv_after[-1].endswith(",failed,20,5,125,0.0001250000,0.0000500000,deepseek-v4.1-flash,1.10.0,0,0,0,0,false,,false"))

    def test_agent_timeout_kills_container_keeps_partial_log_and_grades(self) -> None:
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
            rows, _ = eval_runner.load_results(root / "results.csv")
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row.status, "timeout")
            self.assertFalse(row.passed)
            self.assertIsNone(row.lines_added)
            self.assertIsNone(row.lines_deleted)
            self.assertIsNone(row.files_changed)
            self.assertIsNone(row.tests_touched)
            self.assertIs(row.correct_at_timeout, False)
            self.assertIs(row.tokens_estimated, False)
            self.assertLess(row.duration_sec, 5.0)
            self.assertIn("; time-limited 1, of which correct 0", proc.stdout)

            partial_log = (root / "logs" / "stock-pi" / "sample_bugfix_pass1.log").read_text(encoding="utf-8")
            self.assertIn("message_update", partial_log)
            self.assertTrue((root / "logs" / "stock-pi" / "sample_bugfix_pass1.grade.log").exists())

            calls = [json.loads(line)["args"] for line in docker_log.read_text(encoding="utf-8").splitlines()]
            self.assertTrue(any(c[0] == "kill" and c[1].startswith("pi-eval-") for c in calls))
            grade_calls = [c for c in calls if "/grade/test_hidden.sh" in c]
            self.assertEqual(len(grade_calls), 1)

    def test_timeout_grading_correct_true_and_empty_error_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            _install_fake_docker(bin_dir)
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            shutil.rmtree(setups_dir / "custom")

            cases = [
                ("correct_true", "agent_timeout_fix", "normal", True, None),
                ("grade_exit_2", "agent_timeout", "grade_exit_2", None, "Timeout diagnostic grading exited with code 2 (left empty)"),
                ("grade_timeout", "agent_timeout", "grade_timeout", None, "Grading timed out after 1s (timeout diagnostic left empty)"),
            ]
            for label, agent_mode, grade_mode, expected_cat, expected_note in cases:
                with self.subTest(label=label):
                    case_dir = root / label
                    case_dir.mkdir()
                    results_csv = case_dir / "results.csv"
                    proc = self._run_cli(
                        [
                            "--passes",
                            "1",
                            "--timeout",
                            "1",
                            "--grade-timeout",
                            "1",
                            "--results",
                            str(results_csv),
                            "--setups-dir",
                            str(setups_dir),
                            "--tasks-dir",
                            str(tasks_dir),
                        ],
                        case_dir,
                        env_overrides={
                            "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                            "EVAL_API_KEY": "dummy-secret",
                            "FAKE_DOCKER_MODE": agent_mode,
                            "FAKE_DOCKER_GRADE_MODE": grade_mode,
                            "FAKE_DOCKER_LOG": str(case_dir / "docker_calls.log"),
                        },
                    )
                    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                    rows, _ = eval_runner.load_results(results_csv)
                    self.assertEqual(len(rows), 1)
                    self.assertEqual(rows[0].status, "timeout")
                    self.assertFalse(rows[0].passed)
                    self.assertIsNone(rows[0].lines_added)
                    self.assertIs(rows[0].correct_at_timeout, expected_cat)
                    docker_calls = [
                        json.loads(line)["args"]
                        for line in (case_dir / "docker_calls.log").read_text(encoding="utf-8").splitlines()
                    ]
                    self.assertEqual(len([c for c in docker_calls if "/grade/test_hidden.sh" in c]), 1)
                    if expected_note is not None:
                        grade_log = (case_dir / "logs" / "stock-pi" / "sample_bugfix_pass1.grade.log").read_text(encoding="utf-8")
                        self.assertIn(expected_note, grade_log)

            # Staging failure on timeout keeps status=timeout, leaves correct_at_timeout empty, and logs note.
            stage_logs = root / "stage_logs"
            real_copytree = shutil.copytree
            calls = 0

            def fail_timeout_stage(src, dst, *args, **kwargs):
                nonlocal calls
                calls += 1
                if calls >= 2:
                    raise shutil.Error("disk full")
                return real_copytree(src, dst, *args, **kwargs)

            def fake_timeout_stream(*args, **kwargs):
                lines = [
                    json.dumps({"type": "message_update", "usage": {"input": 10, "output": 1, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 11}}) + "\n",
                ]
                return -9, True, 1.0, lines

            tracker = eval_runner.ActiveContainerTracker()
            with (
                mock.patch("eval_runner._run_container_streaming", side_effect=fake_timeout_stream),
                mock.patch("eval_runner.shutil.copytree", side_effect=fail_timeout_stage),
            ):
                row = eval_runner.execute_single_run(
                    eval_runner.RunSpec("stock-pi", "sample_bugfix", 1),
                    setups_dir=setups_dir,
                    tasks_dir=tasks_dir,
                    logs_dir=stage_logs,
                    image="pi-eval-runner",
                    base_url="http://localhost",
                    model_id="m",
                    thinking=None,
                    timeout_sec=1,
                    grade_timeout_sec=1,
                    template_path=None,
                    keep_workdirs=False,
                    api_key="dummy-stage-key",
                    tracker=tracker,
                )
            self.assertEqual(row.status, "timeout")
            self.assertFalse(row.passed)
            self.assertIsNone(row.correct_at_timeout)
            stage_grade_log = (stage_logs / "stock-pi" / "sample_bugfix_pass1.grade.log").read_text(encoding="utf-8")
            self.assertIn("Failed to stage grading directory for timeout diagnostic: disk full", stage_grade_log)

    def test_timeout_and_budget_estimated_tokens_and_costs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            _install_fake_docker(bin_dir)
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            shutil.rmtree(setups_dir / "custom")

            cases = [
                ("timeout_no_usage", "agent_timeout_stream_cut", [], "timeout", 23, True, 0.000023),
                ("timeout_zero_out", "agent_timeout_stream_cut_zero", [], "timeout", 23, True, 0.000023),
                ("budget_zero_out", "agent_budget_stream_cut", ["--max-tokens", "200"], "budget", 23, True, 0.000023),
                ("error_no_estimate", "agent_error_stream_cut", [], "error", 0, False, 0.0),
            ]
            for label, mode, extra, expected_status, expected_out, expected_est, expected_cost_out in cases:
                with self.subTest(label=label):
                    case_dir = root / label
                    case_dir.mkdir()
                    results_csv = case_dir / "results.csv"
                    proc = self._run_cli(
                        [
                            "--passes",
                            "1",
                            "--timeout",
                            "1" if expected_status == "timeout" else "10",
                            *extra,
                            "--results",
                            str(results_csv),
                            "--setups-dir",
                            str(setups_dir),
                            "--tasks-dir",
                            str(tasks_dir),
                        ],
                        case_dir,
                        env_overrides={
                            "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                            "EVAL_API_KEY": "dummy-secret",
                            "EVAL_PRICE_INPUT": "1.0",
                            "EVAL_PRICE_OUTPUT": "1.0",
                            "FAKE_DOCKER_MODE": mode,
                            "FAKE_DOCKER_GRADE_MODE": "normal",
                        },
                    )
                    expected_rc = 1 if expected_status == "error" else 0
                    self.assertEqual(proc.returncode, expected_rc, proc.stdout + proc.stderr)
                    rows, _ = eval_runner.load_results(results_csv)
                    self.assertEqual(len(rows), 1)
                    row = rows[0]
                    self.assertEqual(row.status, expected_status)
                    self.assertEqual(row.output_tokens, expected_out)
                    self.assertIs(row.tokens_estimated, expected_est)
                    self.assertAlmostEqual(row.cost_output_usd or 0.0, expected_cost_out, places=10)
                    if expected_status != "timeout":
                        self.assertIsNone(row.correct_at_timeout)

    def test_content_filter_variants_log_and_console(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            _install_fake_docker(bin_dir)
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            shutil.rmtree(setups_dir / "custom")

            for mode in (
                "agent_content_filter",
                "agent_content_filter_openrouter",
                "agent_content_filter_fallback",
            ):
                with self.subTest(mode=mode):
                    case_dir = root / mode
                    case_dir.mkdir()
                    results_csv = case_dir / "results.csv"
                    proc = self._run_cli(
                        [
                            "--passes",
                            "1",
                            "--results",
                            str(results_csv),
                            "--setups-dir",
                            str(setups_dir),
                            "--tasks-dir",
                            str(tasks_dir),
                        ],
                        case_dir,
                        env_overrides={
                            "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                            "EVAL_API_KEY": "dummy-secret",
                            "FAKE_DOCKER_MODE": mode,
                        },
                    )
                    self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                    self.assertIn("  -> error: provider content filter (", proc.stdout)
                    stderr_log = (case_dir / "logs" / "stock-pi" / "sample_bugfix_pass1.stderr.log").read_text(encoding="utf-8")
                    self.assertIn("[eval_runner] provider content filter", stderr_log)
                    rows, _ = eval_runner.load_results(results_csv)
                    self.assertEqual(len(rows), 1)
                    self.assertEqual(rows[0].status, "error")
                    self.assertIsNone(rows[0].correct_at_timeout)
                    self.assertFalse(rows[0].tokens_estimated)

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
                    mock.patch("eval_runner.ProxySession.start"),
                    mock.patch("eval_runner.ProxySession.ensure_alive"),
                    mock.patch("eval_runner.ProxySession.stop"),
                    mock.patch("eval_runner.docker_kill_container") as mock_kill,
                    mock.patch("eval_runner.docker_rm_container") as mock_rm,
                    mock.patch("eval_runner.docker_rm_network") as mock_net_rm,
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
                    # Also verify tracker cleanup kills active container, removes proxy and network
                    tracker = eval_runner.ActiveContainerTracker()
                    fake_proc = mock.MagicMock()
                    fake_proc.poll.return_value = None
                    tracker.set("pi-eval-active-123", fake_proc)
                    tracker.set_proxy("pi-eval-proxy-123")
                    tracker.set_network("pi-eval-net-123")
                    tracker.cleanup()
                    mock_kill.assert_called_with("pi-eval-active-123")
                    mock_rm.assert_called_with("pi-eval-proxy-123")
                    mock_net_rm.assert_called_with("pi-eval-net-123")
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

            def fake_stream(cmd, cname, stdout_log, stderr_log, timeout_sec, secret, tracker, collect_stdout=False, **kwargs):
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

            def fake_stream(cmd, cname, stdout_log, stderr_log, timeout_sec, secret, tracker, collect_stdout=False, **kwargs):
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

            def fake_stream(cmd, cname, stdout_log, stderr_log, timeout_sec, secret, tracker, collect_stdout=False, **kwargs):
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
            self.assertIsNone(row.lines_added)
            self.assertIsNone(row.tests_touched)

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
            self.assertIsNone(row.lines_added)
            self.assertIsNone(row.tests_touched)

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

    def test_invalid_hardening_and_upstream_flags_exit_two(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            for extra in (
                ["--pids-limit", "-1"],
                ["--memory", ""],
                ["--cpus", "0"],
                ["--cpus", "nan"],
                ["--cpus", "inf"],
                ["--hook-timeout", "-1"],
            ):
                with self.subTest(extra=extra):
                    proc = self._run_cli(
                        ["--dry-run", *extra, "--setups-dir", str(setups_dir), "--tasks-dir", str(tasks_dir)],
                        root,
                    )
                    self.assertEqual(proc.returncode, 2)

            proc_url = self._run_cli(
                ["--dry-run", "--setups-dir", str(setups_dir), "--tasks-dir", str(tasks_dir)],
                root,
                env_overrides={"EVAL_BASE_URL": "https://user:pass@api.example.com/v1?x=1"},
            )
            self.assertEqual(proc_url.returncode, 2)

    def test_proxy_dns_failure_exits_two_and_cleans_up_and_ip_skips_dns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            _install_fake_docker(bin_dir)
            docker_log = root / "docker_calls.jsonl"
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            shutil.rmtree(setups_dir / "custom")

            proc_fail = self._run_cli(
                ["--passes", "1", "--setups-dir", str(setups_dir), "--tasks-dir", str(tasks_dir)],
                root,
                env_overrides={
                    "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                    "EVAL_API_KEY": "dummy-secret",
                    "EVAL_BASE_URL": "https://unresolvable.invalid/v1",
                    "FAKE_DOCKER_MODE": "proxy_dns_fail",
                    "FAKE_DOCKER_LOG": str(docker_log),
                },
            )
            self.assertEqual(proc_fail.returncode, 2, proc_fail.stdout + proc_fail.stderr)
            self.assertIn("cannot resolve upstream hostname", proc_fail.stderr)
            calls = [json.loads(line)["args"] for line in docker_log.read_text(encoding="utf-8").splitlines()]
            self.assertTrue(any(c[0] == "exec" for c in calls))
            self.assertTrue(any(c[:2] == ["rm", "-f"] for c in calls))
            self.assertTrue(any(c[:2] == ["network", "rm"] for c in calls))

            # Literal IP skips DNS exec check and succeeds.
            docker_log.unlink()
            proc_ip = self._run_cli(
                ["--passes", "1", "--setups-dir", str(setups_dir), "--tasks-dir", str(tasks_dir)],
                root,
                env_overrides={
                    "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                    "EVAL_API_KEY": "dummy-secret",
                    "EVAL_BASE_URL": "http://127.0.0.1:9000/v1",
                    "FAKE_DOCKER_MODE": "proxy_dns_fail",
                    "FAKE_DOCKER_LOG": str(docker_log),
                },
            )
            self.assertEqual(proc_ip.returncode, 0, proc_ip.stdout + proc_ip.stderr)
            ip_calls = [json.loads(line)["args"] for line in docker_log.read_text(encoding="utf-8").splitlines()]
            self.assertFalse(any(c[0] == "exec" for c in ip_calls))

    def test_hook_timeout_kills_hook_and_records_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            _install_fake_docker(bin_dir)
            docker_log = root / "docker_calls.jsonl"
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            shutil.rmtree(setups_dir / "stock-pi")

            proc = self._run_cli(
                [
                    "--passes",
                    "1",
                    "--hook-timeout",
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
                    "FAKE_DOCKER_MODE": "hook_timeout",
                    "FAKE_DOCKER_LOG": str(docker_log),
                },
            )
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            csv_text = (root / "results.csv").read_text(encoding="utf-8")
            self.assertIn(",error,", csv_text)
            self.assertTrue(csv_text.splitlines()[-1].endswith(",,,,,,false"))
            calls = [json.loads(line)["args"] for line in docker_log.read_text(encoding="utf-8").splitlines()]
            self.assertTrue(any(c[0] == "kill" and "hook" in c[1] for c in calls))

    def test_report_setups_uses_internal_capture_proxy_and_no_host_network(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            _install_fake_docker(bin_dir)
            docker_log = root / "docker_calls.jsonl"
            setups_dir, _ = _create_workspace_fixtures(root)
            shutil.rmtree(setups_dir / "custom")

            proc = self._run_cli(
                ["--report-setups", "--setups-dir", str(setups_dir)],
                root,
                env_overrides={
                    "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                    "FAKE_DOCKER_LOG": str(docker_log),
                },
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("stock-pi", proc.stdout)
            calls = [json.loads(line)["args"] for line in docker_log.read_text(encoding="utf-8").splitlines()]
            self.assertTrue(any(c[:3] == ["network", "create", "--internal"] for c in calls))
            self.assertFalse(any(c[:2] == ["network", "connect"] for c in calls))
            self.assertTrue(any("EVAL_PROXY_MODE=capture" in c for c in calls))
            self.assertFalse(any("--network" in c and "host" in c for c in calls))
            self.assertTrue(any(c[:2] == ["rm", "-f"] for c in calls))
            self.assertTrue(any(c[:2] == ["network", "rm"] for c in calls))

    def test_preflight_keeps_filter_and_proxy_liveness_recreates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            _install_fake_docker(bin_dir)
            docker_log = root / "docker_calls.jsonl"
            pid_dir = root / ".fake_docker_pids"
            pid_dir.mkdir()
            tracker = eval_runner.ActiveContainerTracker()
            with mock.patch.dict(
                os.environ,
                {
                    "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                    "FAKE_DOCKER_LOG": str(docker_log),
                    "FAKE_DOCKER_PID_DIR": str(pid_dir),
                },
            ):
                eval_runner.run_preflight(
                    image="pi-eval-runner",
                    base_url="http://127.0.0.1:9000/v1",
                    model_id="deepseek-v4.1-flash",
                    template_path=None,
                    api_key="real-secret",
                    tracker=tracker,
                )
                upstream = eval_runner.parse_upstream_url("http://127.0.0.1:9000/v1")
                session = eval_runner.ProxySession(
                    image="pi-eval-runner",
                    tracker=tracker,
                    mode="proxy",
                    upstream=upstream,
                    api_key="real-secret",
                )
                session.start()
                (pid_dir / f"{session.proxy_name}.running").unlink()
                session.ensure_alive()
                starts = (pid_dir / f"{session.proxy_name}.starts").read_text(encoding="utf-8")
                self.assertEqual(starts, "2")
                session.stop(save_logs=False)

            records = [json.loads(line) for line in docker_log.read_text(encoding="utf-8").splitlines()]
            ps_calls = [r["args"] for r in records if r["args"][0] == "ps"]
            self.assertIn("name=pi-eval-", ps_calls[0])
            pf_calls = [r for r in records if "--list-models" in r["args"]]
            self.assertIn("--network", pf_calls[0]["args"])
            self.assertIn("none", pf_calls[0]["args"])
            self.assertIn("--cap-drop=ALL", pf_calls[0]["args"])
            self.assertIn("--security-opt=no-new-privileges", pf_calls[0]["args"])
            self.assertEqual(pf_calls[0]["eval_api_key"], eval_runner.DUMMY_API_KEY)

    def test_thinking_mode_with_models_template_is_validated_early(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            template_dir = root / "templates"
            template_dir.mkdir()

            def write_template(name: str, models: list) -> Path:
                path = template_dir / name
                path.write_text(
                    json.dumps(
                        {
                            "providers": {
                                "eval": {
                                    "baseUrl": "{{EVAL_BASE_URL}}",
                                    "api": "openai-completions",
                                    "apiKey": "{{EVAL_API_KEY}}",
                                    "models": models,
                                }
                            }
                        }
                    ),
                    encoding="utf-8",
                )
                return path

            bad_type = write_template(
                "bad_type.json", [{"id": "{{EVAL_MODEL}}", "samplingParams": "bad"}]
            )
            no_entry = write_template("no_entry.json", [{"id": "another-model"}])
            for label, template in (("bad_type", bad_type), ("no_entry", no_entry)):
                with self.subTest(case=label):
                    for mode in ("enabled", "disabled"):
                        proc = self._run_cli(
                            [
                                "--dry-run",
                                "--models-template",
                                str(template),
                                "--thinking-mode",
                                mode,
                                "--setups-dir",
                                str(setups_dir),
                                "--tasks-dir",
                                str(tasks_dir),
                            ],
                            root,
                        )
                        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                        self.assertIn("eval model entry" if label == "no_entry" else "samplingParams", proc.stderr)

            # Without the flag the template is not touched by the thinking mode.
            plain = self._run_cli(
                [
                    "--dry-run",
                    "--models-template",
                    str(bad_type),
                    "--setups-dir",
                    str(setups_dir),
                    "--tasks-dir",
                    str(tasks_dir),
                ],
                root,
            )
            self.assertEqual(plain.returncode, 0, plain.stderr)

            # The request pin needs the eval model entry, with or without the flag.
            missing_entry = self._run_cli(
                [
                    "--dry-run",
                    "--models-template",
                    str(no_entry),
                    "--setups-dir",
                    str(setups_dir),
                    "--tasks-dir",
                    str(tasks_dir),
                ],
                root,
            )
            self.assertEqual(missing_entry.returncode, 2, missing_entry.stdout + missing_entry.stderr)
            self.assertIn("no model entry with id", missing_entry.stderr)

    def test_thinking_mode_dry_run_logs_csv_and_staged_models_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            _install_fake_docker(bin_dir)
            setups_dir, tasks_dir = _create_workspace_fixtures(root)
            shutil.rmtree(setups_dir / "custom")

            bad = self._run_cli(
                ["--dry-run", "--thinking-mode", "bogus", "--setups-dir", str(setups_dir), "--tasks-dir", str(tasks_dir)],
                root,
            )
            self.assertEqual(bad.returncode, 2)

            for flag_args, label, thinking_mode in (
                ([], "default", None),
                (["--thinking-mode", "enabled"], "enabled", "enabled"),
                (["--thinking-mode", "disabled"], "disabled", "disabled"),
            ):
                with self.subTest(thinking_mode=label):
                    dry = self._run_cli(
                        ["--dry-run", *flag_args, "--setups-dir", str(setups_dir), "--tasks-dir", str(tasks_dir)],
                        root,
                    )
                    self.assertEqual(dry.returncode, 0, dry.stderr)
                    self.assertIn(f"thinking_mode={label}", dry.stdout.splitlines()[0])

                    case_dir = root / f"run_{label}"
                    case_dir.mkdir()
                    dumped = case_dir / "staged_models.json"
                    results_csv = case_dir / "results.csv"
                    proc = self._run_cli(
                        [
                            "--passes",
                            "1",
                            *flag_args,
                            "--results",
                            str(results_csv),
                            "--setups-dir",
                            str(setups_dir),
                            "--tasks-dir",
                            str(tasks_dir),
                        ],
                        case_dir,
                        env_overrides={
                            "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                            "EVAL_API_KEY": "dummy-secret",
                            "FAKE_DOCKER_DUMP_MODELS": str(dumped),
                        },
                    )
                    self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                    self.assertIn(f"(thinking_mode={label})", proc.stdout)

                    header = results_csv.read_text(encoding="utf-8").splitlines()[0].split(",")
                    self.assertEqual(len(header), 22)

                    stderr_lines = (case_dir / "logs" / "stock-pi" / "sample_bugfix_pass1.stderr.log").read_text(
                        encoding="utf-8"
                    ).splitlines()
                    if thinking_mode is None:
                        self.assertFalse(any("thinking-mode:" in line for line in stderr_lines))
                    else:
                        self.assertEqual(stderr_lines[0], f"[eval_runner] thinking-mode: {thinking_mode}")

                    staged_doc = json.loads(dumped.read_text(encoding="utf-8"))
                    expected_doc = eval_runner.generate_models_json(
                        "http://eval-proxy:8080/v1",
                        eval_runner.DEFAULT_MODEL,
                        thinking_mode=thinking_mode,
                        setup_name="stock-pi",
                    )
                    self.assertEqual(staged_doc, expected_doc)
                    self.assertEqual(staged_doc["providers"]["eval"]["headers"], {"X-Eval-Setup": "stock-pi"})


if __name__ == "__main__":
    unittest.main()
