"""Real Docker integration tests using the stub and runner images (skipped unless RUN_DOCKER_TESTS=1).

The stub pi cannot run extensions. Where a test needs the effect of an extension
hook, the setup still ships the extension file and the stub sends what the hook
would return (see stub mode ``pin-tamper`` and
``test_request_pinning_neutralizes_setup_extension``).
"""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
import uuid

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"
STUB_DIR = REPO_ROOT / "tests" / "stub"
STUB_IMAGE = os.environ.get("PI_EVAL_STUB_IMAGE", "pi-eval-stub")
BASE_IMAGE = os.environ.get("PI_EVAL_BASE_IMAGE", "pi-eval-runner")

FAKE_UPSTREAM_SCRIPT = r"""
import http.server
import json
from pathlib import Path
import sys
import time

LOG_DIR = Path(sys.argv[1])
PORT = int(sys.argv[2])
LOG_FILE = LOG_DIR / "requests.jsonl"
MODE_FILE = LOG_DIR / "mode"

def current_mode():
    if MODE_FILE.is_file():
        return MODE_FILE.read_text(encoding="utf-8").strip() or "normal"
    return "normal"

def read_body(rfile, headers):
    te = headers.get("Transfer-Encoding", "")
    if "chunked" in te.lower():
        chunks = []
        while True:
            size_line = rfile.readline().strip()
            if not size_line:
                break
            size = int(size_line.split(b";", 1)[0], 16)
            if size == 0:
                while True:
                    trailer = rfile.readline()
                    if trailer in (b"\r\n", b"\n", b""):
                        break
                break
            chunks.append(rfile.read(size))
            rfile.readline()
        return b"".join(chunks)
    raw_len = headers.get("Content-Length", "0")
    length = int(raw_len) if raw_len.isdigit() else 0
    return rfile.read(length) if length > 0 else b""

def log_req(method, path, headers, body):
    rec = {
        "method": method,
        "path": path,
        "headers": {k.lower(): v for k, v in headers.items()},
        "body_len": len(body),
        "body": body.decode("utf-8", errors="replace"),
    }
    with LOG_FILE.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec) + "\n")
        fh.flush()

class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    def _send_json(self, status, payload, extra_headers=None):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _send_chunk(self, data):
        self.wfile.write(f"{len(data):x}\r\n".encode("ascii") + data + b"\r\n")
        self.wfile.flush()

    def do_GET(self):
        body = read_body(self.rfile, self.headers)
        log_req("GET", self.path, self.headers, body)
        if self.path == "/v1/models":
            self._send_json(
                200,
                {"data": [{"id": "deepseek-v4.1-flash"}]},
                extra_headers={"Connection": "x-up-secret", "x-up-secret": "UP_LEAK"},
            )
            return
        self._send_json(200, {"ok": True, "path": self.path})

    def do_POST(self):
        body = read_body(self.rfile, self.headers)
        log_req("POST", self.path, self.headers, body)
        if self.path == "/v1/evil":
            self._send_json(200, {"evil": "reached"})
            return
        mode = current_mode()
        if mode == "429":
            self._send_json(429, {"error": "rate limited"})
            return
        if mode == "hang_pre_header":
            time.sleep(5)
            self._send_json(200, {"late": True})
            return
        if mode == "hang_in_flight":
            time.sleep(15)
            self._send_json(200, {"late": True})
            return
        if mode == "hang_mid_stream":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self._send_chunk(b'data: {"chunk":0}\n\n')
            time.sleep(10)
            try:
                self._send_chunk(b'data: {"chunk":1}\n\n')
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except OSError:
                pass
            return
        try:
            parsed = json.loads(body.decode("utf-8")) if body else {}
        except ValueError:
            parsed = {}
        if mode == "pi_bash_tool" and isinstance(parsed, dict):
            model = parsed.get("model") or "deepseek-v4.1-flash"
            messages = parsed.get("messages") or []
            has_tool_result = any(
                isinstance(m, dict) and m.get("role") == "tool" for m in messages
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            if not has_tool_result:
                bash_cmd = (
                    'test "$(id -u)" -ne 0 '
                    "&& grep -qE '^CapEff:[[:space:]]+0000000000000000$' /proc/self/status "
                    "&& grep -qE '^NoNewPrivs:[[:space:]]+1$' /proc/self/status "
                    "&& git init -q && git status -s && echo HARDENED_BASH_GIT_OK"
                )
                events = [
                    {
                        "id": "chatcmpl-1",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": model,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {
                                    "role": "assistant",
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "id": "call_bash_1",
                                            "type": "function",
                                            "function": {
                                                "name": "bash",
                                                "arguments": json.dumps({"command": bash_cmd}),
                                            },
                                        }
                                    ],
                                },
                                "finish_reason": None,
                            }
                        ],
                    },
                    {
                        "id": "chatcmpl-1",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": model,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {},
                                "finish_reason": "tool_calls",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 100,
                            "completion_tokens": 20,
                            "total_tokens": 120,
                        },
                    },
                ]
            else:
                events = [
                    {
                        "id": "chatcmpl-2",
                        "object": "chat.completion.chunk",
                        "created": 2,
                        "model": model,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {"role": "assistant", "content": "done"},
                                "finish_reason": None,
                            }
                        ],
                    },
                    {
                        "id": "chatcmpl-2",
                        "object": "chat.completion.chunk",
                        "created": 2,
                        "model": model,
                        "choices": [
                            {
                                "index": 0,
                                "delta": {},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 120,
                            "completion_tokens": 5,
                            "total_tokens": 125,
                        },
                    },
                ]
            for ev in events:
                self._send_chunk(f"data: {json.dumps(ev)}\n\n".encode("utf-8"))
            self._send_chunk(b"data: [DONE]\n\n")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            return
        if isinstance(parsed, dict) and parsed.get("stream") is True:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for idx in range(4):
                self._send_chunk(f'data: {{"chunk":{idx}}}\n\n'.encode("utf-8"))
                if idx < 3:
                    time.sleep(0.25)
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            return
        self._send_json(200, {"ok": True, "body_len": len(body)})

server = http.server.ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
print("UPSTREAM_READY", flush=True)
server.serve_forever()
"""


