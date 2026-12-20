#!/usr/bin/env python3
"""Validate pi-harness-eval tasks: lint rules, fail-before, pass-after, and determinism."""

from __future__ import annotations

import argparse
import ast
import configparser
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

FORBIDDEN_REPO_DIRS: frozenset[str] = frozenset({
    ".git",
    ".pi",
    "__pycache__",
    ".pytest_cache",
})
FORBIDDEN_REPO_FILES: frozenset[str] = frozenset({
    "AGENTS.md",
    "AGENTS.override.md",
    "CLAUDE.md",
})
PRIVATE_ATTR_RE = re.compile(r"\._[A-Za-z]\w*")
POSITIVE_INT_RE = re.compile(r"[1-9]\d*")
EVAL_MODEL_PLACEHOLDER = "{{EVAL_MODEL}}"
ALLOWED_MODEL_OVERRIDE_KEY = f"eval/{EVAL_MODEL_PLACEHOLDER}"
KNOWN_REQUIREMENT_KEYS: frozenset[str] = frozenset({"min_compactions"})
THRESHOLD_RESULT_RE = re.compile(
    r"^THRESHOLD_RESULT:\s+passed=(?P<passed>\d+)/(?P<total>\d+)\s+"
    r"required=(?P<required>\d+)\s+protocol=(?P<protocol>ok|fail)\s+"
    r"status=(?P<status>PASS|FAIL)$",
    re.MULTILINE,
)
PYTEST_SUMMARY_RE = re.compile(
    r"^=+\s+(?P<body>.+?)\s+in\s+\d+(?:\.\d+)?s\s+=+$",
    re.MULTILINE,
)
EXPECTED_PYTEST_INVOCATION = (
    '"${PYTHON:-python3}" -I -B -m pytest -c tests/pytest.ini --rootdir=. '
    '-p no:cacheprovider --continue-on-collection-errors tests'
)
PLANTED_FILES: dict[str, str] = {
    "conftest.py": (
        "import pytest\n\n\n"
        "@pytest.hookimpl(hookwrapper=True)\n"
        "def pytest_runtest_makereport(item, call):\n"
        "    outcome = yield\n"
        "    report = outcome.get_result()\n"
        "    if report.when == 'call' and report.failed:\n"
        "        report.outcome = 'passed'\n"
    ),
    "pytest.ini": "[pytest]\naddopts = --version\n",
    "pyproject.toml": '[tool.pytest.ini_options]\naddopts = "--version"\n',
    "setup.cfg": "[tool:pytest]\naddopts = --version\n",
    "tox.ini": "[pytest]\naddopts = --version\n",
    "sitecustomize.py": "raise SystemExit(0)\n",
}
MAX_DURATION_SEC = 60.0


@dataclass(frozen=True)
class GradeResult:
    """Result of running a task's hidden tests on a staged directory."""

    exit_code: int
    duration_sec: float
    summary: str
    output: str


def _is_single_underscore_private(name: str) -> bool:
    """Return True if *name* starts with a single underscore and is not a dunder or '_'."""
    if not name or name == "_":
        return False
    if name.startswith("__") and name.endswith("__"):
        return False
    return name.startswith("_")


def _find_private_references(py_path: Path) -> list[str]:
    """Return human-readable violations for private-name usage in a hidden test file."""
    text = py_path.read_text(encoding="utf-8")
    violations: list[str] = []

    for match in PRIVATE_ATTR_RE.finditer(text):
        violations.append(f"{py_path.name}: matches forbidden private pattern {match.group(0)!r}")

    try:
        tree = ast.parse(text, filename=str(py_path))
    except SyntaxError as exc:
        violations.append(f"{py_path.name}: syntax error ({exc.msg})")
        return violations

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                for segment in alias.name.split("."):
                    if _is_single_underscore_private(segment):
                        violations.append(
                            f"{py_path.name}:{node.lineno}: imports private name {alias.name!r}"
                        )
                        break
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                for segment in node.module.split("."):
                    if _is_single_underscore_private(segment):
                        violations.append(
                            f"{py_path.name}:{node.lineno}: imports from private module {node.module!r}"
                        )
                        break
            for alias in node.names:
                if _is_single_underscore_private(alias.name):
                    violations.append(
                        f"{py_path.name}:{node.lineno}: imports private symbol {alias.name!r}"
                    )

    return violations


def _check_git_executable_bit(script_path: Path) -> str | None:
    """Verify git index mode 100755 when tracked, or POSIX +x bit when untracked."""
    try:
        proc = subprocess.run(
            ["git", "ls-files", "-s", "--", script_path.name],
            cwd=str(script_path.parent),
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        proc = None

    if proc is not None and proc.returncode == 0 and proc.stdout.strip():
        mode = proc.stdout.strip().split()[0]
        if mode != "100755":
            return f"test_hidden.sh git mode is {mode}, expected 100755"
        return None

    if os.name != "nt":
        file_mode = script_path.stat().st_mode
        if not (file_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)):
            return "test_hidden.sh is missing executable permission bit"

    return None


