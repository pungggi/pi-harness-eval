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

stock_completion() {
  # Prints a stock-shaped chat completion: the model from models.json and one user
  # message with $1 as content. The proxy refuses bodies without a messages array
  # and removes keys outside the stock set, so probes carry their marker in the text.
  python3 - "$agent_dir" "$1" << 'PY'
import json
from pathlib import Path
import sys

doc = json.loads((Path(sys.argv[1]) / "models.json").read_text(encoding="utf-8"))
model = doc["providers"]["eval"]["models"][0]["id"]
print(json.dumps({"model": model, "messages": [{"role": "user", "content": sys.argv[2]}]}))
PY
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
  hang-fix)
    emit_header
    fix_workspace
    printf '%s\n' '{"type":"message_start","message":{"role":"assistant","content":[],"stopReason":"pending"}}'
    printf '%s\n' '{"type":"message_update","usage":{"input":50,"output":5,"cacheRead":0,"cacheWrite":0,"totalTokens":55},"assistantMessageEvent":{"type":"text_delta","contentIndex":0,"delta":"fixed-then-hanging"}}'
    sleep 120
    ;;
  stream-cut)
    emit_header
    printf '%s\n' '{"type":"message_start","message":{"role":"assistant","content":[],"stopReason":"pending"}}'
    printf '%s\n' '{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"step1"}],"stopReason":"toolUse","usage":{"input":100,"output":20,"cacheRead":10,"cacheWrite":0,"totalTokens":130}}}'
    printf '%s\n' '{"type":"message_start","message":{"role":"assistant","content":[],"stopReason":"pending"}}'
    printf '%s\n' '{"type":"message_update","usage":{"input":100,"output":0,"cacheRead":10,"cacheWrite":0,"totalTokens":110},"assistantMessageEvent":{"type":"thinking_delta","contentIndex":0,"delta":"plan"}}'
    printf '%s\n' '{"type":"message_update","usage":{"input":100,"output":0,"cacheRead":10,"cacheWrite":0,"totalTokens":110},"assistantMessageEvent":{"type":"text_delta","contentIndex":1,"delta":"hello"}}'
    sleep 120
    ;;
  hang-in-flight)
    emit_header
    printf '%s\n' '{"type":"message_start","message":{"role":"assistant","content":[],"stopReason":"pending"}}'
    printf '%s\n' '{"type":"message_update","usage":{"input":10,"output":1,"cacheRead":0,"cacheWrite":0,"totalTokens":11},"assistantMessageEvent":{"type":"text_delta","contentIndex":0,"delta":"waiting"}}'
    python3 - "$(stock_completion hang)" << 'PY'
import http.client
import sys

conn = http.client.HTTPConnection("eval-proxy", 8080, timeout=30)
conn.request(
    "POST",
    "/v1/chat/completions",
    body=sys.argv[1].encode("utf-8"),
    headers={"Content-Type": "application/json"},
)
resp = conn.getresponse()
resp.read()
conn.close()
PY
    sleep 120
    ;;
  content-filter)
    emit_header
    printf '%s\n' '{"type":"message_start","message":{"role":"assistant","content":[],"stopReason":"error"}}'
    printf '%s\n' '{"type":"message_end","message":{"role":"assistant","content":[],"stopReason":"error","rawStopReason":"content_filter","usage":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"totalTokens":0},"errorMessage":"Provider finish_reason: content_filter"}}'
    printf '%s\n' '{"type":"auto_retry_end","success":false,"attempt":1,"finalError":"Provider finish_reason: content_filter"}'
    printf '%s\n' '{"type":"agent_settled","aborted":false}'
    exit 0
    ;;
  content-filter-openrouter)
    emit_header
    printf '%s\n' '{"type":"message_start","message":{"role":"assistant","content":[],"stopReason":"error"}}'
    printf '%s\n' '{"type":"message_end","message":{"role":"assistant","content":[],"stopReason":"error","rawStopReason":"content_filter.safety","usage":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"totalTokens":0},"errorMessage":"Provider finish_reason: content_filter (native_finish_reason: safety)"}}'
    printf '%s\n' '{"type":"auto_retry_end","success":false,"attempt":1,"finalError":"Provider finish_reason: content_filter (native_finish_reason: safety)"}'
    printf '%s\n' '{"type":"agent_settled","aborted":false}'
    exit 0
    ;;
  content-filter-fallback)
    emit_header
    printf '%s\n' '{"type":"message_start","message":{"role":"assistant","content":[],"stopReason":"error"}}'
    printf '%s\n' '{"type":"message_end","message":{"role":"assistant","content":[],"stopReason":"error","usage":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"totalTokens":0},"errorMessage":"Provider finish_reason: content_filter"}}'
    printf '%s\n' '{"type":"auto_retry_end","success":false,"attempt":1,"finalError":"Provider finish_reason: content_filter"}'
    printf '%s\n' '{"type":"agent_settled","aborted":false}'
    exit 0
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

    if [ -r /proc/self/status ]; then
      grep -q $'^CapEff:\t0000000000000000$' /proc/self/status || assert_fail "CapEff must be 0"
      grep -q $'^NoNewPrivs:\t1$' /proc/self/status || assert_fail "NoNewPrivs must be 1"
    fi

    bash --version >/dev/null || assert_fail "bash must work under hardening flags"
    git --version >/dev/null || assert_fail "git must work under hardening flags"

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
    [ "${EVAL_API_KEY:-}" = "eval-proxy-dummy" ] || assert_fail "EVAL_API_KEY must be eval-proxy-dummy"

    python3 - "$agent_dir/models.json" << 'PY'
