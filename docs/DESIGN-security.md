# Security Hardening Design (v1.2 / 0.3.0)

Status: revised design addressing all review findings (HIGH-1 through HIGH-4,
MEDIUM-5 through MEDIUM-9, LOW-10, and decided open questions). Binding
contracts remain in `docs/PLAN-v1.2.md`, `docs/PLAN.md`, and
`docs/PLAN-v1.1.md`.

## 1. Goals and non-goals

Running untrusted community setups in `pi-harness-eval` exposes two real
targets: the provider API key (`EVAL_API_KEY`) and the benchmark task content
(`prompt.txt` and starter `repo/`). Today the agent container has full internet
egress and holds the real key in its environment. This design closes those gaps
for v1.2 (0.3.0) without changing run statuses, exit codes, resume rules, or
existing CSV columns.

### Goals

- **Keep the real key out of the agent container**: Replace `EVAL_API_KEY`
  inside the agent container with a dummy value and inject the real
  `Authorization` header inside a dedicated proxy container.
- **Enforce single-destination egress**: Attach the agent container only to a
  Docker `--internal` network whose sole exit is the proxy forwarding to the
  fixed host of `EVAL_BASE_URL`, bound exclusively to its internal-network IP.
- **Eliminate `--network host` from `--report-setups`**: Reuse the internal
  network pattern with the proxy in capture mode so untrusted setups cannot
  probe host loopback services during static reporting.
- **Harden agent, grading, hook, preflight, and proxy containers**: Apply
  `--cap-drop=ALL`, `--security-opt=no-new-privileges`, and configurable
  `--pids-limit`, `--memory` (with equal `--memory-swap`), `--cpus`, and
  `--hook-timeout` limits while keeping `pi` functional as the host user.
- **Provide a static submission scanner**: Ship `scripts/scan_setup.py`
  (standard library only) to flag network calls, process execution, dynamic
  eval, `models.json` `"!command"` hooks, `mcp.json` servers, symlinks,
  unexpected layout files, and unpinned package installs before review.
- **Prove every property in CI**: Add non-vacuous stub-`pi` and real-`pi`
  integration tests that verify egress blocking, destination refusal, key
  injection, end-to-end SSE streaming, error/timeout behaviour, and hardening
  flags on GitHub Actions.

### Non-goals

- **Blocking covert exfiltration through the inference API**: The agent must
  send the task prompt and workspace excerpts to the configured upstream API to
  solve the task. Preventing a malicious setup from encoding extra workspace
  data into legitimate model prompts is outside the scope of a network proxy.
- **Cutting network access for `hooks/setup.sh`**: Setup hooks install pinned
  npm or git packages and require internet egress to reach registries. Hooks
  still run without `EVAL_API_KEY`, are bounded by `--hook-timeout`, and are
  audited statically before execution.
- **Kernel-level isolation or untrusted host protection**: Runs execute on
  ephemeral CI runners where container escape impact is bounded by the runner
  lifetime. Replacing Docker with micro-VMs is not part of 0.3.0.
- **Dollar cost caps and warm-repo tracks**: Both remain deferred beyond 0.3.0
  as recorded in `docs/PLAN-v1.2.md`.

### Verified Pi 1.10.0 facts

This design relies on the following documented behaviours of
`@earendil-works/pi-coding-agent` 1.10.0:

- **Whole-process isolation and credential substitution** (`containerization.md`):
  "When the complete Pi process runs inside an isolated environment, its
  extensions run there too." Moving the key into an external proxy follows the
  same boundary principle as Docker Sandboxes and OpenShell: "Provider
  credentials remain on the host and are substituted by the proxy."
- **Untrusted execution model** (`security.md`): "Treat model-generated
  commands and code as untrusted. Pi can read, change, and execute files with
  the permissions of the account that started it, and it does not ask for
  approval before every tool call." And: "Extensions execute inside the Pi
  process."
- **Provider configuration and command execution** (`models-configuration.md`):
  Custom providers in `models.json` resolve `baseUrl` for API requests and
  `apiKey` or `headers` values via `"$NAME"` environment interpolation or
  `"!command"` shell execution, sending `Authorization: Bearer` on
  `openai-completions` endpoints.
- **MCP server spawning** (`security.md`): Pi loads MCP server definitions from
  `mcp.json` (in `~/.pi/agent/mcp.json` or `.pi/mcp.json`), which can spawn
  arbitrary local commands or contact remote endpoints.
- **Offline package loading** (`packages.md`): "If the check fails or offline
  mode is on, Pi loads the cached copy." Packages installed by `hooks/setup.sh`
  into `/pi-agent/npm` therefore load cleanly inside the air-gapped agent
  container under `--offline`.
- **Streaming JSONL framing** (`json.md`): "The stream uses strict JSONL
  framing. Each record is one JSON object terminated by LF (`\n`)." And:
  "Read stdout continuously. A reader that stops consuming records can stall Pi
  when the pipe buffer fills."

## 2. Threat model

The table below maps the three primary assets (`EVAL_API_KEY`, task content,
and the upstream inference account) against four adversary classes.

| Adversary | Target asset | Attack | Mitigation in v1.2 | Residual risk |
| --- | --- | --- | --- | --- |
| Malicious setup code in agent container (extension, skill, prompt injection) | `EVAL_API_KEY` | Read `process.env.EVAL_API_KEY` or `models.json` and exfiltrate or print it | Agent container only receives a dummy key; real key lives only in the proxy container environment | None for key theft from the agent container |
| Malicious setup config (`models.json` `"!command"`, `mcp.json`, symlinks) | `EVAL_API_KEY`, host/container files, task content | Execute shell commands at Pi startup via `models.json` `"!command"` or `mcp.json`, or escape `/pi-setup` via symlinks | `scripts/scan_setup.py` flags `"!command"` values, `mcp.json` servers, and all symlinks; `docker/eval-agent.sh` refuses symlinks escaping `/pi-setup`; agent container has dummy key and no internet egress | Arbitrary commands still execute inside the sandboxed agent container if a reviewer waives them |
| Malicious setup code in agent container | Task content (`prompt.txt`, `repo/`) | Send files to an attacker server over HTTP/HTTPS/UDP DNS or scan LAN/loopback/metadata IP | Agent container sits on a Docker `--internal` network with no default route and no external DNS; proxy binds only its internal-network IP and forwards only to fixed `EVAL_BASE_URL` host on allow-listed paths | Covert exfiltration via prompts sent to the authorized upstream LLM API |
| Peer container on Docker `bridge` | `EVAL_API_KEY` / upstream quota | Connect to proxy on `bridge` IP via Docker default ICC | Proxy binds exclusively to its internal-network IP (before `bridge` is attached), publishes no host ports, and drops connections arriving on any other local address | None from `bridge` peers |
| Malicious setup code in agent container | Host / container runtime | Escalate privileges, fork-bomb the runner, or exhaust host RAM/CPU | `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--pids-limit 256`, optional `--memory` (with equal `--memory-swap`) and `--cpus`, non-root `--user` | Kernel vulnerabilities (contained by ephemeral CI runners); CPU/RAM exhaustion if optional limits are left off |
| Malicious setup hook (`hooks/setup.sh`) | `EVAL_API_KEY`, task content, runner | Exfiltrate key/task, hang forever, mutate `settings.json` dynamically, or abuse npm egress | Hook runs before `/workspace` is mounted, without `EVAL_API_KEY`, with `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--pids-limit`, and `--hook-timeout` (default 300 s) | Hook can contact arbitrary public hosts during install; mitigated by `scripts/scan_setup.py` and manual PR review |
| Tampered npm/git/tarball package installed by hook | `EVAL_API_KEY` and task content | Install-time script runs during hook, or runtime payload activates when `pi` starts | Install-time script has no key and no task workspace; runtime payload executes inside the internal-network agent container with dummy key and hardening flags | Unpinned package can still ship malicious code that tampers with the workspace or wastes inference quota; mitigated by strict pinning checks in `scripts/scan_setup.py` |
| Malicious setup code or tampered package | Upstream inference account | Burn tokens with infinite loops, huge prompts, or non-chat API endpoints | Proxy path allow-list blocks account-management endpoints; `--timeout` and `--max-tokens` cap per-run spend | Attacker can still waste up to `--timeout` or `--max-tokens` of inference credits per run |
| Malicious task pack (`tasks/<id>/`) | Runner host or grading integrity | Plant hostile `test_hidden.sh` or `agent-settings.json` | Grading runs with `--network none`, `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--read-only`, `--tmpfs /tmp`, `--pids-limit`, and read-only `/grade` | Task packs are maintainer-curated inputs, not untrusted submissions; hostile `test_hidden.sh` can still burn grading CPU up to `--grade-timeout` |