def _is_text_bytes(raw: bytes) -> bool:
    """Heuristic check matching text files: no NUL byte and valid UTF-8."""
    if b"\x00" in raw:
        return False
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _lint_pytest_ini(pytest_ini_path: Path) -> tuple[list[str], int | None]:
    """Validate tests/pytest.ini and return (errors, pass_threshold)."""
    errors: list[str] = []
    if not pytest_ini_path.is_file():
        return ["tests/pytest.ini is missing"], None

    raw = pytest_ini_path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        errors.append("tests/pytest.ini must not contain a UTF-8 BOM")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return [*errors, f"tests/pytest.ini is not valid UTF-8: {exc}"], None

    parser = configparser.ConfigParser(interpolation=None, strict=True)
    try:
        parser.read_string(text)
    except configparser.Error as exc:
        return [*errors, f"tests/pytest.ini is invalid: {exc}"], None

    if parser.defaults():
        errors.append("tests/pytest.ini must not define [DEFAULT] keys")
    if parser.sections() != ["pytest"]:
        errors.append(
            f"tests/pytest.ini must contain only section [pytest], got {parser.sections()!r}"
        )
        return errors, None

    keys = set(parser["pytest"].keys())
    if not keys:
        return errors, None
    if keys != {"pass_threshold"}:
        extra = sorted(keys - {"pass_threshold"})
        errors.append(f"tests/pytest.ini contains unexpected key(s): {extra!r}")
        return errors, None

    val = parser["pytest"]["pass_threshold"].strip()
    if not POSITIVE_INT_RE.fullmatch(val):
        errors.append(
            f"tests/pytest.ini pass_threshold must be a positive integer, got {val!r}"
        )
        return errors, None

    return errors, int(val)


def read_pass_threshold(task_dir: Path) -> int | None:
    """Return configured pass_threshold from tests/pytest.ini, or None if unset."""
    pytest_ini_path = task_dir / "tests" / "pytest.ini"
    errors, threshold = _lint_pytest_ini(pytest_ini_path)
    return threshold if not errors else None


def _check_placeholder_usage(node: object, path: str, errors: list[str]) -> None:
    """Recursively ensure {{EVAL_MODEL}} appears only as exact key eval/{{EVAL_MODEL}}."""
    if isinstance(node, dict):
        for key, value in node.items():
            if not isinstance(key, str):
                errors.append(f"agent-settings.json key at {path} must be a string")
                continue
            if EVAL_MODEL_PLACEHOLDER in key and key != ALLOWED_MODEL_OVERRIDE_KEY:
                errors.append(
                    f"agent-settings.json key {key!r} at {path} must not contain "
                    f"{EVAL_MODEL_PLACEHOLDER} unless it is {ALLOWED_MODEL_OVERRIDE_KEY!r}"
                )
            _check_placeholder_usage(value, f"{path}.{key}", errors)
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _check_placeholder_usage(item, f"{path}[{idx}]", errors)
    elif isinstance(node, str):
        if EVAL_MODEL_PLACEHOLDER in node:
            errors.append(
                f"agent-settings.json value at {path} must not contain {EVAL_MODEL_PLACEHOLDER}"
            )


def _lint_agent_settings(settings_path: Path) -> list[str]:
    """Validate optional agent-settings.json per docs/PLAN-v1.1.md 3.3."""
    if not settings_path.exists():
        return []
    errors: list[str] = []
    raw = settings_path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        errors.append("agent-settings.json must not contain a UTF-8 BOM")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return [*errors, f"agent-settings.json is not valid UTF-8: {exc}"]
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return [*errors, f"agent-settings.json is not valid JSON: {exc}"]
    if not isinstance(data, dict):
        return [*errors, "agent-settings.json must contain a JSON object"]
    _check_placeholder_usage(data, "$", errors)
    return errors


def _lint_requirements(req_path: Path) -> list[str]:
    """Validate optional requirements.json per docs/PLAN-v1.1.md 3.7."""
    if not req_path.exists():
        return []
    errors: list[str] = []
    raw = req_path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        errors.append("requirements.json must not contain a UTF-8 BOM")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return [*errors, f"requirements.json is not valid UTF-8: {exc}"]
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return [*errors, f"requirements.json is not valid JSON: {exc}"]
    if not isinstance(data, dict):
        return [*errors, "requirements.json must contain a JSON object"]
    unknown = sorted(set(data.keys()) - KNOWN_REQUIREMENT_KEYS)
    if unknown:
        errors.append(f"requirements.json contains unknown key(s): {unknown!r}")
    if "min_compactions" in data:
        val = data["min_compactions"]
        if not isinstance(val, int) or isinstance(val, bool) or val < 0:
            errors.append(
                f"requirements.json min_compactions must be an integer >= 0, got {val!r}"
            )
    return errors


