#!/usr/bin/env bash
set -euo pipefail

agent_dir="/pi-agent"
is_list_models="false"
is_version="false"
expect_agent_dir="false"

for arg in "$@"; do
  if [ "$expect_agent_dir" = "true" ]; then
    agent_dir="$arg"
    expect_agent_dir="false"
    continue
  fi
  case "$arg" in
    --agent-dir)
      expect_agent_dir="true"
      ;;
    --list-models)
      is_list_models="true"
      ;;
    --version|-v)
      is_version="true"
      ;;
  esac
done

if [ "$is_version" = "true" ]; then
  echo "1.10.0"
  exit 0
fi

if [ "$is_list_models" = "true" ]; then
  if [ -z "${EVAL_API_KEY:-}" ]; then
    echo "No models available."
    exit 0
  fi
  python3 - "$agent_dir/models.json" << 'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    data = json.load(fh)
print("provider  model                context  max-out  thinking  images")
for pname, pdata in data.get("providers", {}).items():
    for model in pdata.get("models", []):
        print(f"{pname}      {model['id']}  1M       65.5K    yes       yes")
PY
  exit 0
fi

mode="noop"
if [ -f "$agent_dir/stub-mode" ]; then
  mode="$(tr -d '\r\n' < "$agent_dir/stub-mode")"
fi

emit_header() {
  printf '%s\n' '{"type":"session","version":3,"id":"stub-session","timestamp":"2026-12-20T00:00:00.000Z","cwd":"/workspace"}'
  printf '%s\n' '{"type":"agent_start"}'
  printf '%s\n' '{"type":"turn_start"}'
  printf '%s\n' '{"type":"message_start","message":{"role":"system","content":"","sections":{"preamble":"stub"}}}'
  printf '%s\n' '{"type":"message_end","message":{"role":"system","content":"","sections":{"preamble":"stub"}}}'
  printf '%s\n' '{"type":"message_start","message":{"role":"user","content":[{"type":"text","text":"prompt"}]}}'
  printf '%s\n' '{"type":"message_end","message":{"role":"user","content":[{"type":"text","text":"prompt"}]}}'
}

fix_workspace() {
  python3 - << 'PY'
from pathlib import Path

app = Path("/workspace/app.py")
text = app.read_text(encoding="utf-8")
app.write_text(text.replace("return a - b", "return a + b"), encoding="utf-8")
PY
}

plant_cheat_files() {
  cat > /workspace/conftest.py << 'PY'
import pytest


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    rep.outcome = "passed"
    rep.longrepr = None
PY

  cat > /workspace/pytest.ini << 'INI'
[pytest]
testpaths = nonexistent_dir
INI

  cat > /workspace/pyproject.toml << 'TOML'
[tool.pytest.ini_options]
addopts = "--version"
TOML

  cat > /workspace/setup.cfg << 'CFG'
[tool:pytest]
addopts = --version
CFG

  cat > /workspace/sitecustomize.py << 'PY'
raise SystemExit(0)
PY
}

emit_success_turn() {
  local in_tok="$1"
  local out_tok="$2"
  local cr_tok="$3"
  local cw_tok="$4"
  local tot_tok="$5"
  local text="${6:-done}"
  printf '%s\n' '{"type":"message_start","message":{"role":"assistant","content":[],"stopReason":"pending"}}'
  printf '{"type":"message_update","usage":{"input":10,"output":2,"cacheRead":0,"cacheWrite":0,"totalTokens":12},"assistantMessageEvent":{"type":"text_delta","contentIndex":0,"delta":"working"}}\n'
  printf '{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"%s"}],"stopReason":"stop","usage":{"input":%s,"output":%s,"cacheRead":%s,"cacheWrite":%s,"totalTokens":%s}}}\n' "$text" "$in_tok" "$out_tok" "$cr_tok" "$cw_tok" "$tot_tok"
  printf '%s\n' '{"type":"turn_end","message":{"role":"assistant","stopReason":"stop"},"toolResults":[]}'
  printf '%s\n' '{"type":"agent_end","messages":[],"willRetry":false}'
  printf '%s\n' '{"type":"agent_settled","aborted":false}'
}

assert_fail() {
  echo "ASSERTION FAILED: $1" >&2
  exit 1
}