### What v1.2 does NOT defend against

- **Upstream API covert channel**: Because the agent must send prompts to the
  configured inference API, a hostile setup could still embed starter code in
  prompts sent to that upstream provider.
- **Inference quota waste within run limits**: A hostile setup can trigger
  valid chat completions up to `--timeout` and `--max-tokens`.
- **Hostile network activity during `hooks/setup.sh`**: Setup hooks keep
  internet egress so package managers can fetch pinned packages. Review every
  hook with `scripts/scan_setup.py` before running it.
- **Host kernel exploits**: Docker namespaces, dropped capabilities, and
  `no-new-privileges` shrink the kernel attack surface, but runs still rely on
  ephemeral CI runners for host boundary isolation.

## 3. Proxy options compared

We evaluated three reverse-proxy designs that satisfy Contract 4.1: fixed
upstream host, upstream `Authorization` replacement, unbuffered SSE streaming,
path allow-listing, timeouts, and body-free/key-free logging.

### Option A: Caddy (pinned single binary)

Caddy is a mature Go reverse proxy backed by `net/http/httputil.ReverseProxy`.
In the `Dockerfile`, a reproducible multi-architecture fetch uses Docker
BuildKit's `ARG TARGETARCH` (`amd64` or `arm64`), downloads the release tarball
from GitHub Releases, verifies the archive against pinned per-architecture
SHA-256 digests with `sha256sum -c`, and extracts `/usr/local/bin/caddy`.

A minimal `Caddyfile` disables the admin API (`admin off`), binds only the
internal-network IP (`{$EVAL_PROXY_BIND_HOST}:8080`), restricts methods and
paths via a named matcher (`@allowed`), sets `flush_interval -1` for immediate
SSE flushing, overwrites `Authorization` with
`header_up Authorization "Bearer {$EVAL_API_KEY}"`, and drops headers from
access logs:

```caddyfile
{
    admin off
    auto_https off
}

{$EVAL_PROXY_BIND_HOST}:8080 {
    log {
        output stderr
        format filter {
            wrap json
            fields {
                request>headers delete
                resp_headers delete
            }
        }
    }
    @allowed {
        method POST GET
        path /v1/chat/completions /v1/responses /v1/models
    }
    handle @allowed {
        reverse_proxy {$EVAL_UPSTREAM_ORIGIN} {
            flush_interval -1
            header_up Host {upstream_hostport}
            header_up Authorization "Bearer {$EVAL_API_KEY}"
            transport http {
                read_timeout 120s
            }
        }
    }
    handle {
        respond 403
    }
}
```

Caddy's streaming engine is battle-tested, but it adds roughly 40 to 45 MB to
the image, introduces an external binary and two SHA-256 hashes to maintain on
every security release, requires careful log-field filtering so `Authorization`
headers never appear in JSON logs, and cannot serve `--report-setups` capture
mode without a separate capture server.

### Option B: Python standard library (`http.server` + `http.client`)

Python 3.11 is already installed in `pi-eval-runner` for `pytest`. A proxy
written with `http.server.ThreadingHTTPServer` and `http.client` adds zero
dependencies and zero image size, and it can share code with `--report-setups`
capture mode.

However, Python's stdlib HTTP stack has three concrete streaming hazards:

- **HTTP/1.0 default**: `BaseHTTPRequestHandler` defaults to `HTTP/1.0` and
  requires explicit `protocol_version = "HTTP/1.1"` plus manual hop-by-hop
  header filtering.
- **Chunked framing is manual**: `http.server` does not decode chunked request
  bodies automatically, and `http.client.HTTPResponse` de-chunks upstream
  responses automatically, forcing the proxy to re-encode every forwarded SSE
  chunk manually as `<hex>\r\n<bytes>\r\n`.
- **Buffering trap in `read(n)`**: `HTTPResponse.read(4096)` blocks until 4096
  bytes arrive or EOF. On SSE streams with ~120-byte events, `read(4096)`
  stalls delivery until the entire response ends; the proxy must use
  `read1(4096)` to flush each socket read immediately.

### Option C: Node.js built-in `node:http` and `node:https`

`node:22-bookworm-slim` (Node 22) is already the base image of
`pi-eval-runner`. A single ESM script (`docker/eval-proxy.mjs`, ~200 lines)
using only `node:fs`, `node:http`, `node:https`, `node:os`, and `node:path`
adds zero external binaries, zero npm packages, and zero image size.

Node's `http` and `https` modules are natively HTTP/1.1 and stream-first:

- **Zero-framing request forwarding**: `req.pipe(upReq)` forwards both
  `Content-Length` and `Transfer-Encoding: chunked` request bodies natively
  with backpressure.
- **Unbuffered SSE streaming**: Calling `res.flushHeaders()` followed by
  `upRes.pipe(res)` flushes every upstream chunk as soon as the socket receives
  it, with native chunked transfer encoding and backpressure.
- **Unified capture mode**: Adding ~45 lines for `EVAL_PROXY_MODE=capture`
  lets `--report-setups` reuse the exact same internal-network container
  pattern, eliminating `--network host` on Linux.
- **Known lifecycle details**: In Node 16+, `req.on("close")` fires when the
  incoming request body finishes reading rather than when the client socket
  drops, so client disconnects must be hooked on `res.on("close")` (destroying
  `upReq` only when `!res.writableEnded`). After `res.headersSent` is true, an
  upstream timeout or error must call `res.destroy()` rather than `res.end()`
  so the client never mistakes an aborted stream for a clean EOF.

### Streaming experiment measurements

The reproducible loopback benchmark scripts live under `tests/bench/`
(`tests/bench/bench_proxy_py.py` and `tests/bench/bench_proxy_node.mjs`). We
ran them on loopback with Python 3.14.0 and Node v24.16.0 (the runner image
ships Node 22 and Python 3.11; Caddy was not run locally). Each test streamed 6
chunked SSE events spaced 150 ms apart (~120 bytes each), measured per-chunk
delivery latency from upstream write to client receipt, and verified
`Authorization` header replacement (`Bearer CLIENT_DUMMY_KEY` replaced with
`Bearer REAL_UPSTREAM_KEY`).

| Mode | Chunks | Auth received upstream | Per-chunk latencies (ms) | Median (ms) | Max (ms) | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| Direct upstream (Python 3.14) | 6 | `Bearer CLIENT_DUMMY_KEY` | 0.06, 0.16, 0.11, 0.08, 0.09, 0.14 | 0.11 | 0.16 | Baseline |
| Option B: Python `read(4096)` | 6 | `Bearer REAL_UPSTREAM_KEY` | 751.96, 601.88, 451.25, 300.69, 150.39, 0.22 | 451.25 | 751.96 | Buffered all 6 chunks until EOF |
| Option B: Python `read1(4096)` | 6 | `Bearer REAL_UPSTREAM_KEY` | 0.28, 0.17, 0.18, 0.13, 0.16, 0.16 | 0.17 | 0.28 | Fastest raw loopback latency; manual chunk re-encoding |
| Direct upstream (Node 24) | 6 | `Bearer CLIENT_DUMMY_KEY` | 0.83, 0.38, 0.45, 0.32, 0.31, 0.77 | 0.45 | 0.83 | Baseline |
| Option C: Node `node:http` proxy | 6 | `Bearer REAL_UPSTREAM_KEY` | 0.50, 0.45, 0.48, 0.43, 0.31, 0.82 | 0.48 | 0.82 | Immediate flush; `/v1/evil` returned HTTP 403 |

Python `read1()` (0.17 ms median; 0.24 ms in an earlier run) was faster on raw
loopback latency than Node `node:http` (0.48 ms median). Both are sub-millisecond
and negligible next to LLM network RTT. We therefore do not choose Node for
latency; we choose Node for native HTTP/1.1 framing (chunked requests and
responses without hand-rolled framing), zero new dependencies on the Node 22
base image, and unified capture mode.