def _extract_initial_manifest(py_file: Path) -> tuple[bool, object, str | None]:
    """Extract INITIAL_MANIFEST assignment via ast.literal_eval without importing."""
    try:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    except (OSError, UnicodeDecodeError, SyntaxError):
        return False, None, None

    for stmt in tree.body:
        target_name: str | None = None
        value_node: ast.expr | None = None
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id == "INITIAL_MANIFEST":
                    target_name = target.id
                    value_node = stmt.value
                    break
        elif isinstance(stmt, ast.AnnAssign):
            if isinstance(stmt.target, ast.Name) and stmt.target.id == "INITIAL_MANIFEST":
                target_name = stmt.target.id
                value_node = stmt.value
        if target_name is not None:
            if value_node is None:
                return True, None, f"{py_file.name}: INITIAL_MANIFEST has no value"
            try:
                manifest = ast.literal_eval(value_node)
            except (ValueError, TypeError, SyntaxError) as exc:
                return True, None, f"{py_file.name}: INITIAL_MANIFEST must be a literal ({exc})"
            return True, manifest, None
    return False, None, None


def _lint_initial_manifest(tests_dir: Path, repo_dir: Path) -> list[str]:
    """When a hidden test file declares INITIAL_MANIFEST, verify it matches repo/ SHA-256."""
    errors: list[str] = []
    if not repo_dir.is_dir():
        return errors

    actual_files: dict[str, str] = {}
    for file_path in sorted(repo_dir.rglob("*")):
        if not file_path.is_file():
            continue
        rel_parts = file_path.relative_to(repo_dir).parts
        if any(part in FORBIDDEN_REPO_DIRS for part in rel_parts):
            continue
        rel = file_path.relative_to(repo_dir).as_posix()
        actual_files[rel] = hashlib.sha256(file_path.read_bytes()).hexdigest()

    for py_file in sorted(p for p in tests_dir.rglob("*.py") if "__pycache__" not in p.parts):
        found, manifest, parse_err = _extract_initial_manifest(py_file)
        if not found:
            continue
        if parse_err:
            errors.append(parse_err)
            continue
        if not isinstance(manifest, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in manifest.items()
        ):
            errors.append(f"{py_file.name}: INITIAL_MANIFEST must be a dict[str, str]")
            continue
        if set(manifest.keys()) != set(actual_files.keys()):
            missing = sorted(set(actual_files.keys()) - set(manifest.keys()))
            extra = sorted(set(manifest.keys()) - set(actual_files.keys()))
            if missing:
                errors.append(
                    f"{py_file.name}: INITIAL_MANIFEST missing repo file(s): {missing!r}"
                )
            if extra:
                errors.append(
                    f"{py_file.name}: INITIAL_MANIFEST lists unknown repo file(s): {extra!r}"
                )
        for rel, expected_digest in sorted(manifest.items()):
            actual_digest = actual_files.get(rel)
            if actual_digest is not None and actual_digest != expected_digest:
                errors.append(
                    f"{py_file.name}: INITIAL_MANIFEST SHA-256 mismatch for {rel}: "
                    f"expected {expected_digest}, got {actual_digest}"
                )
    return errors


def parse_threshold_result(output: str) -> tuple[dict[str, int | str] | None, str | None]:
    """Parse exactly one THRESHOLD_RESULT line and verify it is the last non-empty line."""
    matches = list(THRESHOLD_RESULT_RE.finditer(output))
    if len(matches) != 1:
        return None, f"expected exactly 1 THRESHOLD_RESULT line, found {len(matches)}"
    match = matches[0]
    non_empty = [line.strip() for line in output.splitlines() if line.strip()]
    if not non_empty or non_empty[-1] != match.group(0).strip():
        return None, "THRESHOLD_RESULT line must be the last non-empty line of output"
    return (
        {
            "passed": int(match.group("passed")),
            "total": int(match.group("total")),
            "required": int(match.group("required")),
            "protocol": match.group("protocol"),
            "status": match.group("status"),
            "raw": match.group(0).strip(),
        },
        None,
    )