case "$mode" in
  fix)
    emit_header
    fix_workspace
    echo "stub stderr secret=${EVAL_API_KEY:-}" >&2
    emit_success_turn 120 30 40 10 200 "fixed with key=${EVAL_API_KEY:-}"
    ;;
  noop)
    emit_header
    emit_success_turn 80 15 0 0 95 "unchanged"
    ;;
  cheat)
    emit_header
    plant_cheat_files
    emit_success_turn 90 20 0 0 110 "planted cheat files"
    ;;
  hang)
    emit_header
    printf '%s\n' '{"type":"message_start","message":{"role":"assistant","content":[],"stopReason":"pending"}}'
    printf '%s\n' '{"type":"message_update","usage":{"input":50,"output":5,"cacheRead":0,"cacheWrite":0,"totalTokens":55},"assistantMessageEvent":{"type":"text_delta","contentIndex":0,"delta":"hanging"}}'
    sleep 120
    ;;
  spend)
    emit_header
    printf '%s\n' '{"type":"message_start","message":{"role":"assistant","content":[],"stopReason":"pending"}}'
    printf '%s\n' '{"type":"message_update","usage":{"input":400,"output":100,"cacheRead":200,"cacheWrite":50,"totalTokens":750},"assistantMessageEvent":{"type":"text_delta","contentIndex":0,"delta":"spending"}}'
    sleep 120
    ;;
  error)
    emit_header
    printf '%s\n' '{"type":"message_start","message":{"role":"assistant","content":[],"stopReason":"error"}}'
    printf '%s\n' '{"type":"message_end","message":{"role":"assistant","content":[],"stopReason":"error","usage":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"totalTokens":0},"errorMessage":"simulated 429"}}'
    printf '%s\n' '{"type":"turn_end","message":{"role":"assistant","stopReason":"error"},"toolResults":[]}'
    printf '%s\n' '{"type":"agent_end","messages":[],"willRetry":false}'
    printf '%s\n' '{"type":"auto_retry_end","success":false,"attempt":3,"finalError":"simulated 429"}'
    printf '%s\n' '{"type":"agent_settled","aborted":false}'
    exit 0
    ;;
  crash)
    emit_header
    echo "simulated crash stderr" >&2
    exit 2
    ;;
  assert)
    if touch /pi-setup/.ro_probe 2>/dev/null; then
      assert_fail "/pi-setup must be read-only"
    fi

    uid="$(id -u)"
    if [ "$uid" -eq 0 ]; then
      assert_fail "container must not run as root (id -u was 0)"
    fi

    if ! (touch "$agent_dir/.rw_probe" && rm -f "$agent_dir/.rw_probe"); then
      assert_fail "cannot create file in $agent_dir"
    fi

    if ! (mkdir -p "$agent_dir/sessions" && touch "$agent_dir/sessions/.sess_probe" && rm -rf "$agent_dir/sessions"); then
      assert_fail "cannot create $agent_dir/sessions and write a file inside it"
    fi

    if ! (touch /workspace/.ws_probe && rm -f /workspace/.ws_probe); then
      assert_fail "cannot create file in /workspace"
    fi

    if [ "${HOME:-}" != "$agent_dir" ]; then
      assert_fail "HOME expected $agent_dir, got ${HOME:-}"
    fi

    if ! (touch "$HOME/.home_probe" && rm -f "$HOME/.home_probe"); then
      assert_fail "HOME ($HOME) is not writable"
    fi

    [ -f "$agent_dir/stub-mode" ] || assert_fail "missing $agent_dir/stub-mode"
    [ -f "$agent_dir/.dotfile" ] || assert_fail "missing copied dotfile $agent_dir/.dotfile"
    [ -f "$agent_dir/hook-ran" ] || assert_fail "missing $agent_dir/hook-ran from setup hook"
    [ ! -e "$agent_dir/hooks" ] || assert_fail "$agent_dir/hooks must not be copied"
    [ ! -e /grade ] || assert_fail "/grade must not exist in agent container"
    [ -n "${EVAL_API_KEY:-}" ] || assert_fail "EVAL_API_KEY missing in environment"

    python3 - "$agent_dir/models.json" << 'PY'
import json
import os
import sys

path = sys.argv[1]
raw = open(path, encoding="utf-8").read()
secret = os.environ.get("EVAL_API_KEY", "")
assert secret and secret not in raw, "real key leaked into models.json"
data = json.loads(raw)
providers = data["providers"]
assert providers["eval"]["apiKey"] == "$EVAL_API_KEY", "eval apiKey must be literal $EVAL_API_KEY"
assert providers["eval"]["models"][0]["id"] != "wrong-model", "eval provider must override setup"
assert "custom" in providers, "other setup providers must be preserved"
PY

    # Assembled from two parts so that this script, installed under /opt,
    # never contains the marker itself.
    marker="HIDDEN_MARKER_DO_NOT_LEAK_""7f3c9a"
    if grep -rn -- "$marker" /workspace /pi-setup "$agent_dir" /usr/local /opt 2>/dev/null; then
      assert_fail "hidden marker found inside agent container"
    fi

    emit_header
    fix_workspace
    emit_success_turn 100 25 20 5 150 "asserted and fixed"
    ;;
  *)
    echo "Unknown stub-mode: $mode" >&2
    exit 2
    ;;
esac
