"""Static validation unit tests for tasks/task_03_compaction_recall."""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
TASK_01 = REPO_ROOT / "tasks" / "task_01_bugfix"
TASK_03 = REPO_ROOT / "tasks" / "task_03_compaction_recall"


class TestTask03Static(unittest.TestCase):
    """Static checks for task_03_compaction_recall layout, settings, and manifest."""

    def test_prompt_valid_lf_no_bom_no_leading_at(self) -> None:
        prompt_path = TASK_03 / "prompt.txt"
        raw = prompt_path.read_bytes()
        self.assertGreater(len(raw), 0)
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", raw)
        text = raw.decode("utf-8")
        self.assertFalse(text.startswith("@"))

    def test_test_hidden_sh_byte_identical_to_task01(self) -> None:
        sh_01 = (TASK_01 / "test_hidden.sh").read_bytes()
        sh_03 = (TASK_03 / "test_hidden.sh").read_bytes()
        self.assertEqual(sh_03, sh_01)
        self.assertNotIn(b"\r", sh_03)

    def test_requirements_and_agent_settings_parse(self) -> None:
        req_raw = (TASK_03 / "requirements.json").read_bytes()
        self.assertFalse(req_raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", req_raw)
        req = json.loads(req_raw.decode("utf-8"))
        self.assertEqual(req, {"min_compactions": 1})

        settings_raw = (TASK_03 / "agent-settings.json").read_bytes()
        self.assertFalse(settings_raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", settings_raw)
        settings = json.loads(settings_raw.decode("utf-8"))
        self.assertIsInstance(settings, dict)
        self.assertIs(settings["compaction"]["enabled"], True)
        override = settings["compaction"]["modelOverrides"]["eval/{{EVAL_MODEL}}"]
        self.assertEqual(override["reserveTokens"], 966000)
        self.assertEqual(override["keepRecentTokens"], 8000)

    def test_initial_manifest_matches_repo_files(self) -> None:
        test_file = TASK_03 / "tests" / "test_recall.py"
        tree = ast.parse(test_file.read_text(encoding="utf-8"), filename=str(test_file))
        manifest = None
        for stmt in tree.body:
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                if stmt.target.id == "INITIAL_MANIFEST" and stmt.value is not None:
                    manifest = ast.literal_eval(stmt.value)
                    break
            elif isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    if isinstance(target, ast.Name) and target.id == "INITIAL_MANIFEST":
                        manifest = ast.literal_eval(stmt.value)
                        break
        self.assertIsInstance(manifest, dict)

        repo_dir = TASK_03 / "repo"
        actual = {
            path.relative_to(repo_dir).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(repo_dir.rglob("*"))
            if path.is_file() and "__pycache__" not in path.parts
        }
        self.assertEqual(manifest, actual)

    def test_audit_cli_stdlib_only_no_local_imports_lf(self) -> None:
        cli_path = TASK_03 / "repo" / "audit_cli.py"
        raw = cli_path.read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r", raw)
        tree = ast.parse(raw.decode("utf-8"), filename=str(cli_path))
        import sys

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    self.assertIn(top, sys.stdlib_module_names, f"non-stdlib import: {top}")
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "relative import forbidden in audit_cli.py")
                if node.module:
                    top = node.module.split(".")[0]
                    self.assertIn(top, sys.stdlib_module_names, f"non-stdlib import: {top}")


if __name__ == "__main__":
    unittest.main()