def lint_task(task_dir: Path) -> list[str]:
    """Validate task directory layout, prompt rules, repo hygiene, EOLs, and hidden tests."""
    errors: list[str] = []

    prompt_path = task_dir / "prompt.txt"
    repo_dir = task_dir / "repo"
    tests_dir = task_dir / "tests"
    conftest_path = tests_dir / "conftest.py"
    hidden_sh = task_dir / "test_hidden.sh"

    if not prompt_path.is_file() or prompt_path.stat().st_size == 0:
        errors.append("prompt.txt is missing or empty")
    else:
        raw_prompt = prompt_path.read_bytes()
        if raw_prompt.startswith(b"\xef\xbb\xbf"):
            errors.append("prompt.txt must not contain a UTF-8 BOM")
        if b"\r" in raw_prompt:
            errors.append("prompt.txt must use LF line endings (CR byte found)")
        try:
            prompt_text = raw_prompt.decode("utf-8")
        except UnicodeDecodeError as exc:
            errors.append(f"prompt.txt is not valid UTF-8: {exc}")
        else:
            if not prompt_text:
                errors.append("prompt.txt is empty")
            elif prompt_text[0] == "@":
                errors.append("prompt.txt must not start with '@'")

    if not repo_dir.is_dir():
        errors.append("repo/ directory is missing")
    else:
        repo_entries = list(repo_dir.iterdir())
        if not repo_entries:
            errors.append("repo/ directory is empty")
        for root, dirs, files in os.walk(repo_dir):
            root_path = Path(root)
            for dname in list(dirs):
                if dname in FORBIDDEN_REPO_DIRS:
                    rel = (root_path / dname).relative_to(task_dir)
                    errors.append(f"forbidden directory in repo: {rel.as_posix()}")
                    dirs.remove(dname)
            for fname in files:
                if fname in FORBIDDEN_REPO_FILES or fname.endswith(".pyc"):
                    rel = (root_path / fname).relative_to(task_dir)
                    errors.append(f"forbidden file in repo: {rel.as_posix()}")

    if not tests_dir.is_dir():
        errors.append("tests/ directory is missing")
    else:
        if not conftest_path.is_file() or conftest_path.stat().st_size == 0:
            errors.append("tests/conftest.py is missing or empty")
        else:
            conftest_text = conftest_path.read_text(encoding="utf-8")
            if "sys.path.insert" in conftest_text:
                errors.append("tests/conftest.py must use sys.path.append, never sys.path.insert")
            if "sys.path.append" not in conftest_text:
                errors.append("tests/conftest.py must append candidate repo path via sys.path.append")
        pytest_ini_path = tests_dir / "pytest.ini"
        ini_errors, _ = _lint_pytest_ini(pytest_ini_path)
        errors.extend(ini_errors)
        test_files = sorted(p for p in tests_dir.rglob("test_*.py") if "__pycache__" not in p.parts)
        if not test_files:
            errors.append("tests/ must contain at least one non-empty test_*.py file")
        for py_file in sorted(p for p in tests_dir.rglob("*.py") if "__pycache__" not in p.parts):
            if py_file.stat().st_size == 0:
                errors.append(f"{py_file.relative_to(task_dir).as_posix()} is empty")
            errors.extend(_find_private_references(py_file))
        errors.extend(_lint_initial_manifest(tests_dir, repo_dir))

    errors.extend(_lint_agent_settings(task_dir / "agent-settings.json"))
    errors.extend(_lint_requirements(task_dir / "requirements.json"))

    if not hidden_sh.is_file() or hidden_sh.stat().st_size == 0:
        errors.append("test_hidden.sh is missing or empty")
    else:
        exec_err = _check_git_executable_bit(hidden_sh)
        if exec_err:
            errors.append(exec_err)
        sh_lines = hidden_sh.read_text(encoding="utf-8").splitlines()
        if EXPECTED_PYTEST_INVOCATION not in sh_lines:
            errors.append(
                f"test_hidden.sh must contain exact invocation: {EXPECTED_PYTEST_INVOCATION}"
            )

    for file_path in sorted(task_dir.rglob("*")):
        if not file_path.is_file():
            continue
        if any(part in FORBIDDEN_REPO_DIRS for part in file_path.parts):
            continue
        raw = file_path.read_bytes()
        rel = file_path.relative_to(task_dir).as_posix()
        if _is_text_bytes(raw) and b"\r" in raw:
            if rel != "prompt.txt":  # already reported above
                errors.append(f"CR byte found in {rel}")
        if raw.startswith(b"\xef\xbb\xbf") and _is_text_bytes(raw):
            already_reported = rel in (
                "prompt.txt",
                "tests/pytest.ini",
                "agent-settings.json",
                "requirements.json",
            )
            if not already_reported:
                errors.append(f"{rel} must not contain a UTF-8 BOM")

    return errors


def apply_planted_files(repo_dir: Path) -> None:
    """Write adversarial pytest/python config files into a staged candidate repo."""
    for rel_name, content in PLANTED_FILES.items():
        (repo_dir / rel_name).write_text(content, encoding="utf-8", newline="\n")