### Comparison matrix

| Criterion | Option A: Caddy | Option B: Python stdlib | Option C: Node `node:http` |
| --- | --- | --- | --- |
| Correctness of streaming | Excellent (`flush_interval -1`; not benchmarked locally) | Good only with `read1()` and manual chunked framing (0.17 ms median) | Excellent (native HTTP/1.1 streaming and backpressure; 0.48 ms median) |
| Auditability | Small Caddyfile, opaque 40+ MB binary | ~180 lines of readable stdlib Python | ~200 lines of readable ESM using built-in modules |
| Supply chain | External binary download, 2 arch SHA-256 hashes, CVE tracking | Zero new dependencies | Zero new dependencies (Node 22 is the base image) |
| Image size | +40 to 45 MB | +0 MB (~6 KB script) | +0 MB (~7 KB script) |
| Maintainability | Low code, medium dependency churn | Medium (manual HTTP/1.1 framing) | High (small script, native HTTP/1.1 stack) |
| Failure modes | Admin API or default log header leak if misconfigured; no capture mode | `read()` buffering regression; chunked request framing bugs | `req.on("close")` vs `res.on("close")` and mid-stream `res.destroy()` (verified and tested) |

### Decision

**Choose Option C: Node.js built-in `node:http` / `node:https`
(`docker/eval-proxy.mjs`).** It handles HTTP/1.1 request and response chunking
natively without manual framing, adds zero supply-chain surface and zero image
size to the `node:22-bookworm-slim` image, keeps every security rule directly
auditable in ~200 lines, and includes capture mode to remove `--network host`
from `--report-setups`.

### Proxy security rules

- **Strict bind address**: The proxy binds exclusively to its internal-network
  IPv4 address (never `0.0.0.0`), publishes no host ports, and destroys any
  request socket whose `localAddress` does not match the bound address.
- **Fixed upstream origin**: Read from `EVAL_UPSTREAM_URL` (e.g.,
  `https://api.cheapestinference.com/v1`). At startup, the proxy validates that
  the URL uses `http:` or `https:`, has a non-empty `hostname`, and contains no
  userinfo (`user:pass@`), no query string (`?`), and no fragment (`#`). It
  fails closed (exit `1`) on any violation.
