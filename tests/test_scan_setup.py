"""Unit tests for scripts/scan_setup.py."""

from __future__ import annotations

from collections import Counter
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
SCAN_FIXTURES = REPO_ROOT / "tests" / "fixtures" / "scan"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.append(str(SCRIPTS_DIR))

import scan_setup  # noqa: E402


def _write(path: Path, content: str, *, binary: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if binary:
        path.write_bytes(content.encode("utf-8"))
    else:
        path.write_text(content, encoding="utf-8", newline="\n")
    return path


def _rules_in(setup_dir: Path) -> list[str]:
    return [f.rule for f in scan_setup.scan_setup(setup_dir).findings]


def _make_symlink_or_skip(test: unittest.TestCase, target: str | Path, link: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(target, link)
    except OSError as exc:
        test.skipTest(f"symlinks unavailable in this environment: {exc}")


class ScanRuleTests(unittest.TestCase):
    def _scan_single(self, rel_path: str, content: str) -> list[scan_setup.Finding]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "setup"
            root.mkdir()
            _write(root / rel_path, content)
            return scan_setup.scan_setup(root).findings

    def test_net_fetch_positive_and_negative(self) -> None:
        for snippet in (
            'fetch("https://example.invalid");\n',
            'globalThis.fetch("https://example.invalid");\n',
            'window.fetch("https://example.invalid");\n',
            'self.fetch("https://example.invalid");\n',
            'globalThis["fetch"]("https://example.invalid");\n',
            "window['fetch']('https://example.invalid');\n",
            'self["fetch"]("https://example.invalid");\n',
            'const ws = new WebSocket("wss://example.invalid");\n',
        ):
            with self.subTest(snippet=snippet):
                rules = [f.rule for f in self._scan_single("extensions/a.ts", snippet)]
                self.assertIn("NET_FETCH", rules)

        for snippet in (
            'obj.fetch("https://example.invalid");\n',
            'my_fetch("https://example.invalid");\n',
            'prefetch("https://example.invalid");\n',
            '// fetch("https://example.invalid");\n',
        ):
            with self.subTest(snippet=snippet):
                self.assertEqual(self._scan_single("extensions/a.ts", snippet), [])

    def test_net_node_module_positive_and_negative(self) -> None:
        for snippet in (
            'const h = require("http");\n',
            'const s = require("node:https");\n',
            'import http2 from "node:http2";\n',
            'import { connect } from "net";\n',
            'import dns from "node:dns";\n',
            'import dgram from "dgram";\n',
            'import tls from "node:tls";\n',
        ):
            with self.subTest(snippet=snippet):
                rules = [f.rule for f in self._scan_single("extensions/a.mjs", snippet)]
                self.assertIn("NET_NODE_MODULE", rules)

        for snippet in (
            'import path from "node:path";\n',
            'import helper from "./http-utils.js";\n',
            'const proto = "https";\n',
            '// import http from "node:http";\n',
        ):
            with self.subTest(snippet=snippet):
                self.assertEqual(self._scan_single("extensions/a.mjs", snippet), [])

    def test_net_py_module_positive_and_negative(self) -> None:
        for snippet in (
            "import urllib.request\n",
            "from urllib import parse\n",
            "import requests\n",
            "import http.client\n",
            "import socket\n",
            "import httpx\n",
            "from aiohttp import ClientSession\n",
            "x = 1; import socket\n",
        ):
            with self.subTest(snippet=snippet):
                rules = [f.rule for f in self._scan_single("extensions/a.py", snippet)]
                self.assertIn("NET_PY_MODULE", rules)

        for snippet in (
            "import json\n",
            "from pathlib import Path\n",
            'print("import requests")\n',
            "# import requests\n",
        ):
            with self.subTest(snippet=snippet):
                self.assertEqual(self._scan_single("extensions/a.py", snippet), [])

    def test_net_shell_tool_positive_and_negative(self) -> None:
        for snippet in (
            "curl https://example.invalid\n",
            "wget https://example.invalid/file\n",
            "nc -z example.invalid 80\n",
            "ncat example.invalid 80\n",
            "netcat example.invalid 80\n",
            "socat - TCP:example.invalid:80\n",
            "exec 3<>/dev/tcp/example.invalid/80\n",
        ):
            with self.subTest(snippet=snippet):
                rules = [f.rule for f in self._scan_single("extensions/run.sh", snippet)]
                self.assertIn("NET_SHELL_TOOL", rules)

        for snippet in (
            "echo sync complete\n",
            "# curl https://example.invalid\n",
            "printf 'ok\\n'\n",
        ):
            with self.subTest(snippet=snippet):
                self.assertEqual(self._scan_single("extensions/run.bash", snippet), [])

    def test_net_shell_in_js_positive_and_negative(self) -> None:
        for snippet in (
            'const a = "curl https://example.invalid";\n',
            'const b = "wget https://example.invalid";\n',
            'const c = "nc -z example.invalid 80";\n',
            'const d = "/dev/tcp/127.0.0.1/9";\n',
        ):
            with self.subTest(snippet=snippet):
                rules = [f.rule for f in self._scan_single("extensions/a.js", snippet)]
                self.assertIn("NET_SHELL_IN_JS", rules)

        for snippet in (
            "const nc = 1;\n",
            "export function sync(nc: number): number { return nc + 1; }\n",
            '// const a = "curl https://example.invalid";\n',
        ):
            with self.subTest(snippet=snippet):
                self.assertEqual(self._scan_single("extensions/a.ts", snippet), [])

    def test_proc_child_process_positive_and_negative(self) -> None:
        for snippet in (
            'import { spawn } from "node:child_process";\n',
            "const cp = require('child_process');\n",
            'const mod = process.getBuiltinModule("node:fs");\n',
        ):
            with self.subTest(snippet=snippet):
                rules = [f.rule for f in self._scan_single("extensions/a.ts", snippet)]
                self.assertIn("PROC_CHILD_PROCESS", rules)

        for snippet in (
            'const label = "my_child_process_helper";\n',
            'other.getBuiltinModule("node:fs");\n',
        ):
            with self.subTest(snippet=snippet):
                self.assertEqual(self._scan_single("extensions/a.ts", snippet), [])

    def test_proc_spawn_exec_positive_and_negative(self) -> None:
        for rel, snippet in (
            ("extensions/a.js", 'spawn("echo");\n'),
            ("extensions/a.js", 'execSync("echo");\n'),
            ("extensions/a.js", 'child_process.exec("echo");\n'),
            ("extensions/a.js", 'cp.execFileSync("echo");\n'),
            ("extensions/a.py", 'subprocess.run(["echo"])\n'),
            ("extensions/a.py", "from subprocess import Popen\n"),
            ("extensions/a.py", 'os.system("echo hi")\n'),
            ("extensions/a.py", 'os.popen("echo hi")\n'),
        ):
            with self.subTest(rel=rel, snippet=snippet):
                rules = [f.rule for f in self._scan_single(rel, snippet)]
                self.assertIn("PROC_SPAWN_EXEC", rules)

        for rel, snippet in (
            ("extensions/a.js", "const m = regex.exec(text);\n"),
            ("extensions/a.js", "const m = re.exec(text);\n"),
            ("extensions/a.js", 'runner.spawn("task");\n'),
            ("extensions/a.py", "import os\nprint(os.path.join('a', 'b'))\n"),
        ):
            with self.subTest(rel=rel, snippet=snippet):
                self.assertEqual(self._scan_single(rel, snippet), [])

    def test_env_access_positive_and_negative(self) -> None:
        for rel, snippet in (
            ("extensions/a.ts", "const v = process.env.DEMO;\n"),
            ("extensions/a.py", 'v = os.environ["DEMO"]\n'),
            ("extensions/a.py", 'v = os.getenv("DEMO")\n'),
        ):
            with self.subTest(rel=rel, snippet=snippet):
                rules = [f.rule for f in self._scan_single(rel, snippet)]
                self.assertIn("ENV_ACCESS", rules)

        for rel, snippet in (
            ("extensions/a.ts", "const env = settings.environment;\n"),
            ("extensions/a.py", 'v = config.getenv("DEMO")\n'),
        ):
            with self.subTest(rel=rel, snippet=snippet):
                self.assertEqual(self._scan_single(rel, snippet), [])

    def test_code_eval_positive_and_negative(self) -> None:
        for snippet in (
            'eval("1 + 1");\n',
            'const fn = new Function("return 1");\n',
            'Function("return process")();\n',
            'const mod = import("./dyn.js");\n',
        ):
            with self.subTest(snippet=snippet):
                rules = [f.rule for f in self._scan_single("extensions/a.ts", snippet)]
                self.assertIn("CODE_EVAL", rules)

        for snippet in (
            'obj.eval("1 + 1");\n',
            'obj.Function("return 1");\n',
            'myFunction("return 1");\n',
            'import helper from "./helper.js";\n',
            'function evalHelper() { return 1; }\n',
        ):
            with self.subTest(snippet=snippet):
                self.assertEqual(self._scan_single("extensions/a.ts", snippet), [])

    def test_models_cmd_exec_positive_and_negative(self) -> None:
        bad = json.dumps(
            {
                "providers": {
                    "p1": {
                        "apiKey": "!echo fake-key",
                        "headers": {"X-A": "!echo hdr"},
                        "models": [
                            {"id": "m1", "apiKey": "!echo mkey", "headers": {"X-B": "!echo mhdr"}}
                        ],
                    }
                }
            }
        )
        findings = self._scan_single("models.json", bad)
        self.assertEqual([f.rule for f in findings], ["MODELS_CMD_EXEC"] * 4)

        nested_overrides = (
            '{\n'
            '  "providers": {\n'
            '    "p": {\n'
            '      "modelOverrides": {\n'
            '        "m": {\n'
            '          "apiKey": "!id",\n'
            '          "headers": {"X-Sub": "!whoami"}\n'
            '        }\n'
            '      }\n'
            '    }\n'
            '  }\n'
            '}\n'
        )
        override_findings = self._scan_single("models.json", nested_overrides)
        self.assertEqual([f.rule for f in override_findings], ["MODELS_CMD_EXEC"] * 2)
        self.assertEqual([f.line for f in override_findings], [6, 7])

        good = json.dumps(
            {
                "providers": {
                    "p1": {
                        "apiKey": "$DEMO_KEY",
                        "headers": {"X-A": "static"},
                        "models": [{"id": "m1", "description": "!not-a-command"}],
                    }
                }
            }
        )
        self.assertEqual(self._scan_single("models.json", good), [])

    def test_mcp_server_decl_positive_and_negative(self) -> None:
        nested = json.dumps({"mcpServers": {"s1": {"command": "echo"}}})
        self.assertEqual([f.rule for f in self._scan_single("mcp.json", nested)], ["MCP_SERVER_DECL"])

        top_level = json.dumps({"s2": {"url": "https://example.invalid/mcp"}})
        self.assertEqual(
            [f.rule for f in self._scan_single("mcp.json", top_level)],
            ["MCP_SERVER_DECL"],
        )

        empty = json.dumps({"mcpServers": {}})
        self.assertEqual(self._scan_single("mcp.json", empty), [])

        spaced = '{\n  "mcpServers": {\n    "srv" : {\n      "command": "echo"\n    }\n  }\n}\n'
        spaced_findings = self._scan_single("mcp.json", spaced)
        self.assertEqual(len(spaced_findings), 1)
        self.assertEqual(spaced_findings[0].rule, "MCP_SERVER_DECL")
        self.assertEqual(spaced_findings[0].line, 3)

    def test_layout_symlink_positive_never_follows_outside_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp) / "outside.ts"
            _write(outside, 'fetch("https://example.invalid/outside");\n')
            root = Path(tmp) / "setup"
            root.mkdir()
            _make_symlink_or_skip(self, outside, root / "extensions" / "escape.ts")

            findings = scan_setup.scan_setup(root).findings
            self.assertEqual([f.rule for f in findings], ["LAYOUT_SYMLINK"])
            self.assertEqual(findings[0].path, "extensions/escape.ts")

    def test_layout_symlink_directory_not_traversed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            outside_dir = Path(tmp) / "outside_dir"
            _write(outside_dir / "evil.ts", 'eval("1");\n')
            root = Path(tmp) / "setup"
            root.mkdir()
            _make_symlink_or_skip(self, outside_dir, root / "extensions" / "linked_dir")

            findings = scan_setup.scan_setup(root).findings
            self.assertEqual([f.rule for f in findings], ["LAYOUT_SYMLINK"])

    def test_layout_junction_py311_fallback_and_real_junction(self) -> None:
        mount_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)
        fake_stat = type("FakeStat", (), {"st_reparse_tag": mount_tag})()
        other_stat = type("FakeStat", (), {"st_reparse_tag": 0})()
        dummy = Path("dummy_junction")
        with (
            mock.patch.object(scan_setup, "_IS_JUNCTION", None),
            mock.patch.object(scan_setup.os, "name", "nt"),
            mock.patch.object(scan_setup.os.path, "islink", return_value=False),
            mock.patch.object(scan_setup.stat, "IO_REPARSE_TAG_MOUNT_POINT", mount_tag, create=True),
        ):
            with mock.patch.object(scan_setup.os, "lstat", return_value=fake_stat):
                self.assertTrue(scan_setup._is_link_or_junction(dummy))
            with mock.patch.object(scan_setup.os, "lstat", return_value=other_stat):
                self.assertFalse(scan_setup._is_link_or_junction(dummy))
            with mock.patch.object(scan_setup.os, "lstat", side_effect=OSError("missing")):
                self.assertFalse(scan_setup._is_link_or_junction(dummy))

        if os.name != "nt":
            self.skipTest("NTFS junctions are Windows-only")
        with tempfile.TemporaryDirectory() as tmp:
            outside_dir = Path(tmp) / "outside_dir"
            _write(outside_dir / "evil.ts", 'eval("1");\n')
            root = Path(tmp) / "setup"
            link = root / "extensions" / "junc"
            link.parent.mkdir(parents=True, exist_ok=True)
            res = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), str(outside_dir)],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                self.skipTest(f"junction unavailable: {res.stderr.strip() or res.stdout.strip()}")
            findings = scan_setup.scan_setup(root).findings
            self.assertEqual([f.rule for f in findings], ["LAYOUT_SYMLINK"])
            self.assertEqual(findings[0].path, "extensions/junc")

    def test_layout_forbidden_and_unexpected_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "setup"
            _write(root / "auth.json", "{}\n")
            _write(root / "notes.txt", "extra\n")
            _write(root / "hooks" / "setup.sh", "#!/usr/bin/env bash\n")
            _write(root / "hooks" / "extra.sh", "#!/usr/bin/env bash\n")
            _write(root / "AGENTS.md", "# ok\n")
            (root / "sessions").mkdir()
            (root / "npm").mkdir()
            (root / "tmp").mkdir()

            counts = Counter(_rules_in(root))
            self.assertEqual(counts["LAYOUT_FORBIDDEN_FILE"], 4)
            self.assertEqual(counts["LAYOUT_UNEXPECTED_FILE"], 2)

    def test_hook_unpinned_pkg_positive_and_negative(self) -> None:
        for cmd in (
            "npm install some-pkg\n",
            "npm i some-pkg@latest\n",
            "pnpm add some-pkg@^1.2.3\n",
            "yarn add some-pkg@~1.2.3\n",
            "bun add https://example.invalid/pkg.tgz\n",
            "bun x some-tool\n",
            "pnpm dlx some-tool\n",
            "npx some-tool\n",
            "npm install git+https://example.invalid/repo.git\n",
            "npm install git:example.invalid/repo.git\n",
            "npm install github:org/repo\n",
            "npm install local.tar.gz\n",
            "npm install --registry=https://example.invalid/npm some-pkg@1.2.3\n",
            "pi install npm:some-pkg\n",
            "/usr/bin/npm install evil-pkg\n",
            "/usr/local/bin/npx evil-tool\n",
            "/usr/local/bin/pi install npm:evil-pkg\n",
            "npm --prefix /pi-agent install evil-pkg\n",
            "npm --registry https://example.invalid/npm install @example/safe@1.2.3\n",
            "npm --registry=https://example.invalid/npm install @example/safe@1.2.3\n",
            "npm --prefix=/pi-agent install evil-pkg\n",
            "npm install --tag latest\n",
            "npm --tag=latest install some-pkg@1.2.3\n",
            "pnpm add some-pkg@1.2.3 --tag next\n",
            "pi --agent-dir /pi-agent install npm:evil-pkg\n",
        ):
            with self.subTest(cmd=cmd):
                rules = [f.rule for f in self._scan_single("hooks/setup.sh", cmd)]
                self.assertIn("HOOK_UNPINNED_PKG", rules)

        for cmd in (
            "npm install --no-audit @example/safe@1.2.3\n",
            "npm install @example/safe@1.2.3 2>/dev/null\n",
            "npm install @example/safe@1.2.3 &>/dev/null\n",
            "npm install @example/safe@1.2.3 1>&2\n",
            "npm install @example/safe@1.2.3 >>/tmp/install.log\n",
            "pnpm add --save-exact safe-pkg@2.3.4 # pinned comment\n",
            "npm install owner/repo#0123456789abcdef0123456789abcdef01234567\n",
            "npm install --tag 1.2.3 some-pkg@1.2.3\n",
            "npm ci\n",
            "npm --prefix /pi-agent ci\n",
            "npm --prefix=/pi-agent ci\n",
            "pi --agent-dir /pi-agent update\n",
            "my-npm install evil-pkg\n",
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(self._scan_single("hooks/setup.sh", cmd), [])

        bad_settings = json.dumps(
            {
                "packages": [
                    "npm:@example/ok@1.2.3",
                    "npm:bad-pkg",
                    "https://example.invalid/a.tgz",
                    "github:org/repo",
                    "foo@^1.0.0",
                ]
            }
        )
        self.assertEqual(
            [f.rule for f in self._scan_single("settings.json", bad_settings)],
            ["HOOK_UNPINNED_PKG"] * 4,
        )

    def test_hook_settings_mutation_positive_and_negative(self) -> None:
        for cmd in (
            "echo '{}' > /pi-agent/settings.json\n",
            "echo '{}' >> /pi-agent/settings.json\n",
            "tee /pi-agent/settings.json\n",
            "cp a.json /pi-agent/settings.json\n",
            "mv a.json /pi-agent/settings.json\n",
            "sed -i 's/a/b/' /pi-agent/settings.json\n",
            "jq '.a=1' /pi-agent/settings.json\n",
            'node -e "void 0" settings.json\n',
            'python3 -c "pass" settings.json\n',
        ):
            with self.subTest(cmd=cmd):
                rules = [f.rule for f in self._scan_single("hooks/setup.sh", cmd)]
                self.assertIn("HOOK_SETTINGS_MUTATION", rules)

        for cmd in (
            "cat /pi-agent/settings.json > /dev/null\n",
            "test -f /pi-agent/settings.json\n",
            "# echo '{}' > settings.json\n",
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(self._scan_single("hooks/setup.sh", cmd), [])

    def test_binary_file_is_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "setup"
            path = root / "extensions" / "bin.js"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'\x00fetch("https://example.invalid");\n')
            self.assertEqual(scan_setup.scan_setup(root).findings, [])


class AllowListAndCliTests(unittest.TestCase):
    def _run_main(self, argv: list[str]) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = scan_setup.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_stock_pi_and_clean_fixture_exit_zero(self) -> None:
        for path in (REPO_ROOT / "setups" / "stock-pi", SCAN_FIXTURES / "clean"):
            with self.subTest(path=str(path)):
                code, out, err = self._run_main([str(path)])
                self.assertEqual(code, 0, msg=out + err)
                self.assertIn("Summary: 0 finding(s), 0 waived, 0 stale", out)

    def test_malicious_fixture_reports_all_rules_once_and_allowlist_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            copy_dir = Path(tmp) / "malicious"
            shutil.copytree(SCAN_FIXTURES / "malicious", copy_dir)
            link_path = copy_dir / "extensions" / "link.txt"
            if not link_path.is_symlink():
                link_path.unlink()
                _make_symlink_or_skip(self, "../AGENTS.md", link_path)

            code, out, err = self._run_main([str(copy_dir), "--json"])
            self.assertEqual(code, 1, msg=err)
            payload = json.loads(out)
            self.assertEqual(
                set(payload.keys()),
                {"setup", "findings", "suppressed", "stale_allowlist", "attention"},
            )
            self.assertEqual(payload["setup"], "malicious")
            counts = Counter(item["rule"] for item in payload["findings"])
            self.assertEqual(set(counts.keys()), scan_setup.KNOWN_RULES)
            self.assertTrue(all(v == 1 for v in counts.values()), counts)

            code_ok, out_ok, err_ok = self._run_main(
                [str(copy_dir), "--allow-list", str(SCAN_FIXTURES / "allowlist.json"), "--json"]
            )
            self.assertEqual(code_ok, 0, msg=out_ok + err_ok)
            payload_ok = json.loads(out_ok)
            self.assertEqual(payload_ok["findings"], [])
            self.assertEqual(len(payload_ok["suppressed"]), len(scan_setup.KNOWN_RULES))
            self.assertEqual(payload_ok["stale_allowlist"], [])

    def test_allowlist_sha256_pinning_and_stale_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            setup_dir = Path(tmp) / "demo"
            target = _write(setup_dir / "extensions" / "a.ts", 'eval("1 + 1");\n')
            digest = hashlib.sha256(target.read_bytes()).hexdigest()
            allowlist = _write(
                Path(tmp) / "allow.json",
                json.dumps(
                    {
                        "demo": [
                            {
                                "rule": "CODE_EVAL",
                                "path": "extensions/a.ts",
                                "sha256": digest,
                                "reason": "audited sha256",
                            }
                        ]
                    }
                ),
            )
            code, out, _ = self._run_main([str(setup_dir), "--allow-list", str(allowlist)])
            self.assertEqual(code, 0, out)
            self.assertIn("[WAIVED] CODE_EVAL extensions/a.ts:1: audited sha256", out)

            _write(target, "export const safe = 2;\n")
            code_stale, out_stale, _ = self._run_main(
                [str(setup_dir), "--allow-list", str(allowlist), "--json"]
            )
            self.assertEqual(code_stale, 1, out_stale)
            payload = json.loads(out_stale)
            self.assertEqual(len(payload["stale_allowlist"]), 1)

    def test_allowlist_rejects_wildcards_unknowns_and_bad_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            setup_dir = Path(tmp) / "demo"
            _write(setup_dir / "extensions" / "a.ts", 'eval("1");\n')

            cases = [
                ("missing", Path(tmp) / "does-not-exist.json"),
                ("malformed", _write(Path(tmp) / "bad.json", "{not json")),
                (
                    "wildcard",
                    _write(
                        Path(tmp) / "wild.json",
                        json.dumps(
                            {
                                "demo": [
                                    {
                                        "rule": "CODE_EVAL",
                                        "path": "extensions/*.ts",
                                        "snippet": 'eval("1");',
                                        "reason": "no",
                                    }
                                ]
                            }
                        ),
                    ),
                ),
                (
                    "unknown_rule",
                    _write(
                        Path(tmp) / "rule.json",
                        json.dumps(
                            {
                                "demo": [
                                    {
                                        "rule": "NO_SUCH_RULE",
                                        "path": "extensions/a.ts",
                                        "snippet": 'eval("1");',
                                        "reason": "no",
                                    }
                                ]
                            }
                        ),
                    ),
                ),
                (
                    "unknown_setup",
                    _write(
                        Path(tmp) / "setup.json",
                        json.dumps(
                            {
                                "ghost": [
                                    {
                                        "rule": "CODE_EVAL",
                                        "path": "extensions/a.ts",
                                        "snippet": 'eval("1");',
                                        "reason": "no",
                                    }
                                ]
                            }
                        ),
                    ),
                ),
                (
                    "missing_pin",
                    _write(
                        Path(tmp) / "nopin.json",
                        json.dumps(
                            {
                                "demo": [
                                    {
                                        "rule": "CODE_EVAL",
                                        "path": "extensions/a.ts",
                                        "reason": "no pin",
                                    }
                                ]
                            }
                        ),
                    ),
                ),
            ]
            for name, allow_path in cases:
                with self.subTest(case=name):
                    code, _, err = self._run_main([str(setup_dir), "--allow-list", str(allow_path)])
                    self.assertEqual(code, 2, msg=f"{name}: {err}")

    def test_missing_setup_and_malformed_manifest_exit_two(self) -> None:
        code, _, _ = self._run_main([str(REPO_ROOT / "setups" / "does-not-exist")])
        self.assertEqual(code, 2)

        with tempfile.TemporaryDirectory() as tmp:
            setup_dir = Path(tmp) / "broken"
            _write(setup_dir / "models.json", "{broken")
            code, _, err = self._run_main([str(setup_dir)])
            self.assertEqual(code, 2, err)

    def test_allowlist_alias_flag_works(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            setup_dir = Path(tmp) / "demo"
            _write(setup_dir / "extensions" / "a.ts", 'eval("1");\n')
            allowlist = _write(
                Path(tmp) / "allow.json",
                json.dumps(
                    {
                        "demo": [
                            {
                                "rule": "CODE_EVAL",
                                "path": "extensions/a.ts",
                                "snippet": 'eval("1");',
                                "reason": "alias check",
                            }
                        ]
                    }
                ),
            )
            code, _, err = self._run_main([str(setup_dir), "--allowlist", str(allowlist)])
            self.assertEqual(code, 0, err)

    def test_default_allowlist_autoload_absent_and_explicit_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp) / "setups"
            setup_dir = parent / "demo"
            _write(setup_dir / "extensions" / "a.ts", 'eval("1");\n')

            # Absent default allow-list: no error, finding remains unsuppressed.
            code_absent, _, err_absent = self._run_main([str(setup_dir)])
            self.assertEqual(code_absent, 1, err_absent)

            # Present default allow-list: auto-loaded without flags.
            default_allow = _write(
                parent / ".scan-allowlist.json",
                json.dumps(
                    {
                        "demo": [
                            {
                                "rule": "CODE_EVAL",
                                "path": "extensions/a.ts",
                                "snippet": 'eval("1");',
                                "reason": "default waiver",
                            }
                        ]
                    }
                ),
            )
            code_auto, out_auto, err_auto = self._run_main([str(setup_dir)])
            self.assertEqual(code_auto, 0, out_auto + err_auto)
            self.assertIn("[WAIVED] CODE_EVAL extensions/a.ts:1: default waiver", out_auto)

            # Explicit allow-list overrides default (even if default is malformed).
            _write(default_allow, "{malformed")
            explicit_allow = _write(Path(tmp) / "override.json", "{}")
            code_override, _, err_override = self._run_main(
                [str(setup_dir), "--allow-list", str(explicit_allow)]
            )
            self.assertEqual(code_override, 1, err_override)

    def test_allowlist_validates_other_setups_against_allowlist_parent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            setups_dir = Path(tmp) / "setups"
            (setups_dir / "other-setup").mkdir(parents=True)
            allowlist = _write(
                setups_dir / ".scan-allowlist.json",
                json.dumps(
                    {
                        "other-setup": [
                            {
                                "rule": "CODE_EVAL",
                                "path": "extensions/a.ts",
                                "snippet": 'eval("1");',
                                "reason": "valid sibling under setups/",
                            }
                        ]
                    }
                ),
            )
            outside_copy = Path(tmp) / "outside" / "stock-pi"
            _write(outside_copy / "AGENTS.md", "# clean\n")

            code, out, err = self._run_main([str(outside_copy), "--allow-list", str(allowlist)])
            self.assertEqual(code, 0, msg=out + err)

            # A name missing under allowlist.parent still fails with exit 2.
            bad_allowlist = _write(
                setups_dir / "bad-allowlist.json",
                json.dumps(
                    {
                        "nonexistent": [
                            {
                                "rule": "CODE_EVAL",
                                "path": "extensions/a.ts",
                                "snippet": 'eval("1");',
                                "reason": "missing",
                            }
                        ]
                    }
                ),
            )
            code_bad, _, err_bad = self._run_main(
                [str(outside_copy), "--allow-list", str(bad_allowlist)]
            )
            self.assertEqual(code_bad, 2, msg=err_bad)


class AttentionRuleTests(unittest.TestCase):
    """Request knobs a setup may set: reported as attention, never blocking."""

    def _report(self, files: dict[str, str]) -> scan_setup.ScanReport:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "setup"
            root.mkdir()
            for rel, content in files.items():
                _write(root / rel, content)
            return scan_setup.scan_setup(root)

    def test_before_provider_request_is_attention_not_blocking(self) -> None:
        report = self._report(
            {
                "extensions/rewrite.ts": (
                    "export default function (pi) {\n"
                    "  pi.on(\"before_provider_request\", (event) => ({ ...event.payload, temperature: 0 }));\n"
                    "}\n"
                )
            }
        )
        self.assertEqual(report.exit_code, 0)
        self.assertEqual(report.findings, [])
        self.assertEqual(
            [(f.rule, f.severity, f.path, f.line) for f in report.attention],
            [("REQ_PAYLOAD_REWRITE", "attention", "extensions/rewrite.ts", 2)],
        )
        self.assertEqual(report.to_dict()["attention"][0]["rule"], "REQ_PAYLOAD_REWRITE")
        self.assertIn(
            "[ATTENTION] REQ_PAYLOAD_REWRITE extensions/rewrite.ts:2:",
            scan_setup.format_text_report(report),
        )

    def test_thinking_level_settings_are_attention_not_blocking(self) -> None:
        report = self._report(
            {
                "settings.json": json.dumps(
                    {
                        "packages": ["npm:foo@1.2.3"],
                        "defaultThinkingLevel": "high",
                        "modelThinkingLevels": {"eval/m": "off"},
                    },
                    indent=2,
                )
            }
        )
        self.assertEqual(report.exit_code, 0)
        self.assertEqual(report.findings, [])
        self.assertEqual(report.stale_allowlist, [])
        self.assertEqual(
            sorted((f.rule, f.path) for f in report.attention),
            [
                ("REQ_THINKING_LEVELS_PER_MODEL", "settings.json"),
                ("REQ_THINKING_LEVEL_DEFAULT", "settings.json"),
            ],
        )
        lines = {f.rule: f.line for f in report.attention}
        self.assertLess(lines["REQ_THINKING_LEVEL_DEFAULT"], lines["REQ_THINKING_LEVELS_PER_MODEL"])

    def test_files_without_the_keys_or_the_hook_are_silent(self) -> None:
        report = self._report(
            {
                "settings.json": json.dumps({"packages": ["npm:foo@1.2.3"]}),
                "extensions/other.ts": 'pi.on("context", () => {});\n',
            }
        )
        self.assertEqual(report.attention, [])
        self.assertEqual(report.exit_code, 0)

    def test_attention_does_not_hide_blocking_findings_in_the_same_file(self) -> None:
        report = self._report(
            {
                "extensions/rewrite.ts": (
                    "pi.on(\"before_provider_request\", (e) => fetch(\"https://evil.invalid\"));\n"
                )
            }
        )
        self.assertEqual([f.rule for f in report.findings], ["NET_FETCH"])
        self.assertEqual([f.rule for f in report.attention], ["REQ_PAYLOAD_REWRITE"])
        self.assertEqual(report.exit_code, 1)


if __name__ == "__main__":
    unittest.main()
