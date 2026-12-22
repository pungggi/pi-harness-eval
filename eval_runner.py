#!/usr/bin/env python3
"""Standard-library evaluation runner for pi-harness-eval."""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
import difflib
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Iterable, Mapping, Optional, Sequence
from urllib.parse import urlsplit
import uuid

DEFAULT_BASE_URL = "https://api.cheapestinference.com/v1"
DEFAULT_MODEL = "deepseek-v4.1-flash"
DEFAULT_PASSES = 3
DEFAULT_TIMEOUT = 600
DEFAULT_GRADE_TIMEOUT = 120
DEFAULT_REPORT_TIMEOUT = 60
DEFAULT_MAX_TOKENS = 0
DEFAULT_PIDS_LIMIT = 256
PROXY_PIDS_LIMIT = 64
PROXY_USER = "1000:1000"
DEFAULT_HOOK_TIMEOUT = 300
DUMMY_API_KEY = "eval-proxy-dummy"
PROXY_ALIAS = "eval-proxy"
PROXY_PORT = 8080
PROXY_READY_TIMEOUT_SEC = 10.0
PROXY_READY_POLL_INTERVAL_SEC = 0.1
PROXY_DNS_TIMEOUT_SEC = 15
NETWORK_RM_RETRIES = 5
NETWORK_RM_BACKOFF_SEC = 0.2
TMPFS_TMP_SPEC = "/tmp:rw,nosuid,nodev,size=128m"
STREAM_POLL_INTERVAL_SEC = 0.05
DEFAULT_SETUPS_DIR = Path("setups")
DEFAULT_TASKS_DIR = Path("tasks")
DEFAULT_RESULTS_PATH = Path("results.csv")
DEFAULT_IMAGE = "pi-eval-runner"
DEFAULT_LOGS_DIR = Path("logs")
TASK_AGENT_SETTINGS_FILENAME = "agent-settings.json"
TASK_REQUIREMENTS_FILENAME = "requirements.json"
KNOWN_TASK_REQUIREMENT_KEYS = frozenset({"min_compactions"})
EVAL_MODEL_TOKEN = "{{EVAL_MODEL}}"
EVAL_MODEL_PLACEHOLDER = f"eval/{EVAL_MODEL_TOKEN}"

THINKING_LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
THINKING_MODES = ("enabled", "disabled")

CSV_COLUMNS = [
    "setup",
    "task",
    "pass_num",
    "passed",
    "duration_sec",
    "input_tokens",
    "output_tokens",
    "status",
    "cache_read_tokens",
    "cache_write_tokens",
    "first_prompt_tokens",
    "cost_input_usd",
    "cost_output_usd",
    "model",
    "pi_version",
    "compactions",
    "lines_added",
    "lines_deleted",
    "files_changed",
    "tests_touched",
    "correct_at_timeout",
    "tokens_estimated",
]
CSV_COLUMNS_21 = CSV_COLUMNS[:21]
CSV_COLUMNS_20 = CSV_COLUMNS[:20]
CSV_COLUMNS_16 = CSV_COLUMNS[:16]
CSV_COLUMNS_15 = CSV_COLUMNS[:15]
CSV_COLUMNS_13 = CSV_COLUMNS[:13]
CSV_COLUMNS_11 = CSV_COLUMNS[:11]
LEGACY_CSV_COLUMNS = CSV_COLUMNS[:8]
DIFF_IGNORED_DIRS = frozenset({"__pycache__", ".pytest_cache", ".git"})
DIFF_MAX_FILE_BYTES = 4 * 1024 * 1024
DIFF_COMPARE_CHUNK_BYTES = 64 * 1024

COMPLETED_STATUSES = frozenset({"passed", "failed", "timeout", "budget", "invalid"})
VALID_STATUSES = frozenset({"passed", "failed", "timeout", "budget", "invalid", "error"})
CONTENT_FILTER_DETAIL = "provider content filter"
CONTEXT_LENGTH_DETAIL = "context_length"
# Lower-case fragments of provider messages that report an over-long prompt.
CONTEXT_LENGTH_MARKERS = (
    "context length",
    "context_length",
    "context window",
    "maximum context",
    "too many tokens",
    "prompt is too long",
    "input is too long",
)
WILSON_Z_95 = 1.959964


class ConfigError(Exception):
    """Raised when CLI arguments, configuration, or environment are invalid."""


@dataclass(frozen=True)
class RunSpec:
    """Single planned evaluation run."""

    setup: str
    task: str
    pass_num: int


@dataclass(frozen=True)
class PricingConfig:
    """Optional token pricing in USD per 1 million tokens."""

    input_per_million: float
    output_per_million: float
    cache_read_per_million: float
    cache_write_per_million: float


@dataclass(frozen=True)
class ResultRow:
    """One recorded evaluation result row."""

    setup: str
    task: str
    pass_num: int
    passed: bool
    duration_sec: float
    input_tokens: int
    output_tokens: int
    status: str
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    first_prompt_tokens: int = 0
    cost_input_usd: Optional[float] = None
    cost_output_usd: Optional[float] = None
    model: str = ""
    pi_version: str = ""
    compactions: int = 0
    lines_added: Optional[int] = None
    lines_deleted: Optional[int] = None
    files_changed: Optional[int] = None
    tests_touched: Optional[bool] = None
    correct_at_timeout: Optional[bool] = None
    tokens_estimated: bool = False
    error_detail: str = ""


@dataclass(frozen=True)
class DiffMetrics:
    """Line and file diff statistics between pristine repo and final workspace."""

    lines_added: int
    lines_deleted: int
    files_changed: int
    tests_touched: bool


@dataclass(frozen=True)
class UsageSummary:
    """Aggregated token usage and termination state parsed from pi JSONL."""

    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    first_prompt_tokens: int
    final_stop_reason: Optional[str]
    saw_agent_settled: bool
    agent_settled_aborted: bool
    auto_retry_failed: bool
    compactions: int = 0
    estimated_partial_output_tokens: int = 0
    final_raw_stop_reason: Optional[str] = None
    final_error_message: Optional[str] = None


@dataclass(frozen=True)
class SetupStats:
    """Aggregated metrics for one setup in the summary table."""

    setup: str
    completed_runs: int
    passed_runs: int
    timeout_runs: int
    total_duration: float
    total_tokens: int
    total_cost_usd: float = 0.0
    has_missing_cost: bool = False

    @property
    def pass_rate(self) -> Optional[float]:
        if self.completed_runs == 0:
            return None
        return (self.passed_runs / self.completed_runs) * 100.0

    @property
    def avg_time(self) -> Optional[float]:
        if self.completed_runs == 0:
            return None
        return self.total_duration / self.completed_runs

    @property
    def avg_tokens(self) -> Optional[float]:
        if self.completed_runs == 0:
            return None
        return self.total_tokens / self.completed_runs

    @property
    def cost_per_solve(self) -> Optional[float]:
        if (
            self.completed_runs == 0
            or self.passed_runs == 0
            or self.has_missing_cost
        ):
            return None
        return self.total_cost_usd / self.passed_runs


def parse_optional_price(name: str, raw: Optional[str]) -> Optional[float]:
    """Parse an optional non-negative finite USD-per-1M-tokens env var."""
    if raw is None or raw.strip() == "":
        return None
    stripped = raw.strip()
    try:
        value = float(stripped)
    except ValueError as exc:
        raise ConfigError(
            f"{name} must be a non-negative finite number, got {raw!r}"
        ) from exc
    if not math.isfinite(value) or value < 0.0:
        raise ConfigError(
            f"{name} must be a non-negative finite number, got {raw!r}"
        )
    return value


def load_pricing_from_env(
    environ: Optional[Mapping[str, str]] = None,
) -> Optional[PricingConfig]:
    """Load optional EVAL_PRICE_* config; return None unless input and output are set."""
    env = os.environ if environ is None else environ
    p_input = parse_optional_price("EVAL_PRICE_INPUT", env.get("EVAL_PRICE_INPUT"))
    p_output = parse_optional_price("EVAL_PRICE_OUTPUT", env.get("EVAL_PRICE_OUTPUT"))
    p_cache_read = parse_optional_price(
        "EVAL_PRICE_CACHE_READ", env.get("EVAL_PRICE_CACHE_READ")
    )
    p_cache_write = parse_optional_price(
        "EVAL_PRICE_CACHE_WRITE", env.get("EVAL_PRICE_CACHE_WRITE")
    )

    if p_input is None or p_output is None:
        return None

    return PricingConfig(
        input_per_million=p_input,
        output_per_million=p_output,
        cache_read_per_million=p_input if p_cache_read is None else p_cache_read,
        cache_write_per_million=p_input if p_cache_write is None else p_cache_write,
    )


def compute_run_costs(
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int,
    cache_write_tokens: int,
    pricing: Optional[PricingConfig],
) -> tuple[Optional[float], Optional[float]]:
    """Compute (cost_input_usd, cost_output_usd) from runner token counts."""
    if pricing is None:
        return None, None
    cost_input = (
        input_tokens * pricing.input_per_million
        + cache_read_tokens * pricing.cache_read_per_million
        + cache_write_tokens * pricing.cache_write_per_million
    ) / 1_000_000.0
    cost_output = (output_tokens * pricing.output_per_million) / 1_000_000.0
    return cost_input, cost_output


def scrub_secret(text: str, secret: Optional[str]) -> str:
    """Replace any non-empty secret value in text with [REDACTED]."""
    if secret:
        return text.replace(secret, "[REDACTED]")
    return text


@dataclass(frozen=True)
class UpstreamUrl:
    """Validated upstream endpoint URL and derived in-network proxy URL."""

    raw: str
    scheme: str
    hostname: str
    port: Optional[int]
    base_path: str
    proxy_base_url: str


def is_ip_address(host: str) -> bool:
    """Return True when host is a literal IPv4 or IPv6 address."""
    candidate = host.strip()
    if candidate.startswith("[") and candidate.endswith("]"):
        candidate = candidate[1:-1]
    try:
        ipaddress.ip_address(candidate)
        return True
    except ValueError:
        return False


def parse_upstream_url(raw: str) -> UpstreamUrl:
    """Validate EVAL_BASE_URL and derive the normalized proxy base URL."""
    text = raw.strip()
    if not text:
        raise ConfigError("EVAL_BASE_URL must not be empty")
    if (
        "?" in text
        or "#" in text
        or "\\" in text
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in text)
    ):
        raise ConfigError(
            "EVAL_BASE_URL must not contain query strings, fragments, backslashes, or control characters"
        )
    parsed = urlsplit(text)
    if parsed.scheme not in ("http", "https"):
        raise ConfigError(f"EVAL_BASE_URL must use http or https, got {parsed.scheme!r}")
    if (
        not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or "@" in parsed.netloc
        or parsed.query
        or parsed.fragment
    ):
        raise ConfigError(
            "EVAL_BASE_URL must include a hostname and must not contain userinfo, query, or fragment"
        )
    try:
        port = parsed.port
    except ValueError as exc:
        raise ConfigError(f"EVAL_BASE_URL has an invalid port: {exc}") from exc

    base_path = parsed.path.rstrip("/")
    if base_path == "/":
        base_path = ""
    if ".." in base_path or "\\" in base_path or "%2e" in base_path.lower():
        raise ConfigError("EVAL_BASE_URL path must not contain traversal sequences")

    return UpstreamUrl(
        raw=text,
        scheme=parsed.scheme,
        hostname=parsed.hostname,
        port=port,
        base_path=base_path,
        proxy_base_url=f"http://{PROXY_ALIAS}:{PROXY_PORT}{base_path}",
    )


def validate_pids_limit(value: int) -> int:
    """Validate --pids-limit (0 disables the limit)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ConfigError("--pids-limit must be 0 or greater")
    return value


def validate_memory_limit(value: Optional[str]) -> Optional[str]:
    """Validate optional --memory limit string."""
    if value is None:
        return None
    stripped = value.strip()
    if not stripped or any(ch.isspace() for ch in stripped):
        raise ConfigError("--memory must be a non-empty Docker memory value without spaces")
    return stripped


def validate_cpus_limit(value: Optional[str]) -> Optional[str]:
    """Validate optional --cpus limit as a positive finite float string."""
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        raise ConfigError("--cpus must be a positive finite number")
    try:
        parsed = float(stripped)
    except ValueError as exc:
        raise ConfigError(f"--cpus must be a positive finite number, got {value!r}") from exc
    if not math.isfinite(parsed) or parsed <= 0.0:
        raise ConfigError(f"--cpus must be a positive finite number, got {value!r}")
    return stripped


def validate_hook_timeout(value: int) -> int:
    """Validate --hook-timeout (0 disables the timeout)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ConfigError("--hook-timeout must be 0 or greater")
    return value


def parse_optional_idle_timeout_sec(raw: Optional[str]) -> Optional[str]:
    """Validate optional EVAL_PROXY_IDLE_TIMEOUT_SEC env var."""
    if raw is None or raw.strip() == "":
        return None
    stripped = raw.strip()
    try:
        parsed = float(stripped)
    except ValueError as exc:
        raise ConfigError(
            f"EVAL_PROXY_IDLE_TIMEOUT_SEC must be a positive finite number, got {raw!r}"
        ) from exc
    if not math.isfinite(parsed) or parsed <= 0.0:
        raise ConfigError(
            f"EVAL_PROXY_IDLE_TIMEOUT_SEC must be a positive finite number, got {raw!r}"
        )
    return stripped


def make_agent_env(
    base_env: Optional[Mapping[str, str]] = None,
    dummy_key: str = DUMMY_API_KEY,
) -> dict[str, str]:
    """Return a copy of the environment with EVAL_API_KEY replaced by a dummy value."""
    env = dict(os.environ if base_env is None else base_env)
    env["EVAL_API_KEY"] = dummy_key
    return env


def _int_field(mapping: dict[str, Any], key: str) -> int:
    value = mapping.get(key, 0)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


def parse_filter_arg(raw: str) -> Optional[list[str]]:
    """Parse --setups / --tasks filter strings; return None for 'all'."""
    stripped = raw.strip()
    if not stripped:
        raise ConfigError("Filter value cannot be empty; pass 'all' or names.")
    if stripped.lower() == "all":
        return None
    items = [part.strip() for part in stripped.split(",") if part.strip()]
    if not items:
        raise ConfigError("Filter value contained no valid names.")
    return items


def discover_setups(
    setups_dir: Path, filter_names: Optional[list[str]] = None
) -> list[str]:
    """Discover setup directories, placing stock-pi first and sorting the rest."""
    if not setups_dir.is_dir():
        raise ConfigError(f"Setups directory not found: {setups_dir}")

    available = {
        entry.name
        for entry in setups_dir.iterdir()
        if entry.is_dir() and not entry.name.startswith(".")
    }
    if not available:
        raise ConfigError(f"No setup directories found in {setups_dir}")

    if filter_names is not None:
        missing = [name for name in filter_names if name not in available]
        if missing:
            raise ConfigError(
                f"Unknown setup(s) in {setups_dir}: {', '.join(missing)}"
            )
        selected = set(filter_names)
    else:
        selected = available

    ordered: list[str] = []
    if "stock-pi" in selected:
        ordered.append("stock-pi")
    ordered.extend(sorted(name for name in selected if name != "stock-pi"))
    return ordered


def discover_tasks(
    tasks_dir: Path, filter_names: Optional[list[str]] = None
) -> list[str]:
    """Discover task directories sorted alphabetically."""
    if not tasks_dir.is_dir():
        raise ConfigError(f"Tasks directory not found: {tasks_dir}")

    available = {
        entry.name
        for entry in tasks_dir.iterdir()
        if entry.is_dir() and not entry.name.startswith(".")
    }
    if not available:
        raise ConfigError(f"No task directories found in {tasks_dir}")

    if filter_names is not None:
        missing = [name for name in filter_names if name not in available]
        if missing:
            raise ConfigError(
                f"Unknown task(s) in {tasks_dir}: {', '.join(missing)}"
            )
        selected = set(filter_names)
    else:
        selected = available

    return sorted(selected)


def validate_setup(setup_dir: Path) -> None:
    """Validate optional setup configuration files such as models.json."""
    models_path = setup_dir / "models.json"
    if models_path.exists():
        _load_json_dict(models_path, f"setup models.json ({models_path})")