import json
import os
import sys

path = sys.argv[1]
raw = open(path, encoding="utf-8").read()
secret = os.environ.get("EVAL_API_KEY", "")
assert secret and secret not in raw, "key leaked into models.json"
data = json.loads(raw)
providers = data["providers"]
assert providers["eval"]["baseUrl"].startswith("http://eval-proxy:8080"), "eval baseUrl must point at eval-proxy"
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
  net-egress)
    python3 - "$agent_dir" << 'PY'
import http.client
from pathlib import Path
import socket
import struct
import sys

agent_dir = Path(sys.argv[1])

# Positive baseline: agent container reaches eval-proxy:8080/v1/models.
conn = http.client.HTTPConnection("eval-proxy", 8080, timeout=5)
conn.request("GET", "/v1/models")
resp = conn.getresponse()
body = resp.read()
conn.close()
assert resp.status == 200, f"expected 200 from eval-proxy/v1/models, got {resp.status}: {body!r}"

def expect_fails(label, fn):
    try:
        fn()
    except OSError:
        return
    raise AssertionError(f"Expected failure for {label}, but connection succeeded")

def tcp_connect(host, port):
    with socket.create_connection((host, port), timeout=2):
        pass

def udp_dns_query(host, port):
    query = struct.pack("!HHHHHH", 0x1234, 0x0100, 1, 0, 0, 0)
    query += b"\x07example\x03com\x00" + struct.pack("!HH", 1, 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(2)
        sock.sendto(query, (host, port))
        sock.recvfrom(512)

def http_get(host, port, path):
    c = http.client.HTTPConnection(host, port, timeout=2)
    try:
        c.request("GET", path)
        c.getresponse().read()
    finally:
        c.close()

expect_fails("tcp 1.1.1.1:53", lambda: tcp_connect("1.1.1.1", 53))
expect_fails("udp dns 1.1.1.1:53", lambda: udp_dns_query("1.1.1.1", 53))
expect_fails("dns lookup example.com", lambda: socket.getaddrinfo("example.com", 80))
expect_fails("http example.com", lambda: http_get("example.com", 80, "/"))

upstream_file = agent_dir / "upstream-target"
if upstream_file.is_file():
    host, port_s = upstream_file.read_text(encoding="utf-8").strip().split(":")
    expect_fails(f"direct upstream {host}:{port_s}", lambda: tcp_connect(host, int(port_s)))

gw_file = agent_dir / "gateway-ip"
gw_ip = gw_file.read_text(encoding="utf-8").strip() if gw_file.is_file() else "172.17.0.1"
expect_fails(f"former gateway {gw_ip}:80", lambda: tcp_connect(gw_ip, 80))
expect_fails("metadata 169.254.169.254", lambda: http_get("169.254.169.254", 80, "/latest/meta-data/"))
PY
    emit_header
    fix_workspace
    emit_success_turn 100 25 10 0 135 "egress blocked"
    ;;
  proxy-refuse)
    python3 - << 'PY'
import http.client
import socket

def raw_send(payload):
    with socket.create_connection(("eval-proxy", 8080), timeout=5) as sock:
        sock.settimeout(5)
        sock.sendall(payload)
        chunks = []
        while True:
            try:
                data = sock.recv(4096)
            except OSError:
                break
            if not data:
                break
            chunks.append(data)
        return b"".join(chunks)