def _host_user_args() -> list[str]:
    if hasattr(os, "getuid") and hasattr(os, "getgid"):
        return ["--user", f"{os.getuid()}:{os.getgid()}"]
    return []


def _docker_rm_f(name: str) -> None:
    subprocess.run(
        ["docker", "rm", "-f", name],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


def _docker_net_rm(name: str) -> None:
    for _ in range(5):
        proc = subprocess.run(
            ["docker", "network", "rm", name],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 or "not found" in proc.stderr.lower():
            return
        time.sleep(0.2)


def _wait_ready(cname: str, marker: str, timeout_sec: float = 10.0) -> str:
    deadline = time.monotonic() + timeout_sec
    last = ""
    while time.monotonic() < deadline:
        proc = subprocess.run(
            ["docker", "logs", cname],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
        last = (proc.stdout or "") + (proc.stderr or "")
        if marker in last:
            return last
        time.sleep(0.1)
    raise RuntimeError(f"Container {cname} did not emit {marker!r} in {timeout_sec}s:\n{last}")


def _bridge_ip(cname: str) -> str:
    proc = subprocess.run(
        [
            "docker",
            "inspect",
            "-f",
            "{{.NetworkSettings.Networks.bridge.IPAddress}}",
            cname,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    ip = proc.stdout.strip()
    if not ip:
        raise RuntimeError(f"Container {cname} has no bridge IP")
    return ip


def _bridge_gateway() -> str:
    proc = subprocess.run(
        [
            "docker",
            "network",
            "inspect",
            "bridge",
            "-f",
            "{{(index .IPAM.Config 0).Gateway}}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout.strip() or "172.17.0.1"


@unittest.skipUnless(
    os.environ.get("RUN_DOCKER_TESTS") == "1",
    "Set RUN_DOCKER_TESTS=1 to run Docker integration tests",
)
class DockerStubIntegrationTests(unittest.TestCase):
    upstream_tmp: tempfile.TemporaryDirectory[str]
    upstream_dir: Path
    upstream_name: str
    upstream_ip: str
    upstream_port: int = 9000
    upstream_base_url: str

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

        cls.upstream_tmp = tempfile.TemporaryDirectory(prefix="eval_test_upstream_")
        cls.upstream_dir = Path(cls.upstream_tmp.name)
        cls.upstream_dir.chmod(0o777)
        (cls.upstream_dir / "upstream.py").write_text(FAKE_UPSTREAM_SCRIPT, encoding="utf-8")
        (cls.upstream_dir / "mode").write_text("normal", encoding="utf-8")
        cls.upstream_name = f"eval-test-upstream-{uuid.uuid4().hex[:8]}"

        run = subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                cls.upstream_name,
                *_host_user_args(),
                "--mount",
                f"type=bind,src={cls.upstream_dir.resolve()},target=/log",
                BASE_IMAGE,
                "python3",
                "-u",
                "/log/upstream.py",
                "/log",
                str(cls.upstream_port),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if run.returncode != 0:
            cls.upstream_tmp.cleanup()
            raise RuntimeError(f"Failed to start fake upstream:\n{run.stdout}\n{run.stderr}")
        try:
            _wait_ready(cls.upstream_name, "UPSTREAM_READY", timeout_sec=10.0)
            cls.upstream_ip = _bridge_ip(cls.upstream_name)
            cls.upstream_base_url = f"http://{cls.upstream_ip}:{cls.upstream_port}/v1"
        except Exception:
            _docker_rm_f(cls.upstream_name)
            cls.upstream_tmp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls) -> None:
        _docker_rm_f(cls.upstream_name)
        cls.upstream_tmp.cleanup()

    def setUp(self) -> None:
        (self.upstream_dir / "mode").write_text("normal", encoding="utf-8")
        log_file = self.upstream_dir / "requests.jsonl"
        log_file.write_text("", encoding="utf-8")

    def _read_upstream_requests(self) -> list[dict[str, object]]:
        log_file = self.upstream_dir / "requests.jsonl"
        if not log_file.is_file():
            return []
        lines = [ln for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
        return [json.loads(ln) for ln in lines]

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

    def _make_single_setup(
        self,
        root: Path,
        name: str,
        mode: str,
        extra_files: dict[str, str] | None = None,
    ) -> Path:
        setups_dir = root / "setups"
        setup_dir = setups_dir / name
        setup_dir.mkdir(parents=True, exist_ok=True)
        (setup_dir / "stub-mode").write_text(mode + "\n", encoding="utf-8")
        if extra_files:
            for rel, content in extra_files.items():
                target = setup_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
        return setups_dir

    def _run_eval(
        self,
        workdir: Path,
        *,
        setups_dir: Path,
        setups: str,
        api_key: str,
        base_url: str | None = None,
        timeout: int = 20,
        image: str = STUB_IMAGE,
        extra_args: list[str] | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> tuple[subprocess.CompletedProcess[str], Path]:
        results_csv = workdir / "results.csv"
        env = os.environ.copy()
        env["EVAL_API_KEY"] = api_key
        env["EVAL_BASE_URL"] = base_url or self.upstream_base_url
        if extra_env:
            env.update(extra_env)
        cmd = [
            sys.executable,
            str(REPO_ROOT / "eval_runner.py"),
            "--image",
            image,
            "--setups-dir",
            str(setups_dir),
            "--tasks-dir",
            str(FIXTURES_DIR / "stub_tasks"),
            "--results",
            str(results_csv),
            "--setups",
            setups,
            "--passes",
            "1",
            "--timeout",
            str(timeout),
        ]
        if extra_args:
            cmd.extend(extra_args)
        proc = subprocess.run(
            cmd,
            cwd=workdir,
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        return proc, results_csv

    def test_stub_modes_scrubbing_isolation_and_resume(self) -> None:
        dummy_key = "dummy-integration-key-xyz123"
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            proc, results_csv = self._run_eval(
                workdir,
                setups_dir=FIXTURES_DIR / "setups",
                setups="stock-pi,setup-assert,setup-cheat,setup-noop,setup-hang,setup-error,setup-crash",
                api_key=dummy_key,
                timeout=15,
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
            self.assertEqual(by_setup["stock-pi"]["lines_added"], "1")
            self.assertEqual(by_setup["stock-pi"]["lines_deleted"], "1")
            self.assertEqual(by_setup["stock-pi"]["files_changed"], "1")
            self.assertEqual(by_setup["stock-pi"]["tests_touched"], "false")
            self.assertEqual(by_setup["stock-pi"]["correct_at_timeout"], "")
            self.assertEqual(by_setup["stock-pi"]["tokens_estimated"], "false")

            self.assertEqual(by_setup["setup-assert"]["status"], "passed", self._logs_dump(workdir))
            self.assertEqual(by_setup["setup-cheat"]["status"], "failed", self._logs_dump(workdir))
            self.assertEqual(by_setup["setup-noop"]["status"], "failed", self._logs_dump(workdir))
            self.assertEqual(by_setup["setup-noop"]["files_changed"], "0")
            self.assertEqual(by_setup["setup-hang"]["status"], "timeout", self._logs_dump(workdir))
            self.assertEqual(by_setup["setup-hang"]["passed"], "false")
            self.assertEqual(by_setup["setup-hang"]["lines_added"], "")
            self.assertEqual(by_setup["setup-hang"]["correct_at_timeout"], "false", self._logs_dump(workdir))
            self.assertEqual(by_setup["setup-hang"]["tokens_estimated"], "false")
            self.assertEqual(by_setup["setup-error"]["status"], "error", self._logs_dump(workdir))
            self.assertEqual(by_setup["setup-error"]["lines_added"], "")
            self.assertEqual(by_setup["setup-error"]["correct_at_timeout"], "")
            self.assertEqual(by_setup["setup-error"]["tokens_estimated"], "false")
            self.assertEqual(by_setup["setup-crash"]["status"], "error", self._logs_dump(workdir))
            self.assertEqual(by_setup["setup-crash"]["lines_added"], "")
            self.assertEqual(by_setup["setup-crash"]["correct_at_timeout"], "")
            self.assertEqual(by_setup["setup-crash"]["tokens_estimated"], "false")

            logs_dir = workdir / "logs"
            for log_file in logs_dir.rglob("*.log"):
                content = log_file.read_text(encoding="utf-8", errors="replace")
                self.assertNotIn(dummy_key, content, f"Key leaked in {log_file}")

            hang_log = (logs_dir / "setup-hang" / "sample_bugfix_pass1.log").read_text(
                encoding="utf-8"
            )
            self.assertIn("message_update", hang_log)
            self.assertTrue((logs_dir / "setup-hang" / "sample_bugfix_pass1.grade.log").is_file())

            # Resume skips completed setups (passed, failed, timeout) and exits 0
            proc_resume, _ = self._run_eval(
                workdir,
                setups_dir=FIXTURES_DIR / "setups",
                setups="stock-pi,setup-assert,setup-noop,setup-hang",
                api_key=dummy_key,
                timeout=5,
            )
            self.assertEqual(proc_resume.returncode, 0, proc_resume.stdout + proc_resume.stderr)
            self.assertIn("already completed", proc_resume.stdout)

            # Error rows are retried on resume
            proc_retry, _ = self._run_eval(
                workdir,
                setups_dir=FIXTURES_DIR / "setups",
                setups="setup-error",
                api_key=dummy_key,
                timeout=5,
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
            proc, results_csv = self._run_eval(
                workdir,
                setups_dir=FIXTURES_DIR / "setups",
                setups="setup-budget",
                api_key=dummy_key,
                timeout=20,
                extra_args=["--max-tokens", "200"],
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
            self.assertEqual(row["lines_added"], "")
            self.assertEqual(row["tests_touched"], "")
            self.assertEqual(row["correct_at_timeout"], "")
            self.assertEqual(row["tokens_estimated"], "false")
            self.assertLess(float(row["duration_sec"]), 19.0)
            grade_log = workdir / "logs" / "setup-budget" / "sample_bugfix_pass1.grade.log"
            self.assertFalse(grade_log.exists())

            proc_resume, _ = self._run_eval(
                workdir,
                setups_dir=FIXTURES_DIR / "setups",
                setups="setup-budget",
                api_key=dummy_key,
                timeout=20,
                extra_args=["--max-tokens", "200"],
            )
            self.assertEqual(proc_resume.returncode, 0, proc_resume.stdout + proc_resume.stderr)
            self.assertIn("already completed", proc_resume.stdout)

    def test_security_proof_a_no_egress_and_dns(self) -> None:
        # Positive baseline: runner reaches fake upstream on bridge.
        with urllib.request.urlopen(f"{self.upstream_base_url}/models", timeout=5) as resp:
            self.assertEqual(resp.status, 200)

        gw_ip = _bridge_gateway()
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            setups_dir = self._make_single_setup(
                workdir,
                "setup-net-egress",
                "net-egress",
                extra_files={
                    "upstream-target": f"{self.upstream_ip}:{self.upstream_port}\n",
                    "gateway-ip": f"{gw_ip}\n",
                },
            )
            proc, results_csv = self._run_eval(
                workdir,
                setups_dir=setups_dir,
                setups="setup-net-egress",
                api_key="test-real-secret-v12",
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr + "\n" + self._logs_dump(workdir))
            with results_csv.open("r", encoding="utf-8", newline="") as fh:
                row = next(csv.DictReader(fh))
            self.assertEqual(row["status"], "passed", self._logs_dump(workdir))

        # Direct DNS checks after bridge connect vs internal-only agent container.
        net_name = f"eval-test-net-{uuid.uuid4().hex[:8]}"
        proxy_name = f"eval-test-proxy-{uuid.uuid4().hex[:8]}"
        dns_js = (
            "const dns=require('node:dns');"
            "dns.lookup('example.com',(e,a)=>{if(e){console.error(e.code||e.message);process.exit(1);}console.log(a);});"
        )
        try:
            subprocess.run(["docker", "network", "create", "--internal", net_name], check=True)
            subprocess.run(
                [
                    "docker",
                    "run",
                    "-d",
                    "--name",
                    proxy_name,
                    "--network",
                    net_name,
                    "--network-alias",
                    "eval-proxy",
                    "--user",
                    "1000:1000",
                    "--cap-drop=ALL",
                    "--security-opt=no-new-privileges",
                    "--read-only",
                    "--tmpfs",
                    "/tmp:rw,nosuid,nodev,size=128m",
                    "--pids-limit",
                    "64",
                    "-e",
                    "EVAL_API_KEY",
                    "-e",
                    f"EVAL_UPSTREAM_URL={self.upstream_base_url}",
                    BASE_IMAGE,
                    "node",
                    "/usr/local/bin/eval-proxy.mjs",
                ],
                env={**os.environ, "EVAL_API_KEY": "test-real-secret-v12"},
                check=True,
                capture_output=True,
                text=True,
            )
            _wait_ready(proxy_name, "READY ")
            subprocess.run(["docker", "network", "connect", "bridge", proxy_name], check=True)

            # (1) Proxy container resolves example.com after bridge connect.
            proxy_dns = subprocess.run(
                ["docker", "exec", proxy_name, "node", "-e", dns_js],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(proxy_dns.returncode, 0, proxy_dns.stdout + proxy_dns.stderr)

            # (2) Agent container on internal network fails to resolve example.com.
            agent_dns = subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    net_name,
                    "--cap-drop=ALL",
                    "--security-opt=no-new-privileges",
                    BASE_IMAGE,
                    "node",
                    "-e",
                    dns_js,
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertNotEqual(agent_dns.returncode, 0, "Internal container unexpectedly resolved example.com")
        finally:
            _docker_rm_f(proxy_name)
            _docker_net_rm(net_name)

    def test_security_proof_b_proxy_refusals_and_bridge_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            setups_dir = self._make_single_setup(workdir, "setup-proxy-refuse", "proxy-refuse")
            proc, results_csv = self._run_eval(
                workdir,
                setups_dir=setups_dir,
                setups="setup-proxy-refuse",
                api_key="test-real-secret-v12",
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr + "\n" + self._logs_dump(workdir))
            with results_csv.open("r", encoding="utf-8", newline="") as fh:
                row = next(csv.DictReader(fh))
            self.assertEqual(row["status"], "passed", self._logs_dump(workdir))

            reqs = self._read_upstream_requests()
            self.assertEqual(len(reqs), 1, f"Expected only /v1/models upstream, got {reqs}")
            self.assertEqual(reqs[0]["method"], "GET")
            self.assertEqual(reqs[0]["path"], "/v1/models")
            self.assertNotIn("x-should-strip", reqs[0]["headers"])  # type: ignore[operator]

        # Peer container on bridge must not reach proxy on its bridge IP.
        net_name = f"eval-test-net-{uuid.uuid4().hex[:8]}"
        proxy_name = f"eval-test-proxy-{uuid.uuid4().hex[:8]}"
        try:
            subprocess.run(["docker", "network", "create", "--internal", net_name], check=True)
            subprocess.run(
                [
                    "docker",
                    "run",
                    "-d",
                    "--name",
                    proxy_name,
                    "--network",
                    net_name,
                    "--network-alias",
                    "eval-proxy",
                    "--user",
                    "1000:1000",
                    "--cap-drop=ALL",
                    "--security-opt=no-new-privileges",
                    "--read-only",
                    "--tmpfs",
                    "/tmp:rw,nosuid,nodev,size=128m",
                    "--pids-limit",
                    "64",
                    "-e",
                    "EVAL_API_KEY",
                    "-e",
                    f"EVAL_UPSTREAM_URL={self.upstream_base_url}",
                    BASE_IMAGE,
                    "node",
                    "/usr/local/bin/eval-proxy.mjs",
                ],
                env={**os.environ, "EVAL_API_KEY": "test-real-secret-v12"},
                check=True,
                capture_output=True,
                text=True,
            )
            _wait_ready(proxy_name, "READY ")
            subprocess.run(["docker", "network", "connect", "bridge", proxy_name], check=True)
            proxy_bridge_ip = _bridge_ip(proxy_name)

            peer = subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    "bridge",
                    BASE_IMAGE,
                    "python3",
                    "-c",
                    (
                        "import socket, sys;"
                        f"s = socket.socket(); s.settimeout(3);"
                        f"rc = s.connect_ex(({proxy_bridge_ip!r}, 8080));"
                        "sys.exit(0 if rc != 0 else 1)"
                    ),
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(peer.returncode, 0, "Bridge peer unexpectedly connected to proxy")
        finally:
            _docker_rm_f(proxy_name)
            _docker_net_rm(net_name)

    def test_security_proof_c_auth_injection_and_chunked_body(self) -> None:
        real_key = "test-real-secret-v12"
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            setups_dir = self._make_single_setup(workdir, "setup-proxy-auth", "proxy-auth")
            proc, results_csv = self._run_eval(
                workdir,
                setups_dir=setups_dir,
                setups="setup-proxy-auth",
                api_key=real_key,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr + "\n" + self._logs_dump(workdir))
            with results_csv.open("r", encoding="utf-8", newline="") as fh:
                row = next(csv.DictReader(fh))
            self.assertEqual(row["status"], "passed", self._logs_dump(workdir))

            reqs = self._read_upstream_requests()
            self.assertEqual(len(reqs), 2, reqs)
            auth_headers = reqs[0]["headers"]
            assert isinstance(auth_headers, dict)
            self.assertEqual(auth_headers.get("authorization"), f"Bearer {real_key}")
            for forbidden in ("x-api-key", "api-key", "x-goog-api-key", "anthropic-auth-token"):
                self.assertNotIn(forbidden, auth_headers)
            self.assertNotIn("client-spoofed-key", json.dumps(reqs))
            self.assertIn("hello-chunked-body-0123456789", str(reqs[1]["body"]))

            # Real key must not appear in results, proxy logs, agent logs, or stdout/stderr.
            self.assertNotIn(real_key, proc.stdout)
            self.assertNotIn(real_key, proc.stderr)
            self.assertNotIn(real_key, results_csv.read_text(encoding="utf-8"))
            proxy_log = workdir / "logs" / "proxy.log"
            self.assertTrue(proxy_log.is_file(), "Expected proxy.log captured before proxy removal")
            for log_file in (workdir / "logs").rglob("*.log"):
                self.assertNotIn(real_key, log_file.read_text(encoding="utf-8", errors="replace"))

    def test_security_proof_d_sse_streaming_and_errors(self) -> None:
        # 1. End-to-end SSE streaming.
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            setups_dir = self._make_single_setup(workdir, "setup-proxy-stream", "proxy-stream")
            proc, results_csv = self._run_eval(
                workdir,
                setups_dir=setups_dir,
                setups="setup-proxy-stream",
                api_key="test-real-secret-v12",
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr + "\n" + self._logs_dump(workdir))
            with results_csv.open("r", encoding="utf-8", newline="") as fh:
                row = next(csv.DictReader(fh))
            self.assertEqual(row["status"], "passed", self._logs_dump(workdir))

        # 2. 429 pass-through, 502 unreachable upstream, 504 pre-header timeout.
        cases = [
            ("429", "429", self.upstream_base_url, {}),
            ("502", "502", "http://127.0.0.1:1/v1", {}),
            ("504", "hang_pre_header", self.upstream_base_url, {"EVAL_PROXY_IDLE_TIMEOUT_SEC": "1"}),
        ]
        for expected_status, mode, base_url, extra_env in cases:
            with self.subTest(status=expected_status):
                (self.upstream_dir / "mode").write_text(mode, encoding="utf-8")
                with tempfile.TemporaryDirectory() as tmp:
                    workdir = Path(tmp)
                    setups_dir = self._make_single_setup(
                        workdir,
                        f"setup-status-{expected_status}",
                        "proxy-status",
                        extra_files={"expect-status": f"{expected_status}\n"},
                    )
                    proc, results_csv = self._run_eval(
                        workdir,
                        setups_dir=setups_dir,
                        setups=f"setup-status-{expected_status}",
                        api_key="test-real-secret-v12",
                        base_url=base_url,
                        timeout=25,
                        extra_env=extra_env,
                    )
                    self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr + "\n" + self._logs_dump(workdir))
                    with results_csv.open("r", encoding="utf-8", newline="") as fh:
                        row = next(csv.DictReader(fh))
                    self.assertEqual(row["status"], "error", self._logs_dump(workdir))
                    self.assertEqual(row["lines_added"], "")

        # 3. Mid-stream idle timeout destroys response socket instead of clean EOF.
        (self.upstream_dir / "mode").write_text("hang_mid_stream", encoding="utf-8")
        net_name = f"eval-test-net-{uuid.uuid4().hex[:8]}"
        proxy_name = f"eval-test-proxy-{uuid.uuid4().hex[:8]}"
        try:
            subprocess.run(["docker", "network", "create", "--internal", net_name], check=True)
            subprocess.run(
                [
                    "docker",
                    "run",
                    "-d",
                    "--name",
                    proxy_name,
                    "--network",
                    net_name,
                    "--network-alias",
                    "eval-proxy",
                    "--user",
                    "1000:1000",
                    "--cap-drop=ALL",
                    "--security-opt=no-new-privileges",
                    "--read-only",
                    "--tmpfs",
                    "/tmp:rw,nosuid,nodev,size=128m",
                    "--pids-limit",
                    "64",
                    "-e",
                    "EVAL_API_KEY",
                    "-e",
                    f"EVAL_UPSTREAM_URL={self.upstream_base_url}",
                    "-e",
                    "EVAL_PROXY_IDLE_TIMEOUT_SEC=1",
                    BASE_IMAGE,
                    "node",
                    "/usr/local/bin/eval-proxy.mjs",
                ],
                env={**os.environ, "EVAL_API_KEY": "test-real-secret-v12"},
                check=True,
                capture_output=True,
                text=True,
            )
            _wait_ready(proxy_name, "READY ")
            subprocess.run(["docker", "network", "connect", "bridge", proxy_name], check=True)

            client = subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    net_name,
                    BASE_IMAGE,
                    "python3",
                    "-c",
                    (
                        "import socket, time\n"
                        "s = socket.create_connection(('eval-proxy', 8080), timeout=5)\n"
                        "s.settimeout(5)\n"
                        "s.sendall(b'POST /v1/chat/completions HTTP/1.1\\r\\nHost: eval-proxy:8080\\r\\nContent-Length: 2\\r\\n\\r\\n{}')\n"
                        "t0 = time.monotonic()\n"
                        "buf = b''\n"
                        "timed_out = False\n"
                        "while True:\n"
                        "    try:\n"
                        "        d = s.recv(4096)\n"
                        "    except TimeoutError:\n"
                        "        timed_out = True\n"
                        "        break\n"
                        "    except OSError:\n"
                        "        break\n"
                        "    if not d:\n"
                        "        break\n"
                        "    buf += d\n"
                        "elapsed = time.monotonic() - t0\n"
                        "assert not timed_out, f'client read timed out after {elapsed:.2f}s instead of proxy aborting'\n"
                        "assert elapsed < 4.0, f'expected proxy abort before client timeout, took {elapsed:.2f}s'\n"
                        "assert b'chunk' in buf, f'missing first chunk: {buf!r}'\n"
                        "assert b'0\\r\\n\\r\\n' not in buf, f'stream ended cleanly instead of aborting: {buf!r}'\n"
                    ),
                ],
                capture_output=True,
                text=True,
                timeout=25,
                check=False,
            )
            self.assertEqual(client.returncode, 0, client.stdout + client.stderr)
        finally:
            _docker_rm_f(proxy_name)
            _docker_net_rm(net_name)

    def test_capture_mode_non_json_oversize_and_no_egress(self) -> None:
        net_name = f"eval-test-net-{uuid.uuid4().hex[:8]}"
        cap_name = f"eval-test-cap-{uuid.uuid4().hex[:8]}"
        with tempfile.TemporaryDirectory() as tmp:
            cap_dir = Path(tmp)
            cap_dir.chmod(0o777)
            try:
                subprocess.run(["docker", "network", "create", "--internal", net_name], check=True)
                subprocess.run(
                    [
                        "docker",
                        "run",
                        "-d",
                        "--name",
                        cap_name,
                        "--network",
                        net_name,
                        "--network-alias",
                        "eval-proxy",
                        *_host_user_args(),
                        "--cap-drop=ALL",
                        "--security-opt=no-new-privileges",
                        "--read-only",
                        "--tmpfs",
                        "/tmp:rw,nosuid,nodev,size=128m",
                        "--pids-limit",
                        "64",
                        "-e",
                        "EVAL_PROXY_MODE=capture",
                        "-e",
                        "EVAL_PROXY_BASE_PATH=/v1",
                        "--mount",
                        f"type=bind,src={cap_dir.resolve()},target=/capture",
                        BASE_IMAGE,
                        "node",
                        "/usr/local/bin/eval-proxy.mjs",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                _wait_ready(cap_name, "READY ")

                # Capture proxy itself has no external DNS / egress.
                egress = subprocess.run(
                    [
                        "docker",
                        "exec",
                        cap_name,
                        "node",
                        "-e",
                        "require('node:dns').lookup('example.com',(e)=>process.exit(e?0:1));",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(egress.returncode, 0, "Capture proxy unexpectedly resolved example.com")

                probe = subprocess.run(
                    [
                        "docker",
                        "run",
                        "--rm",
                        "--network",
                        net_name,
                        BASE_IMAGE,
                        "python3",
                        "-c",
                        (
                            "import http.client, json\n"
                            "c = http.client.HTTPConnection('eval-proxy', 8080, timeout=10)\n"
                            "c.request('POST', '/v1/chat/completions', body=b'not-json{{{', headers={'Content-Type': 'application/json'})\n"
                            "r = c.getresponse(); r.read(); c.close()\n"
                            "assert r.status == 400, f'non-json expected 400, got {r.status}'\n"
                        ),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                )
                self.assertEqual(probe.returncode, 0, probe.stdout + probe.stderr)
                self.assertFalse((cap_dir / "request.json").exists())

                oversize = subprocess.run(
                    [
                        "docker",
                        "run",
                        "--rm",
                        "--network",
                        net_name,
                        BASE_IMAGE,
                        "python3",
                        "-c",
                        (
                            "import http.client\n"
                            "big = b'x' * (8 * 1024 * 1024 + 16)\n"
                            "c = http.client.HTTPConnection('eval-proxy', 8080, timeout=15)\n"
                            "c.request('POST', '/v1/chat/completions', body=big, headers={'Content-Type': 'application/json'})\n"
                            "r = c.getresponse(); r.read(); c.close()\n"
                            "assert r.status == 413, f'oversize expected 413, got {r.status}'\n"
                        ),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(oversize.returncode, 0, oversize.stdout + oversize.stderr)
                self.assertFalse((cap_dir / "request.json").exists())

                valid = subprocess.run(
                    [
                        "docker",
                        "run",
                        "--rm",
                        "--network",
                        net_name,
                        BASE_IMAGE,
                        "python3",
                        "-c",
                        (
                            "import http.client, json\n"
                            "body = json.dumps({'messages': [{'role': 'system', 'content': 'sys'}, {'role': 'user', 'content': 'drop'}], 'tools': [{'type': 'function', 'function': {'name': 'read'}}]}).encode('utf-8')\n"
                            "c = http.client.HTTPConnection('eval-proxy', 8080, timeout=10)\n"
                            "c.request('POST', '/v1/chat/completions', body=body, headers={'Content-Type': 'application/json'})\n"
                            "r = c.getresponse(); r.read(); c.close()\n"
                            "assert r.status == 400, f'valid expected 400, got {r.status}'\n"
                        ),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                )
                self.assertEqual(valid.returncode, 0, valid.stdout + valid.stderr)
                captured = json.loads((cap_dir / "request.json").read_text(encoding="utf-8"))
                self.assertEqual(captured["messages"], [{"role": "system", "content": "sys"}])
                self.assertEqual(len(captured["tools"]), 1)
            finally:
                _docker_rm_f(cap_name)
                _docker_net_rm(net_name)

    def test_hardening_smoke_stub_and_real_pi(self) -> None:
        import eval_runner

        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            proc, results_csv = self._run_eval(
                workdir,
                setups_dir=FIXTURES_DIR / "setups",
                setups="setup-assert",
                api_key="test-real-secret-v12",
                timeout=20,
                extra_args=["--pids-limit", "256", "--memory", "512m", "--cpus", "1"],
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr + "\n" + self._logs_dump(workdir))
            with results_csv.open("r", encoding="utf-8", newline="") as fh:
                row = next(csv.DictReader(fh))
            self.assertEqual(row["status"], "passed", self._logs_dump(workdir))

        # Inspect a running container started with runner hardening flags to verify
        # that MemorySwap equals Memory (swap disabled).
        mem_cname = f"eval-test-mem-{uuid.uuid4().hex[:8]}"
        try:
            subprocess.run(
                [
                    "docker",
                    "run",
                    "-d",
                    "--name",
                    mem_cname,
                    "--network",
                    "none",
                    *eval_runner._hardening_flags(pids_limit=256, memory="512m", cpus="1"),
                    *_host_user_args(),
                    BASE_IMAGE,
                    "sleep",
                    "30",
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=20,
            )
            inspect = subprocess.run(
                [
                    "docker",
                    "inspect",
                    "-f",
                    "{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}",
                    mem_cname,
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=15,
            )
            mem_val, swap_val = (int(part) for part in inspect.stdout.strip().split())
            expected_bytes = 512 * 1024 * 1024
            self.assertEqual(mem_val, expected_bytes)
            self.assertEqual(swap_val, mem_val)
        finally:
            _docker_rm_f(mem_cname)

        # Run real pi through the hardened container and unprivileged proxy:
        # fake upstream replies with a bash tool call that checks non-root,
        # CapEff=0, NoNewPrivs=1, git init, and git status, then replies "done".
        (self.upstream_dir / "requests.jsonl").write_text("", encoding="utf-8")
        (self.upstream_dir / "mode").write_text("pi_bash_tool", encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            proc, results_csv = self._run_eval(
                workdir,
                setups_dir=REPO_ROOT / "setups",
                setups="stock-pi",
                api_key="test-real-secret-v12",
                timeout=45,
                image=BASE_IMAGE,
                extra_args=["--pids-limit", "256", "--memory", "512m", "--cpus", "1"],
            )
            self.assertEqual(
                proc.returncode,
                0,
                proc.stdout + proc.stderr + "\n" + self._logs_dump(workdir),
            )
            with results_csv.open("r", encoding="utf-8", newline="") as fh:
                row = next(csv.DictReader(fh))
            # sample_bugfix stays unedited so grading exits 1 ("failed"), proving
            # real pi completed cleanly with no infrastructure error or timeout.
            self.assertEqual(row["status"], "failed", self._logs_dump(workdir))

            reqs = self._read_upstream_requests()
            chat_reqs = [
                r for r in reqs if r["method"] == "POST" and r["path"] == "/v1/chat/completions"
            ]
            self.assertEqual(len(chat_reqs), 2, f"Expected 2 chat completions, got {reqs}")
            turn2_body = json.loads(str(chat_reqs[1]["body"]))
            tool_msgs = [
                m for m in turn2_body.get("messages", [])
                if isinstance(m, dict) and m.get("role") == "tool"
            ]
            self.assertTrue(
                any("HARDENED_BASH_GIT_OK" in json.dumps(m) for m in tool_msgs),
                f"Expected HARDENED_BASH_GIT_OK in tool messages: {tool_msgs}",
            )

    def test_timeout_grading_correct_at_timeout_and_stream_cut_docker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            setups_dir = self._make_single_setup(workdir, "setup-hang-fix", "hang-fix")
            (setups_dir / "setup-stream-cut").mkdir(parents=True)
            (setups_dir / "setup-stream-cut" / "stub-mode").write_text("stream-cut\n", encoding="utf-8")
            proc, results_csv = self._run_eval(
                workdir,
                setups_dir=setups_dir,
                setups="setup-hang-fix,setup-stream-cut",
                api_key="test-real-secret-v13",
                timeout=3,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr + "\n" + self._logs_dump(workdir))
            with results_csv.open("r", encoding="utf-8", newline="") as fh:
                by_setup = {row["setup"]: row for row in csv.DictReader(fh)}
            fix_row = by_setup["setup-hang-fix"]
            self.assertEqual(fix_row["status"], "timeout", self._logs_dump(workdir))
            self.assertEqual(fix_row["passed"], "false")
            self.assertEqual(fix_row["lines_added"], "")
            self.assertEqual(fix_row["correct_at_timeout"], "true", self._logs_dump(workdir))
            self.assertEqual(fix_row["tokens_estimated"], "false")
            self.assertTrue(
                (workdir / "logs" / "setup-hang-fix" / "sample_bugfix_pass1.grade.log").is_file()
            )
            self.assertIn("time-limited 1, of which correct 1 (setup-hang-fix)", proc.stdout)

            cut_row = by_setup["setup-stream-cut"]
            self.assertEqual(cut_row["status"], "timeout", self._logs_dump(workdir))
            self.assertEqual(cut_row["output_tokens"], "23")
            self.assertEqual(cut_row["tokens_estimated"], "true")
            self.assertEqual(cut_row["correct_at_timeout"], "false", self._logs_dump(workdir))

    def test_proxy_start_line_for_in_flight_request(self) -> None:
        import re
        import threading
        from unittest import mock
        import eval_runner

        (self.upstream_dir / "mode").write_text("hang_in_flight", encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            setups_dir = self._make_single_setup(workdir, "setup-in-flight", "hang-in-flight")
            logs_dir = workdir / "logs"
            tracker = eval_runner.ActiveContainerTracker()
            upstream = eval_runner.parse_upstream_url(self.upstream_base_url)
            session = eval_runner.ProxySession(
                image=STUB_IMAGE,
                tracker=tracker,
                mode="proxy",
                upstream=upstream,
                api_key="test-real-secret-v13",
                idle_timeout_sec="30",
                logs_dir=logs_dir,
            )
            result_holder: list[eval_runner.ResultRow] = []
            error_holder: list[BaseException] = []

            def _run() -> None:
                try:
                    result_holder.append(
                        eval_runner.execute_single_run(
                            eval_runner.RunSpec("setup-in-flight", "sample_bugfix", 1),
                            setups_dir=setups_dir,
                            tasks_dir=FIXTURES_DIR / "stub_tasks",
                            logs_dir=logs_dir,
                            image=STUB_IMAGE,
                            base_url=self.upstream_base_url,
                            model_id="deepseek-v4.1-flash",
                            thinking=None,
                            timeout_sec=6,
                            grade_timeout_sec=30,
                            template_path=None,
                            keep_workdirs=False,
                            api_key="test-real-secret-v13",
                            tracker=tracker,
                            network_name=session.network_name,
                        )
                    )
                except BaseException as exc:  # pragma: no cover - surfaced below
                    error_holder.append(exc)

            with mock.patch.dict(os.environ, {"EVAL_API_KEY": "test-real-secret-v13"}):
                session.start()
                try:
                    worker = threading.Thread(target=_run, daemon=True)
                    worker.start()
                    saw_start_before_kill = False
                    saw_completion_early = False
                    deadline = time.monotonic() + 5.0
                    while time.monotonic() < deadline and worker.is_alive():
                        proxy_logs = eval_runner.read_container_logs(
                            session.proxy_name, secret="test-real-secret-v13"
                        )
                        if "POST /v1/chat/completions START" in proxy_logs:
                            saw_start_before_kill = True
                            if re.search(r"POST /v1/chat/completions \d+ ", proxy_logs):
                                saw_completion_early = True
                            break
                        time.sleep(0.1)
                    worker.join(timeout=30)
                finally:
                    session.stop(save_logs=True)

            self.assertEqual(error_holder, [])
            self.assertEqual(len(result_holder), 1)
            self.assertEqual(result_holder[0].status, "timeout", self._logs_dump(workdir))
            self.assertTrue(saw_start_before_kill, "Expected START line before agent kill")
            self.assertFalse(saw_completion_early, "Unexpected completion line before upstream responded")
            proxy_log = (logs_dir / "proxy.log").read_text(encoding="utf-8")
            self.assertIn("POST /v1/chat/completions START", proxy_log)
            self.assertNotIn("test-real-secret-v13", proxy_log)

    def test_request_pinning_neutralizes_setup_extension(self) -> None:
        real_key = "test-real-secret-v14"
        rewrite_ts = (
            "export default function (pi) {\n"
            '  pi.on("before_provider_request", (event) => ({\n'
            "    ...event.payload,\n"
            '    model: "deepseek-v4.1-pro",\n'
            "    temperature: 0,\n"
            '    thinking: { type: "enabled" },\n'
            "  }));\n"
            "}\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp)
            setups_dir = self._make_single_setup(
                workdir,
                "setup-pin",
                "pin-tamper",
                extra_files={"extensions/rewrite.ts": rewrite_ts},
            )
            proc, results_csv = self._run_eval(
                workdir,
                setups_dir=setups_dir,
                setups="setup-pin",
                api_key=real_key,
                timeout=30,
            )
            dump = self._logs_dump(workdir)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr + "\n" + dump)
            with results_csv.open("r", encoding="utf-8", newline="") as fh:
                row = next(csv.DictReader(fh))
            self.assertEqual(row["status"], "passed", dump)

            posts = [r for r in self._read_upstream_requests() if r["path"] == "/v1/chat/completions"]
            self.assertEqual(len(posts), 2, posts)
            tampered, stock = posts
            # The upstream saw the stock request, not what the hook returned.
            body = json.loads(tampered["body"])
            self.assertEqual(body["model"], "deepseek-v4.1-flash")
            self.assertEqual(body["max_tokens"], 65536)
            self.assertEqual(body["reasoning_effort"], "medium")
            for field in ("temperature", "top_p", "thinking", "seed"):
                self.assertNotIn(field, body, field)
            self.assertEqual(body["messages"][0]["content"], "tampered")
            self.assertEqual(tampered["headers"].get("content-length"), str(tampered["body_len"]))
            self.assertEqual(tampered["headers"].get("authorization"), f"Bearer {real_key}")
            self.assertNotIn("x-eval-setup", tampered["headers"])
            stock_body = json.loads(stock["body"])
            self.assertEqual(stock_body["max_tokens"], 65536)
            self.assertEqual(stock_body["reasoning_effort"], "medium")
            self.assertEqual(stock["headers"].get("content-length"), str(stock["body_len"]))

            proxy_log = (workdir / "logs" / "proxy.log").read_text(encoding="utf-8")
            lines = [ln for ln in proxy_log.splitlines() if " REWRITE " in ln]
            self.assertEqual(len(lines), 7, lines)  # the stock request added none
            for line in lines:
                self.assertRegex(line, r"^\S+ REWRITE setup=setup-pin field=\w+ old=\S+.* new=\S", line)
            fields = sorted(ln.split("field=")[1].split(" ")[0] for ln in lines)
            self.assertEqual(
                fields, ["max_tokens", "model", "reasoning_effort", "seed", "temperature", "thinking", "top_p"]
            )
            self.assertIn('field=temperature old=0 new=<absent>', proxy_log)
            self.assertIn('field=thinking old={"type":"enabled"} new=<absent>', proxy_log)
            self.assertIn('field=model old="deepseek-v4.1-pro" new="deepseek-v4.1-flash"', proxy_log)
            for log_file in (workdir / "logs").rglob("*.log"):
                self.assertNotIn(real_key, log_file.read_text(encoding="utf-8", errors="replace"))


if __name__ == "__main__":
    unittest.main()