def validate_task(task_dir: Path) -> str:
    """Validate task directory layout and return prompt text."""
    prompt_path = task_dir / "prompt.txt"
    if not prompt_path.is_file():
        raise ConfigError(f"Missing prompt.txt in task {task_dir}")
    try:
        prompt_bytes = prompt_path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"Cannot read {prompt_path}: {exc}") from exc

    if prompt_bytes.startswith(b"\xef\xbb\xbf"):
        raise ConfigError(f"UTF-8 BOM is not allowed in {prompt_path}")
    if b"\r" in prompt_bytes:
        raise ConfigError(f"CRLF line endings are not allowed in {prompt_path}")
    try:
        prompt_text = prompt_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigError(f"Invalid UTF-8 in {prompt_path}: {exc}") from exc

    if not prompt_text.strip():
        raise ConfigError(f"Empty prompt in {prompt_path}")
    if prompt_text.startswith("@"):
        raise ConfigError(
            f"prompt.txt must not start with '@' (pi treats it as a file path): {prompt_path}"
        )

    repo_dir = task_dir / "repo"
    if not repo_dir.is_dir():
        raise ConfigError(f"Missing repo/ directory in task {task_dir}")

    tests_dir = task_dir / "tests"
    if not tests_dir.is_dir():
        raise ConfigError(f"Missing tests/ directory in task {task_dir}")

    hidden_script = task_dir / "test_hidden.sh"
    if not hidden_script.is_file():
        raise ConfigError(f"Missing test_hidden.sh in task {task_dir}")
    try:
        script_bytes = hidden_script.read_bytes()
    except OSError as exc:
        raise ConfigError(f"Cannot read {hidden_script}: {exc}") from exc
    if b"\r" in script_bytes:
        raise ConfigError(f"CRLF line endings are not allowed in {hidden_script}")

    load_task_agent_settings(task_dir)
    load_task_requirements(task_dir)

    return prompt_text


def _load_plain_json_object(path: Path, label: str) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"Invalid {label}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"Invalid {label}: top-level JSON value must be an object")
    return data


def _validate_placeholder_usage(value: Any, label: str, path: str = "$") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ConfigError(f"Invalid {label}: key at {path} must be a string")
            if EVAL_MODEL_TOKEN in key and key != EVAL_MODEL_PLACEHOLDER:
                raise ConfigError(
                    f"Invalid {label}: key {key!r} at {path} must not contain "
                    f"{EVAL_MODEL_TOKEN} unless it is {EVAL_MODEL_PLACEHOLDER!r}"
                )
            _validate_placeholder_usage(item, label, f"{path}.{key}")
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            _validate_placeholder_usage(item, label, f"{path}[{idx}]")
    elif isinstance(value, str):
        if EVAL_MODEL_TOKEN in value:
            raise ConfigError(
                f"Invalid {label}: value at {path} must not contain {EVAL_MODEL_TOKEN}"
            )


