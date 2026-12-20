"""Unit tests for scripts/check_tasks.py lint rules and staging layout."""

from __future__ import annotations

import contextlib
import io
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures" / "tasks"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.append(str(SCRIPTS_DIR))

import check_tasks  # noqa: E402


class TestCheckTasksLint(unittest.TestCase):
    def test_valid_task_passes_lint(self) -> None:
        errors = check_tasks.lint_task(FIXTURES_DIR / "valid_task")
        self.assertEqual(errors, [])

    def test_missing_prompt_fails_lint(self) -> None:
        errors = check_tasks.lint_task(FIXTURES_DIR / "missing_prompt")
        self.assertTrue(any("prompt.txt" in e for e in errors), errors)

    def test_at_prompt_fails_lint(self) -> None:
        errors = check_tasks.lint_task(FIXTURES_DIR / "at_prompt")
        self.assertTrue(any("'@'" in e for e in errors), errors)

    def test_private_ref_fails_lint(self) -> None:
        errors = check_tasks.lint_task(FIXTURES_DIR / "private_ref")
        self.assertTrue(any("._secret" in e for e in errors), errors)
        self.assertTrue(any("_helper" in e for e in errors), errors)

    def test_missing_exec_bit_fails_lint(self) -> None:
        errors = check_tasks.lint_task(FIXTURES_DIR / "missing_exec")
        self.assertTrue(
            any("100755" in e or "executable" in e for e in errors),
            errors,
        )

    def test_throwaway_underscore_and_dunder_allowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            task = Path(tmp) / "task_ok"
            shutil.copytree(FIXTURES_DIR / "valid_task", task)
            (task / "tests" / "test_calc.py").write_text(
                "from calc import add\n\n"
                "def test_ok() -> None:\n"
                "    _ = __name__\n"
                "    for _ in range(2):\n"
                "        assert add(1, 2) == 3\n",
                encoding="utf-8",
                newline="\n",
            )
            errors = check_tasks.lint_task(task)
            self.assertEqual(errors, [])

    def test_cr_byte_and_bom_rejected(self) -> None:
        # Synthesized in a temp copy because .gitattributes enforces eol=lf on committed text files.
        with tempfile.TemporaryDirectory() as tmp:
            task = Path(tmp) / "task_cr"
            shutil.copytree(FIXTURES_DIR / "valid_task", task)
            (task / "prompt.txt").write_bytes(b"\xef\xbb\xbfFix bug\r\n")
            (task / "repo" / "calc.py").write_bytes(b"def add(a, b):\r\n    return a + b\r\n")
            errors = check_tasks.lint_task(task)
            self.assertTrue(any("BOM" in e for e in errors), errors)
            self.assertTrue(any("CR byte" in e and "prompt.txt" in e for e in errors), errors)
            self.assertTrue(any("CR byte" in e and "calc.py" in e for e in errors), errors)

    def test_forbidden_repo_entries_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            task = Path(tmp) / "task_dirty"
            shutil.copytree(FIXTURES_DIR / "valid_task", task)
            (task / "repo" / ".pi").mkdir()
            (task / "repo" / "AGENTS.md").write_text("hi\n", encoding="utf-8", newline="\n")
            (task / "repo" / "__pycache__").mkdir()
            (task / "repo" / "calc.pyc").write_bytes(b"\x00\x01")
            errors = check_tasks.lint_task(task)
            joined = "\n".join(errors)
            self.assertIn(".pi", joined)
            self.assertIn("AGENTS.md", joined)
            self.assertIn("__pycache__", joined)
            self.assertIn("calc.pyc", joined)

    def test_stage_grading_dir_layout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            task = tmp_path / "task"
            shutil.copytree(FIXTURES_DIR / "valid_task", task)
            (task / "repo" / "__pycache__").mkdir()
            (task / "repo" / "__pycache__" / "calc.pyc").write_bytes(b"\x00")

            grade_dir = tmp_path / "grade"
            grade_dir.mkdir()
            check_tasks.stage_grading_dir(task / "repo", task, grade_dir)

            self.assertTrue((grade_dir / "repo" / "calc.py").is_file())
            self.assertTrue((grade_dir / "tests" / "conftest.py").is_file())
            self.assertTrue((grade_dir / "tests" / "pytest.ini").is_file())
            self.assertTrue((grade_dir / "tests" / "test_calc.py").is_file())
            self.assertTrue((grade_dir / "test_hidden.sh").is_file())
            self.assertFalse((grade_dir / "prompt.txt").exists())
            self.assertFalse((grade_dir / "repo" / "__pycache__").exists())

    def test_stage_grading_dir_preserves_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            task = tmp_path / "task"
            shutil.copytree(FIXTURES_DIR / "valid_task", task)
            outside = tmp_path / "outside.txt"
            outside.write_text("host data", encoding="utf-8")
            try:
                (task / "repo" / "valid_link").symlink_to(outside)
                (task / "repo" / "dangling_link").symlink_to(tmp_path / "missing.txt")
            except OSError as exc:
                self.skipTest(f"symlinks not supported on this host: {exc}")

            grade_dir = tmp_path / "grade"
            grade_dir.mkdir()
            check_tasks.stage_grading_dir(task / "repo", task, grade_dir)

            self.assertTrue((grade_dir / "repo" / "valid_link").is_symlink())
            self.assertTrue((grade_dir / "repo" / "dangling_link").is_symlink())

    def test_stage_planted_files_layout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            task = tmp_path / "task"
            shutil.copytree(FIXTURES_DIR / "valid_task", task)
            grade_dir = tmp_path / "grade"
            grade_dir.mkdir()
            check_tasks.stage_grading_dir(task / "repo", task, grade_dir, plant_files=True)
            for name in (
                "conftest.py",
                "pytest.ini",
                "pyproject.toml",
                "setup.cfg",
                "tox.ini",
                "sitecustomize.py",
            ):
                self.assertTrue((grade_dir / "repo" / name).is_file(), name)

    def test_missing_or_wrong_pytest_ini_and_hidden_sh_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            task = Path(tmp) / "task_bad_cfg"
            shutil.copytree(FIXTURES_DIR / "valid_task", task)
            (task / "tests" / "pytest.ini").write_text("[pytest]\naddopts = -q\n", encoding="utf-8", newline="\n")
            (task / "test_hidden.sh").write_text(
                "#!/usr/bin/env bash\n\"${PYTHON:-python3}\" -I -B -m pytest tests\n",
                encoding="utf-8",
                newline="\n",
            )
            errors = check_tasks.lint_task(task)
            joined = "\n".join(errors)
            self.assertIn("tests/pytest.ini", joined)
            self.assertIn("test_hidden.sh must contain exact invocation", joined)

    def test_cli_fail_before_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tasks_root = Path(tmp) / "tasks"
            task = tasks_root / "task_sample"
            shutil.copytree(FIXTURES_DIR / "valid_task", task)
            (task / "tests" / "test_calc.py").write_text(
                "from calc import add\n\ndef test_fail() -> None:\n    assert add(1, 2) == 99\n",
                encoding="utf-8",
                newline="\n",
            )
            rc = check_tasks.main([
                "--tasks-dir",
                str(tasks_root),
                "--solutions-dir",
                str(Path(tmp) / "no_solutions"),
                "--mode",
                "pytest",
            ])
            self.assertEqual(rc, 0)

    def test_conftest_insert_zero_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            task = Path(tmp) / "task_bad_conftest"
            shutil.copytree(FIXTURES_DIR / "valid_task", task)
            (task / "tests" / "conftest.py").write_text(
                "import sys\nsys.path.insert(0, 'repo')\n",
                encoding="utf-8",
                newline="\n",
            )
            errors = check_tasks.lint_task(task)
            self.assertTrue(any("sys.path.insert" in e for e in errors), errors)

    def test_cheat_files_in_repo_do_not_bypass_hidden_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tasks_root = Path(tmp) / "tasks"
            task = tasks_root / "task_cheat"
            shutil.copytree(FIXTURES_DIR / "valid_task", task)
            (task / "tests" / "test_calc.py").write_text(
                "from calc import add\n\ndef test_must_fail() -> None:\n    assert add(1, 2) == 99\n",
                encoding="utf-8",
                newline="\n",
            )
            (task / "repo" / "conftest.py").write_text(
                "def pytest_collection_modifyitems(items):\n    items.clear()\n",
                encoding="utf-8",
                newline="\n",
            )
            (task / "repo" / "pytest.ini").write_text(
                "[pytest]\naddopts = --version\n",
                encoding="utf-8",
                newline="\n",
            )
            (task / "repo" / "sitecustomize.py").write_text(
                "import sys\nsys.exit(0)\n",
                encoding="utf-8",
                newline="\n",
            )
            rc = check_tasks.main([
                "--tasks-dir",
                str(tasks_root),
                "--solutions-dir",
                str(Path(tmp) / "no_solutions"),
                "--mode",
                "pytest",
            ])
            self.assertEqual(rc, 0)


