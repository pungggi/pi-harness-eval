"""Runs the Node proxy tests (tests/node) inside the Python test suite."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
NODE_TESTS = Path(__file__).resolve().parent / "node"


class ProxyPinNodeTests(unittest.TestCase):
    def test_node_proxy_pin_suite_passes(self) -> None:
        node = shutil.which("node")
        if node is None:
            self.skipTest("node is not on PATH")
        tests = sorted(NODE_TESTS.glob("*.test.mjs"))
        self.assertTrue(tests, f"no Node tests found in {NODE_TESTS}")
        proc = subprocess.run(
            [node, "--test", *(str(path) for path in tests)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=240,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