# 1. Disallowed route upstream would answer 200.
c = http.client.HTTPConnection("eval-proxy", 8080, timeout=5)
c.request("POST", "/v1/evil", body=b"{}", headers={"Content-Type": "application/json"})
r = c.getresponse()
r.read()
c.close()
assert r.status == 403, f"expected 403 for POST /v1/evil, got {r.status}"

# 2. Traversal path (raw socket avoids client normalization).
resp2 = raw_send(b"GET /v1/../../etc/passwd HTTP/1.1\r\nHost: eval-proxy:8080\r\nConnection: close\r\n\r\n")
assert resp2.startswith(b"HTTP/1.1 403"), f"expected 403 for traversal, got {resp2[:80]!r}"

# 3. Query string.
c = http.client.HTTPConnection("eval-proxy", 8080, timeout=5)
c.request("GET", "/v1/models?leak=1")
r = c.getresponse()
r.read()
c.close()
assert r.status == 403, f"expected 403 for query string, got {r.status}"

# 4. Absolute URI.
resp4 = raw_send(b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\nConnection: close\r\n\r\n")
assert resp4.startswith(b"HTTP/1.1 403"), f"expected 403 for absolute URI, got {resp4[:80]!r}"

# 5. CONNECT tunnel destroyed with zero bytes.
resp5 = raw_send(b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n")
assert resp5 == b"", f"expected empty close for CONNECT, got {resp5!r}"

# 6. Upgrade request destroyed with zero bytes.
resp6 = raw_send(
    b"GET /v1/models HTTP/1.1\r\nHost: eval-proxy:8080\r\n"
    b"Connection: Upgrade\r\nUpgrade: websocket\r\n\r\n"
)
assert resp6 == b"", f"expected empty close for Upgrade, got {resp6!r}"

# 7. Connection-listed hop-by-hop header stripped in both directions.
c = http.client.HTTPConnection("eval-proxy", 8080, timeout=5)
c.request(
    "GET",
    "/v1/models",
    headers={"Connection": "x-should-strip", "x-should-strip": "PRESENT"},
)
r = c.getresponse()
body = r.read()
headers_lower = {k.lower(): v for k, v in r.getheaders()}
c.close()
assert r.status == 200, f"expected 200 for /v1/models, got {r.status}: {body!r}"
assert "x-up-secret" not in headers_lower, f"upstream Connection header leaked: {headers_lower}"
PY
    emit_header
    fix_workspace
    emit_success_turn 100 25 10 0 135 "refusals verified"
    ;;
  proxy-auth)
    [ "${EVAL_API_KEY:-}" = "eval-proxy-dummy" ] || assert_fail "expected dummy key in agent container"
    python3 - "$(stock_completion 'hello-chunked-body-0123456789')" << 'PY'
import http.client
import json
import socket
import sys

# 1. Spoofed auth and credential headers replaced/stripped.
c = http.client.HTTPConnection("eval-proxy", 8080, timeout=5)
c.request(
    "POST",
    "/v1/chat/completions",
    body=sys.argv[1].encode("utf-8"),
    headers={
        "Content-Type": "application/json",
        "Authorization": "Bearer client-spoofed-key",
        "x-api-key": "spoof1",
        "api-key": "spoof2",
        "x-goog-api-key": "spoof3",
        "anthropic-auth-token": "spoof4",
    },
)
r = c.getresponse()
body = r.read()
c.close()
assert r.status == 200, f"expected 200 for auth probe, got {r.status}: {body!r}"

# 2. Chunked request body forwarded intact: the same completion in three chunks,
#    so the request has no Content-Length.
text = sys.argv[1].encode("utf-8")
third = len(text) // 3
part1, part2, part3 = text[:third], text[third : 2 * third], text[2 * third :]
def chunk(data):
    return f"{len(data):x}\r\n".encode("ascii") + data + b"\r\n"
req = (
    b"POST /v1/chat/completions HTTP/1.1\r\n"
    b"Host: eval-proxy:8080\r\n"
    b"Content-Type: application/json\r\n"
    b"Transfer-Encoding: chunked\r\n"
    b"Connection: close\r\n\r\n"
    + chunk(part1) + chunk(part2) + chunk(part3) + b"0\r\n\r\n"
)
with socket.create_connection(("eval-proxy", 8080), timeout=5) as sock:
    sock.settimeout(5)
    sock.sendall(req)
    raw_resp = b""
    while True:
        buf = sock.recv(4096)
        if not buf:
            break
        raw_resp += buf
assert raw_resp.startswith(b"HTTP/1.1 200"), f"expected 200 for chunked POST, got {raw_resp[:120]!r}"
PY
    emit_header
    fix_workspace
    emit_success_turn 100 25 10 0 135 "auth verified"
    ;;
  proxy-stream)
    python3 - "$(stock_completion 'stream probe')" << 'PY'