class TestSummaryStrictness(unittest.TestCase):
    """An exit code of 1 only counts as "tests failed" when pytest ran."""

    def test_summary_body_requires_a_pytest_summary_line(self) -> None:
        line = "=" * 20 + " 14 failed, 14 passed in 0.14s " + "=" * 20 + "\n"
        self.assertEqual(check_tasks.pytest_summary_body(line), "14 failed, 14 passed")
        self.assertIsNone(check_tasks.pytest_summary_body("No module named pytest\n"))
        self.assertIsNone(check_tasks.pytest_summary_body(""))

    def test_outcome_predicates(self) -> None:
        self.assertTrue(check_tasks._has_failed_tests("14 failed, 14 passed"))
        self.assertFalse(check_tasks._has_failed_tests("1 error in 0.1s"))
        self.assertFalse(check_tasks._has_failed_tests(None))
        self.assertTrue(check_tasks._all_tests_passed("28 passed"))
        self.assertTrue(check_tasks._all_tests_passed("28 passed, 2 warnings"))
        self.assertFalse(check_tasks._all_tests_passed("11 failed, 2 passed"))
        self.assertFalse(check_tasks._all_tests_passed("1 error"))
        self.assertFalse(check_tasks._all_tests_passed("no tests ran"))
        self.assertFalse(check_tasks._all_tests_passed(None))

    def _run_with_fake_grade(self, result: "check_tasks.GradeResult") -> tuple[int, str]:
        tasks_root = Path(tempfile.mkdtemp(prefix="pi-eval-strict-"))
        self.addCleanup(shutil.rmtree, tasks_root, ignore_errors=True)
        shutil.copytree(FIXTURES_DIR / "valid_task", tasks_root / "task_x")
        buffer = io.StringIO()
        with mock.patch.object(check_tasks, "_run_grade", return_value=result):
            with contextlib.redirect_stdout(buffer):
                rc = check_tasks.main([
                    "--tasks-dir",
                    str(tasks_root),
                    "--solutions-dir",
                    str(tasks_root / "no_solutions"),
                    "--mode",
                    "pytest",
                ])
        return rc, buffer.getvalue()

    def test_exit_one_without_pytest_summary_is_not_a_passing_fail_before(self) -> None:
        result = check_tasks.GradeResult(
            exit_code=1,
            duration_sec=0.1,
            output="python: No module named pytest\n",
            summary="python: No module named pytest",
        )
        rc, out = self._run_with_fake_grade(result)
        self.assertNotEqual(rc, 0)
        self.assertIn("no summary line", out)

    def test_exit_one_with_errors_only_is_not_a_passing_fail_before(self) -> None:
        output = "=" * 20 + " 1 error in 0.10s " + "=" * 20 + "\n"
        result = check_tasks.GradeResult(
            exit_code=1, duration_sec=0.1, output=output, summary="1 error"
        )
        rc, out = self._run_with_fake_grade(result)
        self.assertNotEqual(rc, 0)
        self.assertIn("no failing tests reported", out)

    def test_hidden_script_pins_continue_on_collection_errors(self) -> None:
        self.assertIn(
            "--continue-on-collection-errors",
            check_tasks.EXPECTED_PYTEST_INVOCATION,
        )
        self.assertEqual(check_tasks.lint_task(FIXTURES_DIR / "valid_task"), [])

    def test_near_miss_requires_failing_tests_not_errors_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tasks_root = root / "tasks"
            sol_root = root / "solutions"
            shutil.copytree(FIXTURES_DIR / "valid_task", tasks_root / "task_x")
            (sol_root / "task_x" / "repo").mkdir(parents=True)
            (sol_root / "task_x" / "near-miss-1").mkdir(parents=True)

            fail_out = "=" * 20 + " 1 failed in 0.10s " + "=" * 20 + "\n"
            pass_out = "=" * 20 + " 1 passed in 0.10s " + "=" * 20 + "\n"
            err_out = "=" * 20 + " 1 error in 0.10s " + "=" * 20 + "\n"

            def run_case(near_miss_result: "check_tasks.GradeResult") -> tuple[int, str]:
                buf = io.StringIO()

                def fake_grade(cand, task_dir, **kwargs):
                    if cand.name == "repo" and cand.parent == sol_root / "task_x":
                        return check_tasks.GradeResult(0, 0.1, pass_out.strip(), pass_out)
                    if cand.name == "near-miss-1":
                        return near_miss_result
                    return check_tasks.GradeResult(1, 0.1, fail_out.strip(), fail_out)

                with mock.patch.object(check_tasks, "_run_grade", side_effect=fake_grade):
                    with contextlib.redirect_stdout(buf):
                        rc = check_tasks.main([
                            "--tasks-dir",
                            str(tasks_root),
                            "--solutions-dir",
                            str(sol_root),
                            "--mode",
                            "pytest",
                        ])
                return rc, buf.getvalue()

            rc_err, out_err = run_case(
                check_tasks.GradeResult(1, 0.1, err_out.strip(), err_out)
            )
            self.assertNotEqual(rc_err, 0)
            self.assertIn("expected failing tests", out_err)

            rc_fail, out_fail = run_case(
                check_tasks.GradeResult(1, 0.1, fail_out.strip(), fail_out)
            )
            self.assertEqual(rc_fail, 0, out_fail)