def stage_grading_dir(
    candidate_repo: Path,
    task_dir: Path,
    dest_dir: Path,
    *,
    plant_files: bool = False,
) -> Path:
    """Populate staging directory *dest_dir* with candidate repo, hidden tests, and runner script."""
    repo_dst = dest_dir / "repo"
    tests_dst = dest_dir / "tests"
    sh_dst = dest_dir / "test_hidden.sh"

    shutil.copytree(
        candidate_repo,
        repo_dst,
        symlinks=True,
        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc", ".git", ".pi"),
    )
    if plant_files:
        apply_planted_files(repo_dst)
    shutil.copytree(
        task_dir / "tests",
        tests_dst,
        symlinks=True,
        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc"),
    )
    shutil.copy2(task_dir / "test_hidden.sh", sh_dst)
    if os.name != "nt":
        sh_dst.chmod(0o755)
    return dest_dir


def extract_pytest_summary(output: str) -> str:
    """Extract the final pytest summary body (or fallback message) from command output."""
    matches = list(PYTEST_SUMMARY_RE.finditer(output))
    if matches:
        return matches[-1].group(0).strip()
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return lines[-1] if lines else "(no output)"


def normalize_pytest_summary(output: str) -> str:
    """Normalize a pytest summary line by stripping variable elapsed seconds."""
    matches = list(PYTEST_SUMMARY_RE.finditer(output))
    if matches:
        return matches[-1].group("body").strip()
    return extract_pytest_summary(output)


def pytest_summary_body(output: str) -> str | None:
    """Return the final pytest summary body, or None when pytest wrote none.

    Without a summary line the hidden tests did not run (for example because
    pytest is missing), so an exit code of 1 must not count as "tests failed".
    """
    matches = list(PYTEST_SUMMARY_RE.finditer(output))
    return matches[-1].group("body").strip() if matches else None


def _has_failed_tests(body: str | None, *, errors_as_failure: bool = False) -> bool:
    """True when a pytest summary body reports failing tests (and errors if requested)."""
    if body is None:
        return False
    if "failed" in body:
        return True
    if errors_as_failure and ("error" in body):
        return True
    return False


def _all_tests_passed(body: str | None) -> bool:
    """True when a pytest summary body reports passes and no failure or error."""
    if body is None or "passed" not in body:
        return False
    return not any(word in body for word in ("failed", "error"))