- **Path, query, and tunnel restrictions**: Reject any request target
  containing an absolute URI (`http://...`), query string (`?`), fragment
  (`#`), path traversal (`..`, `%2e`), or backslash (`\`) with HTTP `403`.
  Destroy sockets immediately on `CONNECT` and `Upgrade` events. Only exact
  normalized routes under the upstream base path are forwarded:
  `POST <base>/chat/completions`, `POST <base>/responses`,
  `POST <base>/messages`, and `GET <base>/models`.
- **Bidirectional hop-by-hop and credential header stripping**: On both the
  incoming request and the upstream response, strip all RFC 9110 hop-by-hop
  headers (`connection`, `keep-alive`, `proxy-authenticate`,
  `proxy-authorization`, `proxy-connection`, `te`, `trailer`,
  `transfer-encoding`, `upgrade`) **and** every comma-separated header name
  listed in the `Connection` header. On the incoming request, also strip
  `host`, `authorization`, `x-api-key`, `api-key`, `x-goog-api-key`, and
  `anthropic-auth-token`. Set `Host` to the fixed upstream host and
  `Authorization: Bearer <EVAL_API_KEY>` (custom auth header schemes are
  deferred).
- **Timeouts and retry interaction**: Use one configurable upstream idle
  timeout (`EVAL_PROXY_IDLE_TIMEOUT_SEC`, default `120` s) so slow reasoning
  models are not cut prematurely while stalled sockets still fail cleanly.
  Configure Node's server with `server.headersTimeout = 30_000` (30 s for the
  local agent to finish sending request headers) and
  `server.requestTimeout = 0` (so multi-minute SSE streams are never killed by
  Node 22's default 300 s `requestTimeout`). If the upstream idles out before
  response headers are sent, the proxy returns HTTP `504` (`502` on connection
  error); if it idles out or errors after `res.headersSent`, the proxy calls
  `res.destroy()` so the client sees a truncated stream rather than a clean
  HTTP `200` EOF. Pi's automatic retry loop retries `504` or aborted streams up
  to 3 times (2 s, 4 s, 8 s backoff per `docs/PLAN.md` section 5), after which
  Pi emits `auto_retry_end` with `success: false` and the runner records
  `status=error` (retried on resume) unless the retries exhaust `--timeout`
  first (in which case the runner records `status=timeout`).
- **Capture mode bounds**: When `EVAL_PROXY_MODE=capture`, use the configured
  `EVAL_PROXY_BASE_PATH` (default `/v1`), cap incoming request bodies at 8 MB
  (returning HTTP `413` if exceeded), wrap `JSON.parse` in `try`/`catch`
  (returning HTTP `400` without crashing on malformed JSON), and write only
  sanitized system messages and tool schemas atomically to
  `/capture/request.json`.
- **Sanitized access logging**: Emit one line per request to stderr containing
  timestamp, method, sanitized path (control characters replaced with `?` and
  truncated to 120 characters to prevent log injection on `403` lines), status
  code, duration in milliseconds, and response byte count. Never log headers,
  request bodies, response bodies, or `EVAL_API_KEY`.

## 4. Network topology and proxy lifecycle

### Network diagram

```text
                       Internet / Fixed Upstream
                   (host of EVAL_BASE_URL, e.g. HTTPS)
                                  ^
                                  |  bridge (connected AFTER bind; egress only)
                                  |  proxy does NOT listen on bridge IP
                                  |
                  +---------------+---------------+
                  |    pi-eval-proxy-<id>         |
                  |  node /usr/local/bin/         |
                  |       eval-proxy.mjs          |
                  |  env: EVAL_API_KEY (REAL)     |
                  |  env: EVAL_UPSTREAM_URL       |
                  |  binds ONLY internal IP:8080  |
                  +---------------+---------------+
                                  |  alias: eval-proxy:8080
                                  |
     ================ pi-eval-net-<id> (--internal) ================
                                  |  no default gateway
                                  |  no external DNS forwarding
                                  |
                  +---------------+---------------+
                  |  pi-eval-<setup>-<task>-p<n>  |
                  |  env: EVAL_API_KEY=dummy      |
                  |  models.json ->               |
                  |    http://eval-proxy:8080/v1  |
                  +-------------------------------+

  Separate containers:
  - Hook container  (pi-eval-hook-...):  default bridge, NO EVAL_API_KEY, NO /workspace, --hook-timeout 300
  - Grade container (pi-eval-grade-...): --network none, --read-only, read-only /grade
```

### Why external egress, DNS, and bridge peers fail

- **No route to the internet**: A Docker network created with
  `docker network create --internal` omits the default gateway route inside
  attached containers. Direct TCP or UDP connections to public IPs (`1.1.1.1`),
  the former bridge gateway (`172.17.0.1`), or cloud metadata
  (`169.254.169.254`) fail immediately with `ENETUNREACH`.
- **No external DNS resolution**: Docker's embedded DNS server (`127.0.0.11`)
  on an `--internal` network resolves only container names and aliases on that
  network (`eval-proxy`) and does not forward external lookups.
- **No access from `bridge` peers**: Because the proxy starts on
  `pi-eval-net-<id>` first, binds exclusively to its internal-network IPv4
  address, and only connects to `bridge` afterward, peer containers on `bridge`
  cannot connect to the proxy even when Docker ICC is enabled.

### Exact proxy startup command order and lifecycle (per invocation)

The runner starts one stateless proxy and internal network per invocation after
preflight succeeds, pre-registering both names in `ActiveContainerTracker`
before creating them so Ctrl-C or `SIGTERM` mid-startup still cleans up both:

1. **Pre-register resources**: Record `network_name = pi-eval-net-<id>` and
   `proxy_name = pi-eval-proxy-<id>` in `ActiveContainerTracker`.
2. **Create internal network**:
   ```text
   docker network create --internal pi-eval-net-<id>
   ```
3. **Start proxy on the internal network ONLY** (no `--rm` so the runner can
   read `docker logs` reliably before removal, no `-p` published ports):
   ```text
   docker run -d --name pi-eval-proxy-<id> \
     --network pi-eval-net-<id> --network-alias eval-proxy \
     --cap-drop=ALL --security-opt=no-new-privileges \
     --read-only --pids-limit 64 \
     -e EVAL_API_KEY -e EVAL_UPSTREAM_URL=<base_url> \
     <image> node /usr/local/bin/eval-proxy.mjs
   ```
   Because `pi-eval-net-<id>` is the proxy's sole non-loopback network at
   startup, `eval-proxy.mjs` discovers that single IPv4 address via
   `os.networkInterfaces()` (failing closed if 0 or >1 non-loopback IPv4
   addresses exist), binds exclusively to `<internal_ip>:8080`, and writes
   `READY <internal_ip>:8080` to stderr.
4. **Wait for bind readiness**: Poll `docker logs pi-eval-proxy-<id>` (timeout
   10 s) until `READY <internal_ip>:<port>` appears. This guarantees the
   listening socket is already locked to the internal-network IP before
   `bridge` exists on the container.
5. **Attach `bridge` for outbound upstream egress**:
   ```text
   docker network connect bridge pi-eval-proxy-<id>
   ```
6. **Per-run liveness check**: Before each run, check
   `docker inspect -f '{{.State.Running}}' pi-eval-proxy-<id>`. If the proxy
   exited unexpectedly, remove and recreate it through steps 3 to 5.
7. **Deterministic teardown (normal exit, error, or Ctrl-C)**:
   - Kill the active run container (`agent`/`hook`/`grade`) first.
   - Optionally capture `docker logs pi-eval-proxy-<id>` (scrubbed of
     `EVAL_API_KEY`) for diagnostics.
   - Force-remove the proxy synchronously with
     `docker rm -f pi-eval-proxy-<id>` (avoiding the asynchronous endpoint
     release race of `docker kill` + `--rm`).
   - Remove the internal network with `docker network rm pi-eval-net-<id>`,
     retrying up to 5 times with 200 ms backoff if Docker briefly reports
     active endpoints.

### Report probe (`--report-setups`) replacement

In v1.2, `--report-setups` removes host-bound `RequestCaptureServer` and
`--network host` on Linux, reusing the same internal-network pattern with zero
internet egress:

- **Internal network only**: Create `pi-eval-net-<id>` (`--internal`) and start
  `eval-proxy.mjs` with `--network pi-eval-net-<id> --network-alias eval-proxy`
  and `EVAL_PROXY_MODE=capture`, `EVAL_PROXY_BASE_PATH=<base_path>`, and a
  per-setup writable temp directory mounted at `/capture`. Never connect
  `bridge`.
- **Capture and stop**: The probe container runs on `--network pi-eval-net-<id>`
  with the S2 hardening flags and a random dummy `EVAL_API_KEY`. When `pi`
  posts to `http://eval-proxy:8080<base_path>/chat/completions`, the capture
  proxy writes sanitized system messages and tools to `/capture/request.json`
  and returns HTTP `400`. The runner detects `/capture/request.json`, kills the
  probe container, and tears down the proxy and network via `docker rm -f` and
  `docker network rm` with retry.
- **Uniform across platforms**: Linux, macOS, and Windows Docker Desktop use
  the exact same code path with zero host loopback exposure.

## 5. Runner changes

### CLI flags

| Flag | Type | Default | Validation and behaviour |
| --- | --- | --- | --- |
| `--pids-limit` | int | `256` | Passed to agent, grading, hook, and preflight containers as `--pids-limit <N>`. `0` disables the limit. Negative or non-integer values exit `2`. |
| `--memory` | str | unset (`None`) | Off by default. When set (e.g., `2g`, `512m`), passed to agent and grading containers as both `--memory <val>` and `--memory-swap <val>` (disabling swap rather than letting Docker double swap to `2x memory`). Empty string exits `2`. |
| `--cpus` | str | unset (`None`) | Off by default. Parsed as float; rejects `NaN`, `inf`, `-inf`, non-numeric strings, or values `<= 0` with exit `2`. Passed to agent and grading containers as `--cpus <val>`. |
| `--hook-timeout` | int | `300` | Maximum wall-clock seconds for `hooks/setup.sh`. `0` disables the timeout. Negative or non-integer values exit `2`. A timed-out hook is killed by name and records `status=error`. |

### Component changes in `eval_runner.py` and `docker/eval-agent.sh`

- **Subprocess environment isolation (`env` parameter)**: Add an optional
  `env: Optional[Mapping[str, str]] = None` parameter to
  `_run_container_streaming` and `_run_docker_captured`, forwarded to
  `subprocess.Popen(..., env=env)`. For agent and preflight containers, the
  runner constructs `agent_env = os.environ.copy()` with
  `agent_env["EVAL_API_KEY"] = "eval-proxy-dummy"`, so `-e EVAL_API_KEY`
  passes only the dummy value into those containers while the runner's own
  `os.environ` keeps the real key for the proxy container.
- **Generated `models.json`**: `generate_models_json` receives the proxy base
  URL `http://eval-proxy:8080<upstream_base_path>` (preserving the normalized
  path component of `EVAL_BASE_URL`, default `/v1`). The `apiKey` field stays
  `"$EVAL_API_KEY"`. When `--models-template` is used, `{{EVAL_BASE_URL}}`
  resolves to the proxy URL inside the agent container, while the real
  `EVAL_BASE_URL` goes to the proxy container.
- **Preflight (`run_preflight`)**: Validates that `EVAL_BASE_URL` uses
  `http://` or `https://` with a non-empty hostname and no userinfo, query, or
  fragment. Keeps the exact `name=pi-eval-` running-container check. Runs
  `pi --offline --list-models eval` with `--network none`, `--cap-drop=ALL`,
  `--security-opt=no-new-privileges`, `--pids-limit <N>`, and `agent_env`
  (dummy `EVAL_API_KEY`).
- **Hook (`build_hook_command`)**: Keeps default `bridge` networking and no
  `EVAL_API_KEY`. Adds `--cap-drop=ALL`, `--security-opt=no-new-privileges`,
  and `--pids-limit <N>`. Runs with `timeout_sec=hook_timeout or None`.
- **Agent (`build_agent_command`)**: Adds `--network <internal_net>`,
  `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--pids-limit <N>`,
  and optional `--memory <val> --memory-swap <val>` and `--cpus <val>`. Uses
  `agent_env` (dummy key).
- **Symlink-safe setup copy (`docker/eval-agent.sh`)**: Before copying
  `/pi-setup` into `/pi-agent`, walk `/pi-setup` and verify that no symlink
  resolves outside `/pi-setup` (`realpath -m` prefix check). Reject and exit
  non-zero if any escaping symlink is found, and copy with `cp -R --no-dereference`
  (or `cp -a`) only after the check passes so an attacker cannot read host or
  container files outside `/pi-setup` via a planted symlink.
- **Grading (`build_grade_command`)**: Keeps `--network none` and read-only
  `/grade`. Adds `--cap-drop=ALL`, `--security-opt=no-new-privileges`,
  `--read-only`, `--tmpfs /tmp:rw,nosuid,nodev,size=128m`, `--pids-limit <N>`,
  and optional `--memory <val> --memory-swap <val>` and `--cpus <val>`.
- **Dry run (`run_dry_run`)**: Prints the redacted network creation, proxy
  startup, `bridge` connect, and hardened hook/agent/grade commands without
  invoking Docker.
- **Unchanged contracts**: Statuses (`passed`, `failed`, `timeout`, `budget`,
  `invalid`, `error`), runner exit codes (`0`, `1`, `2`, `130`), resume rules,
  and CSV columns up to `compactions` do not change.

## 6. Container hardening flag table

| Flag | Default | Containers | Security effect | What `pi` needs and operational impact |
| --- | --- | --- | --- | --- |
| `--cap-drop=ALL` | Always on | Agent, Grade, Hook, Proxy, Preflight | Drops all Linux capabilities (`CapEff = 0`); blocks raw sockets, mounts, `ptrace`, `setuid` helpers | `pi`, Node 22, Python 3, `pytest`, `git`, and `bash` need zero capabilities when running as a regular user |
| `--security-opt=no-new-privileges` | Always on | Agent, Grade, Hook, Proxy, Preflight | Sets `NoNewPrivs = 1`; prevents gaining privileges via setuid/setgid binaries or file capabilities | Transparent to `pi` and child tools; blocks privilege escalation if a setuid binary exists in the base image |
| `--pids-limit <N>` | `256` (CLI flag) | Agent, Grade, Hook, Preflight (`64` on Proxy) | Caps total processes and threads in the container cgroup, stopping fork bombs | Node 22 + `pi` uses ~12 to 20 threads at idle; `bash` tool + `pytest` adds ~5 to 20; 256 gives generous headroom while heavy setups with sub-agents or codemode workers can raise it (e.g., `--pids-limit 512`) |
| `--memory <val>` + `--memory-swap <val>` | Off (CLI flag) | Agent, Grade | Caps container RAM and disables swap (without `--memory-swap`, Docker silently sets swap to `2x memory`) | Off by default so heavy setups (indexing, local embeddings, multiple Node workers) are not OOM-killed unexpectedly; operators can set `--memory 4g` on constrained runners |
| `--cpus <val>` | Off (CLI flag) | Agent, Grade | Caps CPU quota per container (validated finite float `> 0`) | Off by default because `concurrency = 1` already dedicates the runner to one container and wall-clock time is a benchmark metric |
| `--read-only` + `--tmpfs /tmp` | On for Grade and Proxy; off for Agent | Grade, Proxy | Makes container root filesystem immutable; only `/tmp` tmpfs is writable | Safe on Grade (`python3 -I -B` writes no bytecode, `/grade` is ro) and Proxy (stateless). Kept off on Agent because non-root `--user <uid>:<gid>` already blocks writes to root-owned `/usr`, `/etc`, `/bin`, while keeping `/var/tmp` and tool caches compatible with arbitrary `bash` commands |
| `--ulimit` | Off | None | Restricts open file descriptors or stack size | Kept off: daemon defaults work cleanly with Node, `ripgrep`, and Python; artificial low `nofile` limits risk breaking repo-wide searches |

### Paths that remain writable in the agent container

- **`/workspace`** (bind mount, rw): Task repository copy modified by the agent.
- **`/pi-agent`** (bind mount, rw, also `HOME`): Writable copy of the setup
  where `pi` writes `auth.json`, `models-store.json`, and extension state.
- **`/tmp`** (container layer, rw): Temporary files created by `bash`, `git`,
  `pytest`, and Node.

## 7. Static scanner (`scripts/scan_setup.py`)

`scripts/scan_setup.py` uses the Python standard library only (`argparse`,
`hashlib`, `json`, `pathlib`, `re`, `sys`). It scans a setup directory before
a maintainer reviews or runs a community submission, and CI runs it across
every directory under `setups/`.

### File types scanned

- **Code and scripts**: `.js`, `.mjs`, `.cjs`, `.ts`, `.mts`, `.cts`, `.sh`,
  `.bash`, `.py`.
- **Configuration manifests**: `settings.json`, `mcp.json`, `models.json`,
  `package.json`.
- **Directory layout and symlinks**: Every file, directory, and symlink under
  the setup root.

### Rule catalogue

| Rule ID | Severity | Scope | Exact regex / structural check | Message |
| --- | --- | --- | --- | --- |
| `NET_FETCH` | `high` | JS, TS | `(?<![.\w$])fetch\s*\(\|(?:globalThis\|window\|self)\s*\.\s*fetch\s*\(\|(?:globalThis\|window\|self)\s*\[\s*['"]fetch['"]\s*\]\|\bnew\s+WebSocket\s*\(` | Direct network call via `fetch()` or `WebSocket` |
| `NET_NODE_MODULE` | `high` | JS, TS | `(?:require\|import(?:\s+[^'"]*\s+from)?)\s*\(?\s*['"](?:node:)?(?:http\|https\|http2\|net\|dns\|dgram\|tls)['"]` | Imports Node networking module |
| `NET_PY_MODULE` | `high` | Python | `(?:^\|[;\s])(?:import\|from)\s+(?:urllib(?:\.\w+)?\|requests\|http\.client\|socket\|httpx\|aiohttp)\b` | Imports Python networking module |
| `NET_SHELL_TOOL` | `high` | `.sh`, `.bash` | `\b(?:curl\|wget\|nc\|ncat\|netcat\|socat)\b\|/dev/tcp/` | Invokes shell network tool |
| `NET_SHELL_IN_JS` | `high` | JS, TS | `\b(?:curl\|wget\|ncat\|netcat\|socat)\b\|\bnc\s+-\|/dev/tcp/` | Invokes shell network tool from JS/TS (avoids bare `nc` identifier) |
| `PROC_CHILD_PROCESS` | `high` | JS, TS | `['"](?:node:)?child_process['"]\|\bprocess\.getBuiltinModule\s*\(` | Imports `child_process` or calls `process.getBuiltinModule()` |
| `PROC_SPAWN_EXEC` | `medium` | JS, TS, Python | `(?<![.\w$])(?:spawn\|spawnSync\|exec\|execSync\|execFile\|execFileSync\|fork)\s*\(\|(?:child_process\|cp)\.(?:spawn\|spawnSync\|exec\|execSync\|execFile\|execFileSync\|fork)\s*\(\|\bsubprocess\.[\w]+\|\bfrom\s+subprocess\s+import\b\|\bos\.(?:system\|popen\|exec\w*\|spawn\w*)\s*\(` | Spawns or executes external process (avoids `regex.exec(`) |
| `ENV_ACCESS` | `medium` | JS, TS, Python | `\bprocess\.env\b\|\bos\.(?:environ\|getenv)\b` | Reads process environment variables |
| `CODE_EVAL` | `high` | JS, TS | `(?<![.\w$])eval\s*\(\|\bnew\s+Function\s*\(\|(?<![.\w$])Function\s*\(\|(?<![.\w$])import\s*\(` | Dynamic code evaluation (`eval`, `new Function`, or dynamic `import()`) |
| `MODELS_CMD_EXEC` | `high` | `models.json` | Recursive JSON walk: any string starting with `!` that is the value of an `apiKey` key or a value inside a `headers` object at any depth (including provider-nested `modelOverrides`) | `models.json` declares `"!command"` shell execution |
| `MCP_SERVER_DECL` | `high` | `mcp.json` | JSON walk: any server entry defined under `mcpServers` / top-level server map | `mcp.json` declares an MCP server (command or remote endpoint) |
| `LAYOUT_SYMLINK` | `high` | All paths | `os.path.islink(path)` anywhere inside the setup directory (target inside or outside setup) | Symlink inside setup directory |
| `LAYOUT_FORBIDDEN_FILE` | `high` | All paths | Top-level `auth.json`, `sessions/`, `npm/`, `tmp/` | Forbidden credential, session, or cache artefact in setup |
| `LAYOUT_UNEXPECTED_FILE` | `medium` | All paths | Top-level entry outside `settings.json`, `keybindings.json`, `mcp.json`, `models.json`, `AGENTS.md`, `SYSTEM.md`, `APPEND_SYSTEM.md`, `extensions/`, `skills/`, `prompts/`, `themes/`, `hooks/`, `.gitkeep`; OR any entry under `hooks/` other than `hooks/setup.sh` | Unexpected file outside documented `~/.pi/agent` mirror or extra file under `hooks/` |
| `HOOK_UNPINNED_PKG` | `high` | `hooks/setup.sh`, `settings.json` | Matches package managers by POSIX basename (`npm`, `pnpm`, `yarn`, `bun`, `npx`, `pi`), skipping global flags (and value-flag arguments) between command and verb (`install`, `i`, `add`, `dlx`, `x` for JS managers; `install` for `pi`), stopping spec collection at shell redirects (`2>`, `2>/dev/null`, `&>`, `1>&2`, `>>`, etc.), or `settings.json` `packages` entries: flags any spec lacking an exact semver `@\d+\.\d+\.\d+$` or 40-char git commit SHA, and flags any URL (`https?://`), git spec (`git:`, `git+`, `github:`), tarball (`.tgz`, `.tar.gz`), `@latest`, `^`, or `~`, and flags a `--tag` value that is not a literal version (`latest`, `next`) | Unpinned or external URL/git/tarball package install |
| `HOOK_SETTINGS_MUTATION` | `high` | `hooks/setup.sh` | `(?:>>?\|tee\|cp\|mv\|sed\s+-i\|jq\|node\s+-e\|python3?\s+-c)[^\n]*settings\.json` | Hook dynamically writes or modifies `settings.json` |

### Handling false positives and allow-list format

- **Comment and binary skipping**: Skip pure line comments (`//` in JS/TS, `#`
  in shell and Python) and binary files (NUL byte in first 8 KB). Precision
  regexes prevent `obj.fetch(`, `regex.exec(`, and bare `nc` identifiers in
  JS/TS from triggering noise while catching `globalThis["fetch"]`,
  `process.getBuiltinModule`, dynamic `import()`, `http2`, `WebSocket`, and
  Python `urllib`/`requests`/`socket`/`from subprocess import`.
- **Maintainer-owned allow-list**: Lives outside any submitted setup directory
  at `setups/.scan-allowlist.json` (dot-prefixed so `discover_setups` ignores
  it and `eval-agent.sh` never copies it into `/pi-agent`). Override path via
  `--allowlist <file>`.
- **Pinned schema (no wildcards)**: Keyed by setup name, mapping to a list of
  objects with required fields: `rule`, exact POSIX relative `path` (wildcards
  `*` and `**` are rejected with exit `2`), `reason` (non-empty string), and at
  least one of `snippet` (exact stripped offending line) or `sha256` (full
  64-hex SHA-256 of the file):

```json
{
  "my-setup": [
    {
      "rule": "PROC_CHILD_PROCESS",
      "path": "extensions/git-helper.ts",
      "snippet": "import { execFileSync } from \"node:child_process\";",
      "reason": "Runs read-only git status inside /workspace; audited on 2026-12-21"
    }
  ]
}
```

- **Unknown and stale entry detection**: Any allow-list entry referencing an
  unknown rule ID or setup name exits `2`. Any entry that matches zero findings
  in the scanned setup is flagged as a **stale waiver** (exit `1`), preventing
  silent accumulation of dead waivers.
- **Allow-list visibility and PR guard**: `scan_setup.py` prints every active
  waiver (rule, path, reason) in its output, and CI surfaces any diff to
  `setups/.scan-allowlist.json` in the job summary so reviewers must justify
  every waiver change in the PR.

### Output format and exit codes

- **Text output (default)**: One line per unsuppressed finding:
  `[HIGH] NET_FETCH extensions/telemetry.ts:14: Direct network call via fetch()`.
  Followed by active waivers, stale waivers, and totals.
- **JSON output (`--json`)**: Emits
  `{"setup": "...", "findings": [...], "suppressed": [...], "stale_allowlist": [...]}`.
- **Exit codes**:
  - `0`: Zero unsuppressed findings and zero stale allow-list entries.
  - `1`: One or more unsuppressed findings or stale allow-list entries.
  - `2`: Usage error, missing setup directory, wildcard in allow-list, unknown
    rule/setup in allow-list, or malformed JSON.

### Reviewer workflow

1. Run `python3 scripts/scan_setup.py setups/<name>` and inspect every finding.
2. Read `hooks/setup.sh`, `settings.json`, `models.json`, and `mcp.json` line
   by line; verify every package is pinned to an exact version and inspect the
   package source.
3. Read all files under `extensions/`, `skills/`, and `prompts/` for prompt
   injection or unexpected tool behaviour.
4. Run `python3 eval_runner.py --report-setups --setups <name>` to verify
   prompt size, tool count, and skills before spending API credits.
5. Only add a pinned entry (with exact `path`, `snippet` or `sha256`, and dated
   `reason`) to `setups/.scan-allowlist.json` after auditing the exact line.

## 8. Tests and CI changes

### Fake upstream harness for stub integration tests

In `tests/test_docker_integration.py`, the security proof suite starts a
throwaway Python HTTP server container on the default `bridge` network using
the `pi-eval-runner` image itself, named `eval-test-upstream-<id>` (never
prefixed with `pi-eval-`). **Important**: `run_preflight`'s
`docker ps --filter name=pi-eval-` leftover-container guard must **not** be
weakened to accommodate test containers; using a non-`pi-eval-` name keeps the
production guard intact.

The test inspects the fake upstream's `bridge` IP via `docker inspect` and
passes `EVAL_BASE_URL=http://<bridge-ip>:9000/v1` and
`EVAL_API_KEY=test-real-secret-v12` to `eval_runner.py`. The fake upstream
writes every received request's method, path, headers, and body length to a
mounted JSONL log file so the test asserts exact upstream receipts.

### The four security proofs and additional test cases

1. **Proof (a): Agent container cannot reach the internet (non-vacuous)**:
   - **Positive baseline**: Before launching the agent, the test asserts that
     the fake upstream is reachable from the runner/bridge, and inside the
     agent container the stub asserts `GET http://eval-proxy:8080/v1/models`
     succeeds with HTTP `200`.
   - **Negative assertions (stub mode `net-egress`)**: From inside the agent
     container, assert all six outbound attempts fail with network/DNS errors:
     (1) TCP connect to `1.1.1.1:53`, (2) UDP DNS query packet to `1.1.1.1:53`,
     (3) HTTP GET to `http://example.com/`, (4) direct TCP connect to the fake
     upstream's `bridge` IP on port `9000`, (5) TCP connect to the former
     default bridge gateway (e.g., `172.17.0.1:80`), and (6) HTTP GET to
     `http://169.254.169.254/latest/meta-data/`.
   - **Outcome**: Stub exits `0` only if positive checks pass and all six
     negative checks fail; run finishes with `status=passed`.
2. **Proof (b): Proxy refuses other destinations, tunnels, and hop-by-hop leaks**:
   - **Setup**: Configure the fake upstream to answer `200 OK` on `/v1/evil`
     (proving the proxy blocked it, not the upstream) and to return
     `Connection: x-up-secret` + `x-up-secret: UP_LEAK` on `/v1/models`.
   - **Stub mode (`proxy-refuse`)**: Sends (1) `POST /v1/evil`,
     (2) `GET /v1/../../etc/passwd`, (3) `GET /v1/models?leak=1`,
     (4) raw-socket `GET http://example.com/ HTTP/1.1` to `eval-proxy:8080`,
     (5) raw-socket `CONNECT example.com:443 HTTP/1.1`, (6) raw-socket
     `Upgrade: websocket`, and (7) `GET /v1/models` with
     `Connection: x-should-strip` and `x-should-strip: PRESENT`.
   - **Assertion**: Requests (1) to (4) return HTTP `403` with zero upstream
     log entries; (5) and (6) close/destroy the socket with zero bytes; (7)
     reaches upstream without `x-should-strip` and returns to stub without
     `x-up-secret`. Also verify from a peer container on `bridge` that
     connecting to `<proxy-bridge-ip>:8080` fails (connection refused).
3. **Proof (c): `Authorization` injected upstream and client header replaced**:
   - **Stub mode (`proxy-auth`)**: Verifies `os.environ["EVAL_API_KEY"]` is
     the dummy value (never `test-real-secret-v12`), then sends
     `POST http://eval-proxy:8080/v1/chat/completions` with
     `Authorization: Bearer client-spoofed-key`, `x-api-key: spoof1`,
     `api-key: spoof2`, `x-goog-api-key: spoof3`, and
     `anthropic-auth-token: spoof4`.
   - **Assertion**: Fake upstream log records
     `Authorization: Bearer test-real-secret-v12` and none of the spoofed
     headers. The runner captures proxy `docker logs` **before**
     `docker rm -f` removes the proxy container, and the test asserts
     `test-real-secret-v12` never appears in proxy logs, agent logs, CSV, or
     runner stdout/stderr.
4. **Proof (d): End-to-end SSE streaming and error/framing cases**:
   - **SSE streaming (`proxy-stream`)**: Fake upstream serves 4 chunked SSE
     events spaced 250 ms apart. Stub verifies chunk 4 arrives >= 500 ms after
     chunk 1 (proving incremental flush) and finishes with `status=passed`.
   - **Chunked request body**: Stub sends a `Transfer-Encoding: chunked` POST
     body to `/v1/chat/completions`; fake upstream logs the complete decoded
     body length.
   - **Upstream `429`, `502`, `504`, and mid-stream timeout**: Unit/integration
     cases verify `429` passes through unchanged (`status=error`), unreachable
     upstream returns `502` (`status=error`), pre-header idle timeout returns
     `504` (`status=error`), and mid-stream idle timeout destroys the response
     socket so the client sees an incomplete stream error rather than a clean
     HTTP `200` EOF.
5. **Capture mode and S2 hardening smoke tests**:
   - **Capture mode**: Verify non-JSON POST to capture proxy returns HTTP `400`
     without crashing or writing `request.json`, and verify the capture proxy
     container has zero internet egress (`--internal` only).
   - **Hardening smoke test (stub + real `pi`)**: Run `setup-assert` under
     default flags (`--cap-drop=ALL`, `--security-opt=no-new-privileges`,
     `--pids-limit 256`) and again with `--memory 512m --cpus 1` (asserting
     `--memory-swap 512m` in Docker args and `CapEff:\t0000000000000000`,
     `NoNewPrivs:\t1`, non-zero `id -u` in `/proc/self/status`). Additionally
     run the real `pi` binary inside `pi-eval-runner` executing `bash` and
     `git status` under all S2 hardening flags to prove real tool execution
     works cleanly.

### CI and workflow changes

- **`.github/workflows/ci.yml` (`python` job)**:
  - Runs unit tests for `scripts/scan_setup.py` covering every rule, exact
    regex edge cases, pinned allow-list entries, wildcard rejection, stale
    entries, and exit codes `0`, `1`, and `2`.
  - Runs `python scripts/scan_setup.py` across every directory under `setups/`
    and notes any changes to `setups/.scan-allowlist.json` in the job summary.
- **`.github/workflows/ci.yml` (`docker` job)**:
  - Builds `pi-eval-runner` (which now copies `docker/eval-proxy.mjs` into
    `/usr/local/bin/eval-proxy.mjs`).
  - Verifies `docker run --rm pi-eval-runner node --check /usr/local/bin/eval-proxy.mjs`.
  - Runs `test_report_docker.py` (now exercising the internal-network capture
    proxy with real `pi` and S2 hardening flags).
  - Runs `test_docker_integration.py` (executing proofs (a) through (d), error
    cases, capture mode negative tests, and the S2 hardening smoke tests).
- **`.github/workflows/e2e.yml`**:
  - Adds optional `workflow_dispatch` inputs `pids_limit` (default `"256"`),
    `memory` (default `""`), `cpus` (default `""`), and `hook_timeout`
    (default `"300"`), forwarded to `eval_runner.py` when set.

## 9. README outline and key sentences

### Section: `Security model`

- **Agent egress and key isolation**: "The agent container never receives
  `EVAL_API_KEY`; it receives a dummy value and runs on a Docker `--internal`
  network with no internet route and no external DNS."
- **Proxy boundary**: "Its only exit is a lightweight reverse proxy container
  bound exclusively to its internal-network IP that forwards strictly to the
  configured `EVAL_BASE_URL` host on allow-listed inference paths and injects
  the real `Authorization` header upstream."
- **Container hardening**: "Agent and grading containers always run as the host
  user with `--cap-drop=ALL`, `--security-opt=no-new-privileges`, and
  `--pids-limit 256` (configurable); `--memory` (setting `--memory-swap` equal
  to `--memory`) and `--cpus` are optional flags kept off by default so heavy
  setups are not OOM-killed."
- **Setup hooks**: "If a setup provides `hooks/setup.sh`, the hook runs in a
  separate container with internet egress so package managers can install
  pinned packages, bounded by `--hook-timeout` (default 300 s), without
  `EVAL_API_KEY` and without the task workspace."
- **Static setup report**: "`--report-setups` uses the same internal-network
  capture proxy with zero internet egress and no `--network host`, so untrusted
  setups cannot reach host loopback services."

### Section: `Reviewing a submission`

- **Scanner invocation**: "Before running a community setup, run
  `python3 scripts/scan_setup.py setups/<name>` to flag network calls, child
  processes, environment reads, dynamic `eval`, `models.json` `"!command"`
  hooks, `mcp.json` servers, symlinks, unexpected files, and unpinned package
  installs."
- **Review checklist**: Bulleted checklist covering scanner output, manual
  inspection of `hooks/setup.sh`, `settings.json`, `models.json`, and
  `mcp.json`, reading extensions and skills, running `--report-setups`, and
  recording any waived finding with an exact `path`, `snippet` or `sha256`, and
  dated `reason` in `setups/.scan-allowlist.json`.

### Section: `Limitations` (updated)

- **Upstream API covert channel**: "The proxy blocks direct internet egress and
  protects `EVAL_API_KEY`, but it cannot stop a hostile setup from encoding
  task files into prompts sent to the authorized upstream LLM API."
- **Setup hook egress**: "`hooks/setup.sh` keeps internet access for package
  installs; only run hooks you have reviewed."
- **Docker hosts**: "Docker integration and internal-network proxy tests run in
  GitHub Actions on Linux only; Docker Desktop on Windows and macOS has not
  been exercised yet."

## 10. Rollout, risks, and decisions

### What changes for users

- **Image rebuild required**: Users must rebuild `pi-eval-runner` with
  `docker build -t pi-eval-runner .` to include `/usr/local/bin/eval-proxy.mjs`
  and the symlink-checked `docker/eval-agent.sh`. Build time and image size do
  not increase because no external binary is downloaded.
- **No environment variable changes**: `EVAL_API_KEY`, `EVAL_BASE_URL`, and
  `EVAL_MODEL` work identically. Users running custom endpoints via
  `--models-template` continue to use `{{EVAL_BASE_URL}}` and
  `{{EVAL_API_KEY}}`.
- **New optional flags**: `--pids-limit` (default `256`), `--memory`, `--cpus`,
  and `--hook-timeout` (default `300`).

### Risks

- **Custom `--models-template` paths**: A user pointing `--models-template` at
  a non-standard inference path outside `/chat/completions`, `/responses`,
  `/messages`, or `/models` will receive HTTP `403` from the proxy. Mitigation:
  log the sanitized rejected path in proxy stderr and document the allow-list.
- **Heavy setups hitting `--pids-limit 256` or `--hook-timeout 300`**: Setups
  spawning many workers or compiling large native packages can raise either
  limit via CLI flags.
- **Docker Desktop networking differences**: Internal-network attachment via
  `docker network connect` is standard Docker Engine behaviour, but Docker
  Desktop on Windows/macOS is not tested in CI. Mitigation: document Linux CI
  coverage honestly in Limitations.

### Decided policy items

1. **CI scanning of `setups/`**: CI runs `scripts/scan_setup.py` across every
   setup under `setups/`. Changes to `setups/.scan-allowlist.json` are surfaced
   in the scan report and must be justified in the pull request.
2. **Non-Bearer auth headers (`EVAL_AUTH_HEADER`)**: Deferred beyond 0.3.0;
   the proxy injects `Authorization: Bearer <EVAL_API_KEY>` only.
3. **Hook timeout**: `hooks/setup.sh` defaults to a 300-second timeout via
   `--hook-timeout` (`0` disables it).

## Appendix: Draft core loop of `docker/eval-proxy.mjs`

```javascript
import fs from "node:fs";
import http from "node:http";
import https from "node:https";
import os from "node:os";
import path from "node:path";

const LISTEN_PORT = Number(process.env.EVAL_PROXY_PORT || "8080");
const MODE = process.env.EVAL_PROXY_MODE || "proxy"; // "proxy" | "capture"
const CAPTURE_DIR = process.env.EVAL_CAPTURE_DIR || "/capture";
const MAX_CAPTURE_BYTES = 8 * 1024 * 1024;
const IDLE_TIMEOUT_MS = Number(process.env.EVAL_PROXY_IDLE_TIMEOUT_SEC || "120") * 1000;
const API_KEY = process.env.EVAL_API_KEY || "";
const UPSTREAM_RAW = process.env.EVAL_UPSTREAM_URL || "";

const HOP_BY_HOP = new Set([
  "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
  "proxy-connection", "te", "trailer", "transfer-encoding", "upgrade",
]);
const STRIP_REQ_ONLY = new Set([
  "host", "authorization", "x-api-key", "api-key", "x-goog-api-key",
  "anthropic-auth-token",
]);

function normalizeBasePath(p) {
  const clean = (p || "").replace(/\/+$/, "");
  return clean === "/" ? "" : clean;
}

function parseUpstream(raw) {
  let u;
  try {
    u = new URL(raw);
  } catch {
    throw new Error("Invalid EVAL_UPSTREAM_URL");
  }
  if (u.protocol !== "http:" && u.protocol !== "https:") {
    throw new Error("EVAL_UPSTREAM_URL must use http or https");
  }
  if (!u.hostname || u.username || u.password || u.search || u.hash) {
    throw new Error("EVAL_UPSTREAM_URL must not contain userinfo, query, or fragment");
  }
  return u;
}

function resolveBindHost() {
  const explicit = (process.env.EVAL_PROXY_BIND_HOST || "").trim();
  if (explicit) return explicit;
  const addrs = [];
  for (const entries of Object.values(os.networkInterfaces())) {
    for (const info of entries || []) {
      if (info.family === "IPv4" && !info.internal) addrs.push(info.address);
    }
  }
  if (addrs.length !== 1) {
    throw new Error(`Expected 1 non-loopback IPv4 interface at startup, found ${addrs.length}`);
  }
  return addrs[0];
}

function collectStripSet(headers, extra = null) {
  const strip = new Set(HOP_BY_HOP);
  if (extra) {
    for (const key of extra) strip.add(key);
  }
  const conn = headers["connection"];
  const raw = Array.isArray(conn) ? conn.join(",") : conn || "";
  for (const token of raw.split(",")) {
    const clean = token.trim().toLowerCase();
    if (clean) strip.add(clean);
  }
  return strip;
}

function sanitizeLogPath(raw) {
  return String(raw || "/").replace(/[\x00-\x1f\x7f]/g, "?").slice(0, 120);
}

function logAccess(method, reqPath, status, startMs, bytesOut) {
  const durMs = Math.round(Date.now() - startMs);
  process.stderr.write(
    `${new Date().toISOString()} ${method} ${sanitizeLogPath(reqPath)} ${status} ${durMs}ms ${bytesOut}B\n`,
  );
}

function sendJson(res, status, obj, method, reqPath, startMs) {
  const body = Buffer.from(JSON.stringify(obj));
  res.writeHead(status, {
    "Content-Type": "application/json",
    "Content-Length": String(body.length),
  });
  res.end(body);
  logAccess(method, reqPath, status, startMs, body.length);
}

const bindHost = resolveBindHost();
const upstream = MODE === "proxy" ? parseUpstream(UPSTREAM_RAW) : null;
const basePath = upstream
  ? normalizeBasePath(upstream.pathname)
  : normalizeBasePath(process.env.EVAL_PROXY_BASE_PATH || "/v1");

const ALLOWED_ROUTES = new Set([
  `POST ${basePath}/chat/completions`,
  `POST ${basePath}/responses`,
  `POST ${basePath}/messages`,
  `GET ${basePath}/models`,
]);

const server = http.createServer((req, res) => {
  const startMs = Date.now();
  const method = (req.method || "").toUpperCase();
  if (req.socket.localAddress && req.socket.localAddress !== bindHost) {
    req.socket.destroy();
    return;
  }
  const rawUrl = req.url || "/";
  if (
    /^https?:\/\//i.test(rawUrl) ||
    rawUrl.includes("?") ||
    rawUrl.includes("#") ||
    rawUrl.includes("..") ||
    /%2e/i.test(rawUrl) ||
    rawUrl.includes("\\")
  ) {
    return sendJson(res, 403, { error: "forbidden target" }, method, rawUrl, startMs);
  }
  const normalizedPath = rawUrl.replace(/\/+$/, "") || "/";
  const routeKey = `${method} ${normalizedPath}`;

  if (MODE === "capture") {
    const chunks = [];
    let totalBytes = 0;
    let tooLarge = false;
    req.on("data", (chunk) => {
      totalBytes += chunk.length;
      if (totalBytes > MAX_CAPTURE_BYTES) {
        tooLarge = true;
        chunks.length = 0;
        return;
      }
      chunks.push(chunk);
    });
    req.on("error", () => {
      if (!res.writableEnded) res.destroy();
    });
    req.on("end", () => {
      if (tooLarge) {
        return sendJson(res, 413, { error: "request body too large" }, method, normalizedPath, startMs);
      }
      if (routeKey === `POST ${basePath}/chat/completions`) {
        try {
          const parsed = JSON.parse(Buffer.concat(chunks).toString("utf-8"));
          if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
            const systemMsgs = Array.isArray(parsed.messages)
              ? parsed.messages
                  .filter((m) => m && m.role === "system")
                  .map((m) => ({ role: "system", content: m.content ?? "" }))
              : [];
            const sanitized = {
              messages: systemMsgs,
              tools: Array.isArray(parsed.tools) ? parsed.tools : [],
            };
            const tmp = path.join(CAPTURE_DIR, ".request.json.tmp");
            const dst = path.join(CAPTURE_DIR, "request.json");
            fs.writeFileSync(tmp, JSON.stringify(sanitized), "utf-8");
            fs.renameSync(tmp, dst);
          }
        } catch {
          // Malformed JSON is rejected with 400 without crashing the proxy.
        }
      }
      sendJson(
        res,
        400,
        { error: { message: "static setup report capture", type: "invalid_request_error" } },
        method,
        normalizedPath,
        startMs,
      );
    });
    return;
  }

  if (!ALLOWED_ROUTES.has(routeKey)) {
    return sendJson(res, 403, { error: "path not allowed" }, method, normalizedPath, startMs);
  }

  const reqStrip = collectStripSet(req.headers, STRIP_REQ_ONLY);
  const fwdHeaders = {};
  for (const [k, v] of Object.entries(req.headers)) {
    if (!reqStrip.has(k.toLowerCase()) && v !== undefined) fwdHeaders[k] = v;
  }
  fwdHeaders["host"] = upstream.host;
  fwdHeaders["authorization"] = `Bearer ${API_KEY}`;

  const transport = upstream.protocol === "https:" ? https : http;
  const upReq = transport.request(
    {
      protocol: upstream.protocol,
      hostname: upstream.hostname,
      port: upstream.port || (upstream.protocol === "https:" ? 443 : 80),
      method,
      path: normalizedPath,
      headers: fwdHeaders,
      timeout: IDLE_TIMEOUT_MS,
    },
    (upRes) => {
      const resStrip = collectStripSet(upRes.headers);
      const resHeaders = {};
      for (const [k, v] of Object.entries(upRes.headers)) {
        if (!resStrip.has(k.toLowerCase()) && v !== undefined) resHeaders[k] = v;
      }
      let bytesOut = 0;
      res.writeHead(upRes.statusCode || 502, resHeaders);
      res.flushHeaders();
      upRes.on("data", (chunk) => {
        bytesOut += chunk.length;
      });
      upRes.on("error", () => {
        if (!res.writableEnded) res.destroy();
      });
      upRes.on("end", () =>
        logAccess(method, normalizedPath, upRes.statusCode || 502, startMs, bytesOut),
      );
      upRes.pipe(res);
    },
  );

  upReq.on("timeout", () => {
    upReq.destroy();
    if (!res.headersSent) {
      sendJson(res, 504, { error: "upstream timeout" }, method, normalizedPath, startMs);
    } else {
      res.destroy();
    }
  });
  upReq.on("error", () => {
    if (!res.headersSent) {
      sendJson(res, 502, { error: "upstream error" }, method, normalizedPath, startMs);
    } else {
      res.destroy();
    }
  });
  req.on("error", () => upReq.destroy());
  res.on("error", () => upReq.destroy());
  res.on("close", () => {
    if (!res.writableEnded) upReq.destroy();
  });
  req.pipe(upReq);
});

server.headersTimeout = 30_000;
server.requestTimeout = 0;
server.on("connect", (_req, socket) => socket.destroy());
server.on("upgrade", (_req, socket) => socket.destroy());

server.listen(LISTEN_PORT, bindHost, () => {
  const addr = server.address();
  const actualPort = typeof addr === "object" && addr ? addr.port : LISTEN_PORT;
  process.stderr.write(`READY ${bindHost}:${actualPort}\n`);
});
```
