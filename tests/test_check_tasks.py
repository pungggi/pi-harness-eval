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


if __name__ == "__main__":
    unittest.main()