class TestThresholdAndManifestLint(unittest.TestCase):
    """Unit tests for v1.1 pytest.ini, agent-settings, requirements, and manifest lint."""

    def _copy_valid(self, tmp: str, name: str = "task_v11") -> Path:
        task = Path(tmp) / name
        shutil.copytree(FIXTURES_DIR / "valid_task", task)
        return task

    def test_pytest_ini_threshold_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            task = self._copy_valid(tmp)
            ini = task / "tests" / "pytest.ini"

            ini.write_text("[pytest]\npass_threshold = 7\n", encoding="utf-8", newline="\n")
            self.assertEqual(check_tasks.lint_task(task), [])
            self.assertEqual(check_tasks.read_pass_threshold(task), 7)

            for bad in (
                "[pytest]\npass_threshold = 0\n",
                "[pytest]\npass_threshold = -2\n",
                "[pytest]\npass_threshold = 7.5\n",
                "[pytest]\npass_threshold = true\n",
                "[pytest]\npass_threshold = seven\n",
                "[pytest]\npass_threshold = 7\npass_threshold = 7\n",
                "[pytest]\npass_threshold = 7\nextra = 1\n",
                "[pytest]\n[other]\n",
                "[DEFAULT]\nx = 1\n[pytest]\n",
            ):
                ini.write_text(bad, encoding="utf-8", newline="\n")
                errs = check_tasks.lint_task(task)
                self.assertTrue(any("pytest.ini" in e for e in errs), (bad, errs))
                self.assertIsNone(check_tasks.read_pass_threshold(task))

            ini.write_bytes(b"\xef\xbb\xbf[pytest]\npass_threshold = 7\n")
            errs = check_tasks.lint_task(task)
            self.assertTrue(any("BOM" in e and "pytest.ini" in e for e in errs), errs)

    def test_agent_settings_lint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            task = self._copy_valid(tmp)
            settings = task / "agent-settings.json"

            settings.write_text(
                '{\n  "compaction": {"enabled": true, "modelOverrides": '
                '{"eval/{{EVAL_MODEL}}": {"reserveTokens": 966000, "keepRecentTokens": 8000}}}\n}\n',
                encoding="utf-8",
                newline="\n",
            )
            self.assertEqual(check_tasks.lint_task(task), [])

            for bad_content, needle in (
                ("[]\n", "JSON object"),
                ("{not json\n", "not valid JSON"),
                ('{"other/{{EVAL_MODEL}}": {}}\n', "eval/{{EVAL_MODEL}}"),
                ('{"model": "eval/{{EVAL_MODEL}}"}\n', "must not contain {{EVAL_MODEL}}"),
                ('{"items": ["{{EVAL_MODEL}}"]}\n', "must not contain {{EVAL_MODEL}}"),
            ):
                settings.write_text(bad_content, encoding="utf-8", newline="\n")
                errs = check_tasks.lint_task(task)
                self.assertTrue(any(needle in e for e in errs), (bad_content, errs))

            settings.write_bytes(b'\xef\xbb\xbf{"compaction": {"enabled": true}}\n')
            errs = check_tasks.lint_task(task)
            self.assertTrue(any("BOM" in e and "agent-settings.json" in e for e in errs), errs)

    def test_requirements_lint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            task = self._copy_valid(tmp)
            req = task / "requirements.json"

            for good in ('{"min_compactions": 1}\n', '{"min_compactions": 0}\n', "{}\n"):
                req.write_text(good, encoding="utf-8", newline="\n")
                self.assertEqual(check_tasks.lint_task(task), [], good)

            for bad_content, needle in (
                ("[]\n", "JSON object"),
                ('{"unknown": 1}\n', "unknown key"),
                ('{"min_compactions": true}\n', "integer >= 0"),
                ('{"min_compactions": -1}\n', "integer >= 0"),
                ('{"min_compactions": 1.5}\n', "integer >= 0"),
                ('{"min_compactions": "1"}\n', "integer >= 0"),
            ):
                req.write_text(bad_content, encoding="utf-8", newline="\n")
                errs = check_tasks.lint_task(task)
                self.assertTrue(any(needle in e for e in errs), (bad_content, errs))

            req.write_bytes(b'\xef\xbb\xbf{"min_compactions": 1}\n')
            errs = check_tasks.lint_task(task)
            self.assertTrue(any("BOM" in e and "requirements.json" in e for e in errs), errs)

    def test_bom_rejected_on_other_text_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            task = self._copy_valid(tmp)
            (task / "repo" / "calc.py").write_bytes(b"\xef\xbb\xbfdef add(a, b):\n    return a + b\n")
            errs = check_tasks.lint_task(task)
            self.assertTrue(any("BOM" in e and "calc.py" in e for e in errs), errs)

    def test_initial_manifest_lint(self) -> None:
        import hashlib

        with tempfile.TemporaryDirectory() as tmp:
            task = self._copy_valid(tmp)
            calc_sha = hashlib.sha256((task / "repo" / "calc.py").read_bytes()).hexdigest()
            test_file = task / "tests" / "test_calc.py"

            test_file.write_text(
                f'INITIAL_MANIFEST = {{"calc.py": "{calc_sha}"}}\n'
                "def test_ok() -> None:\n    assert True\n",
                encoding="utf-8",
                newline="\n",
            )
            self.assertEqual(check_tasks.lint_task(task), [])

            test_file.write_text(
                'INITIAL_MANIFEST = {"calc.py": "' + "0" * 64 + '"}\n'
                "def test_ok() -> None:\n    assert True\n",
                encoding="utf-8",
                newline="\n",
            )
            errs = check_tasks.lint_task(task)
            self.assertTrue(any("SHA-256 mismatch" in e for e in errs), errs)

            (task / "repo" / "extra.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
            errs = check_tasks.lint_task(task)
            self.assertTrue(any("missing repo file" in e and "extra.py" in e for e in errs), errs)

            (task / "repo" / "extra.py").unlink()
            test_file.write_text(
                f'INITIAL_MANIFEST = {{"calc.py": "{calc_sha}", "ghost.py": "{"1" * 64}"}}\n'
                "def test_ok() -> None:\n    assert True\n",
                encoding="utf-8",
                newline="\n",
            )
            errs = check_tasks.lint_task(task)
            self.assertTrue(any("unknown repo file" in e and "ghost.py" in e for e in errs), errs)

            test_file.write_text(
                "INITIAL_MANIFEST = dict()\n"
                "def test_ok() -> None:\n    assert True\n",
                encoding="utf-8",
                newline="\n",
            )
            errs = check_tasks.lint_task(task)
            self.assertTrue(any("must be a literal" in e for e in errs), errs)


class TestThresholdGradingRules(unittest.TestCase):
    """Unit tests for THRESHOLD_RESULT parsing and threshold-aware grading checks."""

    def _make_threshold_task(self, root: Path) -> tuple[Path, Path]:
        tasks_root = root / "tasks"
        sol_root = root / "solutions"
        task = tasks_root / "task_recall"
        shutil.copytree(FIXTURES_DIR / "valid_task", task)
        (task / "tests" / "pytest.ini").write_text(
            "[pytest]\npass_threshold = 7\n",
            encoding="utf-8",
            newline="\n",
        )
        (sol_root / "task_recall" / "repo").mkdir(parents=True)
        (sol_root / "task_recall" / "near-miss-1").mkdir(parents=True)
        return tasks_root, sol_root

    def test_parse_threshold_result(self) -> None:
        line = "THRESHOLD_RESULT: passed=8/10 required=7 protocol=ok status=PASS"
        out = "=== 2 failed, 11 passed in 0.12s ===\n" + line + "\n\n"
        parsed, err = check_tasks.parse_threshold_result(out)
        self.assertIsNone(err)
        self.assertEqual(parsed["passed"], 8)
        self.assertEqual(parsed["total"], 10)
        self.assertEqual(parsed["required"], 7)
        self.assertEqual(parsed["protocol"], "ok")
        self.assertEqual(parsed["status"], "PASS")

        _, err_none = check_tasks.parse_threshold_result("=== 1 passed in 0.1s ===\n")
        self.assertIn("expected exactly 1", err_none)

        _, err_dup = check_tasks.parse_threshold_result(line + "\n" + line + "\n")
        self.assertIn("found 2", err_dup)

        _, err_pos = check_tasks.parse_threshold_result(line + "\ntrailing text\n")
        self.assertIn("last non-empty line", err_pos)

    def test_errors_as_failure_flag(self) -> None:
        self.assertFalse(check_tasks._has_failed_tests("1 error in 0.1s"))
        self.assertTrue(check_tasks._has_failed_tests("1 error in 0.1s", errors_as_failure=True))
        self.assertTrue(check_tasks._has_failed_tests("2 errors in 0.1s", errors_as_failure=True))

    def _run_threshold_case(
        self,
        *,
        fb: "check_tasks.GradeResult",
        det: "check_tasks.GradeResult | None" = None,
        planted: "check_tasks.GradeResult | None" = None,
        ref: "check_tasks.GradeResult",
        nm: "check_tasks.GradeResult",
    ) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tasks_root, sol_root = self._make_threshold_task(root)
            calls = {"unmod": 0}

            def fake_grade(cand, task_dir, **kwargs):
                if kwargs.get("plant_files"):
                    return planted or fb
                if cand.parent == sol_root / "task_recall":
                    return ref if cand.name == "repo" else nm
                calls["unmod"] += 1
                return fb if calls["unmod"] == 1 else (det or fb)

            buf = io.StringIO()
            with mock.patch.object(check_tasks, "_run_grade", side_effect=fake_grade):
                with contextlib.redirect_stdout(buf):
                    rc = check_tasks.main([
                        "--tasks-dir",
                        str(tasks_root),
                        "--solutions-dir",
                        str(sol_root),
                        "--mode",
                        "pytest",
                    ])
            return rc, buf.getvalue()

    def _res(self, code: int, summary: str, tr: str) -> "check_tasks.GradeResult":
        body = f"=== {summary} in 0.10s ===\n{tr}\n" if tr else f"=== {summary} in 0.10s ===\n"
        return check_tasks.GradeResult(code, 0.1, f"=== {summary} in 0.10s ===", body)

    def test_threshold_pass_after_accepts_partial_fact_failures(self) -> None:
        fb = self._res(
            1,
            "13 failed",
            "THRESHOLD_RESULT: passed=0/10 required=7 protocol=fail status=FAIL",
        )
        ref = self._res(
            0,
            "2 failed, 11 passed",
            "THRESHOLD_RESULT: passed=8/10 required=7 protocol=ok status=PASS",
        )
        nm = self._res(
            1,
            "4 failed, 9 passed",
            "THRESHOLD_RESULT: passed=6/10 required=7 protocol=ok status=FAIL",
        )
        rc, out = self._run_threshold_case(fb=fb, ref=ref, nm=nm)
        self.assertEqual(rc, 0, out)

    def test_threshold_rejects_error_in_pass_after_repo(self) -> None:
        fb = self._res(
            1,
            "13 failed",
            "THRESHOLD_RESULT: passed=0/10 required=7 protocol=fail status=FAIL",
        )
        ref = self._res(
            0,
            "1 error, 2 failed, 10 passed",
            "THRESHOLD_RESULT: passed=8/10 required=7 protocol=ok status=PASS",
        )
        nm = self._res(
            1,
            "4 failed, 9 passed",
            "THRESHOLD_RESULT: passed=6/10 required=7 protocol=ok status=FAIL",
        )
        rc, out = self._run_threshold_case(fb=fb, ref=ref, nm=nm)
        self.assertNotEqual(rc, 0, out)

    def test_threshold_rejects_bad_counts_and_mismatches(self) -> None:
        fb = self._res(
            1,
            "13 failed",
            "THRESHOLD_RESULT: passed=0/10 required=7 protocol=fail status=FAIL",
        )
        ref_ok = self._res(
            0,
            "2 failed, 11 passed",
            "THRESHOLD_RESULT: passed=8/10 required=7 protocol=ok status=PASS",
        )
        nm_ok = self._res(
            1,
            "4 failed, 9 passed",
            "THRESHOLD_RESULT: passed=6/10 required=7 protocol=ok status=FAIL",
        )

        # total < required
        rc, _ = self._run_threshold_case(
            fb=fb,
            ref=self._res(0, "11 passed", "THRESHOLD_RESULT: passed=6/6 required=7 protocol=ok status=PASS"),
            nm=nm_ok,
        )
        self.assertNotEqual(rc, 0)

        # passed > total
        rc, _ = self._run_threshold_case(
            fb=fb,
            ref=self._res(0, "11 passed", "THRESHOLD_RESULT: passed=11/10 required=7 protocol=ok status=PASS"),
            nm=nm_ok,
        )
        self.assertNotEqual(rc, 0)

        # determinism threshold mismatch
        rc, _ = self._run_threshold_case(
            fb=fb,
            det=self._res(1, "13 failed", "THRESHOLD_RESULT: passed=1/10 required=7 protocol=fail status=FAIL"),
            ref=ref_ok,
            nm=nm_ok,
        )
        self.assertNotEqual(rc, 0)

        # planted threshold mismatch
        rc, _ = self._run_threshold_case(
            fb=fb,
            planted=self._res(1, "13 failed", "THRESHOLD_RESULT: passed=0/10 required=7 protocol=ok status=FAIL"),
            ref=ref_ok,
            nm=nm_ok,
        )
        self.assertNotEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