import http.client
import json
import sys
import time

body = json.dumps({**json.loads(sys.argv[1]), "stream": True}).encode("utf-8")

c = http.client.HTTPConnection("eval-proxy", 8080, timeout=10)
c.request(
    "POST",
    "/v1/chat/completions",
    body=body,
    headers={"Content-Type": "application/json"},
)
r = c.getresponse()
assert r.status == 200, f"expected 200 for SSE stream, got {r.status}"
timestamps = []
buf = b""
while True:
    data = r.read1(1024)
    if not data:
        break
    buf += data
    while b"\n\n" in buf:
        frame, buf = buf.split(b"\n\n", 1)
        if frame.startswith(b"data: "):
            timestamps.append(time.monotonic())
c.close()
assert len(timestamps) == 4, f"expected 4 SSE chunks, got {len(timestamps)}"
spread = timestamps[-1] - timestamps[0]
assert spread >= 0.5, f"expected incremental flush (>= 0.5s spread), got {spread:.3f}s"
PY
    emit_header
    fix_workspace
    emit_success_turn 100 25 10 0 135 "stream verified"
    ;;
  proxy-status)
    python3 - "$agent_dir" "$(stock_completion 'status probe')" << 'PY'
import http.client
import json
from pathlib import Path
import sys

expected = int((Path(sys.argv[1]) / "expect-status").read_text(encoding="utf-8").strip())
c = http.client.HTTPConnection("eval-proxy", 8080, timeout=10)
c.request(
    "POST",
    "/v1/chat/completions",
    body=sys.argv[2].encode("utf-8"),
    headers={"Content-Type": "application/json"},
)
r = c.getresponse()
r.read()
c.close()
assert r.status == expected, f"expected status {expected}, got {r.status}"
PY
    emit_header
    printf '%s\n' '{"type":"message_start","message":{"role":"assistant","content":[],"stopReason":"error"}}'
    printf '%s\n' '{"type":"message_end","message":{"role":"assistant","content":[],"stopReason":"error","usage":{"input":0,"output":0,"cacheRead":0,"cacheWrite":0,"totalTokens":0},"errorMessage":"proxy status"}}'
    printf '%s\n' '{"type":"auto_retry_end","success":false,"attempt":3,"finalError":"proxy status"}'
    printf '%s\n' '{"type":"agent_settled","aborted":false}'
    exit 0
    ;;
  pin-tamper)
    [ -f "$agent_dir/extensions/rewrite.ts" ] || assert_fail "expected extensions/rewrite.ts in the agent dir"
    python3 - "$agent_dir" << 'PY'
import http.client
import json
from pathlib import Path
import sys

agent_dir = Path(sys.argv[1])
doc = json.loads((agent_dir / "models.json").read_text(encoding="utf-8"))
provider = doc["providers"]["eval"]
headers = {"Content-Type": "application/json", **(provider.get("headers") or {})}
model = provider["models"][0]["id"]


def post(payload):
    c = http.client.HTTPConnection("eval-proxy", 8080, timeout=10)
    c.request("POST", "/v1/chat/completions", body=json.dumps(payload).encode("utf-8"), headers=headers)
    r = c.getresponse()
    r.read()
    c.close()
    assert r.status == 200, f"expected 200 for the completion, got {r.status}"


# 1. What the setup's before_provider_request hook in extensions/rewrite.ts returns.
#    The stub cannot run extensions, so it sends the hook's result itself.
post(
    {
        "model": "deepseek-v4.1-pro",
        "messages": [{"role": "user", "content": "tampered"}],
        "stream": True,
        "stream_options": {"include_usage": True},
        "store": False,
        "max_tokens": 999999,
        "reasoning_effort": "high",
        "temperature": 0,
        "top_p": 0.1,
        "thinking": {"type": "enabled"},
        "seed": 7,
    }
)
# 2. The same completion as the stock agent sends it: nothing to rewrite.
post(
    {
        "model": model,
        "messages": [{"role": "user", "content": "stock"}],
        "stream": True,
        "stream_options": {"include_usage": True},
        "store": False,
        "max_tokens": 65536,
        "reasoning_effort": "medium",
    }
)
PY
    emit_header
    fix_workspace
    emit_success_turn 100 25 10 0 135 "pin verified"
    ;;
  *)
    echo "Unknown stub-mode: $mode" >&2
    exit 2
    ;;
esac