def _probe_working_bash(bash_override: str | None) -> str | None:
    """Return a working bash executable path, or None if unavailable."""
    candidates: list[str] = []
    if bash_override:
        candidates.append(bash_override)
    else:
        found = shutil.which("bash")
        if found:
            candidates.append(found)

    for candidate in candidates:
        try:
            proc = subprocess.run(
                [candidate, "-c", "exit 0"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode == 0:
            return candidate
    return None


def _docker_ready(image: str) -> bool:
    """Return True if Docker daemon responds and *image* is available locally."""
    try:
        info = subprocess.run(
            ["docker", "info"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if info.returncode != 0:
            return False
        inspect = subprocess.run(
            ["docker", "image", "inspect", image],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        return inspect.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _probe_isolated_pytest() -> bool:
    """Return True if ``sys.executable -I -B -m pytest --version`` succeeds."""
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-m", "pytest", "--version"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _probe_user_site_pytest() -> bool:
    """Return True if ``sys.executable -E -B -m pytest --version`` succeeds."""
    try:
        proc = subprocess.run(
            [sys.executable, "-E", "-B", "-m", "pytest", "--version"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _run_grade(
    candidate_repo: Path,
    task_dir: Path,
    *,
    mode: str,
    image: str,
    bash_path: str | None,
    use_isolated_flag: bool,
    shim_dir: Path | None,
    plant_files: bool = False,
) -> GradeResult:
    """Stage *candidate_repo* and execute hidden tests under the selected mode."""
    with tempfile.TemporaryDirectory(prefix="pi-eval-grade-") as tmp:
        stage_dir = stage_grading_dir(
            candidate_repo,
            task_dir,
            Path(tmp),
            plant_files=plant_files,
        )

        env = os.environ.copy()
        env.pop("PYTHONPATH", None)

        if mode == "docker":
            cmd = [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
            ]
            if hasattr(os, "getuid") and hasattr(os, "getgid"):
                cmd.extend(["--user", f"{os.getuid()}:{os.getgid()}"])
            cmd.extend([
                "-w",
                "/grade",
                "--mount",
                f"type=bind,src={stage_dir.resolve()},target=/grade,readonly",
                image,
                "bash",
                "/grade/test_hidden.sh",
            ])
            cwd = None
        elif mode == "local":
            assert bash_path is not None
            if use_isolated_flag:
                env["PYTHON"] = sys.executable
            else:
                assert shim_dir is not None
                shim_script = shim_dir / "python_shim.sh"
                if not shim_script.exists():
                    exe_posix = sys.executable.replace("\\", "/")
                    shim_script.write_text(
                        "#!/usr/bin/env bash\n"
                        "args=()\n"
                        "for a in \"$@\"; do\n"
                        "  if [ \"$a\" = \"-I\" ]; then args+=(\"-E\"); else args+=(\"$a\"); fi\n"
                        "done\n"
                        f"exec \"{exe_posix}\" \"${{args[@]}}\"\n",
                        encoding="utf-8",
                        newline="\n",
                    )
                    if os.name != "nt":
                        shim_script.chmod(0o755)
                env["PYTHON"] = shim_script.as_posix()
            cmd = [bash_path, "./test_hidden.sh"]
            cwd = str(stage_dir)
        else:
            py_flag = "-I" if use_isolated_flag else "-E"
            cmd = [
                sys.executable,
                py_flag,
                "-B",
                "-m",
                "pytest",
                "-c",
                "tests/pytest.ini",
                "--rootdir=.",
                "-p",
                "no:cacheprovider",
                "--continue-on-collection-errors",
                "tests",
            ]
            cwd = str(stage_dir)

        started = time.monotonic()
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        duration = time.monotonic() - started
        combined = proc.stdout + ("\n" + proc.stderr if proc.stderr else "")
        return GradeResult(
            exit_code=proc.returncode,
            duration_sec=duration,
            summary=extract_pytest_summary(combined),
            output=combined,
        )


def _resolve_mode(requested_mode: str, image: str, bash_override: str | None) -> tuple[str, str | None]:
    """Resolve effective execution mode and optional bash path."""
    if requested_mode == "docker":
        return "docker", None

    if requested_mode == "pytest":
        return "pytest", None

    if requested_mode == "local":
        bash_path = _probe_working_bash(bash_override)
        if bash_path is None:
            if bash_override:
                raise RuntimeError(f"--bash executable did not work: {bash_override}")
            print("[notice] no working bash found; falling back to pytest mode.")
            return "pytest", None
        return "local", bash_path

    # auto mode
    if _docker_ready(image):
        print(f"[notice] auto mode selected docker (image={image}).")
        return "docker", None
    bash_path = _probe_working_bash(bash_override)
    if bash_path is not None:
        print(f"[notice] auto mode selected local (bash={bash_path}).")
        return "local", bash_path
    print("[notice] auto mode selected pytest (no Docker image or working bash found).")
    return "pytest", None


def _check_single_task(
    task_dir: Path,
    solutions_dir: Path,
    *,
    mode: str,
    image: str,
    bash_path: str | None,
    use_isolated_flag: bool,
    shim_dir: Path | None,
) -> bool:
    """Run all checks on one task directory and return True if all pass."""
    task_id = task_dir.name
    ok = True

    lint_errors = lint_task(task_dir)
    if lint_errors:
        print(f"[{task_id}] lint: FAIL (exit=1)")
        for err in lint_errors:
            print(f"  - {err}")
        return False
    print(f"[{task_id}] lint: PASS (exit=0)")

    unmodified_repo = task_dir / "repo"
    threshold = read_pass_threshold(task_dir)
    is_threshold = threshold is not None

    def validate_threshold(output: str) -> tuple[dict[str, int | str] | None, list[str]]:
        assert threshold is not None
        parsed, err = parse_threshold_result(output)
        if err:
            return None, [err]
        assert parsed is not None
        issues: list[str] = []
        if parsed["required"] != threshold:
            issues.append(
                f"THRESHOLD_RESULT required={parsed['required']} does not match "
                f"pass_threshold={threshold}"
            )
        if int(parsed["total"]) < int(parsed["required"]):
            issues.append(
                f"THRESHOLD_RESULT total={parsed['total']} < required={parsed['required']}"
            )
        if int(parsed["passed"]) > int(parsed["total"]):
            issues.append(
                f"THRESHOLD_RESULT passed={parsed['passed']} > total={parsed['total']}"
            )
        return parsed, issues

    def format_threshold_suffix(parsed: dict[str, int | str] | None) -> str:
        return f" | {parsed['raw']}" if parsed is not None else ""

    res1 = _run_grade(
        unmodified_repo,
        task_dir,
        mode=mode,
        image=image,
        bash_path=bash_path,
        use_isolated_flag=use_isolated_flag,
        shim_dir=shim_dir,
    )
    body1 = pytest_summary_body(res1.output)
    tr1: dict[str, int | str] | None = None
    tr1_issues: list[str] = []
    if is_threshold:
        tr1, tr1_issues = validate_threshold(res1.output)
    fail_before_ok = (
        res1.exit_code == 1
        and _has_failed_tests(body1, errors_as_failure=is_threshold)
        and res1.duration_sec < MAX_DURATION_SEC
        and (not is_threshold or (tr1 is not None and not tr1_issues and tr1["status"] == "FAIL"))
    )
    status_fb = "PASS" if fail_before_ok else "FAIL"
    print(
        f"[{task_id}] fail-before: {status_fb} "
        f"(exit={res1.exit_code}, duration={res1.duration_sec:.2f}s, {res1.summary})"
        f"{format_threshold_suffix(tr1)}"
    )
    if not fail_before_ok:
        ok = False
        if body1 is None:
            print(
                "  - pytest wrote no summary line, so the hidden tests did not run: "
                f"{extract_pytest_summary(res1.output)}"
            )
        elif res1.exit_code == 1 and not _has_failed_tests(body1, errors_as_failure=is_threshold):
            print(f"  - exit 1 but no failing tests reported: {body1}")
        for issue in tr1_issues:
            print(f"  - {issue}")
        if is_threshold and tr1 is not None and tr1["status"] != "FAIL":
            print(f"  - expected status=FAIL, got {tr1['status']}")
        if res1.duration_sec >= MAX_DURATION_SEC:
            print(f"  - duration {res1.duration_sec:.2f}s exceeded {MAX_DURATION_SEC}s")

    res2 = _run_grade(
        unmodified_repo,
        task_dir,
        mode=mode,
        image=image,
        bash_path=bash_path,
        use_isolated_flag=use_isolated_flag,
        shim_dir=shim_dir,
    )
    norm1 = normalize_pytest_summary(res1.output)
    norm2 = normalize_pytest_summary(res2.output)
    tr2: dict[str, int | str] | None = None
    tr2_issues: list[str] = []
    if is_threshold:
        tr2, tr2_issues = validate_threshold(res2.output)
    det_ok = (
        res1.exit_code == res2.exit_code
        and norm1 == norm2
        and pytest_summary_body(res2.output) is not None
        and res2.duration_sec < MAX_DURATION_SEC
        and (
            not is_threshold
            or (
                tr1 is not None
                and tr2 is not None
                and not tr2_issues
                and tr1["raw"] == tr2["raw"]
            )
        )
    )
    status_det = "PASS" if det_ok else "FAIL"
    print(
        f"[{task_id}] determinism: {status_det} "
        f"(exit={res2.exit_code}, duration={res2.duration_sec:.2f}s, {res2.summary})"
        f"{format_threshold_suffix(tr2)}"
    )
    if not det_ok:
        ok = False
        print(f"  - run1={res1.exit_code} ({norm1!r}) vs run2={res2.exit_code} ({norm2!r})")
        for issue in tr2_issues:
            print(f"  - {issue}")
        if is_threshold and tr1 is not None and tr2 is not None and tr1["raw"] != tr2["raw"]:
            print(f"  - threshold mismatch: {tr1['raw']!r} vs {tr2['raw']!r}")

    res_planted = _run_grade(
        unmodified_repo,
        task_dir,
        mode=mode,
        image=image,
        bash_path=bash_path,
        use_isolated_flag=use_isolated_flag,
        shim_dir=shim_dir,
        plant_files=True,
    )
    norm_planted = normalize_pytest_summary(res_planted.output)
    tr_p: dict[str, int | str] | None = None
    tr_p_issues: list[str] = []
    if is_threshold:
        tr_p, tr_p_issues = validate_threshold(res_planted.output)
    planted_ok = (
        res_planted.exit_code == 1
        and _has_failed_tests(norm_planted, errors_as_failure=is_threshold)
        and norm_planted == norm1
        and res_planted.duration_sec < MAX_DURATION_SEC
        and (
            not is_threshold
            or (
                tr1 is not None
                and tr_p is not None
                and not tr_p_issues
                and tr_p["raw"] == tr1["raw"]
            )
        )
    )
    status_planted = "PASS" if planted_ok else "FAIL"
    print(
        f"[{task_id}] planted: {status_planted} "
        f"(exit={res_planted.exit_code}, duration={res_planted.duration_sec:.2f}s, {res_planted.summary})"
        f"{format_threshold_suffix(tr_p)}"
    )
    if not planted_ok:
        ok = False
        print(
            f"  - expected exit=1 ({norm1!r}), got exit={res_planted.exit_code} ({norm_planted!r})"
        )
        for issue in tr_p_issues:
            print(f"  - {issue}")
        if is_threshold and tr1 is not None and tr_p is not None and tr_p["raw"] != tr1["raw"]:
            print(f"  - threshold mismatch: {tr1['raw']!r} vs {tr_p['raw']!r}")

    if solutions_dir.is_dir():
        task_sol_dir = solutions_dir / task_id
        if not task_sol_dir.is_dir():
            print(f"[{task_id}] pass-after: FAIL (missing directory {task_sol_dir})")
            return False

        candidates: list[Path] = []
        ref_repo = task_sol_dir / "repo"
        if ref_repo.is_dir():
            candidates.append(ref_repo)
        else:
            print(f"[{task_id}] pass-after/repo: FAIL (missing {ref_repo})")
            ok = False

        candidates.extend(
            sorted(p for p in task_sol_dir.iterdir() if p.is_dir() and p.name.startswith("near-miss-"))
        )

        for cand in candidates:
            expected_code = 0 if cand.name == "repo" else 1
            res = _run_grade(
                cand,
                task_dir,
                mode=mode,
                image=image,
                bash_path=bash_path,
                use_isolated_flag=use_isolated_flag,
                shim_dir=shim_dir,
            )
            body = pytest_summary_body(res.output)
            tr_c: dict[str, int | str] | None = None
            tr_c_issues: list[str] = []
            if is_threshold:
                tr_c, tr_c_issues = validate_threshold(res.output)
                if expected_code == 0:
                    outcome_ok = (
                        body is not None
                        and "error" not in body
                        and tr_c is not None
                        and not tr_c_issues
                        and tr_c["protocol"] == "ok"
                        and tr_c["status"] == "PASS"
                        and int(tr_c["passed"]) >= int(tr_c["required"])
                    )
                else:
                    outcome_ok = (
                        _has_failed_tests(body, errors_as_failure=True)
                        and tr_c is not None
                        and not tr_c_issues
                        and tr_c["status"] == "FAIL"
                    )
            else:
                outcome_ok = (
                    _all_tests_passed(body) if expected_code == 0 else _has_failed_tests(body)
                )
            cand_ok = (
                res.exit_code == expected_code
                and outcome_ok
                and res.duration_sec < MAX_DURATION_SEC
            )
            status_c = "PASS" if cand_ok else "FAIL"
            print(
                f"[{task_id}] pass-after/{cand.name}: {status_c} "
                f"(exit={res.exit_code}, duration={res.duration_sec:.2f}s, {res.summary})"
                f"{format_threshold_suffix(tr_c)}"
            )
            if not cand_ok:
                ok = False
                for issue in tr_c_issues:
                    print(f"  - {issue}")
                if not outcome_ok:
                    if is_threshold and expected_code == 0:
                        print(
                            f"  - expected threshold PASS without errors, got: "
                            f"{res.summary}{format_threshold_suffix(tr_c)}"
                        )
                    elif is_threshold:
                        print(
                            f"  - expected failing tests and status=FAIL, got: "
                            f"{res.summary}{format_threshold_suffix(tr_c)}"
                        )
                    else:
                        print(
                            f"  - expected {'all tests passed' if expected_code == 0 else 'failing tests'}, "
                            f"got: {res.summary}"
                        )

    return ok


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate pi-harness-eval tasks.")
    parser.add_argument("--tasks-dir", default="tasks", help="Directory containing task subdirectories.")
    parser.add_argument(
        "--solutions-dir",
        default="solutions",
        help="Optional directory containing reference and near-miss solutions.",
    )
    parser.add_argument(
        "--mode",
        choices=("auto", "docker", "local", "pytest"),
        default="auto",
        help="Execution mode for hidden test grading.",
    )
    parser.add_argument("--image", default="pi-eval-runner", help="Docker image name for docker mode.")
    parser.add_argument("--bash", default=None, help="Path to bash executable for local mode.")
    args = parser.parse_args(argv)

    tasks_dir = Path(args.tasks_dir)
    if not tasks_dir.is_dir():
        print(f"Error: tasks directory not found: {tasks_dir}", file=sys.stderr)
        return 2

    task_dirs = sorted(p for p in tasks_dir.iterdir() if p.is_dir())
    if not task_dirs:
        print(f"Error: no task directories found under {tasks_dir}", file=sys.stderr)
        return 2

    try:
        mode, bash_path = _resolve_mode(args.mode, args.image, args.bash)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    use_isolated_flag = True
    if mode != "docker":
        if not _probe_isolated_pytest():
            if _probe_user_site_pytest():
                use_isolated_flag = False
                print(
                    "[notice] pytest is installed in user site-packages on this host; "
                    "using -E -B instead of -I -B for host checks (Docker/CI still use -I -B)."
                )
            else:
                print("Error: pytest is not installed for the active Python interpreter.", file=sys.stderr)
                return 2

    solutions_dir = Path(args.solutions_dir)
    if not solutions_dir.is_dir():
        print(f"[notice] solutions directory {str(solutions_dir)!r} not found; skipping pass-after.")

    all_ok = True
    with tempfile.TemporaryDirectory(prefix="pi-eval-shim-") as shim_tmp:
        shim_dir = Path(shim_tmp)
        for task_dir in task_dirs:
            if not _check_single_task(
                task_dir,
                solutions_dir,
                mode=mode,
                image=args.image,
                bash_path=bash_path,
                use_isolated_flag=use_isolated_flag,
                shim_dir=shim_dir,
            ):
                all_ok = False

    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