def _replace_model_key_placeholder(value: Any, model_id: str) -> Any:
    if isinstance(value, dict):
        target_key = f"eval/{model_id}"
        return {
            (target_key if key == EVAL_MODEL_PLACEHOLDER else key): _replace_model_key_placeholder(
                item, model_id
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_replace_model_key_placeholder(item, model_id) for item in value]
    return value


def deep_merge_dicts(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Deep-merge override over base without mutating inputs; lists are replaced."""
    merged: dict[str, Any] = dict(base)
    for key, value in override.items():
        existing = merged.get(key)
        if isinstance(existing, dict) and isinstance(value, dict):
            merged[key] = deep_merge_dicts(existing, value)
        else:
            merged[key] = value
    return merged


def load_task_agent_settings(
    task_dir: Path, model_id: Optional[str] = None
) -> Optional[dict[str, Any]]:
    """Load optional tasks/<task>/agent-settings.json and optionally resolve model key."""
    settings_path = task_dir / TASK_AGENT_SETTINGS_FILENAME
    if not settings_path.exists():
        return None
    label = f"task {TASK_AGENT_SETTINGS_FILENAME} ({settings_path})"
    data = _load_plain_json_object(settings_path, label)
    _validate_placeholder_usage(data, label)
    if model_id is not None:
        return _replace_model_key_placeholder(data, model_id)
    return data


def load_task_requirements(task_dir: Path) -> int:
    """Load optional tasks/<task>/requirements.json and return min_compactions."""
    req_path = task_dir / TASK_REQUIREMENTS_FILENAME
    if not req_path.exists():
        return 0
    label = f"task {TASK_REQUIREMENTS_FILENAME} ({req_path})"
    data = _load_plain_json_object(req_path, label)
    unknown = sorted(set(data.keys()) - KNOWN_TASK_REQUIREMENT_KEYS)
    if unknown:
        raise ConfigError(
            f"Invalid {label}: unknown key(s): {', '.join(unknown)}"
        )
    if "min_compactions" not in data:
        return 0
    min_compactions = data["min_compactions"]
    if isinstance(min_compactions, bool) or not isinstance(min_compactions, int):
        raise ConfigError(
            f"Invalid {label}: 'min_compactions' must be a non-negative integer"
        )
    if min_compactions < 0:
        raise ConfigError(
            f"Invalid {label}: 'min_compactions' must be a non-negative integer"
        )
    return min_compactions


def merge_task_settings_into_agent_dir(
    setup_dir: Path,
    agent_dir: Path,
    task_settings: Optional[dict[str, Any]],
) -> None:
    """Write merged settings.json into agent_dir when task_settings is provided."""
    if task_settings is None:
        return
    agent_settings_path = agent_dir / "settings.json"
    setup_settings_path = setup_dir / "settings.json"
    if agent_settings_path.is_file():
        base_settings = _load_plain_json_object(
            agent_settings_path, f"agent settings.json ({agent_settings_path})"
        )
    elif setup_settings_path.is_file():
        base_settings = _load_plain_json_object(
            setup_settings_path, f"setup settings.json ({setup_settings_path})"
        )
    else:
        base_settings = {}
    merged = deep_merge_dicts(base_settings, task_settings)
    agent_settings_path.write_text(
        json.dumps(merged, indent=2) + "\n", encoding="utf-8"
    )


def _load_json_dict(path: Path, label: str) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"Invalid {label}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"Invalid {label}: top-level JSON value must be an object")
    providers = data.get("providers")
    if providers is not None and not isinstance(providers, dict):
        raise ConfigError(f"Invalid {label}: 'providers' must be a JSON object")
    return data


def _substitute_placeholders(value: Any, replacements: dict[str, str]) -> Any:
    if isinstance(value, str):
        out = value
        for token, replacement in replacements.items():
            out = out.replace(token, replacement)
        return out
    if isinstance(value, list):
        return [_substitute_placeholders(item, replacements) for item in value]
    if isinstance(value, dict):
        return {
            key: _substitute_placeholders(item, replacements)
            for key, item in value.items()
        }
    return value


def _apply_thinking_mode(
    eval_doc: dict[str, Any],
    model_id: str,
    thinking_mode: Optional[str],
) -> None:
    """Set samplingParams.thinking on the generated eval model entry when requested."""
    if thinking_mode is None:
        return
    if thinking_mode not in THINKING_MODES:
        raise ConfigError(
            f"--thinking-mode must be one of {', '.join(THINKING_MODES)}, got {thinking_mode!r}"
        )
    missing = (
        f"--thinking-mode needs an eval model entry with id {model_id!r} "
        "in the eval provider of the models document"
    )
    providers = eval_doc.get("providers")
    if not isinstance(providers, dict):
        raise ConfigError(missing)
    eval_provider = providers.get("eval")
    if not isinstance(eval_provider, dict):
        raise ConfigError(missing)
    models = eval_provider.get("models")
    if not isinstance(models, list):
        raise ConfigError(missing)
    matched = False
    for entry in models:
        if isinstance(entry, dict) and entry.get("id") == model_id:
            matched = True
            existing = entry.get("samplingParams")
            if existing is None:
                merged_params: dict[str, Any] = {}
            elif isinstance(existing, dict):
                merged_params = dict(existing)
            else:
                raise ConfigError(
                    f"Invalid 'samplingParams' for eval/{model_id}: must be a JSON object"
                )
            merged_params["thinking"] = {"type": thinking_mode}
            entry["samplingParams"] = merged_params
    if not matched:
        raise ConfigError(missing)


def build_eval_models_doc(
    base_url: str,
    model_id: str,
    thinking_mode: Optional[str] = None,
) -> dict[str, Any]:
    """Build the default eval provider models.json document."""
    doc: dict[str, Any] = {
        "providers": {
            "eval": {
                "baseUrl": base_url,
                "api": "openai-completions",
                "apiKey": "$EVAL_API_KEY",
                "compat": {
                    "maxTokensField": "max_tokens",
                    "supportsReasoningEffort": True,
                    "thinkingFormat": "openai",
                },
                "models": [
                    {
                        "id": model_id,
                        "name": model_id,
                        "reasoning": True,
                        "thinkingLevelMap": {
                            "off": None,
                            "minimal": "low",
                            "low": "low",
                            "medium": "medium",
                            "high": "high",
                            "xhigh": "high",
                            "max": "high",
                        },
                        "input": ["text", "image"],
                        "cost": {
                            "input": 0,
                            "output": 0,
                            "cacheRead": 0,
                            "cacheWrite": 0,
                        },
                        "contextWindow": 1000000,
                        "maxTokens": 65536,
                    }
                ],
            }
        }
    }
    _apply_thinking_mode(doc, model_id, thinking_mode)
    return doc


def load_models_template(
    template_path: Path,
    base_url: str,
    model_id: str,
    thinking_mode: Optional[str] = None,
) -> dict[str, Any]:
    """Load and validate a --models-template file with placeholder substitution."""
    if not template_path.is_file():
        raise ConfigError(f"Models template not found: {template_path}")
    raw_doc = _load_json_dict(template_path, f"models template ({template_path})")
    replacements = {
        "{{EVAL_BASE_URL}}": base_url,
        "{{EVAL_MODEL}}": model_id,
        "{{EVAL_API_KEY}}": "$EVAL_API_KEY",
    }
    rendered = _substitute_placeholders(raw_doc, replacements)
    providers = rendered.get("providers")
    if not isinstance(providers, dict) or not isinstance(providers.get("eval"), dict):
        raise ConfigError(
            f"Models template {template_path} must define a 'providers.eval' object"
        )
    _apply_thinking_mode(rendered, model_id, thinking_mode)
    return rendered


def generate_models_json(
    base_url: str,
    model_id: str,
    setup_models_path: Optional[Path] = None,
    template_path: Optional[Path] = None,
    thinking_mode: Optional[str] = None,
    setup_name: Optional[str] = None,
) -> dict[str, Any]:
    """Generate final models.json content where the eval provider always wins.

    With ``setup_name`` the eval provider sends an ``X-Eval-Setup`` header, so the
    proxy can label its log lines per setup. The proxy strips the header upstream.
    """
    if template_path is not None:
        eval_doc = load_models_template(template_path, base_url, model_id, thinking_mode)
    else:
        eval_doc = build_eval_models_doc(base_url, model_id)
    _apply_thinking_mode(eval_doc, model_id, thinking_mode)

    merged: dict[str, Any] = {}
    merged_providers: dict[str, Any] = {}

    if setup_models_path is not None and setup_models_path.exists():
        setup_doc = _load_json_dict(
            setup_models_path, f"setup models.json ({setup_models_path})"
        )
        for key, value in setup_doc.items():
            if key != "providers":
                merged[key] = value
        setup_providers = setup_doc.get("providers")
        if isinstance(setup_providers, dict):
            for provider_name, provider_cfg in setup_providers.items():
                if provider_name != "eval":
                    merged_providers[provider_name] = provider_cfg

    for key, value in eval_doc.items():
        if key != "providers":
            merged[key] = value

    for provider_name, provider_cfg in eval_doc["providers"].items():
        merged_providers[provider_name] = provider_cfg

    if setup_name:
        eval_headers = merged_providers["eval"].get("headers")
        if not isinstance(eval_headers, dict):
            eval_headers = {}
        eval_headers["X-Eval-Setup"] = setup_name
        merged_providers["eval"]["headers"] = eval_headers

    merged["providers"] = merged_providers
    return merged


# pi's startup thinking level when the runner passes no --thinking.
DEFAULT_THINKING_LEVEL = "medium"
PINNED_REQUEST_FIELDS = (
    "model",
    "reasoning_effort",
    "thinking",
    "temperature",
    "top_p",
    "max_tokens",
)
# The two names pi knows for the output limit of a chat completion.
ALLOWED_MAX_TOKENS_FIELDS = ("max_tokens", "max_completion_tokens")


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def build_request_pin(
    models_doc: dict[str, Any],
    model_id: str,
    *,
    thinking: Optional[str] = None,
) -> dict[str, Any]:
    """Values the proxy enforces on every chat completion of the eval model.

    They are what pi sends for the eval model entry when no setup interferes, so a
    pinned request equals the stock request. ``None`` means the field must be absent.
    """
    provider = models_doc.get("providers", {}).get("eval")
    if not isinstance(provider, dict):
        raise ConfigError("models document has no eval provider")
    api = provider.get("api", "openai-completions")
    if api != "openai-completions":
        raise ConfigError(
            "request pinning supports only api 'openai-completions' for the eval "
            f"provider, got {api!r}"
        )
    entries = [
        entry
        for entry in provider.get("models", [])
        if isinstance(entry, dict) and entry.get("id") == model_id
    ]
    if not entries:
        raise ConfigError(f"no model entry with id {model_id!r} in the eval provider")
    entry = entries[0]

    compat: dict[str, Any] = {}
    for source in (provider.get("compat"), entry.get("compat")):
        if isinstance(source, dict):
            compat.update(source)

    # pi merges the model's samplingParams, then the override of the effective level.
    level = thinking or DEFAULT_THINKING_LEVEL
    sampling: dict[str, Any] = {}
    if isinstance(entry.get("samplingParams"), dict):
        sampling.update(entry["samplingParams"])
    by_level = entry.get("samplingParamsByThinkingLevel")
    if isinstance(by_level, dict) and isinstance(by_level.get(level), dict):
        sampling.update(by_level[level])

    reasoning_effort: Optional[str] = None
    if entry.get("reasoning") and compat.get("supportsReasoningEffort"):
        level_map = entry.get("thinkingLevelMap")
        level_map = level_map if isinstance(level_map, dict) else {}
        if level_map and level not in level_map:
            raise ConfigError(
                f"--thinking {level} is not in the thinkingLevelMap of eval/{model_id}; "
                "the proxy cannot pin reasoning_effort"
            )
        if level == "off":
            off_value = level_map.get("off") if level_map else None
            reasoning_effort = off_value if isinstance(off_value, str) else None
        else:
            mapped = level_map.get(level) if level_map else None
            # pi falls back to the level name when the map has no string for it.
            reasoning_effort = mapped if isinstance(mapped, str) and mapped else level

    max_tokens_field = compat.get("maxTokensField") or "max_completion_tokens"
    if max_tokens_field not in ALLOWED_MAX_TOKENS_FIELDS:
        raise ConfigError(
            "compat.maxTokensField of eval/" + model_id + " must be one of "
            + ", ".join(ALLOWED_MAX_TOKENS_FIELDS) + f"; got {max_tokens_field!r}"
        )
    max_tokens = sampling.get(max_tokens_field, entry.get("maxTokens"))
    temperature = sampling.get("temperature")
    top_p = sampling.get("top_p")
    thinking_value = sampling.get("thinking")
    return {
        "model": model_id,
        "reasoning_effort": reasoning_effort,
        "thinking": thinking_value if isinstance(thinking_value, dict) else None,
        "temperature": temperature if _is_number(temperature) else None,
        "top_p": top_p if _is_number(top_p) else None,
        "max_tokens": (
            max_tokens if _is_number(max_tokens) and int(max_tokens) == max_tokens else None
        ),
        "max_tokens_field": max_tokens_field,
    }


def build_plan(setups: list[str], tasks: list[str], passes: int) -> list[RunSpec]:
    """Build the ordered list of runs: setups -> tasks -> 1..passes."""
    plan: list[RunSpec] = []
    for setup in setups:
        for task in tasks:
            for pass_num in range(1, passes + 1):
                plan.append(RunSpec(setup=setup, task=task, pass_num=pass_num))
    return plan


def _collect_workspace_entries(root: Path) -> dict[str, tuple[str, Any]]:
    """Collect relative POSIX paths to ('symlink', target) or ('file', Path)."""
    entries: dict[str, tuple[str, Any]] = {}
    if not root.is_dir():
        return entries

    def _walk(current: Path, rel_prefix: str) -> None:
        with os.scandir(current) as it:
            for item in sorted(it, key=lambda e: e.name):
                name = item.name
                rel_path = f"{rel_prefix}/{name}" if rel_prefix else name
                if item.is_symlink():
                    entries[rel_path] = ("symlink", os.readlink(item.path))
                elif item.is_dir(follow_symlinks=False):
                    if name in DIFF_IGNORED_DIRS:
                        continue
                    _walk(Path(item.path), rel_path)
                else:
                    if name.endswith(".pyc"):
                        continue
                    st = item.stat(follow_symlinks=False)
                    if stat.S_ISREG(st.st_mode):
                        entries[rel_path] = ("file", Path(item.path))

    _walk(root, "")
    return entries


def _decode_text_lines(raw: bytes) -> Optional[list[str]]:
    if b"\x00" in raw:
        return None
    try:
        return raw.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return None


def _files_equal_chunked(path_a: Path, path_b: Path) -> bool:
    """Compare two regular files in fixed-size chunks without loading them wholly."""
    with path_a.open("rb") as fh_a, path_b.open("rb") as fh_b:
        while True:
            chunk_a = fh_a.read(DIFF_COMPARE_CHUNK_BYTES)
            chunk_b = fh_b.read(DIFF_COMPARE_CHUNK_BYTES)
            if chunk_a != chunk_b:
                return False
            if not chunk_a:
                return True


def compute_diff_metrics(pristine_dir: Path, workspace_dir: Path) -> DiffMetrics:
    """Compute stdlib-only diff metrics without invoking git or following symlinks."""
    old_entries = _collect_workspace_entries(pristine_dir)
    new_entries = _collect_workspace_entries(workspace_dir)

    lines_added = 0
    lines_deleted = 0
    files_changed = 0
    tests_touched = False

    for rel_path in sorted(set(old_entries) | set(new_entries)):
        old_item = old_entries.get(rel_path)
        new_item = new_entries.get(rel_path)

        if old_item is not None and new_item is not None:
            old_kind, old_val = old_item
            new_kind, new_val = new_item
            if old_kind == "symlink" and new_kind == "symlink":
                if old_val == new_val:
                    continue
                files_changed += 1
            elif old_kind == "file" and new_kind == "file":
                old_size = old_val.stat().st_size
                new_size = new_val.stat().st_size
                if old_size > DIFF_MAX_FILE_BYTES or new_size > DIFF_MAX_FILE_BYTES:
                    if old_size == new_size and _files_equal_chunked(old_val, new_val):
                        continue
                    files_changed += 1
                else:
                    old_bytes = old_val.read_bytes()
                    new_bytes = new_val.read_bytes()
                    if old_bytes == new_bytes:
                        continue
                    files_changed += 1
                    old_lines = _decode_text_lines(old_bytes)
                    new_lines = _decode_text_lines(new_bytes)
                    if old_lines is not None and new_lines is not None:
                        matcher = difflib.SequenceMatcher(None, old_lines, new_lines)
                        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
                            if tag == "insert":
                                lines_added += j2 - j1
                            elif tag == "delete":
                                lines_deleted += i2 - i1
                            elif tag == "replace":
                                lines_added += j2 - j1
                                lines_deleted += i2 - i1
            else:
                files_changed += 1
        elif new_item is not None:
            files_changed += 1
            new_kind, new_val = new_item
            if new_kind == "file" and new_val.stat().st_size <= DIFF_MAX_FILE_BYTES:
                new_lines = _decode_text_lines(new_val.read_bytes())
                if new_lines is not None:
                    lines_added += len(new_lines)
        elif old_item is not None:
            files_changed += 1
            old_kind, old_val = old_item
            if old_kind == "file" and old_val.stat().st_size <= DIFF_MAX_FILE_BYTES:
                old_lines = _decode_text_lines(old_val.read_bytes())
                if old_lines is not None:
                    lines_deleted += len(old_lines)

        if rel_path.startswith("tests/"):
            tests_touched = True

    return DiffMetrics(
        lines_added=lines_added,
        lines_deleted=lines_deleted,
        files_changed=files_changed,
        tests_touched=tests_touched,
    )


def _parse_csv_row(fields: list[str]) -> ResultRow:
    if len(fields) not in (8, 11, 13, 15, 16, 20, 21, 22):
        raise ValueError(f"Unexpected column count {len(fields)}")

    setup = fields[0]
    task = fields[1]
    if not setup or not task:
        raise ValueError("Empty setup or task")
    pass_num = int(fields[2])
    if pass_num < 1:
        raise ValueError("pass_num must be >= 1")

    passed_raw = fields[3].strip().lower()
    if passed_raw not in ("true", "false"):
        raise ValueError(f"Invalid passed value: {fields[3]}")
    passed = passed_raw == "true"

    duration_sec = float(fields[4])
    input_tokens = int(fields[5])
    output_tokens = int(fields[6])
    status = fields[7].strip()
    if status not in VALID_STATUSES:
        raise ValueError(f"Invalid status: {status}")

    if len(fields) >= 11:
        cache_read_tokens = int(fields[8])
        cache_write_tokens = int(fields[9])
        first_prompt_tokens = int(fields[10])
    else:
        cache_read_tokens = 0
        cache_write_tokens = 0
        first_prompt_tokens = 0

    cost_input_usd: Optional[float] = None
    cost_output_usd: Optional[float] = None
    if len(fields) >= 13:
        ci_raw = fields[11].strip()
        co_raw = fields[12].strip()
        if ci_raw == "" and co_raw == "":
            pass
        elif ci_raw == "" or co_raw == "":
            raise ValueError(
                "cost_input_usd and cost_output_usd must both be empty or both set"
            )
        else:
            cost_input_usd = float(ci_raw)
            cost_output_usd = float(co_raw)
            if (
                not math.isfinite(cost_input_usd)
                or cost_input_usd < 0.0
                or not math.isfinite(cost_output_usd)
                or cost_output_usd < 0.0
            ):
                raise ValueError("cost_input_usd and cost_output_usd must be non-negative finite numbers")

    model = fields[13] if len(fields) >= 15 else ""
    pi_version = fields[14] if len(fields) >= 15 else ""
    compactions = int(fields[15]) if len(fields) >= 16 else 0

    lines_added: Optional[int] = None
    lines_deleted: Optional[int] = None
    files_changed: Optional[int] = None
    tests_touched: Optional[bool] = None
    if len(fields) >= 20:
        diff_raw = [fields[16].strip(), fields[17].strip(), fields[18].strip(), fields[19].strip()]
        if all(part == "" for part in diff_raw):
            pass
        elif any(part == "" for part in diff_raw):
            raise ValueError(
                "lines_added, lines_deleted, files_changed, and tests_touched must all be empty or all set"
            )
        else:
            lines_added = int(diff_raw[0])
            lines_deleted = int(diff_raw[1])
            files_changed = int(diff_raw[2])
            if lines_added < 0 or lines_deleted < 0 or files_changed < 0:
                raise ValueError("diff counts must be non-negative integers")
            tt_raw = diff_raw[3].lower()
            if tt_raw not in ("true", "false"):
                raise ValueError(f"Invalid tests_touched value: {diff_raw[3]}")
            tests_touched = tt_raw == "true"

    correct_at_timeout: Optional[bool] = None
    if len(fields) >= 21:
        cat_raw = fields[20].strip().lower()
        if cat_raw == "":
            correct_at_timeout = None
        elif cat_raw in ("true", "false"):
            correct_at_timeout = cat_raw == "true"
        else:
            raise ValueError(f"Invalid correct_at_timeout value: {fields[20]}")

    tokens_estimated = False
    if len(fields) == 22:
        te_raw = fields[21].strip().lower()
        if te_raw not in ("true", "false"):
            raise ValueError(f"Invalid tokens_estimated value: {fields[21]}")
        tokens_estimated = te_raw == "true"

    return ResultRow(
        setup=setup,
        task=task,
        pass_num=pass_num,
        passed=passed,
        duration_sec=duration_sec,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        status=status,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
        first_prompt_tokens=first_prompt_tokens,
        cost_input_usd=cost_input_usd,
        cost_output_usd=cost_output_usd,
        model=model,
        pi_version=pi_version,
        compactions=compactions,
        lines_added=lines_added,
        lines_deleted=lines_deleted,
        files_changed=files_changed,
        tests_touched=tests_touched,
        correct_at_timeout=correct_at_timeout,
        tokens_estimated=tokens_estimated,
    )


def load_results(
    results_path: Path,
) -> tuple[list[ResultRow], set[tuple[str, str, int]]]:
    """Load results CSV, tolerating legacy widths and a torn last line."""
    rows, completed_keys, _ = _read_results_with_status(results_path)
    return rows, completed_keys


def _read_results_with_status(
    results_path: Path,
) -> tuple[list[ResultRow], set[tuple[str, str, int]], bool]:
    if not results_path.exists():
        return [], set(), False
    raw_text = results_path.read_text(encoding="utf-8", errors="replace")
    if not raw_text.strip():
        return [], set(), False

    parsed_csv = [row for row in csv.reader(raw_text.splitlines()) if row]
    if not parsed_csv:
        return [], set(), False

    start_idx = 0
    first_row = parsed_csv[0]
    if first_row in (
        CSV_COLUMNS,
        CSV_COLUMNS_21,
        CSV_COLUMNS_20,
        CSV_COLUMNS_16,
        CSV_COLUMNS_15,
        CSV_COLUMNS_13,
        CSV_COLUMNS_11,
        LEGACY_CSV_COLUMNS,
    ):
        start_idx = 1
    elif first_row and first_row[0] == "setup" and first_row[1:3] == ["task", "pass_num"]:
        raise ConfigError(f"Unsupported CSV header in {results_path}: {first_row}")

    rows: list[ResultRow] = []
    had_torn_last_line = False
    for idx in range(start_idx, len(parsed_csv)):
        is_last = idx == len(parsed_csv) - 1
        fields = parsed_csv[idx]
        try:
            row = _parse_csv_row(fields)
        except ValueError as exc:
            if is_last:
                had_torn_last_line = True
                print(
                    f"Warning: ignoring torn last line in {results_path}: {exc}",
                    file=sys.stderr,
                )
                break
            raise ConfigError(
                f"Malformed CSV row {idx + 1} in {results_path}: {exc}"
            ) from exc
        rows.append(row)

    completed_keys = {
        (row.setup, row.task, row.pass_num)
        for row in rows
        if row.status in COMPLETED_STATUSES
    }
    return rows, completed_keys, had_torn_last_line


def _format_csv_row(row: ResultRow, secret: Optional[str] = None) -> list[str]:
    cost_in = "" if row.cost_input_usd is None else f"{row.cost_input_usd:.10f}"
    cost_out = "" if row.cost_output_usd is None else f"{row.cost_output_usd:.10f}"
    return [
        scrub_secret(row.setup, secret),
        scrub_secret(row.task, secret),
        str(row.pass_num),
        "true" if row.passed else "false",
        f"{row.duration_sec:.1f}",
        str(row.input_tokens),
        str(row.output_tokens),
        row.status,
        str(row.cache_read_tokens),
        str(row.cache_write_tokens),
        str(row.first_prompt_tokens),
        cost_in,
        cost_out,
        scrub_secret(row.model, secret),
        scrub_secret(row.pi_version, secret),
        str(row.compactions),
        "" if row.lines_added is None else str(row.lines_added),
        "" if row.lines_deleted is None else str(row.lines_deleted),
        "" if row.files_changed is None else str(row.files_changed),
        "" if row.tests_touched is None else ("true" if row.tests_touched else "false"),
        "" if row.correct_at_timeout is None else ("true" if row.correct_at_timeout else "false"),
        "true" if row.tokens_estimated else "false",
    ]


def rewrite_clean_results(
    results_path: Path, rows: Sequence[ResultRow], secret: Optional[str] = None
) -> None:
    """Rewrite results CSV cleanly and atomically after dropping a torn trailing line."""
    results_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        dir=str(results_path.parent),
        prefix=f".{results_path.name}.",
        suffix=".tmp",
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(CSV_COLUMNS)
            for row in rows:
                writer.writerow(_format_csv_row(row, secret))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, results_path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


def append_result_row(
    results_path: Path, row: ResultRow, secret: Optional[str] = None
) -> None:
    """Append one result row immediately with header-once and fsync durability."""
    results_path.parent.mkdir(parents=True, exist_ok=True)
    needs_header = not results_path.exists() or results_path.stat().st_size == 0

    if not needs_header:
        with results_path.open("rb") as rf:
            rf.seek(-1, os.SEEK_END)
            last_byte = rf.read(1)
        if last_byte != b"\n":
            with results_path.open("ab") as af:
                af.write(b"\n")
                af.flush()
                os.fsync(af.fileno())

    with results_path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        if needs_header:
            writer.writerow(CSV_COLUMNS)
        writer.writerow(_format_csv_row(row, secret))
        handle.flush()
        os.fsync(handle.fileno())


class EventStreamAccumulator:
    """Incrementally parses pi JSONL events for usage, budget, and lifecycle state."""

    def __init__(self) -> None:
        self._in_assistant = False
        self._current_usage: Optional[dict[str, Any]] = None
        self._current_stop_reason: Optional[str] = None
        self._current_raw_stop_reason: Optional[str] = None
        self._current_error_message: Optional[str] = None
        self._current_streamed_chars = 0
        self._assistant_usages: list[dict[str, Any]] = []
        self._committed_total_tokens = 0
        self._final_stop_reason: Optional[str] = None
        self._final_raw_stop_reason: Optional[str] = None
        self._final_error_message: Optional[str] = None
        self._saw_agent_settled = False
        self._agent_settled_aborted = False
        self._auto_retry_failed = False
        self._compactions = 0

    def _finalize_current(self) -> None:
        if self._in_assistant:
            if isinstance(self._current_usage, dict):
                self._assistant_usages.append(self._current_usage)
                self._committed_total_tokens += _int_field(
                    self._current_usage, "totalTokens"
                )
            if self._current_stop_reason is not None:
                self._final_stop_reason = self._current_stop_reason
                self._final_raw_stop_reason = self._current_raw_stop_reason
                self._final_error_message = self._current_error_message
            self._in_assistant = False
            self._current_usage = None
            self._current_stop_reason = None
            self._current_raw_stop_reason = None
            self._current_error_message = None
            self._current_streamed_chars = 0

    def running_total_tokens(self) -> int:
        """Return totalTokens across committed messages plus newest partial usage."""
        current = 0
        if self._in_assistant and isinstance(self._current_usage, dict):
            current = _int_field(self._current_usage, "totalTokens")
        return self._committed_total_tokens + current

    def feed_line(self, raw_line: str) -> None:
        """Consume one JSONL line, ignoring blanks and malformed JSON."""
        stripped = raw_line.strip()
        if not stripped:
            return
        try:
            event = json.loads(stripped)
        except ValueError:
            return
        if not isinstance(event, dict):
            return

        etype = event.get("type")
        if etype == "message_start":
            msg = event.get("message")
            if isinstance(msg, dict):
                role = msg.get("role")
                if role == "assistant":
                    self._finalize_current()
                    self._in_assistant = True
                    usage = msg.get("usage")
                    self._current_usage = usage if isinstance(usage, dict) else None
                    stop_reason = msg.get("stopReason")
                    self._current_stop_reason = (
                        stop_reason if isinstance(stop_reason, str) else None
                    )
                    raw_stop_reason = msg.get("rawStopReason")
                    self._current_raw_stop_reason = (
                        raw_stop_reason if isinstance(raw_stop_reason, str) else None
                    )
                    error_message = msg.get("errorMessage")
                    self._current_error_message = (
                        error_message if isinstance(error_message, str) else None
                    )
                elif self._in_assistant:
                    self._finalize_current()
        elif etype == "message_update":
            usage = event.get("usage")
            if isinstance(usage, dict):
                self._in_assistant = True
                self._current_usage = usage
            ame = event.get("assistantMessageEvent")
            if isinstance(ame, dict):
                ame_type = ame.get("type")
                delta = ame.get("delta")
                if ame_type in ("text_delta", "thinking_delta") and isinstance(delta, str):
                    self._in_assistant = True
                    self._current_streamed_chars += len(delta)
        elif etype == "message_end":
            msg = event.get("message")
            if isinstance(msg, dict) and msg.get("role") == "assistant":
                usage = msg.get("usage")
                if isinstance(usage, dict):
                    self._current_usage = usage
                stop_reason = msg.get("stopReason")
                if isinstance(stop_reason, str):
                    self._current_stop_reason = stop_reason
                raw_stop_reason = msg.get("rawStopReason")
                if isinstance(raw_stop_reason, str):
                    self._current_raw_stop_reason = raw_stop_reason
                error_message = msg.get("errorMessage")
                if isinstance(error_message, str):
                    self._current_error_message = error_message
                self._in_assistant = True
                self._finalize_current()
            elif self._in_assistant:
                self._finalize_current()
        elif etype == "compaction_end":
            if event.get("aborted") is False and isinstance(event.get("result"), dict):
                self._compactions += 1
        elif etype == "auto_retry_end":
            if event.get("success") is False:
                self._auto_retry_failed = True
        elif etype == "agent_settled":
            self._saw_agent_settled = True
            if event.get("aborted") is True:
                self._agent_settled_aborted = True

    def finalize(self) -> UsageSummary:
        """Finalize any open assistant message and return the aggregated summary."""
        estimated_partial_output_tokens = 0
        if (
            self._in_assistant
            and self._current_streamed_chars > 0
            and (
                not isinstance(self._current_usage, dict)
                or _int_field(self._current_usage, "output") == 0
            )
        ):
            estimated_partial_output_tokens = (self._current_streamed_chars + 3) // 4
        self._finalize_current()
        input_tokens = sum(_int_field(u, "input") for u in self._assistant_usages)
        output_tokens = sum(_int_field(u, "output") for u in self._assistant_usages)
        cache_read_tokens = sum(
            _int_field(u, "cacheRead") for u in self._assistant_usages
        )
        cache_write_tokens = sum(
            _int_field(u, "cacheWrite") for u in self._assistant_usages
        )

        first_prompt_tokens = 0
        for usage in self._assistant_usages:
            if _int_field(usage, "totalTokens") > 0:
                first_prompt_tokens = (
                    _int_field(usage, "input")
                    + _int_field(usage, "cacheRead")
                    + _int_field(usage, "cacheWrite")
                )
                break

        return UsageSummary(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_write_tokens=cache_write_tokens,
            first_prompt_tokens=first_prompt_tokens,
            final_stop_reason=self._final_stop_reason,
            saw_agent_settled=self._saw_agent_settled,
            agent_settled_aborted=self._agent_settled_aborted,
            auto_retry_failed=self._auto_retry_failed,
            compactions=self._compactions,
            estimated_partial_output_tokens=estimated_partial_output_tokens,
            final_raw_stop_reason=self._final_raw_stop_reason,
            final_error_message=self._final_error_message,
        )


def parse_jsonl_events(lines: Iterable[str]) -> UsageSummary:
    """Parse pi JSONL event lines into final per-message usage and error signals."""
    accumulator = EventStreamAccumulator()
    for raw_line in lines:
        accumulator.feed_line(raw_line)
    return accumulator.finalize()


def classify_agent_outcome(
    timed_out: bool,
    returncode: int,
    usage: UsageSummary,
    budget_exceeded: bool = False,
    min_compactions: int = 0,
) -> Optional[str]:
    """Return 'budget', 'timeout', 'error', or 'invalid'; None when ready to grade."""
    if budget_exceeded:
        return "budget"
    if timed_out:
        return "timeout"
    if returncode != 0:
        return "error"
    if not usage.saw_agent_settled or usage.agent_settled_aborted:
        return "error"
    if usage.auto_retry_failed:
        return "error"
    if usage.final_stop_reason in ("error", "aborted"):
        return "error"
    if usage.compactions < min_compactions:
        return "invalid"
    return None


def classify_grade_outcome(timed_out: bool, returncode: int) -> str:
    """Map grading container termination to passed, failed, or error."""
    if timed_out:
        return "failed"
    if returncode == 0:
        return "passed"
    if returncode == 1:
        return "failed"
    return "error"


def classify_timeout_grade_outcome(timed_out: bool, returncode: int) -> Optional[bool]:
    """Map timeout diagnostic grading termination to True, False, or None."""
    if timed_out:
        return None
    if returncode == 0:
        return True
    if returncode == 1:
        return False
    return None


def classify_error_detail(usage: UsageSummary) -> Optional[str]:
    """Return a readable error detail when provider signals match, else None."""
    if usage.final_stop_reason != "error":
        return None
    raw_reason = usage.final_raw_stop_reason
    error_msg = usage.final_error_message
    if raw_reason:
        if raw_reason == "content_filter" or raw_reason.startswith("content_filter."):
            return CONTENT_FILTER_DETAIL
    elif error_msg and (
        error_msg == "Provider finish_reason: content_filter"
        or error_msg.startswith("Provider finish_reason: content_filter (")
    ):
        return CONTENT_FILTER_DETAIL
    if error_msg:
        lowered = error_msg.lower()
        if any(marker in lowered for marker in CONTEXT_LENGTH_MARKERS):
            return CONTEXT_LENGTH_DETAIL
    return None


def wilson_interval_95(passed: int, total: int) -> Optional[tuple[float, float]]:
    """Return the 95 % Wilson score interval in percentage points, or None if total <= 0."""
    if total <= 0:
        return None
    p = passed / total
    z = WILSON_Z_95
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p + z2 / (2.0 * total)) / denom
    half = z * math.sqrt(p * (1.0 - p) / total + z2 / (4.0 * total * total)) / denom
    low = max(0.0, (center - half) * 100.0)
    high = min(100.0, (center + half) * 100.0)
    return (low, high)


def _format_per_task_lines(rows: Sequence[ResultRow]) -> list[str]:
    """Build per-task passed-run summary lines in task order."""
    tasks = sorted({row.task for row in rows})
    by_task: dict[str, dict[str, list[int]]] = {task: {} for task in tasks}
    timeouts_by_task: dict[str, dict[str, list[int]]] = {task: {} for task in tasks}
    for row in rows:
        if row.status in COMPLETED_STATUSES:
            counts = by_task[row.task].setdefault(row.setup, [0, 0])
            counts[1] += 1
            if row.status == "passed":
                counts[0] += 1
            if row.status == "timeout":
                t_counts = timeouts_by_task[row.task].setdefault(row.setup, [0, 0])
                t_counts[0] += 1
                if row.correct_at_timeout is True:
                    t_counts[1] += 1

    lines: list[str] = []
    for task in tasks:
        setup_counts = by_task[task]
        task_timeouts = timeouts_by_task[task]
        if not setup_counts:
            lines.append(f"- {task}: no completed runs")
        elif len(setup_counts) == 1:
            setup, (passed, total) = next(iter(setup_counts.items()))
            line = f"- {task}: passed {passed}/{total} ({setup})"
            if setup in task_timeouts:
                t_total, t_correct = task_timeouts[setup]
                line += f"; time-limited {t_total}, of which correct {t_correct}"
            lines.append(line)
        else:
            ordered = sorted(
                setup_counts.items(),
                key=lambda item: (item[1][0], item[0]),
            )
            low_setup, (low_passed, low_total) = ordered[0]
            high_setup, (high_passed, high_total) = ordered[-1]
            line = (
                f"- {task}: passed {low_passed}/{low_total} ({low_setup}) "
                f"to {high_passed}/{high_total} ({high_setup})"
            )
            for setup in sorted(task_timeouts):
                t_total, t_correct = task_timeouts[setup]
                line += f"; time-limited {t_total}, of which correct {t_correct} ({setup})"
            lines.append(line)
    return lines


def format_summary(rows: Sequence[ResultRow]) -> str:
    """Format the Markdown summary table, per-task lines, and status notes."""
    stats_map: dict[str, dict[str, Any]] = {}
    completed_keys = {
        (row.setup, row.task, row.pass_num)
        for row in rows
        if row.status in COMPLETED_STATUSES
    }
    error_rows: list[ResultRow] = []
    budget_count = 0
    invalid_count = 0

    for row in rows:
        bucket = stats_map.setdefault(
            row.setup,
            {
                "completed_runs": 0,
                "passed_runs": 0,
                "timeout_runs": 0,
                "total_duration": 0.0,
                "total_tokens": 0,
                "total_cost_usd": 0.0,
                "has_missing_cost": False,
            },
        )
        if row.status in COMPLETED_STATUSES:
            bucket["completed_runs"] += 1
            if row.status == "passed":
                bucket["passed_runs"] += 1
            if row.status == "timeout":
                bucket["timeout_runs"] += 1
            if row.status == "budget":
                budget_count += 1
            if row.status == "invalid":
                invalid_count += 1
            bucket["total_duration"] += row.duration_sec
            bucket["total_tokens"] += row.input_tokens + row.output_tokens
            if row.cost_input_usd is None or row.cost_output_usd is None:
                bucket["has_missing_cost"] = True
            else:
                bucket["total_cost_usd"] += row.cost_input_usd + row.cost_output_usd
        elif row.status == "error":
            if (row.setup, row.task, row.pass_num) not in completed_keys:
                error_rows.append(row)

    all_stats = [
        SetupStats(
            setup=setup,
            completed_runs=data["completed_runs"],
            passed_runs=data["passed_runs"],
            timeout_runs=data["timeout_runs"],
            total_duration=data["total_duration"],
            total_tokens=data["total_tokens"],
            total_cost_usd=data["total_cost_usd"],
            has_missing_cost=data["has_missing_cost"],
        )
        for setup, data in stats_map.items()
    ]

    stock_stats = next((s for s in all_stats if s.setup == "stock-pi"), None)
    stock_rate = stock_stats.pass_rate if stock_stats is not None else None

    def sort_key(item: SetupStats) -> tuple[float, float, str]:
        if item.pass_rate is None or item.avg_time is None:
            return (1.0, float("inf"), item.setup)
        return (-item.pass_rate, item.avg_time, item.setup)

    sorted_stats = sorted(all_stats, key=sort_key)

    lines = [
        "| Setup | Pass Rate | Runs | Avg Time | Timeouts | Avg Tokens | Delta vs. stock-pi | Cost per Solve |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]

    for item in sorted_stats:
        if item.completed_runs == 0:
            pass_rate_str = "n/a"
            avg_time_str = "n/a"
            avg_tokens_str = "n/a"
            delta_str = "n/a"
        else:
            assert item.pass_rate is not None
            assert item.avg_time is not None
            assert item.avg_tokens is not None
            interval = wilson_interval_95(item.passed_runs, item.completed_runs)
            assert interval is not None
            pass_rate_str = f"{item.pass_rate:.1f} % [{interval[0]:.1f}, {interval[1]:.1f}]"
            avg_time_str = f"{item.avg_time:.1f}s"
            avg_tokens_str = f"{item.avg_tokens:.0f}"
            if item.setup == "stock-pi":
                delta_str = "baseline"
            elif stock_rate is None:
                delta_str = "n/a"
            else:
                delta_str = f"{item.pass_rate - stock_rate:+.1f} pp"

        cost_str = (
            f"${item.cost_per_solve:.4f}"
            if item.cost_per_solve is not None
            else "n/a"
        )

        lines.append(
            f"| {item.setup} | {pass_rate_str} | {item.completed_runs} | "
            f"{avg_time_str} | {item.timeout_runs} | {avg_tokens_str} | {delta_str} | {cost_str} |"
        )

    per_task_lines = _format_per_task_lines(rows)
    if per_task_lines:
        lines.append("")
        lines.extend(per_task_lines)

    if error_rows or budget_count or invalid_count:
        lines.append("")
    if error_rows:
        listed = ", ".join(
            f"{row.setup}/{row.task}#pass{row.pass_num}" for row in error_rows
        )
        lines.append(
            f"Note: Excluded {len(error_rows)} error row(s): {listed}."
        )
    if budget_count:
        lines.append(f"Note: Budget overruns: {budget_count} run(s).")
    if invalid_count:
        lines.append(
            f"Note: Runs that did not meet the task's compaction requirement: {invalid_count}."
        )

    return "\n".join(lines)


def _sanitize_name_part(value: str, max_len: int = 20) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", value.lower()).strip("-")
    if not cleaned:
        cleaned = "x"
    return cleaned[:max_len]


def make_container_name(
    role: str,
    setup: str,
    task: str,
    pass_num: int,
    unique_id: Optional[str] = None,
) -> str:
    """Create a unique, Docker-safe pi-eval-* container name."""
    safe_setup = _sanitize_name_part(setup)
    safe_task = _sanitize_name_part(task)
    uid = unique_id or uuid.uuid4().hex[:8]
    if role == "agent":
        return f"pi-eval-{safe_setup}-{safe_task}-p{pass_num}-{uid}"
    return f"pi-eval-{role}-{safe_setup}-{safe_task}-p{pass_num}-{uid}"


def make_network_name(unique_id: Optional[str] = None) -> str:
    """Create a unique pi-eval-net-* Docker internal network name."""
    uid = unique_id or uuid.uuid4().hex[:8]
    return f"pi-eval-net-{uid}"


def make_proxy_name(unique_id: Optional[str] = None) -> str:
    """Create a unique pi-eval-proxy-* Docker proxy container name."""
    uid = unique_id or uuid.uuid4().hex[:8]
    return f"pi-eval-proxy-{uid}"


def _host_user_args() -> list[str]:
    if hasattr(os, "getuid") and hasattr(os, "getgid"):
        return ["--user", f"{os.getuid()}:{os.getgid()}"]
    return []


def _hardening_flags(
    pids_limit: int = DEFAULT_PIDS_LIMIT,
    *,
    memory: Optional[str] = None,
    cpus: Optional[str] = None,
    read_only: bool = False,
) -> list[str]:
    flags = ["--cap-drop=ALL", "--security-opt=no-new-privileges"]
    if pids_limit > 0:
        flags.extend(["--pids-limit", str(pids_limit)])
    if memory is not None:
        flags.extend(["--memory", memory, "--memory-swap", memory])
    if cpus is not None:
        flags.extend(["--cpus", cpus])
    if read_only:
        flags.extend(["--read-only", "--tmpfs", TMPFS_TMP_SPEC])
    return flags


def _bind_mount_arg(
    src: Path, target: str, readonly: bool = False, resolve: bool = True
) -> str:
    src_str = str(src.resolve()) if resolve else str(src)
    arg = f"type=bind,src={src_str},target={target}"
    if readonly:
        arg += ",readonly"
    return arg


def build_network_create_command(network_name: str) -> list[str]:
    """Build docker network create argv for an internal network."""
    return ["docker", "network", "create", "--internal", network_name]


def build_network_connect_command(network_name: str, container_name: str) -> list[str]:
    """Build docker network connect argv to attach a container to a network."""
    return ["docker", "network", "connect", network_name, container_name]


def build_network_rm_command(network_name: str) -> list[str]:
    """Build docker network rm argv."""
    return ["docker", "network", "rm", network_name]


def build_proxy_command(
    proxy_name: str,
    network_name: str,
    image: str,
    *,
    upstream_url: Optional[str] = None,
    mode: str = "proxy",
    base_path: str = "/v1",
    capture_dir: Optional[Path] = None,
    idle_timeout_sec: Optional[str] = None,
    pin: Optional[dict[str, Any]] = None,
    resolve: bool = True,
) -> list[str]:
    """Build detached docker run argv for eval-proxy.mjs (proxy or capture mode)."""
    cmd = [
        "docker",
        "run",
        "-d",
        "--name",
        proxy_name,
        "--network",
        network_name,
        "--network-alias",
        PROXY_ALIAS,
    ]
    if mode == "capture":
        cmd.extend(_host_user_args())
    else:
        cmd.extend(["--user", PROXY_USER])
    cmd.extend(_hardening_flags(pids_limit=PROXY_PIDS_LIMIT, read_only=True))
    if mode == "capture":
        if capture_dir is None:
            raise ValueError("capture_dir is required in capture mode")
        env_base_path = base_path if base_path else "/"
        cmd.extend(
            [
                "-e",
                "EVAL_PROXY_MODE=capture",
                "-e",
                f"EVAL_PROXY_BASE_PATH={env_base_path}",
                "--mount",
                _bind_mount_arg(capture_dir, "/capture", readonly=False, resolve=resolve),
            ]
        )
    else:
        if not upstream_url:
            raise ValueError("upstream_url is required in proxy mode")
        cmd.extend(
            [
                "-e",
                "EVAL_API_KEY",
                "-e",
                f"EVAL_UPSTREAM_URL={upstream_url}",
            ]
        )
        if idle_timeout_sec is not None:
            cmd.extend(["-e", f"EVAL_PROXY_IDLE_TIMEOUT_SEC={idle_timeout_sec}"])
        if pin is not None:
            cmd.extend(["-e", "EVAL_PIN=" + json.dumps(pin, separators=(",", ":"))])
    cmd.extend([image, "node", "/usr/local/bin/eval-proxy.mjs"])
    return cmd


def build_hook_command(
    container_name: str,
    setup_dir: Path,
    agent_dir: Path,
    image: str,
    *,
    pids_limit: int = DEFAULT_PIDS_LIMIT,
    resolve: bool = True,
) -> list[str]:
    """Build docker run argv for setup hook (without EVAL_API_KEY)."""
    return [
        "docker",
        "run",
        "--rm",
        "--name",
        container_name,
        *_hardening_flags(pids_limit=pids_limit),
        *_host_user_args(),
        "-e",
        "HOME=/pi-agent",
        "-w",
        "/pi-agent",
        "--mount",
        _bind_mount_arg(setup_dir, "/pi-setup", readonly=True, resolve=resolve),
        "--mount",
        _bind_mount_arg(agent_dir, "/pi-agent", readonly=False, resolve=resolve),
        image,
        "bash",
        "/pi-setup/hooks/setup.sh",
    ]


def build_agent_command(
    container_name: str,
    workspace_dir: Path,
    setup_dir: Path,
    agent_dir: Path,
    image: str,
    model_id: str,
    prompt_text: str,
    thinking: Optional[str] = None,
    *,
    network_name: Optional[str] = None,
    pids_limit: int = DEFAULT_PIDS_LIMIT,
    memory: Optional[str] = None,
    cpus: Optional[str] = None,
    resolve: bool = True,
) -> list[str]:
    """Build docker run argv for the hardened internal-network agent container."""
    net_args = ["--network", network_name] if network_name else []
    cmd = [
        "docker",
        "run",
        "--rm",
        "--name",
        container_name,
        *net_args,
        *_hardening_flags(pids_limit=pids_limit, memory=memory, cpus=cpus),
        *_host_user_args(),
        "-e",
        "HOME=/pi-agent",
        "-e",
        "EVAL_API_KEY",
        "-w",
        "/workspace",
        "--mount",
        _bind_mount_arg(workspace_dir, "/workspace", readonly=False, resolve=resolve),
        "--mount",
        _bind_mount_arg(setup_dir, "/pi-setup", readonly=True, resolve=resolve),
        "--mount",
        _bind_mount_arg(agent_dir, "/pi-agent", readonly=False, resolve=resolve),
        image,
        "bash",
        "/usr/local/bin/eval-agent",
        "--model",
        f"eval/{model_id}",
    ]
    if thinking:
        cmd.extend(["--thinking", thinking])
    cmd.extend(["--", prompt_text])
    return cmd


def build_grade_command(
    container_name: str,
    grade_dir: Path,
    image: str,
    *,
    pids_limit: int = DEFAULT_PIDS_LIMIT,
    memory: Optional[str] = None,
    cpus: Optional[str] = None,
    resolve: bool = True,
) -> list[str]:
    """Build docker run argv for the hardened network-isolated grading container."""
    return [
        "docker",
        "run",
        "--rm",
        "--name",
        container_name,
        "--network",
        "none",
        *_hardening_flags(
            pids_limit=pids_limit, memory=memory, cpus=cpus, read_only=True
        ),
        *_host_user_args(),
        "-w",
        "/grade",
        "--mount",
        _bind_mount_arg(grade_dir, "/grade", readonly=True, resolve=resolve),
        image,
        "bash",
        "/grade/test_hidden.sh",
    ]


def _format_cmd_for_display(cmd: Sequence[str], prompt_text: Optional[str] = None) -> str:
    rendered: list[str] = []
    for arg in cmd:
        if prompt_text is not None and arg == prompt_text:
            rendered.append(f"<prompt:{len(prompt_text)} chars>")
        else:
            rendered.append(arg)
    return " ".join(rendered)


def _docker_bin() -> str:
    return shutil.which("docker") or "docker"


def _resolve_docker_cmd(cmd: Sequence[str]) -> list[str]:
    if cmd and cmd[0] == "docker":
        return [_docker_bin(), *cmd[1:]]
    return list(cmd)


def docker_kill_container(container_name: str) -> None:
    """Best-effort docker kill by container name."""
    try:
        subprocess.run(
            [_docker_bin(), "kill", container_name],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def docker_rm_container(container_name: str) -> None:
    """Best-effort synchronous docker rm -f by container name."""
    try:
        subprocess.run(
            [_docker_bin(), "rm", "-f", container_name],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def docker_rm_network(
    network_name: str,
    retries: int = NETWORK_RM_RETRIES,
    backoff_sec: float = NETWORK_RM_BACKOFF_SEC,
) -> None:
    """Best-effort docker network rm with retry for releasing active endpoints."""
    for attempt in range(max(1, retries)):
        try:
            proc = subprocess.run(
                _resolve_docker_cmd(build_network_rm_command(network_name)),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return
        if proc.returncode == 0:
            return
        err = proc.stderr.lower()
        if "not found" in err or "no such network" in err:
            return
        if attempt + 1 < retries:
            time.sleep(backoff_sec)


def read_container_logs(
    container_name: str, secret: Optional[str] = None
) -> str:
    """Read combined stdout/stderr logs of a container, scrubbed of secret."""
    try:
        proc = subprocess.run(
            [_docker_bin(), "logs", container_name],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    combined = (proc.stdout or "") + (proc.stderr or "")
    return scrub_secret(combined, secret)


def is_proxy_running(proxy_name: str) -> bool:
    """Return True when the named proxy container is currently running."""
    try:
        proc = subprocess.run(
            [_docker_bin(), "inspect", "-f", "{{.State.Running}}", proxy_name],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0 and proc.stdout.strip() == "true"


def parse_proxy_ready_line(logs: str) -> Optional[str]:
    """Extract '<ip>:<port>' from a 'READY <ip>:<port>' proxy log line."""
    match = re.search(r"(?m)^READY (\S+:\d+)\s*$", logs)
    return match.group(1) if match else None


def wait_for_proxy_ready(
    proxy_name: str,
    timeout_sec: float = PROXY_READY_TIMEOUT_SEC,
    secret: Optional[str] = None,
) -> str:
    """Wait until the proxy prints READY <ip>:<port> before bridge is connected."""
    deadline = time.monotonic() + timeout_sec
    last_logs = ""
    while True:
        last_logs = read_container_logs(proxy_name, secret=secret)
        addr = parse_proxy_ready_line(last_logs)
        if addr is not None:
            return addr
        if not is_proxy_running(proxy_name):
            raise ConfigError(
                f"Proxy container {proxy_name} exited before becoming ready: {last_logs.strip()}"
            )
        if time.monotonic() >= deadline:
            raise ConfigError(
                f"Proxy container {proxy_name} did not report READY within {timeout_sec:.0f}s: "
                f"{last_logs.strip()}"
            )
        time.sleep(PROXY_READY_POLL_INTERVAL_SEC)


def check_proxy_dns(
    proxy_name: str,
    hostname: str,
    secret: Optional[str] = None,
) -> None:
    """Verify the proxy container can resolve hostname after connecting to bridge."""
    if is_ip_address(hostname):
        return
    js = (
        "const dns=require('node:dns');"
        "dns.lookup(process.argv[1],(err)=>{"
        "if(err){console.error(err.code||err.message);process.exit(1);}"
        "});"
    )
    try:
        proc = subprocess.run(
            [_docker_bin(), "exec", proxy_name, "node", "-e", js, hostname],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=PROXY_DNS_TIMEOUT_SEC,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ConfigError(
            f"Proxy container could not resolve upstream hostname {hostname!r}: DNS lookup timed out"
        ) from exc
    except OSError as exc:
        raise ConfigError(
            f"Failed to run DNS check in proxy container for {hostname!r}: {exc}"
        ) from exc
    if proc.returncode != 0:
        detail = scrub_secret((proc.stderr or proc.stdout).strip(), secret)
        raise ConfigError(
            f"Proxy container cannot resolve upstream hostname {hostname!r}: {detail}"
        )


def _append_proxy_log(logs_dir: Optional[Path], content: str) -> None:
    if logs_dir is None or not content:
        return
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / "proxy.log"
    with log_path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(content)
        if not content.endswith("\n"):
            handle.write("\n")


class ProxySession:
    """Manages an internal Docker network and eval-proxy container lifecycle."""

    def __init__(
        self,
        *,
        image: str,
        tracker: ActiveContainerTracker,
        mode: str = "proxy",
        upstream: Optional[UpstreamUrl] = None,
        api_key: Optional[str] = None,
        base_path: str = "/v1",
        capture_dir: Optional[Path] = None,
        idle_timeout_sec: Optional[str] = None,
        logs_dir: Optional[Path] = None,
        network_name: Optional[str] = None,
        proxy_name: Optional[str] = None,
        pin: Optional[dict[str, Any]] = None,
    ) -> None:
        self.image = image
        self.tracker = tracker
        self.mode = mode
        self.upstream = upstream
        self.api_key = api_key
        self.base_path = base_path
        self.capture_dir = capture_dir
        self.idle_timeout_sec = idle_timeout_sec
        self.logs_dir = logs_dir
        self.pin = pin
        self.network_name = network_name or make_network_name()
        self.proxy_name = proxy_name or make_proxy_name()
        self.ready_addr: Optional[str] = None
        self._active = False

    def _start_proxy_container(self) -> None:
        self.tracker.set_proxy(self.proxy_name)
        proxy_cmd = _resolve_docker_cmd(
            build_proxy_command(
                self.proxy_name,
                self.network_name,
                self.image,
                upstream_url=self.upstream.raw if self.upstream is not None else None,
                mode=self.mode,
                base_path=self.base_path,
                capture_dir=self.capture_dir,
                idle_timeout_sec=self.idle_timeout_sec,
                pin=self.pin,
            )
        )
        run_proc = subprocess.run(
            proxy_cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if run_proc.returncode != 0:
            detail = scrub_secret((run_proc.stderr or run_proc.stdout).strip(), self.api_key)
            raise ConfigError(f"Failed to start proxy container {self.proxy_name}: {detail}")

        self.ready_addr = wait_for_proxy_ready(self.proxy_name, secret=self.api_key)

        if self.mode == "proxy":
            conn_proc = subprocess.run(
                _resolve_docker_cmd(build_network_connect_command("bridge", self.proxy_name)),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if conn_proc.returncode != 0:
                detail = scrub_secret(
                    (conn_proc.stderr or conn_proc.stdout).strip(), self.api_key
                )
                raise ConfigError(
                    f"Failed to connect proxy container {self.proxy_name} to bridge: {detail}"
                )
            assert self.upstream is not None
            check_proxy_dns(self.proxy_name, self.upstream.hostname, secret=self.api_key)

    def start(self) -> None:
        """Pre-register resources, create the internal network, and start the proxy."""
        self.tracker.set_network(self.network_name)
        self.tracker.set_proxy(self.proxy_name)
        self._active = True
        net_proc = subprocess.run(
            _resolve_docker_cmd(build_network_create_command(self.network_name)),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if net_proc.returncode != 0:
            detail = scrub_secret((net_proc.stderr or net_proc.stdout).strip(), self.api_key)
            raise ConfigError(
                f"Failed to create internal network {self.network_name}: {detail}"
            )
        self._start_proxy_container()

    def ensure_alive(self) -> None:
        """Recreate the proxy container if it exited unexpectedly."""
        if is_proxy_running(self.proxy_name):
            return
        if self.mode == "proxy":
            _append_proxy_log(
                self.logs_dir, read_container_logs(self.proxy_name, secret=self.api_key)
            )
        docker_rm_container(self.proxy_name)
        self._start_proxy_container()

    def stop(self, *, save_logs: bool = True) -> None:
        """Capture proxy logs, force-remove the proxy, and remove the internal network."""
        if not self._active:
            return
        self._active = False
        proxy_name, network_name = self.tracker.take_proxy_and_network()
        if proxy_name:
            if save_logs and self.mode == "proxy":
                _append_proxy_log(
                    self.logs_dir, read_container_logs(proxy_name, secret=self.api_key)
                )
            docker_rm_container(proxy_name)
        if network_name:
            docker_rm_network(network_name)


def parse_list_models_output(output: str, model_id: str) -> bool:
    """Return True if pi --list-models eval output includes eval/<model_id>."""
    for line in output.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "eval" and parts[1] == model_id:
            return True
    return False


def _run_docker_captured(
    cmd: list[str],
    container_name: str,
    timeout: int,
    tracker: Optional[ActiveContainerTracker] = None,
    env: Optional[Mapping[str, str]] = None,
) -> subprocess.CompletedProcess[str]:
    """Run a short docker container and capture its output.

    The container is killed by name when *timeout* expires. While it runs it is
    registered with *tracker*, so an interrupt can clean it up.
    """
    proc = subprocess.Popen(
        cmd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if tracker is not None:
        tracker.set(container_name, proc)
    deadline = time.monotonic() + timeout
    try:
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(cmd, timeout)
                try:
                    stdout, stderr = proc.communicate(timeout=min(0.2, remaining))
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        raise
        except subprocess.TimeoutExpired:
            docker_kill_container(container_name)
            try:
                proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            raise
        except BaseException:
            if tracker is not None:
                tracker.cleanup()
            else:
                docker_kill_container(container_name)
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            raise
    finally:
        if tracker is not None:
            tracker.set(None, None)
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def capture_pi_version(
    image: str,
    tracker: Optional[ActiveContainerTracker] = None,
) -> str:
    """Capture 'pi --version' inside the image; return '' if the call fails."""
    cname = f"pi-eval-ver-{uuid.uuid4().hex[:8]}"
    try:
        proc = _run_docker_captured(
            [_docker_bin(), "run", "--rm", "--name", cname, image, "pi", "--version"],
            cname,
            timeout=30,
            tracker=tracker,
        )
    except subprocess.TimeoutExpired:
        # _run_docker_captured already killed the container.
        return ""
    except (OSError, subprocess.SubprocessError):
        return ""
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def run_preflight(
    image: str,
    base_url: str,
    model_id: str,
    template_path: Optional[Path],
    api_key: str,
    tracker: Optional[ActiveContainerTracker] = None,
    pids_limit: int = DEFAULT_PIDS_LIMIT,
) -> str:
    """Verify Docker daemon, image, absence of running eval containers, and model.

    Returns the stripped output of ``pi --version`` inside the image, or ``""``
    if the version check fails.
    """
    upstream = parse_upstream_url(base_url)
    _check_docker_and_image(image, secret=api_key)

    ps_proc = subprocess.run(
        [_docker_bin(), "ps", "--filter", "name=pi-eval-", "--format", "{{.Names}}"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if ps_proc.returncode != 0:
        detail = scrub_secret(ps_proc.stderr.strip(), api_key)
        raise ConfigError(f"Failed to list running containers: {detail}")
    running = [
        line.strip()
        for line in ps_proc.stdout.splitlines()
        if line.strip().startswith("pi-eval-")
    ]
    if running:
        raise ConfigError(
            f"Another pi-eval-* container is already running: {', '.join(running)}"
        )

    models_doc = generate_models_json(
        base_url=upstream.proxy_base_url,
        model_id=model_id,
        setup_models_path=None,
        template_path=template_path,
    )
    with tempfile.TemporaryDirectory(prefix="pi_eval_preflight_") as tmp_dir:
        agent_dir = Path(tmp_dir)
        (agent_dir / "models.json").write_text(
            json.dumps(models_doc, indent=2) + "\n", encoding="utf-8"
        )
        cname = f"pi-eval-preflight-{uuid.uuid4().hex[:8]}"
        cmd = [
            _docker_bin(),
            "run",
            "--rm",
            "--name",
            cname,
            "--network",
            "none",
            *_hardening_flags(pids_limit=pids_limit),
            *_host_user_args(),
            "-e",
            "HOME=/pi-agent",
            "-e",
            "EVAL_API_KEY",
            "--mount",
            _bind_mount_arg(agent_dir, "/pi-agent", readonly=False),
            image,
            "pi",
            "--offline",
            "--agent-dir",
            "/pi-agent",
            "--list-models",
            "eval",
        ]
        try:
            proc = _run_docker_captured(
                cmd,
                cname,
                timeout=60,
                tracker=tracker,
                env=make_agent_env(),
            )
        except subprocess.TimeoutExpired as exc:
            # _run_docker_captured already killed the container.
            raise ConfigError("Preflight model check timed out") from exc

        if proc.returncode != 0 or not parse_list_models_output(proc.stdout, model_id):
            combined = scrub_secret(
                (proc.stdout + "\n" + proc.stderr).strip(), api_key
            )
            raise ConfigError(
                f"Preflight check failed: eval/{model_id} not listed by pi --list-models eval.\n{combined}"
            )

    return capture_pi_version(image, tracker=tracker)


class ActiveContainerTracker:
    """Tracks active containers, proxy, and internal network for cleanup."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.container_name: Optional[str] = None
        self.process: Optional[subprocess.Popen[Any]] = None
        self.proxy_name: Optional[str] = None
        self.network_name: Optional[str] = None

    def set(
        self, container_name: Optional[str], process: Optional[subprocess.Popen[Any]]
    ) -> None:
        with self._lock:
            self.container_name = container_name
            self.process = process

    def set_proxy(self, proxy_name: Optional[str]) -> None:
        with self._lock:
            self.proxy_name = proxy_name

    def set_network(self, network_name: Optional[str]) -> None:
        with self._lock:
            self.network_name = network_name

    def take_proxy_and_network(self) -> tuple[Optional[str], Optional[str]]:
        with self._lock:
            proxy_name = self.proxy_name
            network_name = self.network_name
            self.proxy_name = None
            self.network_name = None
            return proxy_name, network_name

    def cleanup(self) -> None:
        with self._lock:
            cname = self.container_name
            proc = self.process
            proxy_name = self.proxy_name
            network_name = self.network_name
            self.proxy_name = None
            self.network_name = None
        if cname:
            docker_kill_container(cname)
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except (OSError, subprocess.SubprocessError):
                pass
        if proxy_name:
            docker_rm_container(proxy_name)
        if network_name:
            docker_rm_network(network_name)


def _stream_pipe_to_file(
    pipe: Any,
    log_path: Path,
    secret: Optional[str],
    collected_lines: Optional[list[str]] = None,
    on_line: Optional[Any] = None,
    header: Optional[str] = None,
) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8", newline="\n") as log_file:
        if header:
            log_file.write(scrub_secret(header, secret))
            log_file.flush()
        while True:
            raw = pipe.readline()
            if not raw:
                break
            if isinstance(raw, bytes):
                text = raw.decode("utf-8", errors="replace")
            else:
                text = raw
            cleaned = scrub_secret(text, secret)
            log_file.write(cleaned)
            log_file.flush()
            if collected_lines is not None:
                collected_lines.append(cleaned)
            if on_line is not None:
                on_line(cleaned)


def _kill_and_wait_container(container_name: str, proc: subprocess.Popen[Any]) -> None:
    """Kill a running container by name and wait for its client process to exit."""
    docker_kill_container(container_name)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def _run_container_streaming(
    cmd: list[str],
    container_name: str,
    stdout_log: Path,
    stderr_log: Path,
    timeout_sec: Optional[int],
    secret: Optional[str],
    tracker: ActiveContainerTracker,
    collect_stdout: bool = False,
    max_tokens: int = 0,
    budget_exceeded: Optional[threading.Event] = None,
    env: Optional[Mapping[str, str]] = None,
    stderr_header: Optional[str] = None,
) -> tuple[int, bool, float, list[str]]:
    """Run a container, stream stdout/stderr line by line, and enforce timeout/budget."""
    collected: list[str] = []
    budget_callback = None
    budget_event: Optional[threading.Event] = None
    if max_tokens > 0:
        accumulator = EventStreamAccumulator()
        triggered = False
        event = budget_exceeded if budget_exceeded is not None else threading.Event()
        budget_event = event

        def _check_budget(line: str) -> None:
            nonlocal triggered
            accumulator.feed_line(line)
            if not triggered and accumulator.running_total_tokens() > max_tokens:
                triggered = True
                # Only signal here; the main thread runs docker kill so the
                # reader thread never blocks on Docker beyond the join timeout.
                event.set()

        budget_callback = _check_budget

    start = time.monotonic()
    deadline = (start + timeout_sec) if timeout_sec is not None else None
    proc = subprocess.Popen(
        _resolve_docker_cmd(cmd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
    )
    tracker.set(container_name, proc)

    t_out = threading.Thread(
        target=_stream_pipe_to_file,
        args=(
            proc.stdout,
            stdout_log,
            secret,
            collected if collect_stdout else None,
            budget_callback,
        ),
        daemon=True,
    )
    t_err = threading.Thread(
        target=_stream_pipe_to_file,
        args=(proc.stderr, stderr_log, secret, None, None, stderr_header),
        daemon=True,
    )
    t_out.start()
    t_err.start()

    timed_out = False
    try:
        while True:
            if budget_event is not None and budget_event.is_set():
                _kill_and_wait_container(container_name, proc)
                break
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    _kill_and_wait_container(container_name, proc)
                    break
                wait_slice = min(STREAM_POLL_INTERVAL_SEC, remaining)
            else:
                wait_slice = STREAM_POLL_INTERVAL_SEC
            try:
                proc.wait(timeout=wait_slice)
                break
            except subprocess.TimeoutExpired:
                continue
    finally:
        t_out.join(timeout=5)
        t_err.join(timeout=5)
        tracker.set(None, None)

    duration = time.monotonic() - start
    returncode = proc.returncode if proc.returncode is not None else -1
    return returncode, timed_out, duration, collected


@dataclass(frozen=True)
class _GradeRunResult:
    """Outcome of staging the workspace and running the grading container."""

    staged: bool
    returncode: int
    timed_out: bool
    staging_error: Optional[Exception] = None


def _append_log_note(log_path: Path, text: str, secret: Optional[str]) -> None:
    """Append a scrubbed runner note on its own line to a log file."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    prefix = ""
    if log_path.exists() and log_path.stat().st_size > 0:
        with log_path.open("rb") as rf:
            rf.seek(-1, os.SEEK_END)
            if rf.read(1) != b"\n":
                prefix = "\n"
    cleaned = scrub_secret(text, secret)
    with log_path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(f"{prefix}{cleaned}\n")


def _stage_and_run_grade(
    *,
    spec: RunSpec,
    task_dir: Path,
    workspace_dir: Path,
    grade_dir: Path,
    grade_log: Path,
    setup_logs_dir: Path,
    image: str,
    grade_timeout_sec: int,
    api_key: str,
    tracker: ActiveContainerTracker,
    pids_limit: int,
    memory: Optional[str],
    cpus: Optional[str],
) -> _GradeRunResult:
    """Stage workspace and hidden tests (preserving symlinks) and run grading."""
    try:
        grade_dir.mkdir(parents=True, exist_ok=True)
        shutil.copytree(workspace_dir, grade_dir / "repo", symlinks=True)
        shutil.copytree(task_dir / "tests", grade_dir / "tests", symlinks=True)
        shutil.copy2(task_dir / "test_hidden.sh", grade_dir / "test_hidden.sh")
    except (OSError, shutil.Error) as exc:
        return _GradeRunResult(
            staged=False, returncode=-1, timed_out=False, staging_error=exc
        )

    grade_name = make_container_name("grade", spec.setup, spec.task, spec.pass_num)
    grade_cmd = build_grade_command(
        grade_name,
        grade_dir,
        image,
        pids_limit=pids_limit,
        memory=memory,
        cpus=cpus,
    )
    grade_err_tmp = setup_logs_dir / f"{spec.task}_pass{spec.pass_num}.grade.stderr.tmp"
    grade_rc, grade_timed_out, _, _ = _run_container_streaming(
        grade_cmd,
        grade_name,
        grade_log,
        grade_err_tmp,
        timeout_sec=grade_timeout_sec,
        secret=api_key,
        tracker=tracker,
        collect_stdout=False,
    )
    if grade_err_tmp.exists():
        err_text = grade_err_tmp.read_text(encoding="utf-8", errors="replace")
        if err_text:
            with grade_log.open("a", encoding="utf-8", newline="\n") as gf:
                gf.write(err_text)
        grade_err_tmp.unlink(missing_ok=True)
    return _GradeRunResult(staged=True, returncode=grade_rc, timed_out=grade_timed_out)


def execute_single_run(
    spec: RunSpec,
    *,
    setups_dir: Path,
    tasks_dir: Path,
    logs_dir: Path,
    image: str,
    base_url: str,
    model_id: str,
    thinking: Optional[str],
    timeout_sec: int,
    grade_timeout_sec: int,
    template_path: Optional[Path],
    keep_workdirs: bool,
    api_key: str,
    tracker: ActiveContainerTracker,
    pricing: Optional[PricingConfig] = None,
    pi_version: str = "",
    max_tokens: int = 0,
    network_name: Optional[str] = None,
    pids_limit: int = DEFAULT_PIDS_LIMIT,
    memory: Optional[str] = None,
    cpus: Optional[str] = None,
    hook_timeout_sec: int = DEFAULT_HOOK_TIMEOUT,
    thinking_mode: Optional[str] = None,
) -> ResultRow:
    """Execute hook (if present), agent container, and grading container for one run."""
    setup_dir = setups_dir / spec.setup
    task_dir = tasks_dir / spec.task
    prompt_text = validate_task(task_dir)
    task_settings = load_task_agent_settings(task_dir, model_id=model_id)
    min_compactions = load_task_requirements(task_dir)
    upstream = parse_upstream_url(base_url)

    setup_models_path = setup_dir / "models.json"
    models_doc = generate_models_json(
        base_url=upstream.proxy_base_url,
        model_id=model_id,
        setup_models_path=setup_models_path if setup_models_path.exists() else None,
        template_path=template_path,
        thinking_mode=thinking_mode,
        setup_name=spec.setup,
    )

    setup_logs_dir = logs_dir / spec.setup
    setup_logs_dir.mkdir(parents=True, exist_ok=True)
    stdout_log = setup_logs_dir / f"{spec.task}_pass{spec.pass_num}.log"
    stderr_log = setup_logs_dir / f"{spec.task}_pass{spec.pass_num}.stderr.log"
    grade_log = setup_logs_dir / f"{spec.task}_pass{spec.pass_num}.grade.log"

    temp_prefix = f"pi_eval_{_sanitize_name_part(spec.setup)}_{_sanitize_name_part(spec.task)}_p{spec.pass_num}_"
    temp_root = Path(tempfile.mkdtemp(prefix=temp_prefix))
    try:
        workspace_dir = temp_root / "workspace"
        agent_dir = temp_root / "pi-agent"
        grade_dir = temp_root / "grade"

        shutil.copytree(
            task_dir / "repo",
            workspace_dir,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"),
        )
        agent_dir.mkdir(parents=True, exist_ok=True)
        (agent_dir / "models.json").write_text(
            json.dumps(models_doc, indent=2) + "\n", encoding="utf-8"
        )

        hook_script = setup_dir / "hooks" / "setup.sh"
        if hook_script.is_file():
            hook_name = make_container_name("hook", spec.setup, spec.task, spec.pass_num)
            hook_cmd = build_hook_command(
                hook_name,
                setup_dir,
                agent_dir,
                image,
                pids_limit=pids_limit,
            )
            hook_out_log = setup_logs_dir / f"{spec.task}_pass{spec.pass_num}.hook.log"
            hook_err_log = setup_logs_dir / f"{spec.task}_pass{spec.pass_num}.hook.stderr.log"
            effective_hook_timeout = hook_timeout_sec if hook_timeout_sec > 0 else None
            hook_rc, hook_timed_out, hook_dur, _ = _run_container_streaming(
                hook_cmd,
                hook_name,
                hook_out_log,
                hook_err_log,
                timeout_sec=effective_hook_timeout,
                secret=api_key,
                tracker=tracker,
                collect_stdout=False,
            )
            if hook_timed_out or hook_rc != 0:
                stdout_log.write_text("", encoding="utf-8")
                if hook_timed_out:
                    msg = (
                        f"Setup hook timed out after {hook_timeout_sec}s; "
                        f"see {hook_err_log.name}\n"
                    )
                else:
                    msg = (
                        f"Setup hook failed with exit code {hook_rc}; "
                        f"see {hook_err_log.name}\n"
                    )
                if thinking_mode is not None:
                    msg = f"[eval_runner] thinking-mode: {thinking_mode}\n{msg}"
                stderr_log.write_text(msg, encoding="utf-8")
                hook_ci, hook_co = compute_run_costs(0, 0, 0, 0, pricing)
                return ResultRow(
                    setup=spec.setup,
                    task=spec.task,
                    pass_num=spec.pass_num,
                    passed=False,
                    duration_sec=hook_dur,
                    input_tokens=0,
                    output_tokens=0,
                    status="error",
                    cost_input_usd=hook_ci,
                    cost_output_usd=hook_co,
                    model=model_id,
                    pi_version=pi_version,
                )

        merge_task_settings_into_agent_dir(setup_dir, agent_dir, task_settings)

        agent_name = make_container_name("agent", spec.setup, spec.task, spec.pass_num)
        agent_cmd = build_agent_command(
            agent_name,
            workspace_dir,
            setup_dir,
            agent_dir,
            image,
            model_id,
            prompt_text,
            thinking=thinking,
            network_name=network_name,
            pids_limit=pids_limit,
            memory=memory,
            cpus=cpus,
        )
        agent_env = make_agent_env()
        stderr_header = (
            f"[eval_runner] thinking-mode: {thinking_mode}\n"
            if thinking_mode is not None
            else None
        )
        budget_exceeded = threading.Event()
        if max_tokens > 0:
            agent_rc, agent_timed_out, duration_sec, stdout_lines = (
                _run_container_streaming(
                    agent_cmd,
                    agent_name,
                    stdout_log,
                    stderr_log,
                    timeout_sec=timeout_sec,
                    secret=api_key,
                    tracker=tracker,
                    collect_stdout=True,
                    max_tokens=max_tokens,
                    budget_exceeded=budget_exceeded,
                    env=agent_env,
                    stderr_header=stderr_header,
                )
            )
        else:
            agent_rc, agent_timed_out, duration_sec, stdout_lines = (
                _run_container_streaming(
                    agent_cmd,
                    agent_name,
                    stdout_log,
                    stderr_log,
                    timeout_sec=timeout_sec,
                    secret=api_key,
                    tracker=tracker,
                    collect_stdout=True,
                    env=agent_env,
                    stderr_header=stderr_header,
                )
            )

        usage = parse_jsonl_events(stdout_lines)
        agent_failure_status = classify_agent_outcome(
            agent_timed_out,
            agent_rc,
            usage,
            budget_exceeded=budget_exceeded.is_set(),
            min_compactions=min_compactions,
        )
        tokens_estimated = (
            agent_failure_status in ("timeout", "budget")
            and usage.estimated_partial_output_tokens > 0
        )
        output_tokens = usage.output_tokens + (
            usage.estimated_partial_output_tokens if tokens_estimated else 0
        )
        cost_in, cost_out = compute_run_costs(
            usage.input_tokens,
            output_tokens,
            usage.cache_read_tokens,
            usage.cache_write_tokens,
            pricing,
        )
        if agent_failure_status == "timeout":
            grade_res = _stage_and_run_grade(
                spec=spec,
                task_dir=task_dir,
                workspace_dir=workspace_dir,
                grade_dir=grade_dir,
                grade_log=grade_log,
                setup_logs_dir=setup_logs_dir,
                image=image,
                grade_timeout_sec=grade_timeout_sec,
                api_key=api_key,
                tracker=tracker,
                pids_limit=pids_limit,
                memory=memory,
                cpus=cpus,
            )
            if not grade_res.staged:
                correct_at_timeout: Optional[bool] = None
                _append_log_note(
                    grade_log,
                    f"[eval_runner] Failed to stage grading directory for timeout diagnostic: {grade_res.staging_error}",
                    api_key,
                )
            else:
                correct_at_timeout = classify_timeout_grade_outcome(
                    grade_res.timed_out, grade_res.returncode
                )
                if grade_res.timed_out:
                    _append_log_note(
                        grade_log,
                        f"[eval_runner] Grading timed out after {grade_timeout_sec}s (timeout diagnostic left empty)",
                        api_key,
                    )
                elif correct_at_timeout is None:
                    _append_log_note(
                        grade_log,
                        f"[eval_runner] Timeout diagnostic grading exited with code {grade_res.returncode} (left empty)",
                        api_key,
                    )
            return ResultRow(
                setup=spec.setup,
                task=spec.task,
                pass_num=spec.pass_num,
                passed=False,
                duration_sec=duration_sec,
                input_tokens=usage.input_tokens,
                output_tokens=output_tokens,
                status="timeout",
                cache_read_tokens=usage.cache_read_tokens,
                cache_write_tokens=usage.cache_write_tokens,
                first_prompt_tokens=usage.first_prompt_tokens,
                cost_input_usd=cost_in,
                cost_output_usd=cost_out,
                model=model_id,
                pi_version=pi_version,
                compactions=usage.compactions,
                correct_at_timeout=correct_at_timeout,
                tokens_estimated=tokens_estimated,
            )

        if agent_failure_status is not None:
            error_detail = (
                classify_error_detail(usage) or ""
                if agent_failure_status == "error"
                else ""
            )
            if error_detail:
                _append_log_note(stderr_log, f"[eval_runner] {error_detail}", api_key)
            return ResultRow(
                setup=spec.setup,
                task=spec.task,
                pass_num=spec.pass_num,
                passed=False,
                duration_sec=duration_sec,
                input_tokens=usage.input_tokens,
                output_tokens=output_tokens,
                status=agent_failure_status,
                cache_read_tokens=usage.cache_read_tokens,
                cache_write_tokens=usage.cache_write_tokens,
                first_prompt_tokens=usage.first_prompt_tokens,
                cost_input_usd=cost_in,
                cost_output_usd=cost_out,
                model=model_id,
                pi_version=pi_version,
                compactions=usage.compactions,
                correct_at_timeout=None,
                tokens_estimated=tokens_estimated,
                error_detail=error_detail,
            )

        try:
            diff_metrics = compute_diff_metrics(task_dir / "repo", workspace_dir)
        except (OSError, shutil.Error) as exc:
            _append_log_note(
                grade_log,
                f"[eval_runner] Failed to stage grading directory: {exc}",
                api_key,
            )
            return ResultRow(
                setup=spec.setup,
                task=spec.task,
                pass_num=spec.pass_num,
                passed=False,
                duration_sec=duration_sec,
                input_tokens=usage.input_tokens,
                output_tokens=output_tokens,
                status="error",
                cache_read_tokens=usage.cache_read_tokens,
                cache_write_tokens=usage.cache_write_tokens,
                first_prompt_tokens=usage.first_prompt_tokens,
                cost_input_usd=cost_in,
                cost_output_usd=cost_out,
                model=model_id,
                pi_version=pi_version,
                compactions=usage.compactions,
            )

        grade_res = _stage_and_run_grade(
            spec=spec,
            task_dir=task_dir,
            workspace_dir=workspace_dir,
            grade_dir=grade_dir,
            grade_log=grade_log,
            setup_logs_dir=setup_logs_dir,
            image=image,
            grade_timeout_sec=grade_timeout_sec,
            api_key=api_key,
            tracker=tracker,
            pids_limit=pids_limit,
            memory=memory,
            cpus=cpus,
        )
        if not grade_res.staged:
            _append_log_note(
                grade_log,
                f"[eval_runner] Failed to stage grading directory: {grade_res.staging_error}",
                api_key,
            )
            return ResultRow(
                setup=spec.setup,
                task=spec.task,
                pass_num=spec.pass_num,
                passed=False,
                duration_sec=duration_sec,
                input_tokens=usage.input_tokens,
                output_tokens=output_tokens,
                status="error",
                cache_read_tokens=usage.cache_read_tokens,
                cache_write_tokens=usage.cache_write_tokens,
                first_prompt_tokens=usage.first_prompt_tokens,
                cost_input_usd=cost_in,
                cost_output_usd=cost_out,
                model=model_id,
                pi_version=pi_version,
                compactions=usage.compactions,
            )

        if grade_res.timed_out:
            _append_log_note(
                grade_log,
                f"[eval_runner] Grading timed out after {grade_timeout_sec}s",
                api_key,
            )

        final_status = classify_grade_outcome(grade_res.timed_out, grade_res.returncode)
        is_error = final_status == "error"
        return ResultRow(
            setup=spec.setup,
            task=spec.task,
            pass_num=spec.pass_num,
            passed=(final_status == "passed"),
            duration_sec=duration_sec,
            input_tokens=usage.input_tokens,
            output_tokens=output_tokens,
            status=final_status,
            cache_read_tokens=usage.cache_read_tokens,
            cache_write_tokens=usage.cache_write_tokens,
            first_prompt_tokens=usage.first_prompt_tokens,
            cost_input_usd=cost_in,
            cost_output_usd=cost_out,
            model=model_id,
            pi_version=pi_version,
            compactions=usage.compactions,
            lines_added=None if is_error else diff_metrics.lines_added,
            lines_deleted=None if is_error else diff_metrics.lines_deleted,
            files_changed=None if is_error else diff_metrics.files_changed,
            tests_touched=None if is_error else diff_metrics.tests_touched,
            correct_at_timeout=None,
            tokens_estimated=False,
        )
    finally:
        if keep_workdirs:
            print(f"Kept workdir: {temp_root}")
        else:
            shutil.rmtree(temp_root, ignore_errors=True)


def run_dry_run(
    *,
    plan: list[RunSpec],
    completed_keys: set[tuple[str, str, int]],
    setups_dir: Path,
    tasks_dir: Path,
    image: str,
    base_url: str,
    model_id: str,
    thinking: Optional[str],
    timeout_sec: int,
    grade_timeout_sec: int,
    template_path: Optional[Path],
    api_key: Optional[str],
    pids_limit: int = DEFAULT_PIDS_LIMIT,
    memory: Optional[str] = None,
    cpus: Optional[str] = None,
    hook_timeout_sec: int = DEFAULT_HOOK_TIMEOUT,
    thinking_mode: Optional[str] = None,
) -> None:
    """Validate configuration and print the execution plan without running Docker."""
    upstream = parse_upstream_url(base_url)
    request_pin = build_request_pin(
        generate_models_json(
            base_url=upstream.proxy_base_url,
            model_id=model_id,
            template_path=template_path,
            thinking_mode=thinking_mode,
        ),
        model_id,
        thinking=thinking,
    )
    for setup in dict.fromkeys(spec.setup for spec in plan):
        validate_setup(setups_dir / setup)
    prompts: dict[str, str] = {}
    for task in dict.fromkeys(spec.task for spec in plan):
        prompts[task] = validate_task(tasks_dir / task)

    pending = [
        spec for spec in plan if (spec.setup, spec.task, spec.pass_num) not in completed_keys
    ]
    skipped = len(plan) - len(pending)
    net_name = make_network_name("dryrun")
    proxy_name = make_proxy_name("dryrun")
    thinking_mode_label = thinking_mode or "default"

    print(
        scrub_secret(
            f"Dry run: model=eval/{model_id}, base_url={upstream.raw}, "
            f"proxy_url={upstream.proxy_base_url}, image={image}, "
            f"timeout={timeout_sec}s, grade_timeout={grade_timeout_sec}s, "
            f"hook_timeout={hook_timeout_sec}s, pids_limit={pids_limit}, "
            f"thinking_mode={thinking_mode_label}",
            api_key,
        )
    )
    print(f"Planned runs: {len(plan)} total ({skipped} already completed, {len(pending)} to run)")
    print(f"request pin: {json.dumps(request_pin, sort_keys=True)}")
    print(f"network: {scrub_secret(_format_cmd_for_display(build_network_create_command(net_name)), api_key)}")
    print(
        f"proxy:   {scrub_secret(_format_cmd_for_display(build_proxy_command(proxy_name, net_name, image, upstream_url=upstream.raw, pin=request_pin)), api_key)}"
    )
    print(
        f"connect: {scrub_secret(_format_cmd_for_display(build_network_connect_command('bridge', proxy_name)), api_key)}"
    )

    for spec in plan:
        key = (spec.setup, spec.task, spec.pass_num)
        if key in completed_keys:
            print(f"[SKIP] {spec.setup} / {spec.task} / pass {spec.pass_num}")
            continue
        print(f"[RUN]  {spec.setup} / {spec.task} / pass {spec.pass_num}")
        setup_dir = setups_dir / spec.setup
        if (setup_dir / "hooks" / "setup.sh").is_file():
            hook_cmd = build_hook_command(
                make_container_name("hook", spec.setup, spec.task, spec.pass_num, "dryrun"),
                setup_dir,
                Path("<fresh-agent-dir>"),
                image,
                pids_limit=pids_limit,
                resolve=False,
            )
            print(f"  hook:  {scrub_secret(_format_cmd_for_display(hook_cmd), api_key)}")
        agent_cmd = build_agent_command(
            make_container_name("agent", spec.setup, spec.task, spec.pass_num, "dryrun"),
            Path("<workspace-copy>"),
            setup_dir,
            Path("<fresh-agent-dir>"),
            image,
            model_id,
            prompts[spec.task],
            thinking=thinking,
            network_name=net_name,
            pids_limit=pids_limit,
            memory=memory,
            cpus=cpus,
            resolve=False,
        )
        print(
            f"  agent: {scrub_secret(_format_cmd_for_display(agent_cmd, prompts[spec.task]), api_key)}"
        )
        grade_cmd = build_grade_command(
            make_container_name("grade", spec.setup, spec.task, spec.pass_num, "dryrun"),
            Path("<grade-staging>"),
            image,
            pids_limit=pids_limit,
            memory=memory,
            cpus=cpus,
            resolve=False,
        )
        print(f"  grade: {scrub_secret(_format_cmd_for_display(grade_cmd), api_key)}")
    print(f"teardown: docker rm -f {proxy_name}; docker network rm {net_name}")


@dataclass(frozen=True)
class SetupReportEntry:
    """Static setup inspection metrics extracted from the first provider request."""

    setup: str
    system_prompt_chars: int
    est_tokens: int
    tools: int
    tool_schema_chars: int
    tool_names: tuple[str, ...]
    skills: int
    skills_source: str
    packages: tuple[str, ...]
    system_prompt_text: str
    thinking: Optional[dict[str, Any]] = None
    reasoning_effort: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize entry for --report-json (never includes headers or credentials)."""
        doc: dict[str, Any] = {
            "setup": self.setup,
            "system_prompt_chars": self.system_prompt_chars,
            "est_tokens": self.est_tokens,
            "tools": self.tools,
            "tool_schema_chars": self.tool_schema_chars,
            "tool_names": list(self.tool_names),
            "skills": self.skills,
            "skills_source": self.skills_source,
            "packages": list(self.packages),
            "system_prompt_text": self.system_prompt_text,
        }
        if self.thinking is not None:
            doc["thinking"] = self.thinking
        if self.reasoning_effort is not None:
            doc["reasoning_effort"] = self.reasoning_effort
        return doc


def build_report_probe_command(
    container_name: str,
    workspace_dir: Path,
    setup_dir: Path,
    agent_dir: Path,
    image: str,
    model_id: str,
    *,
    network_name: str,
    pids_limit: int = DEFAULT_PIDS_LIMIT,
    resolve: bool = True,
) -> list[str]:
    """Build docker run argv for a hardened internal-network report probe container."""
    return [
        "docker",
        "run",
        "--rm",
        "--name",
        container_name,
        "--network",
        network_name,
        *_hardening_flags(pids_limit=pids_limit),
        *_host_user_args(),
        "-e",
        "HOME=/pi-agent",
        "-e",
        "EVAL_API_KEY",
        "-w",
        "/workspace",
        "--mount",
        _bind_mount_arg(workspace_dir, "/workspace", readonly=False, resolve=resolve),
        "--mount",
        _bind_mount_arg(setup_dir, "/pi-setup", readonly=True, resolve=resolve),
        "--mount",
        _bind_mount_arg(agent_dir, "/pi-agent", readonly=False, resolve=resolve),
        image,
        "bash",
        "/usr/local/bin/eval-agent",
        "--model",
        f"eval/{model_id}",
        "--",
        "probe",
    ]


def _check_docker_and_image(image: str, secret: Optional[str] = None) -> None:
    try:
        info_proc = subprocess.run(
            [_docker_bin(), "info"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except OSError as exc:
        raise ConfigError(f"Docker CLI could not be executed: {exc}") from exc
    if info_proc.returncode != 0:
        detail = scrub_secret(
            info_proc.stderr.strip() or info_proc.stdout.strip(), secret
        )
        raise ConfigError(f"Docker daemon is not available: {detail}")

    inspect_proc = subprocess.run(
        [_docker_bin(), "image", "inspect", image],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if inspect_proc.returncode != 0:
        raise ConfigError(f"Docker image not found: {image}")


def _extract_system_prompt_text(payload: dict[str, Any]) -> str:
    messages = payload.get("messages")
    if not isinstance(messages, list):
        return ""
    parts: list[str] = []
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("role") != "system":
            continue
        content = msg.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            text_chunks = [
                str(item.get("text", ""))
                for item in content
                if isinstance(item, dict) and item.get("type") == "text"
            ]
            if text_chunks:
                parts.append("".join(text_chunks))
            else:
                parts.append(json.dumps(content))
        elif content is not None:
            parts.append(json.dumps(content))
    return "\n".join(parts)


def count_skills_from_prompt_or_dir(
    system_prompt_text: str, agent_dir: Optional[Path]
) -> tuple[int, str]:
    """Count offered skills from <available_skills> or fall back to skills/*/SKILL.md."""
    block_match = re.search(
        r"<available_skills>(.*?)</available_skills>",
        system_prompt_text,
        flags=re.DOTALL,
    )
    if block_match is not None:
        skill_tags = re.findall(r"<skill>", block_match.group(1))
        return len(skill_tags), "prompt"

    if agent_dir is not None:
        skills_dir = agent_dir / "skills"
        if skills_dir.is_dir():
            count = sum(1 for p in skills_dir.glob("*/SKILL.md") if p.is_file())
            return count, "agent_dir"
    return 0, "agent_dir"


def _read_setup_packages(agent_dir: Path, setup_dir: Path) -> tuple[str, ...]:
    for candidate in (agent_dir / "settings.json", setup_dir / "settings.json"):
        if candidate.is_file():
            data = _load_plain_json_object(candidate, f"settings.json ({candidate})")
            pkgs = data.get("packages")
            if isinstance(pkgs, list):
                return tuple(str(item) for item in pkgs)
            return ()
    return ()


def parse_captured_request(
    setup: str,
    payload: dict[str, Any],
    agent_dir: Optional[Path] = None,
    packages: Sequence[str] = (),
) -> SetupReportEntry:
    """Parse system prompt, tool schemas, and skills count from a captured request."""
    system_prompt_text = _extract_system_prompt_text(payload)
    system_prompt_chars = len(system_prompt_text)
    est_tokens = system_prompt_chars // 4

    raw_tools = payload.get("tools")
    tools_list = raw_tools if isinstance(raw_tools, list) else []
    tool_schema_chars = len(json.dumps(tools_list))
    tool_names: list[str] = []
    for item in tools_list:
        if not isinstance(item, dict):
            continue
        fn = item.get("function")
        if isinstance(fn, dict) and isinstance(fn.get("name"), str):
            tool_names.append(fn["name"])
        elif isinstance(item.get("name"), str):
            tool_names.append(item["name"])

    skills_count, skills_source = count_skills_from_prompt_or_dir(
        system_prompt_text, agent_dir
    )
    raw_thinking = payload.get("thinking")
    thinking = raw_thinking if isinstance(raw_thinking, dict) else None
    raw_effort = payload.get("reasoning_effort")
    reasoning_effort = raw_effort if isinstance(raw_effort, str) else None
    return SetupReportEntry(
        setup=setup,
        system_prompt_chars=system_prompt_chars,
        est_tokens=est_tokens,
        tools=len(tools_list),
        tool_schema_chars=tool_schema_chars,
        tool_names=tuple(tool_names),
        skills=skills_count,
        skills_source=skills_source,
        packages=tuple(packages),
        system_prompt_text=system_prompt_text,
        thinking=thinking,
        reasoning_effort=reasoning_effort,
    )


def format_setup_report_table(entries: Sequence[SetupReportEntry]) -> str:
    """Format static setup report entries as a Markdown table."""
    lines = [
        "| Setup | System Chars | Est. Tokens | Tools | Tool Schema Chars | Skills | Packages | Thinking |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for entry in entries:
        pkgs_str = ", ".join(entry.packages) if entry.packages else "none"
        thinking_type = (
            entry.thinking.get("type") if isinstance(entry.thinking, dict) else None
        )
        thinking_cell = (
            thinking_type if isinstance(thinking_type, str) and thinking_type else "-"
        )
        lines.append(
            f"| {entry.setup} | {entry.system_prompt_chars} | {entry.est_tokens} | "
            f"{entry.tools} | {entry.tool_schema_chars} | "
            f"{entry.skills} ({entry.skills_source}) | {pkgs_str} | {thinking_cell} |"
        )
    return "\n".join(lines)


def write_setup_report_json(
    report_path: Path, entries: Sequence[SetupReportEntry]
) -> None:
    """Atomically write static setup report JSON without headers or credentials."""
    report_path.parent.mkdir(parents=True, exist_ok=True)
    doc = {"setups": [entry.to_dict() for entry in entries]}
    fd, temp_name = tempfile.mkstemp(
        dir=str(report_path.parent),
        prefix=f".{report_path.name}.",
        suffix=".tmp",
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(doc, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, report_path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


def run_setup_report(
    *,
    setups: Sequence[str],
    setups_dir: Path,
    image: str,
    model_id: str,
    template_path: Optional[Path],
    tracker: ActiveContainerTracker,
    timeout_sec: int = DEFAULT_REPORT_TIMEOUT,
    base_path: str = "/v1",
    pids_limit: int = DEFAULT_PIDS_LIMIT,
    hook_timeout_sec: int = DEFAULT_HOOK_TIMEOUT,
    thinking_mode: Optional[str] = None,
) -> list[SetupReportEntry]:
    """Probe each setup via an internal-network capture proxy without model calls."""
    for setup in setups:
        validate_setup(setups_dir / setup)
    dummy_key = f"report-dummy-{uuid.uuid4().hex}"
    _check_docker_and_image(image, secret=dummy_key)

    normalized_base_path = base_path.rstrip("/")
    if normalized_base_path == "/":
        normalized_base_path = ""
    proxy_base_url = f"http://{PROXY_ALIAS}:{PROXY_PORT}{normalized_base_path}"
    entries: list[SetupReportEntry] = []

    for setup in setups:
        setup_dir = setups_dir / setup
        setup_models_path = setup_dir / "models.json"
        models_doc = generate_models_json(
            base_url=proxy_base_url,
            model_id=model_id,
            setup_models_path=setup_models_path if setup_models_path.exists() else None,
            template_path=template_path,
            thinking_mode=thinking_mode,
        )
        temp_root = Path(
            tempfile.mkdtemp(prefix=f"pi_eval_report_{_sanitize_name_part(setup)}_")
        )
        session: Optional[ProxySession] = None
        try:
            workspace_dir = temp_root / "workspace"
            agent_dir = temp_root / "pi-agent"
            capture_dir = temp_root / "capture"
            workspace_dir.mkdir(parents=True, exist_ok=True)
            agent_dir.mkdir(parents=True, exist_ok=True)
            capture_dir.mkdir(parents=True, exist_ok=True)
            (agent_dir / "models.json").write_text(
                json.dumps(models_doc, indent=2) + "\n", encoding="utf-8"
            )

            hook_script = setup_dir / "hooks" / "setup.sh"
            if hook_script.is_file():
                hook_name = make_container_name("report-hook", setup, "probe", 1)
                hook_cmd = build_hook_command(
                    hook_name,
                    setup_dir,
                    agent_dir,
                    image,
                    pids_limit=pids_limit,
                )
                hook_out = temp_root / "hook.log"
                hook_err = temp_root / "hook.stderr.log"
                effective_hook_timeout = hook_timeout_sec if hook_timeout_sec > 0 else None
                hook_rc, hook_timed_out, _, _ = _run_container_streaming(
                    hook_cmd,
                    hook_name,
                    hook_out,
                    hook_err,
                    timeout_sec=effective_hook_timeout,
                    secret=dummy_key,
                    tracker=tracker,
                    collect_stdout=False,
                )
                if hook_timed_out or hook_rc != 0:
                    detail = ""
                    if hook_err.is_file():
                        detail = scrub_secret(
                            hook_err.read_text(encoding="utf-8", errors="replace").strip(),
                            dummy_key,
                        )
                    reason = (
                        f"timed out after {hook_timeout_sec}s"
                        if hook_timed_out
                        else f"exit {hook_rc}"
                    )
                    raise ConfigError(
                        f"Setup hook failed for {setup} ({reason}): {detail}"
                    )

            packages = _read_setup_packages(agent_dir, setup_dir)
            session = ProxySession(
                image=image,
                tracker=tracker,
                mode="capture",
                api_key=dummy_key,
                base_path=normalized_base_path or "/",
                capture_dir=capture_dir,
            )
            session.start()

            capture_file = capture_dir / "request.json"
            cname = make_container_name("report", setup, "probe", 1)
            cmd = _resolve_docker_cmd(
                build_report_probe_command(
                    cname,
                    workspace_dir,
                    setup_dir,
                    agent_dir,
                    image,
                    model_id,
                    network_name=session.network_name,
                    pids_limit=pids_limit,
                )
            )
            probe_env = make_agent_env(dummy_key=dummy_key)
            out_log = temp_root / "probe.stdout.log"
            err_log = temp_root / "probe.stderr.log"
            captured = False
            with out_log.open("wb") as out_handle, err_log.open("wb") as err_handle:
                proc = subprocess.Popen(
                    cmd,
                    env=probe_env,
                    stdin=subprocess.DEVNULL,
                    stdout=out_handle,
                    stderr=err_handle,
                )
                tracker.set(cname, proc)
                try:
                    deadline = time.monotonic() + timeout_sec
                    while time.monotonic() < deadline:
                        if capture_file.is_file():
                            captured = True
                            break
                        if proc.poll() is not None:
                            captured = capture_file.is_file()
                            break
                        time.sleep(STREAM_POLL_INTERVAL_SEC)
                finally:
                    docker_kill_container(cname)
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            pass
                    tracker.set(None, None)

            if not captured:
                err_detail = err_log.read_text(encoding="utf-8", errors="replace").strip()
                out_detail = out_log.read_text(encoding="utf-8", errors="replace").strip()
                if not err_detail and out_detail:
                    err_detail = out_detail[-1000:]
                detail = scrub_secret(err_detail, dummy_key)
                raise ConfigError(
                    f"Static setup report did not capture a request for {setup} "
                    f"within {timeout_sec}s. {detail}".strip()
                )

            try:
                payload = json.loads(capture_file.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ConfigError(
                    f"Static setup report capture failed for {setup}: {exc}"
                ) from exc
            if not isinstance(payload, dict):
                raise ConfigError(
                    f"Static setup report capture failed for {setup}: invalid JSON object"
                )
            entries.append(
                parse_captured_request(
                    setup=setup,
                    payload=payload,
                    agent_dir=agent_dir,
                    packages=packages,
                )
            )
        finally:
            if session is not None:
                session.stop(save_logs=False)
            shutil.rmtree(temp_root, ignore_errors=True)
    return entries


def build_arg_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="Benchmark custom pi setups against stock-pi inside isolated Docker containers."
    )
    parser.add_argument(
        "--passes",
        type=int,
        default=DEFAULT_PASSES,
        help=f"Number of passes per task (default: {DEFAULT_PASSES})",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT,
        help=f"Agent container timeout in seconds (default: {DEFAULT_TIMEOUT})",
    )
    parser.add_argument(
        "--setups-dir",
        type=Path,
        default=DEFAULT_SETUPS_DIR,
        help=f"Directory containing setup subdirectories (default: {DEFAULT_SETUPS_DIR})",
    )
    parser.add_argument(
        "--tasks-dir",
        type=Path,
        default=DEFAULT_TASKS_DIR,
        help=f"Directory containing task subdirectories (default: {DEFAULT_TASKS_DIR})",
    )
    parser.add_argument(
        "--results",
        type=Path,
        default=DEFAULT_RESULTS_PATH,
        help=f"CSV results path (default: {DEFAULT_RESULTS_PATH})",
    )
    parser.add_argument(
        "--summary-only",
        action="store_true",
        help="Print the summary table from existing results CSV and exit",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate setups, tasks, and plan without calling Docker or a model",
    )
    parser.add_argument(
        "--report-setups",
        action="store_true",
        help="Capture and print static system prompt, tool, and skill overhead per setup",
    )
    parser.add_argument(
        "--report-json",
        type=Path,
        default=None,
        help="Optional path to write full JSON output for --report-setups",
    )
    parser.add_argument(
        "--setups",
        default="all",
        help="Comma-separated setup names or 'all' (default: all)",
    )
    parser.add_argument(
        "--tasks",
        default="all",
        help="Comma-separated task names or 'all' (default: all)",
    )
    parser.add_argument(
        "--image",
        default=DEFAULT_IMAGE,
        help=f"Docker image name (default: {DEFAULT_IMAGE})",
    )
    parser.add_argument(
        "--grade-timeout",
        type=int,
        default=DEFAULT_GRADE_TIMEOUT,
        help=f"Grading container timeout in seconds (default: {DEFAULT_GRADE_TIMEOUT})",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=DEFAULT_MAX_TOKENS,
        help=f"Per-run token budget cap (0 disables cap; default: {DEFAULT_MAX_TOKENS})",
    )
    parser.add_argument(
        "--pids-limit",
        type=int,
        default=DEFAULT_PIDS_LIMIT,
        help=f"Container PID limit (0 disables limit; default: {DEFAULT_PIDS_LIMIT})",
    )
    parser.add_argument(
        "--memory",
        type=str,
        default=None,
        help="Optional Docker memory limit for agent and grading containers (sets equal --memory-swap)",
    )
    parser.add_argument(
        "--cpus",
        type=str,
        default=None,
        help="Optional Docker CPU quota for agent and grading containers",
    )
    parser.add_argument(
        "--hook-timeout",
        type=int,
        default=DEFAULT_HOOK_TIMEOUT,
        help=f"Setup hook timeout in seconds (0 disables timeout; default: {DEFAULT_HOOK_TIMEOUT})",
    )
    parser.add_argument(
        "--thinking",
        choices=THINKING_LEVELS,
        default=None,
        help="Optional thinking level passed to pi via --thinking",
    )
    parser.add_argument(
        "--thinking-mode",
        choices=THINKING_MODES,
        default=None,
        help="Optional vendor thinking switch added to samplingParams.thinking on the generated eval model entry",
    )
    parser.add_argument(
        "--models-template",
        type=Path,
        default=None,
        help="Optional models.json template with {{EVAL_BASE_URL}}, {{EVAL_MODEL}}, {{EVAL_API_KEY}}",
    )
    parser.add_argument(
        "--keep-workdirs",
        action="store_true",
        help="Keep per-run temporary workspace and agent directories for debugging",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entry point."""
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    api_key = os.environ.get("EVAL_API_KEY", "").strip()
    base_url = os.environ.get("EVAL_BASE_URL", "").strip() or DEFAULT_BASE_URL
    model_id = os.environ.get("EVAL_MODEL", "").strip() or DEFAULT_MODEL

    try:
        if args.passes < 1:
            raise ConfigError("--passes must be at least 1")
        if args.timeout < 1:
            raise ConfigError("--timeout must be at least 1")
        if args.grade_timeout < 1:
            raise ConfigError("--grade-timeout must be at least 1")
        if args.max_tokens < 0:
            raise ConfigError("--max-tokens must be 0 or greater")
        pids_limit = validate_pids_limit(args.pids_limit)
        memory_limit = validate_memory_limit(args.memory)
        cpus_limit = validate_cpus_limit(args.cpus)
        hook_timeout = validate_hook_timeout(args.hook_timeout)
        idle_timeout_sec = parse_optional_idle_timeout_sec(
            os.environ.get("EVAL_PROXY_IDLE_TIMEOUT_SEC")
        )
        if args.report_json is not None and not args.report_setups:
            raise ConfigError("--report-json requires --report-setups")

        if args.report_setups:
            setup_filter = parse_filter_arg(args.setups)
            setups = discover_setups(args.setups_dir, setup_filter)
            upstream = parse_upstream_url(base_url)
            if args.models_template is not None:
                load_models_template(
                    args.models_template, upstream.proxy_base_url, model_id, args.thinking_mode
                )
            tracker = ActiveContainerTracker()
            prev_sigterm = None
            if hasattr(signal, "SIGTERM"):
                def _sigterm_report(_signum: int, _frame: Any) -> None:
                    raise KeyboardInterrupt()
                prev_sigterm = signal.signal(signal.SIGTERM, _sigterm_report)
            try:
                entries = run_setup_report(
                    setups=setups,
                    setups_dir=args.setups_dir,
                    image=args.image,
                    model_id=model_id,
                    template_path=args.models_template,
                    tracker=tracker,
                    base_path=upstream.base_path,
                    pids_limit=pids_limit,
                    hook_timeout_sec=hook_timeout,
                    thinking_mode=args.thinking_mode,
                )
            except KeyboardInterrupt:
                tracker.cleanup()
                print("\nInterrupted; cleaned up active container.", file=sys.stderr)
                return 130
            except BaseException:
                tracker.cleanup()
                raise
            finally:
                if prev_sigterm is not None and hasattr(signal, "SIGTERM"):
                    signal.signal(signal.SIGTERM, prev_sigterm)
            if args.report_json is not None:
                write_setup_report_json(args.report_json, entries)
            print(format_setup_report_table(entries))
            return 0

        existing_rows, completed_keys, had_torn_last_line = _read_results_with_status(
            args.results
        )

        if args.summary_only:
            if not existing_rows:
                print(f"No results found in {args.results}.")
                return 0
            print(format_summary(existing_rows))
            return 0

        upstream = parse_upstream_url(base_url)
        pricing = load_pricing_from_env()
        setup_filter = parse_filter_arg(args.setups)
        task_filter = parse_filter_arg(args.tasks)
        setups = discover_setups(args.setups_dir, setup_filter)
        tasks = discover_tasks(args.tasks_dir, task_filter)
        plan = build_plan(setups, tasks, args.passes)

        if args.dry_run:
            run_dry_run(
                plan=plan,
                completed_keys=completed_keys,
                setups_dir=args.setups_dir,
                tasks_dir=args.tasks_dir,
                image=args.image,
                base_url=upstream.raw,
                model_id=model_id,
                thinking=args.thinking,
                timeout_sec=args.timeout,
                grade_timeout_sec=args.grade_timeout,
                template_path=args.models_template,
                api_key=api_key or None,
                pids_limit=pids_limit,
                memory=memory_limit,
                cpus=cpus_limit,
                hook_timeout_sec=hook_timeout,
                thinking_mode=args.thinking_mode,
            )
            return 0

        if not api_key:
            raise ConfigError(
                "EVAL_API_KEY environment variable is required unless --summary-only or --dry-run is set."
            )

        if args.models_template is not None:
            load_models_template(
                args.models_template, upstream.proxy_base_url, model_id, args.thinking_mode
            )
        for setup in setups:
            validate_setup(args.setups_dir / setup)
        for task in tasks:
            validate_task(args.tasks_dir / task)

        pending = [
            spec
            for spec in plan
            if (spec.setup, spec.task, spec.pass_num) not in completed_keys
        ]
        if not pending:
            print("All planned runs are already completed.")
            if existing_rows:
                print(format_summary(existing_rows))
            return 0

        tracker = ActiveContainerTracker()
        prev_sigterm = None
        if hasattr(signal, "SIGTERM"):
            def _sigterm_handler(_signum: int, _frame: Any) -> None:
                raise KeyboardInterrupt()
            prev_sigterm = signal.signal(signal.SIGTERM, _sigterm_handler)

        had_error = False
        proxy_session: Optional[ProxySession] = None
        try:
            pi_version = run_preflight(
                image=args.image,
                base_url=upstream.raw,
                model_id=model_id,
                template_path=args.models_template,
                api_key=api_key,
                tracker=tracker,
                pids_limit=pids_limit,
            )

            request_pin = build_request_pin(
                generate_models_json(
                    base_url=upstream.proxy_base_url,
                    model_id=model_id,
                    template_path=args.models_template,
                    thinking_mode=args.thinking_mode,
                ),
                model_id,
                thinking=args.thinking,
            )
            print(f"[eval_runner] request pin: {json.dumps(request_pin, sort_keys=True)}", flush=True)

            proxy_session = ProxySession(
                image=args.image,
                tracker=tracker,
                mode="proxy",
                upstream=upstream,
                api_key=api_key,
                idle_timeout_sec=idle_timeout_sec,
                logs_dir=DEFAULT_LOGS_DIR,
                pin=request_pin,
            )
            proxy_session.start()

            if had_torn_last_line:
                rewrite_clean_results(args.results, existing_rows, secret=api_key)

            thinking_mode_label = args.thinking_mode or "default"
            for spec in pending:
                proxy_session.ensure_alive()
                print(
                    f"Running {spec.setup} / {spec.task} / pass {spec.pass_num} "
                    f"(thinking_mode={thinking_mode_label})...",
                    flush=True,
                )
                row = execute_single_run(
                    spec,
                    setups_dir=args.setups_dir,
                    tasks_dir=args.tasks_dir,
                    logs_dir=DEFAULT_LOGS_DIR,
                    image=args.image,
                    base_url=upstream.raw,
                    model_id=model_id,
                    thinking=args.thinking,
                    timeout_sec=args.timeout,
                    grade_timeout_sec=args.grade_timeout,
                    template_path=args.models_template,
                    keep_workdirs=args.keep_workdirs,
                    api_key=api_key,
                    tracker=tracker,
                    pricing=pricing,
                    pi_version=pi_version,
                    max_tokens=args.max_tokens,
                    network_name=proxy_session.network_name,
                    pids_limit=pids_limit,
                    memory=memory_limit,
                    cpus=cpus_limit,
                    hook_timeout_sec=hook_timeout,
                    thinking_mode=args.thinking_mode,
                )
                append_result_row(args.results, row, secret=api_key)
                existing_rows.append(row)
                if row.status == "error":
                    had_error = True
                status_label = (
                    f"{row.status}: {row.error_detail}" if row.error_detail else row.status
                )
                print(
                    f"  -> {status_label} ({row.duration_sec:.1f}s, "
                    f"in={row.input_tokens}, out={row.output_tokens})",
                    flush=True,
                )
        except KeyboardInterrupt:
            tracker.cleanup()
            print("\nInterrupted; cleaned up active container.", file=sys.stderr)
            return 130
        except BaseException:
            if proxy_session is not None:
                proxy_session.stop(save_logs=True)
            tracker.cleanup()
            raise
        finally:
            if proxy_session is not None:
                proxy_session.stop(save_logs=True)
            if prev_sigterm is not None and hasattr(signal, "SIGTERM"):
                signal.signal(signal.SIGTERM, prev_sigterm)

        print()
        print(format_summary(existing_rows))
        return 1 if had_error else 0

    except ConfigError as exc:
        print(f"Configuration error: {scrub_secret(str(exc), api_key or None)}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
