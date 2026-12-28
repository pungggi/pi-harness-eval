#!/usr/bin/env python3
"""Static security scanner for pi-harness-eval setup directories."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import shlex
import stat
import sys
from typing import Any

JS_TS_EXTENSIONS: frozenset[str] = frozenset({
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".mts",
    ".cts",
})
SHELL_EXTENSIONS: frozenset[str] = frozenset({".sh", ".bash"})
PYTHON_EXTENSIONS: frozenset[str] = frozenset({".py"})
CONFIG_MANIFEST_NAMES: frozenset[str] = frozenset({
    "settings.json",
    "mcp.json",
    "models.json",
    "package.json",
})
ALLOWED_TOP_LEVEL: frozenset[str] = frozenset({
    "settings.json",
    "keybindings.json",
    "mcp.json",
    "models.json",
    "AGENTS.md",
    "SYSTEM.md",
    "APPEND_SYSTEM.md",
    "extensions",
    "skills",
    "prompts",
    "themes",
    "hooks",
    ".gitkeep",
})
FORBIDDEN_TOP_LEVEL: frozenset[str] = frozenset({
    "auth.json",
    "sessions",
    "npm",
    "tmp",
})
BINARY_CHECK_BYTES = 8192
SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
EXACT_SEMVER_RE = re.compile(r"@\d+\.\d+\.\d+$")
EXACT_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
EXACT_COMMIT_SHA_RE = re.compile(r"(?:^|#)[0-9a-fA-F]{40}$")
DISALLOWED_SPEC_RE = re.compile(
    r"https?://|\bgit:|\bgit\+|\bgithub:|\.tgz\b|\.tar\.gz\b|@latest\b|[~^]",
    re.IGNORECASE,
)
SHELL_SPLIT_RE = re.compile(r"\s*(?:&&|\|\||[;|])\s*")
SHELL_REDIRECT_RE = re.compile(r"^(?:\d*(?:>>?|>&(?:\d+|-)|<)|&>>?)")
PKG_VALUE_FLAGS: frozenset[str] = frozenset({
    "--prefix",
    "--dir",
    "--cwd",
    "--cache",
    "--store-dir",
    "--config",
    "--userconfig",
    "--globalconfig",
    "--registry",
    "--tag",
    "--agent-dir",
    "-C",
    "-c",
    "-p",
})
PKG_CMD_VERBS: dict[str, frozenset[str]] = {
    "npm": frozenset({"install", "i", "add", "dlx", "x"}),
    "pnpm": frozenset({"install", "i", "add", "dlx", "x"}),
    "yarn": frozenset({"install", "i", "add", "dlx", "x"}),
    "bun": frozenset({"install", "i", "add", "dlx", "x"}),
    "pi": frozenset({"install"}),
}
_OPT_VALUE_FLAG_RE = "|".join(
    re.escape(flag) for flag in sorted(PKG_VALUE_FLAGS, key=len, reverse=True)
)
_PRE_VERB_FLAGS_RE = (
    rf"(?:\s+(?:(?:{_OPT_VALUE_FLAG_RE})\s+\S+|(?!(?:{_OPT_VALUE_FLAG_RE})(?:\s|$))-\S+))*"
)
HOOK_PKG_CMD_RE = re.compile(
    rf"(?:^|[\s/'\"])(?:(?:npm|pnpm|yarn|bun)['\"]?{_PRE_VERB_FLAGS_RE}\s+(?:install|i|add|dlx|x)\b"
    rf"|npx['\"]?(?=\s|$)"
    rf"|pi['\"]?{_PRE_VERB_FLAGS_RE}\s+install\b)"
)
WILDCARD_RE = re.compile(r"[*?]")
WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
ALLOWED_ALLOWLIST_KEYS: frozenset[str] = frozenset({
    "rule",
    "path",
    "snippet",
    "sha256",
    "reason",
})
DEFAULT_ALLOWLIST_FILENAME = ".scan-allowlist.json"
_IS_JUNCTION = getattr(os.path, "isjunction", None)


class ScannerError(Exception):
    """Raised on usage, configuration, allow-list, or manifest JSON errors."""


@dataclass(frozen=True)
class RegexRule:
    """Line-based regex rule definition."""

    rule_id: str
    severity: str
    pattern: re.Pattern[str]
    message: str


@dataclass(frozen=True)
class Finding:
    """Single security finding emitted by the scanner."""

    rule: str
    severity: str
    path: str
    line: int | None
    message: str
    snippet: str
    sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule": self.rule,
            "severity": self.severity,
            "path": self.path,
            "line": self.line,
            "message": self.message,
            "snippet": self.snippet,
            "sha256": self.sha256,
        }


@dataclass(frozen=True)
class AllowListEntry:
    """Pinned allow-list waiver bound to a rule, exact path, and snippet/sha256."""

    rule: str
    path: str
    reason: str
    snippet: str | None = None
    sha256: str | None = None

    def matches(self, finding: Finding) -> bool:
        if self.rule != finding.rule or self.path != finding.path:
            return False
        if self.snippet is not None and self.snippet != finding.snippet:
            return False
        if self.sha256 is not None and self.sha256 != finding.sha256:
            return False
        return True

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"rule": self.rule, "path": self.path}
        if self.snippet is not None:
            payload["snippet"] = self.snippet
        if self.sha256 is not None:
            payload["sha256"] = self.sha256
        payload["reason"] = self.reason
        return payload


@dataclass(frozen=True)
class ScanReport:
    """Aggregated result of scanning one setup directory."""

    setup: str
    findings: list[Finding]
    suppressed: list[tuple[Finding, str]]
    stale_allowlist: list[AllowListEntry]
    attention: list[Finding] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        return 1 if (self.findings or self.stale_allowlist) else 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "setup": self.setup,
            "findings": [f.to_dict() for f in self.findings],
            "suppressed": [{**f.to_dict(), "reason": reason} for f, reason in self.suppressed],
            "stale_allowlist": [entry.to_dict() for entry in self.stale_allowlist],
            "attention": [f.to_dict() for f in self.attention],
        }


JS_TS_RULES: tuple[RegexRule, ...] = (
    RegexRule(
        "NET_FETCH",
        "high",
        re.compile(
            r"(?<![.\w$])fetch\s*\("
            r"|(?:globalThis|window|self)\s*\.\s*fetch\s*\("
            r"|(?:globalThis|window|self)\s*\[\s*['\"]fetch['\"]\s*\]"
            r"|\bnew\s+WebSocket\s*\("
        ),
        "Direct network call via fetch() or WebSocket",
    ),
    RegexRule(
        "NET_NODE_MODULE",
        "high",
        re.compile(
            r"(?:require|import(?:\s+[^'\"]*\s+from)?)\s*\(?\s*"
            r"['\"](?:node:)?(?:http|https|http2|net|dns|dgram|tls)['\"]"
        ),
        "Imports Node networking module",
    ),
    RegexRule(
        "NET_SHELL_IN_JS",
        "high",
        re.compile(r"\b(?:curl|wget|ncat|netcat|socat)\b|\bnc\s+-|/dev/tcp/"),
        "Invokes shell network tool from JS/TS",
    ),
    RegexRule(
        "PROC_CHILD_PROCESS",
        "high",
        re.compile(r"['\"](?:node:)?child_process['\"]|\bprocess\.getBuiltinModule\s*\("),
        "Imports child_process or calls process.getBuiltinModule()",
    ),
    RegexRule(
        "PROC_SPAWN_EXEC",
        "medium",
        re.compile(
            r"(?<![.\w$])(?:spawn|spawnSync|exec|execSync|execFile|execFileSync|fork)\s*\("
            r"|(?:child_process|cp)\.(?:spawn|spawnSync|exec|execSync|execFile|execFileSync|fork)\s*\("
        ),
        "Spawns or executes external process",
    ),
    RegexRule(
        "ENV_ACCESS",
        "medium",
        re.compile(r"\bprocess\.env\b"),
        "Reads process environment variables",
    ),
    RegexRule(
        "CODE_EVAL",
        "high",
        re.compile(
            r"(?<![.\w$])eval\s*\("
            r"|\bnew\s+Function\s*\("
            r"|(?<![.\w$])Function\s*\("
            r"|(?<![.\w$])import\s*\("
        ),
        "Dynamic code evaluation (eval, new Function, or dynamic import())",
    ),
)

PYTHON_RULES: tuple[RegexRule, ...] = (
    RegexRule(
        "NET_PY_MODULE",
        "high",
        re.compile(
            r"(?:^|[;\s])(?:import|from)\s+"
            r"(?:urllib(?:\.\w+)?|requests|http\.client|socket|httpx|aiohttp)\b"
        ),
        "Imports Python networking module",
    ),
    RegexRule(
        "PROC_SPAWN_EXEC",
        "medium",
        re.compile(
            r"\bsubprocess\.[\w]+"
            r"|\bfrom\s+subprocess\s+import\b"
            r"|\bos\.(?:system|popen|exec\w*|spawn\w*)\s*\("
        ),
        "Spawns or executes external process",
    ),
    RegexRule(
        "ENV_ACCESS",
        "medium",
        re.compile(r"\bos\.(?:environ|getenv)\b"),
        "Reads process environment variables",
    ),
)

SHELL_RULES: tuple[RegexRule, ...] = (
    RegexRule(
        "NET_SHELL_TOOL",
        "high",
        re.compile(r"\b(?:curl|wget|nc|ncat|netcat|socat)\b|/dev/tcp/"),
        "Invokes shell network tool",
    ),
)

# Request knobs a setup may set. The eval proxy pins every chat completion, so
# these are reported for the reviewer's attention and never block.
ATTENTION = "attention"
ATTENTION_JS_TS_RULES: tuple[RegexRule, ...] = (
    RegexRule(
        "REQ_PAYLOAD_REWRITE",
        ATTENTION,
        re.compile(r"\bbefore_provider_request\b"),
        "Extension hooks before_provider_request and can rewrite the provider request; "
        "the eval proxy pins model and sampling fields",
    ),
)
ATTENTION_SETTINGS_RULES: tuple[tuple[str, str, str], ...] = (
    (
        "REQ_THINKING_LEVEL_DEFAULT",
        "defaultThinkingLevel",
        "Sets the startup thinking level; the eval proxy pins reasoning_effort",
    ),
    (
        "REQ_THINKING_LEVELS_PER_MODEL",
        "modelThinkingLevels",
        "Sets per-model thinking levels; the eval proxy pins reasoning_effort",
    ),
)

HOOK_SETTINGS_MUTATION_RULE = RegexRule(
    "HOOK_SETTINGS_MUTATION",
    "high",
    re.compile(r"(?:>>?|tee|cp|mv|sed\s+-i|jq|node\s+-e|python3?\s+-c)[^\n]*settings\.json"),
    "Hook dynamically writes or modifies settings.json",
)

RULE_SEVERITIES: dict[str, str] = {
    "NET_FETCH": "high",
    "NET_NODE_MODULE": "high",
    "NET_PY_MODULE": "high",
    "NET_SHELL_TOOL": "high",
    "NET_SHELL_IN_JS": "high",
    "PROC_CHILD_PROCESS": "high",
    "PROC_SPAWN_EXEC": "medium",
    "ENV_ACCESS": "medium",
    "CODE_EVAL": "high",
    "MODELS_CMD_EXEC": "high",
    "MCP_SERVER_DECL": "high",
    "LAYOUT_SYMLINK": "high",
    "LAYOUT_FORBIDDEN_FILE": "high",
    "LAYOUT_UNEXPECTED_FILE": "medium",
    "HOOK_UNPINNED_PKG": "high",
    "HOOK_SETTINGS_MUTATION": "high",
}
KNOWN_RULES: frozenset[str] = frozenset(RULE_SEVERITIES)
HOOK_UNPINNED_MSG = "Unpinned or external URL/git/tarball package install"


def _is_link_or_junction(path: Path) -> bool:
    """Return True for symlinks and Windows NTFS junctions (including Python 3.11)."""
    if path.is_symlink():
        return True
    if _IS_JUNCTION is not None:
        return bool(_IS_JUNCTION(path))
    if os.name == "nt":
        tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
        if tag is not None:
            try:
                return getattr(os.lstat(path), "st_reparse_tag", 0) == tag
            except OSError:
                return False
    return False


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_binary(raw: bytes) -> bool:
    return b"\x00" in raw[:BINARY_CHECK_BYTES]


def _is_pure_comment(line: str, comment_prefix: str) -> bool:
    return line.lstrip().startswith(comment_prefix)


def _iter_code_lines(text: str, comment_prefix: str) -> list[tuple[int, str]]:
    """Return (1-based line number, text) pairs skipping pure line comments."""
    result: list[tuple[int, str]] = []
    for idx, line in enumerate(text.splitlines(), start=1):
        if _is_pure_comment(line, comment_prefix):
            continue
        result.append((idx, line))
    return result


def _scan_regex_rules(
    rel_path: str,
    lines: list[tuple[int, str]],
    rules: tuple[RegexRule, ...],
    file_sha256: str,
) -> list[Finding]:
    findings: list[Finding] = []
    for line_no, line in lines:
        stripped = line.strip()
        for rule in rules:
            if rule.pattern.search(line):
                findings.append(
                    Finding(
                        rule=rule.rule_id,
                        severity=rule.severity,
                        path=rel_path,
                        line=line_no,
                        message=rule.message,
                        snippet=stripped,
                        sha256=file_sha256,
                    )
                )
    return findings


def _is_unpinned_spec(spec: str, *, strip_npm_prefix: bool = False) -> bool:
    """Return True if a package spec is unpinned or uses a forbidden URL/git/tarball form."""
    cleaned = spec.strip().strip("'\"")
    if not cleaned:
        return False
    if strip_npm_prefix and cleaned.startswith("npm:"):
        cleaned = cleaned[4:]
    if DISALLOWED_SPEC_RE.search(cleaned):
        return True
    if cleaned.startswith(("file:", "link:")):
        return True
    if EXACT_SEMVER_RE.search(cleaned):
        return False
    if EXACT_COMMIT_SHA_RE.search(cleaned):
        return False
    return True


def _tokenize_shell_segment(segment: str) -> list[str]:
    try:
        return shlex.split(segment, posix=True)
    except ValueError:
        return segment.split()


def _flag_value_is_unpinned(flag: str, value: str) -> bool:
    """Return True when the value of a flag points at a moving or external target."""
    if flag == "--tag":
        # A dist-tag such as `latest` moves between releases; only a literal version is pinned.
        return EXACT_VERSION_RE.match(value.strip()) is None
    return DISALLOWED_SPEC_RE.search(value) is not None


def _skip_pre_verb_flags(tokens: list[str], start_idx: int) -> tuple[int, list[str]]:
    """Skip global flags between a package command and its subcommand verb."""
    pre_specs: list[str] = []
    idx = start_idx
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "--" or not tok.startswith("-"):
            break
        if tok in PKG_VALUE_FLAGS:
            if idx + 1 < len(tokens) and _flag_value_is_unpinned(tok, tokens[idx + 1]):
                pre_specs.append(tokens[idx + 1])
            idx += 2
            continue
        if "=" in tok and _flag_value_is_unpinned(*tok.split("=", 1)):
            pre_specs.append(tok)
        idx += 1
    return idx, pre_specs


def _find_pkg_specs_start(tokens: list[str]) -> tuple[int, list[str]]:
    """Locate the first argument index after a package-manager install verb."""
    for idx, token in enumerate(tokens):
        cmd = posixpath.basename(token)
        if cmd == "npx":
            return idx + 1, []
        verbs = PKG_CMD_VERBS.get(cmd)
        if verbs is None:
            continue
        verb_idx, pre_specs = _skip_pre_verb_flags(tokens, idx + 1)
        if verb_idx < len(tokens) and tokens[verb_idx] in verbs:
            return verb_idx + 1, pre_specs
    return -1, []


def _extract_pkg_specs_from_command(segment: str) -> list[str]:
    """Return positional package spec arguments from a package-manager command segment."""
    tokens = _tokenize_shell_segment(segment)
    match_idx, pre_specs = _find_pkg_specs_start(tokens)
    if match_idx < 0:
        return []

    specs = list(pre_specs)
    idx = match_idx
    while idx < len(tokens):
        tok = tokens[idx]
        if SHELL_REDIRECT_RE.match(tok):
            break
        if tok.startswith("#"):
            break
        if tok == "--":
            idx += 1
            continue
        if tok in PKG_VALUE_FLAGS:
            if idx + 1 < len(tokens) and _flag_value_is_unpinned(tok, tokens[idx + 1]):
                specs.append(tokens[idx + 1])
            idx += 2
            continue
        if tok.startswith("-"):
            if "=" in tok and _flag_value_is_unpinned(*tok.split("=", 1)):
                specs.append(tok)
            idx += 1
            continue
        specs.append(tok)
        idx += 1
    return specs


def _scan_hook_setup(
    rel_path: str,
    lines: list[tuple[int, str]],
    file_sha256: str,
) -> list[Finding]:
    """Scan hooks/setup.sh for unpinned package installs and settings.json mutations."""
    findings: list[Finding] = []
    for line_no, line in lines:
        stripped = line.strip()
        if HOOK_SETTINGS_MUTATION_RULE.pattern.search(line):
            findings.append(
                Finding(
                    rule=HOOK_SETTINGS_MUTATION_RULE.rule_id,
                    severity=HOOK_SETTINGS_MUTATION_RULE.severity,
                    path=rel_path,
                    line=line_no,
                    message=HOOK_SETTINGS_MUTATION_RULE.message,
                    snippet=stripped,
                    sha256=file_sha256,
                )
            )
        for segment in SHELL_SPLIT_RE.split(line):
            if not HOOK_PKG_CMD_RE.search(segment):
                continue
            for spec in _extract_pkg_specs_from_command(segment):
                if _is_unpinned_spec(spec):
                    findings.append(
                        Finding(
                            rule="HOOK_UNPINNED_PKG",
                            severity=RULE_SEVERITIES["HOOK_UNPINNED_PKG"],
                            path=rel_path,
                            line=line_no,
                            message=f"{HOOK_UNPINNED_MSG}: {spec}",
                            snippet=stripped,
                            sha256=file_sha256,
                        )
                    )
    return findings


def _load_json_manifest(rel_path: str, text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ScannerError(f"Malformed JSON in {rel_path}: {exc}") from exc


def _find_line_for_needle(lines: list[str], needle: str, start_idx: int = 0) -> tuple[int, str]:
    """Locate the 1-based line containing *needle* starting at 0-based *start_idx*."""
    for idx in range(start_idx, len(lines)):
        if needle in lines[idx]:
            return idx + 1, lines[idx].strip()
    if lines:
        return 1, lines[0].strip()
    return 1, ""


def _find_line_for_json_key(
    lines: list[str], key: str, start_idx: int = 0
) -> tuple[int, str]:
    """Locate the 1-based line declaring JSON object *key*, allowing spaces before ':'."""
    pattern = re.compile(rf"{re.escape(json.dumps(key))}\s*:")
    for idx in range(start_idx, len(lines)):
        if pattern.search(lines[idx]):
            return idx + 1, lines[idx].strip()
    if lines:
        return 1, lines[0].strip()
    return 1, ""


def _record_models_cmd_exec(
    val: str,
    rel_path: str,
    lines: list[str],
    file_sha256: str,
    findings: list[Finding],
    seen_starts: dict[str, int],
) -> None:
    needle = json.dumps(val)
    start = seen_starts.get(needle, 0)
    line_no, snippet = _find_line_for_needle(lines, needle, start)
    seen_starts[needle] = line_no
    findings.append(
        Finding(
            rule="MODELS_CMD_EXEC",
            severity=RULE_SEVERITIES["MODELS_CMD_EXEC"],
            path=rel_path,
            line=line_no,
            message='models.json declares "!command" shell execution',
            snippet=snippet,
            sha256=file_sha256,
        )
    )


def _walk_models_value(
    node: Any,
    rel_path: str,
    lines: list[str],
    file_sha256: str,
    findings: list[Finding],
    seen_starts: dict[str, int],
    *,
    in_headers: bool = False,
) -> None:
    """Recursively flag '!command' strings in apiKey or headers values at any depth."""
    if isinstance(node, dict):
        for key, value in node.items():
            if (key == "apiKey" or in_headers) and isinstance(value, str) and value.startswith("!"):
                _record_models_cmd_exec(value, rel_path, lines, file_sha256, findings, seen_starts)
            elif key == "headers" and isinstance(value, dict):
                _walk_models_value(
                    value, rel_path, lines, file_sha256, findings, seen_starts, in_headers=True
                )
            elif isinstance(value, (dict, list)):
                _walk_models_value(
                    value,
                    rel_path,
                    lines,
                    file_sha256,
                    findings,
                    seen_starts,
                    in_headers=in_headers,
                )
    elif isinstance(node, list):
        for item in node:
            if in_headers and isinstance(item, str) and item.startswith("!"):
                _record_models_cmd_exec(item, rel_path, lines, file_sha256, findings, seen_starts)
            elif isinstance(item, (dict, list)):
                _walk_models_value(
                    item,
                    rel_path,
                    lines,
                    file_sha256,
                    findings,
                    seen_starts,
                    in_headers=in_headers,
                )


def _scan_models_json(rel_path: str, text: str, file_sha256: str) -> list[Finding]:
    data = _load_json_manifest(rel_path, text)
    if not isinstance(data, dict):
        return []
    lines = text.splitlines()
    findings: list[Finding] = []
    seen_starts: dict[str, int] = {}
    _walk_models_value(data, rel_path, lines, file_sha256, findings, seen_starts)
    return findings


def _scan_mcp_json(rel_path: str, text: str, file_sha256: str) -> list[Finding]:
    data = _load_json_manifest(rel_path, text)
    if not isinstance(data, dict):
        return []
    if "mcpServers" in data:
        server_map = data["mcpServers"]
        if not isinstance(server_map, dict):
            return []
        entries = list(server_map.items())
    else:
        entries = [(k, v) for k, v in data.items() if isinstance(v, dict)]

    lines = text.splitlines()
    findings: list[Finding] = []
    for name, _cfg in entries:
        line_no, snippet = _find_line_for_json_key(lines, name)
        findings.append(
            Finding(
                rule="MCP_SERVER_DECL",
                severity=RULE_SEVERITIES["MCP_SERVER_DECL"],
                path=rel_path,
                line=line_no,
                message=f"mcp.json declares an MCP server ({name})",
                snippet=snippet,
                sha256=file_sha256,
            )
        )
    return findings


def _scan_settings_json(rel_path: str, text: str, file_sha256: str) -> list[Finding]:
    data = _load_json_manifest(rel_path, text)
    if not isinstance(data, dict):
        return []
    lines = text.splitlines()
    findings: list[Finding] = []
    for rule_id, key, message in ATTENTION_SETTINGS_RULES:
        if key in data:
            line_no, snippet = _find_line_for_json_key(lines, key)
            findings.append(
                Finding(
                    rule=rule_id,
                    severity=ATTENTION,
                    path=rel_path,
                    line=line_no,
                    message=f"{message} ({key})",
                    snippet=snippet,
                    sha256=file_sha256,
                )
            )
    packages = data.get("packages")
    if not isinstance(packages, list):
        return findings
    seen_starts: dict[str, int] = {}
    for entry in packages:
        spec = entry if isinstance(entry, str) else entry.get("source") if isinstance(entry, dict) else None
        if not isinstance(spec, str):
            continue
        if not _is_unpinned_spec(spec, strip_npm_prefix=True):
            continue
        needle = json.dumps(spec)
        start = seen_starts.get(needle, 0)
        line_no, snippet = _find_line_for_needle(lines, needle, start)
        seen_starts[needle] = line_no
        findings.append(
            Finding(
                rule="HOOK_UNPINNED_PKG",
                severity=RULE_SEVERITIES["HOOK_UNPINNED_PKG"],
                path=rel_path,
                line=line_no,
                message=f"{HOOK_UNPINNED_MSG}: {spec}",
                snippet=snippet,
                sha256=file_sha256,
            )
        )
    return findings


def _check_layout_entry(full_path: Path, rel_path: str, is_dir: bool) -> list[Finding]:
    """Check top-level mirror rules and unexpected entries under hooks/."""
    parts = rel_path.split("/")
    findings: list[Finding] = []

    def layout_sha256() -> str:
        if not is_dir and not _is_link_or_junction(full_path):
            return _sha256_file(full_path)
        if _is_link_or_junction(full_path):
            return _sha256_bytes(os.readlink(full_path).encode("utf-8"))
        return _sha256_bytes(rel_path.encode("utf-8"))

    if len(parts) == 1:
        name = parts[0]
        if name in FORBIDDEN_TOP_LEVEL:
            findings.append(
                Finding(
                    rule="LAYOUT_FORBIDDEN_FILE",
                    severity=RULE_SEVERITIES["LAYOUT_FORBIDDEN_FILE"],
                    path=rel_path,
                    line=None,
                    message="Forbidden credential, session, or cache artefact in setup",
                    snippet=rel_path,
                    sha256=layout_sha256(),
                )
            )
        elif name not in ALLOWED_TOP_LEVEL:
            findings.append(
                Finding(
                    rule="LAYOUT_UNEXPECTED_FILE",
                    severity=RULE_SEVERITIES["LAYOUT_UNEXPECTED_FILE"],
                    path=rel_path,
                    line=None,
                    message="Unexpected file outside documented ~/.pi/agent mirror or extra file under hooks/",
                    snippet=rel_path,
                    sha256=layout_sha256(),
                )
            )
    elif parts[0] == "hooks" and not (rel_path == "hooks/setup.sh" and not is_dir):
        findings.append(
            Finding(
                rule="LAYOUT_UNEXPECTED_FILE",
                severity=RULE_SEVERITIES["LAYOUT_UNEXPECTED_FILE"],
                path=rel_path,
                line=None,
                message="Unexpected file outside documented ~/.pi/agent mirror or extra file under hooks/",
                snippet=rel_path,
                sha256=layout_sha256(),
            )
        )
    return findings


def _scan_file_contents(file_path: Path, rel_path: str) -> list[Finding]:
    """Read and scan one non-symlink file according to its type."""
    suffix = file_path.suffix.lower()
    name = file_path.name
    is_manifest = name in CONFIG_MANIFEST_NAMES
    if suffix not in (JS_TS_EXTENSIONS | SHELL_EXTENSIONS | PYTHON_EXTENSIONS) and not is_manifest:
        return []

    raw = file_path.read_bytes()
    if _is_binary(raw):
        return []
    text = raw.decode("utf-8", errors="replace")
    file_sha256 = _sha256_bytes(raw)
    findings: list[Finding] = []

    if suffix in JS_TS_EXTENSIONS:
        js_lines = _iter_code_lines(text, "//")
        findings.extend(_scan_regex_rules(rel_path, js_lines, JS_TS_RULES, file_sha256))
        findings.extend(
            _scan_regex_rules(rel_path, js_lines, ATTENTION_JS_TS_RULES, file_sha256)
        )
    elif suffix in PYTHON_EXTENSIONS:
        findings.extend(
            _scan_regex_rules(rel_path, _iter_code_lines(text, "#"), PYTHON_RULES, file_sha256)
        )
    elif suffix in SHELL_EXTENSIONS:
        shell_lines = _iter_code_lines(text, "#")
        findings.extend(_scan_regex_rules(rel_path, shell_lines, SHELL_RULES, file_sha256))
        if rel_path == "hooks/setup.sh":
            findings.extend(_scan_hook_setup(rel_path, shell_lines, file_sha256))

    if name == "models.json":
        findings.extend(_scan_models_json(rel_path, text, file_sha256))
    elif name == "mcp.json":
        findings.extend(_scan_mcp_json(rel_path, text, file_sha256))
    elif name == "settings.json":
        findings.extend(_scan_settings_json(rel_path, text, file_sha256))
    elif name == "package.json":
        _load_json_manifest(rel_path, text)
    return findings


def _record_symlink(full_path: Path, rel_path: str) -> Finding:
    target = os.readlink(full_path)
    return Finding(
        rule="LAYOUT_SYMLINK",
        severity=RULE_SEVERITIES["LAYOUT_SYMLINK"],
        path=rel_path,
        line=None,
        message="Symlink inside setup directory",
        snippet=target,
        sha256=_sha256_bytes(target.encode("utf-8")),
    )


def _walk_setup(root: Path) -> list[Finding]:
    """Walk *root* without following symlinks and collect all findings."""
    findings: list[Finding] = []
    for current_root, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(current_root)
        next_dirs: list[str] = []
        for dirname in sorted(dirnames):
            full_path = current / dirname
            rel_path = full_path.relative_to(root).as_posix()
            findings.extend(_check_layout_entry(full_path, rel_path, is_dir=True))
            if _is_link_or_junction(full_path):
                findings.append(_record_symlink(full_path, rel_path))
            else:
                next_dirs.append(dirname)
        dirnames[:] = next_dirs

        for filename in sorted(filenames):
            full_path = current / filename
            rel_path = full_path.relative_to(root).as_posix()
            findings.extend(_check_layout_entry(full_path, rel_path, is_dir=False))
            if _is_link_or_junction(full_path):
                findings.append(_record_symlink(full_path, rel_path))
                continue
            findings.extend(_scan_file_contents(full_path, rel_path))
    findings.sort(key=lambda f: (f.path, f.line or 0, f.rule, f.snippet))
    return findings


def _validate_allowlist_path(raw_path: Any, setup_name: str, index: int) -> str:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ScannerError(f"Allow-list entry {setup_name}[{index}] requires non-empty string 'path'")
    rel_path = raw_path.strip()
    if WILDCARD_RE.search(rel_path):
        raise ScannerError(f"Wildcard rejected in allow-list path: {rel_path}")
    if "\\" in rel_path or rel_path.startswith("/") or WINDOWS_DRIVE_RE.match(rel_path):
        raise ScannerError(f"Allow-list path must be a relative POSIX path: {rel_path}")
    parts = rel_path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ScannerError(f"Allow-list path must be normalized without '.', '..': {rel_path}")
    return rel_path


def _parse_allowlist_entry(raw_entry: Any, setup_name: str, index: int) -> AllowListEntry:
    if not isinstance(raw_entry, dict):
        raise ScannerError(f"Allow-list entry {setup_name}[{index}] must be an object")
    unknown_keys = sorted(set(raw_entry.keys()) - ALLOWED_ALLOWLIST_KEYS)
    if unknown_keys:
        raise ScannerError(
            f"Allow-list entry {setup_name}[{index}] has unknown field(s): {', '.join(unknown_keys)}"
        )

    rule = raw_entry.get("rule")
    if not isinstance(rule, str) or rule not in KNOWN_RULES:
        raise ScannerError(f"Unknown rule in allow-list {setup_name}[{index}]: {rule!r}")
    rel_path = _validate_allowlist_path(raw_entry.get("path"), setup_name, index)

    reason = raw_entry.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise ScannerError(f"Allow-list entry {setup_name}[{index}] requires non-empty 'reason'")

    snippet: str | None = None
    if "snippet" in raw_entry and raw_entry["snippet"] is not None:
        if not isinstance(raw_entry["snippet"], str) or not raw_entry["snippet"].strip():
            raise ScannerError(f"Allow-list entry {setup_name}[{index}] has invalid 'snippet'")
        snippet = raw_entry["snippet"].strip()

    sha256: str | None = None
    if "sha256" in raw_entry and raw_entry["sha256"] is not None:
        if not isinstance(raw_entry["sha256"], str) or not SHA256_HEX_RE.match(raw_entry["sha256"]):
            raise ScannerError(
                f"Allow-list entry {setup_name}[{index}] requires 64-hex 'sha256'"
            )
        sha256 = raw_entry["sha256"].lower()

    if snippet is None and sha256 is None:
        raise ScannerError(
            f"Allow-list entry {setup_name}[{index}] requires 'snippet' or 'sha256'"
        )
    return AllowListEntry(
        rule=rule,
        path=rel_path,
        reason=reason.strip(),
        snippet=snippet,
        sha256=sha256,
    )


def load_allowlist(allowlist_path: Path, setup_dir: Path) -> list[AllowListEntry]:
    """Load and validate *allowlist_path*, returning entries for *setup_dir.name*."""
    if not allowlist_path.is_file():
        raise ScannerError(f"Allow-list file not found: {allowlist_path}")
    try:
        data = json.loads(allowlist_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ScannerError(f"Could not read allow-list {allowlist_path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ScannerError(f"Malformed JSON in allow-list {allowlist_path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ScannerError("Allow-list root must be a JSON object keyed by setup name")

    target_name = setup_dir.name
    setups_parent = Path(os.path.abspath(allowlist_path)).parent
    parsed: dict[str, list[AllowListEntry]] = {}
    for setup_name, raw_entries in data.items():
        if not isinstance(setup_name, str) or not setup_name.strip():
            raise ScannerError(f"Invalid setup name key in allow-list: {setup_name!r}")
        if setup_name != target_name and not (setups_parent / setup_name).is_dir():
            raise ScannerError(f"Unknown setup name in allow-list: {setup_name}")
        if not isinstance(raw_entries, list):
            raise ScannerError(f"Allow-list value for '{setup_name}' must be a list")
        parsed[setup_name] = [
            _parse_allowlist_entry(entry, setup_name, idx)
            for idx, entry in enumerate(raw_entries)
        ]
    return parsed.get(target_name, [])


def apply_allowlist(
    findings: list[Finding],
    entries: list[AllowListEntry],
) -> tuple[list[Finding], list[tuple[Finding, str]], list[AllowListEntry]]:
    """Split findings into unsuppressed, suppressed, and stale allow-list entries."""
    matched_indices: set[int] = set()
    unsuppressed: list[Finding] = []
    suppressed: list[tuple[Finding, str]] = []

    for finding in findings:
        matched_reason: str | None = None
        for idx, entry in enumerate(entries):
            if entry.matches(finding):
                matched_indices.add(idx)
                if matched_reason is None:
                    matched_reason = entry.reason
        if matched_reason is not None:
            suppressed.append((finding, matched_reason))
        else:
            unsuppressed.append(finding)

    stale = [entry for idx, entry in enumerate(entries) if idx not in matched_indices]
    return unsuppressed, suppressed, stale


def _resolve_allowlist_path(abs_setup_dir: Path, allowlist_path: Path | None) -> Path | None:
    """Return the explicit allow-list, or the sibling default file if present."""
    if allowlist_path is not None:
        return allowlist_path
    default_path = abs_setup_dir.parent / DEFAULT_ALLOWLIST_FILENAME
    if default_path.exists() or default_path.is_symlink():
        return default_path
    return None


def scan_setup(setup_dir: Path, allowlist_path: Path | None = None) -> ScanReport:
    """Scan *setup_dir* read-only and optionally apply an explicit or default allow-list."""
    abs_setup_dir = Path(os.path.abspath(setup_dir))
    if not abs_setup_dir.exists():
        raise ScannerError(f"Setup directory does not exist: {setup_dir}")
    if not abs_setup_dir.is_dir():
        raise ScannerError(f"Setup path is not a directory: {setup_dir}")
    effective_allowlist = _resolve_allowlist_path(abs_setup_dir, allowlist_path)
    entries = load_allowlist(effective_allowlist, abs_setup_dir) if effective_allowlist is not None else []
    raw_findings = _walk_setup(abs_setup_dir)
    attention = [f for f in raw_findings if f.severity == ATTENTION]
    unsuppressed, suppressed, stale = apply_allowlist(
        [f for f in raw_findings if f.severity != ATTENTION], entries
    )
    return ScanReport(
        setup=abs_setup_dir.name,
        findings=unsuppressed,
        suppressed=suppressed,
        stale_allowlist=stale,
        attention=attention,
    )


def format_text_report(report: ScanReport) -> str:
    """Render *report* in the human-readable line format."""
    lines: list[str] = []
    for finding in report.findings:
        location = f"{finding.path}:{finding.line}" if finding.line is not None else finding.path
        lines.append(f"[{finding.severity.upper()}] {finding.rule} {location}: {finding.message}")
    for finding, reason in report.suppressed:
        location = f"{finding.path}:{finding.line}" if finding.line is not None else finding.path
        lines.append(f"[WAIVED] {finding.rule} {location}: {reason}")
    for entry in report.stale_allowlist:
        lines.append(f"[STALE] {entry.rule} {entry.path}: No matching finding ({entry.reason})")
    for finding in report.attention:
        location = f"{finding.path}:{finding.line}" if finding.line is not None else finding.path
        lines.append(f"[ATTENTION] {finding.rule} {location}: {finding.message}")
    lines.append(
        f"Summary: {len(report.findings)} finding(s), "
        f"{len(report.suppressed)} waived, "
        f"{len(report.stale_allowlist)} stale allow-list entry/entries, "
        f"{len(report.attention)} attention."
    )
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Static security scanner for pi-harness-eval setup directories."
    )
    parser.add_argument("setup_dir", type=Path, help="Path to the setup directory to scan.")
    parser.add_argument(
        "--allow-list",
        "--allowlist",
        dest="allow_list",
        type=Path,
        default=None,
        help="Optional JSON allow-list file keyed by setup name (--allowlist is a legacy alias).",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit the scan report as JSON.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    try:
        report = scan_setup(args.setup_dir, args.allow_list)
    except ScannerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.json_output:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(format_text_report(report))
    return report.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
