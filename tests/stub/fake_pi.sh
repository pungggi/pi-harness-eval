#!/usr/bin/env bash
set -euo pipefail

agent_dir="/pi-agent"
is_list_models="false"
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
  esac
done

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
  hang)
    emit_header
    printf '%s\n' '{"type":"message_start","message":{"role":"assistant","content":[],"stopReason":"pending"}}'
    printf '%s\n' '{"type":"message_update","usage":{"input":50,"output":5,"cacheRead":0,"cacheWrite":0,"totalTokens":55},"assistantMessageEvent":{"type":"text_delta","contentIndex":0,"delta":"hanging"}}'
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
      echo "ASSERTION FAILED: /pi-setup is writable" >&2
      exit 1
    fi
    touch "$agent_dir/.rw_probe" && rm -f "$agent_dir/.rw_probe"
    test -f "$agent_dir/stub-mode"
    test -f "$agent_dir/.dotfile"
    test -f "$agent_dir/hook-ran"
    test ! -e "$agent_dir/hooks"
    test ! -e /grade
    test "$(id -u)" -ne 0
    test "${HOME:-}" = "$agent_dir"
    touch "$HOME/.home_probe" && rm -f "$HOME/.home_probe"
    test -n "${EVAL_API_KEY:-}"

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

    if grep -rn "HIDDEN_MARKER_DO_NOT_LEAK_7f3c9a" /workspace /pi-setup "$agent_dir" /usr/local /opt 2>/dev/null; then
      echo "ASSERTION FAILED: hidden marker found inside agent container" >&2
      exit 1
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
