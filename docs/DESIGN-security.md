# Security Hardening Design (v1.2 / 0.3.0)

Status: proposed design for review before implementation. Binding contracts remain
in `docs/PLAN-v1.2.md`, `docs/PLAN.md`, and `docs/PLAN-v1.1.md`.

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
  fixed host of `EVAL_BASE_URL`.
- **Eliminate `--network host` from `--report-setups`**: Reuse the internal
  network pattern with the proxy in capture mode so untrusted setups cannot
  probe host loopback services during static reporting.
- **Harden agent and grading containers**: Apply `--cap-drop=ALL`,
  `--security-opt=no-new-privileges`, and configurable `--pids-limit`,
  `--memory`, and `--cpus` limits while keeping `pi` functional as the host
  user.
- **Provide a static submission scanner**: Ship `scripts/scan_setup.py`
  (standard library only) to flag network calls, process execution, dynamic
  eval, unexpected layout files, and unpinned npm installs before review.
- **Prove every property in CI**: Add stub-`pi` integration tests that verify
  egress blocking, destination refusal, key injection, end-to-end SSE
  streaming, and hardening flags on GitHub Actions.

### Non-goals

- **Blocking covert exfiltration through the inference API**: The agent must
  send the task prompt and workspace excerpts to the configured upstream API to
  solve the task. Preventing a malicious setup from encoding extra workspace data
  into legitimate model prompts is outside the scope of a network proxy.
- **Cutting network access for `hooks/setup.sh`**: Setup hooks install pinned
  npm or git packages and require internet egress to reach registries. Hooks
  still run without `EVAL_API_KEY`, and reviewers audit them statically before
  execution.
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
- **Provider configuration** (`models-configuration.md`): Custom providers in
  `models.json` resolve `baseUrl` for API requests and `apiKey` via `"$NAME"`
  environment interpolation, sending `Authorization: Bearer` on
  `openai-completions` endpoints.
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
| Malicious setup code in agent container | Task content (`prompt.txt`, `repo/`) | Send files to an attacker server over HTTP/HTTPS/DNS or scan LAN/loopback | Agent container sits on a Docker `--internal` network with no default route and no external DNS; proxy forwards only to fixed `EVAL_BASE_URL` host and allow-listed paths | Covert exfiltration via prompts sent to the authorized upstream LLM API |
| Malicious setup code in agent container | Host / container runtime | Escalate privileges, fork-bomb the runner, or exhaust host RAM/CPU | `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--pids-limit 256`, optional `--memory` and `--cpus`, non-root `--user` | Kernel vulnerabilities (contained by ephemeral CI runners); CPU/RAM exhaustion if optional limits are left off |
| Malicious setup hook (`hooks/setup.sh`) | `EVAL_API_KEY` and task content | Exfiltrate key or task repo while npm egress is open | Hook runs before the workspace is mounted and without `EVAL_API_KEY`; `/workspace` is not mounted in the hook container | Hook can contact arbitrary hosts or abuse runner CPU/disk during install; mitigated by `scripts/scan_setup.py` and manual PR review |
| Tampered npm package installed by hook | `EVAL_API_KEY` and task content | Install-time script runs during hook, or runtime payload activates when `pi` starts | Install-time script has no key and no task workspace; runtime payload executes inside the internal-network agent container with dummy key and hardening flags | Unpinned package can still ship malicious code that tampers with the workspace or wastes inference quota; mitigated by pinning checks in `scripts/scan_setup.py` |
| Malicious setup code or tampered package | Upstream inference account | Burn tokens with infinite loops, huge prompts, or non-chat API endpoints | Proxy path allow-list blocks account-management endpoints; `--timeout` and `--max-tokens` cap per-run spend | Attacker can still waste up to `--timeout` or `--max-tokens` of inference credits per run |
| Malicious task pack (`tasks/<id>/`) | Runner host or grading integrity | Plant hostile `test_hidden.sh` or `agent-settings.json` | Grading runs with `--network none`, `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--pids-limit`, and read-only `/grade` | Task packs are maintainer-curated inputs, not untrusted submissions; hostile `test_hidden.sh` can still burn grading CPU up to `--grade-timeout` |

### What v1.2 does NOT defend against

- **Upstream API covert channel**: Because the agent must send prompts to the
  configured inference API, a hostile setup could still embed starter code in
  prompts sent to that upstream provider.
- **Inference quota waste within run limits**: A hostile setup can trigger
  valid chat completions up to `--timeout` and `--max-tokens`.
- **Hostile network activity during `hooks/setup.sh`**: Setup hooks keep
  internet egress so `npm` and `pi update` can fetch pinned packages. Review
  every hook with `scripts/scan_setup.py` before running it.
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

A minimal `Caddyfile` disables the admin API (`admin off`), restricts methods
and paths via a named matcher (`@allowed`), sets `flush_interval -1` for
immediate SSE flushing, overwrites `Authorization` with
`header_up Authorization "Bearer {$EVAL_API_KEY}"`, and configures access
logging without bodies:

```caddyfile
{
    admin off
    auto_https off
}

:8080 {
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
                dial_timeout 15s
                response_header_timeout 30s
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

`node:22-bookworm-slim` is already the base image of `pi-eval-runner`. A single
ESM script (`docker/eval-proxy.mjs`, ~140 lines) using only `node:http`,
`node:https`, and `node:url` adds zero external binaries, zero npm packages,
and zero image size.

Node's `http` and `https` modules are natively HTTP/1.1 and stream-first:

- **Zero-framing request forwarding**: `req.pipe(upReq)` forwards both
  `Content-Length` and `Transfer-Encoding: chunked` request bodies natively
  with backpressure.
- **Unbuffered SSE streaming**: Calling `res.flushHeaders()` followed by
  `upRes.pipe(res)` flushes every upstream chunk as soon as the socket receives
  it, with native chunked transfer encoding and backpressure.
- **Unified capture mode**: Adding ~30 lines for `EVAL_PROXY_MODE=capture`
  lets `--report-setups` reuse the exact same internal-network container
  pattern, eliminating `--network host` on Linux.
- **Known lifecycle detail**: In Node 16+, `req.on("close")` fires as soon as
  the incoming request body finishes reading, not when the client socket drops.
  Client disconnects must therefore be hooked on `res.on("close")` (destroying
  `upReq` only when `!res.writableEnded`).

### Streaming experiment measurements

We ran a throwaway benchmark outside the repository (Python 3.14.0 and Node
v24.16.0 on loopback) against a mock upstream sending 6 chunked SSE events
spaced 150 ms apart (~120 bytes each), measuring per-chunk delivery latency
from upstream write to client receipt and verifying `Authorization` header
replacement (`Bearer CLIENT_DUMMY_KEY` replaced with `Bearer REAL_UPSTREAM_KEY`).

| Mode | Chunks | Auth received upstream | Per-chunk latencies (ms) | Median (ms) | Max (ms) | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| Direct upstream (Python) | 6 | `Bearer CLIENT_DUMMY_KEY` | 0.15, 0.17, 0.13, 0.16, 0.15, 0.14 | 0.15 | 0.17 | Baseline |
| Option B: Python `read(4096)` | 6 | `Bearer REAL_UPSTREAM_KEY` | 751.85, 601.49, 451.32, 300.99, 150.82, 0.28 | 451.32 | 751.85 | Buffered all 6 chunks until EOF |
| Option B: Python `read1(4096)` | 6 | `Bearer REAL_UPSTREAM_KEY` | 0.27, 0.29, 0.22, 0.24, 0.22, 0.22 | 0.24 | 0.29 | Immediate flush; manual chunk re-encoding |
| Direct upstream (Node) | 6 | `Bearer CLIENT_DUMMY_KEY` | 0.84, 0.42, 0.32, 0.35, 0.41, 0.70 | 0.42 | 0.84 | Baseline |
| Option C: Node `node:http` proxy | 6 | `Bearer REAL_UPSTREAM_KEY` | 0.48, 0.59, 0.45, 0.33, 0.39, 0.89 | 0.48 | 0.89 | Immediate flush; `/v1/evil` returned HTTP 403 |

### Comparison matrix

| Criterion | Option A: Caddy | Option B: Python stdlib | Option C: Node `node:http` |
| --- | --- | --- | --- |
| Correctness of streaming | Excellent (`flush_interval -1`) | Good only with `read1()` and manual chunked framing | Excellent (native HTTP/1.1 streaming and backpressure; 0.48 ms median) |
| Auditability | Small Caddyfile, opaque 40+ MB binary | ~180 lines of readable stdlib Python | ~140 lines of readable ESM using built-in modules |
| Supply chain | External binary download, 2 arch SHA-256 hashes, CVE tracking | Zero new dependencies | Zero new dependencies (Node 22 is the base image) |
| Image size | +40 to 45 MB | +0 MB (~6 KB script) | +0 MB (~5 KB script) |
| Maintainability | Low code, medium dependency churn | Medium (manual HTTP/1.1 framing) | High (small script, native HTTP/1.1 stack) |
| Failure modes | Admin API or default log header leak if misconfigured; no capture mode | `read()` buffering regression; chunked request framing bugs | `req.on("close")` vs `res.on("close")` (caught and unit-tested) |

### Decision

**Choose Option C: Node.js built-in `node:http` / `node:https`
(`docker/eval-proxy.mjs`).** It achieves sub-millisecond per-chunk SSE
forwarding without manual chunked encoding, adds zero supply-chain surface and
zero image size, keeps every security rule directly auditable in ~140 lines,
and natively supports capture mode to remove `--network host` from
`--report-setups`.

### Proxy security rules

- **Fixed upstream origin**: Read from `EVAL_UPSTREAM_URL` (e.g.,
  `https://api.cheapestinference.com/v1`). The proxy parses scheme, hostname,
  port, and base path once at startup and ignores any client `Host` header or
  absolute-URI request target (`http://...` in `req.url` is rejected with
  `403`).
- **Path and method allow-list**: Only exact normalized paths under the
  configured upstream base path are forwarded: `POST <base>/chat/completions`,
  `POST <base>/responses`, `POST <base>/messages` (for Anthropic-compatible
  templates), and `GET <base>/models`. Any path containing `..`, `%2e`, `\\`,
  or outside the allow-list returns HTTP `403`.
- **Header handling**: Strip all hop-by-hop headers (`connection`,
  `keep-alive`, `proxy-authenticate`, `proxy-authorization`, `te`, `trailer`,
  `transfer-encoding`, `upgrade`) and any client-supplied `authorization`,
  `x-api-key`, or `host` header. Set `Host` to the fixed upstream authority and
  set `Authorization: Bearer <EVAL_API_KEY>` (or `x-api-key` only when
  explicitly configured for an Anthropic template via `EVAL_AUTH_HEADER`).
- **Timeouts**: Apply a 30-second upstream connect/response-header timeout and
  a 120-second idle socket timeout between chunks (configurable via
  `EVAL_PROXY_TIMEOUT_SEC`). Timeouts return HTTP `504` (`502` on upstream
  network errors), which Pi retries and the runner records as `status=error`.
- **Access logging**: Emit one line per request to stderr containing timestamp,
  method, normalized path, status code, duration in milliseconds, and response
  byte count. Never log headers, query strings, request bodies, response
  bodies, or `EVAL_API_KEY`.

## 4. Network topology and proxy lifecycle

### Network diagram

```text
                       Internet / Fixed Upstream
                   (host of EVAL_BASE_URL, e.g. HTTPS)
                                  ^
                                  |  bridge (default Docker network)
                                  |
                  +---------------+---------------+
                  |    pi-eval-proxy-<id>         |
                  |  node /usr/local/bin/         |
                  |       eval-proxy.mjs          |
                  |  env: EVAL_API_KEY (REAL)     |
                  |  env: EVAL_UPSTREAM_URL       |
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

  Separate containers (unchanged network boundaries):
  - Hook container  (pi-eval-hook-...):  default bridge, NO EVAL_API_KEY, NO /workspace
  - Grade container (pi-eval-grade-...): --network none, read-only /grade
```

### Why external egress and DNS fail in the agent container

- **No route to the internet**: A Docker network created with
  `docker network create --internal` omits the default gateway route inside
  attached containers. Direct TCP or UDP connections to public IPs (such as
  `1.1.1.1:53`) fail immediately with `ENETUNREACH`.
- **No external DNS resolution**: Docker's embedded DNS server (`127.0.0.11`)
  on an `--internal` network answers only for container names and aliases on
  that network (`eval-proxy`) and does not forward external lookups to host or
  public resolvers.
- **No path to other bridge containers**: Because the agent container is not
  attached to `bridge`, it cannot reach any other container on `bridge` or the
  host gateway IP.

### Proxy lifecycle (per invocation)

- **Start once per runner invocation**: After preflight passes and before the
  first pending run, the runner creates `pi-eval-net-<id>` with
  `docker network create --internal pi-eval-net-<id>`. It then starts the
  proxy container detached on `bridge`:
  `docker run -d --rm --name pi-eval-proxy-<id> --network bridge --cap-drop=ALL --security-opt=no-new-privileges --read-only --pids-limit 64 -e EVAL_API_KEY -e EVAL_UPSTREAM_URL=<base_url> <image> node /usr/local/bin/eval-proxy.mjs`.
- **Attach internal network with alias**: Immediately after `docker run -d`,
  the runner attaches the internal network:
  `docker network connect --alias eval-proxy pi-eval-net-<id> pi-eval-proxy-<id>`.
  Running on `bridge` first and connecting the internal network second avoids
  Docker CLI single-`--network` limitations and ensures the proxy has both
  egress and the stable DNS name `eval-proxy`.
- **Readiness and liveness check**: The proxy prints `READY 8080` to stderr
  once its listening socket is bound. The runner polls `docker logs` (timeout
  10 s) until `READY 8080` appears before starting the first run, and checks
  `docker inspect -f '{{.State.Running}}'` before each subsequent run
  (restarting the proxy if it exited unexpectedly).
- **Why per invocation rather than per run**: Runs execute strictly one at a
  time (`concurrency = 1`), and the proxy is stateless (it stores no bodies,
  no sessions, and no per-run files). Reusing one proxy per invocation avoids
  30+ network/container creation cycles per benchmark while keeping the same
  security boundary.
- **Cleanup on normal exit, error, or Ctrl-C**: `ActiveContainerTracker`
  records the active run container (`agent`/`hook`/`grade`), the proxy
  container name, and the internal network name. On `KeyboardInterrupt`,
  `SIGTERM`, or `finally`, the runner kills the active run container first,
  then runs `docker kill pi-eval-proxy-<id>` (auto-removed via `--rm`), and
  finally runs `docker network rm pi-eval-net-<id>`.

### Report probe (`--report-setups`) replacement

Today `--report-setups` uses `--network host` on Linux so the probe container
can reach the host's `127.0.0.1` capture server. That exposes host loopback
services to untrusted setup extensions during reporting.

In v1.2, `--report-setups` replaces `RequestCaptureServer` and `--network host`
with the same internal-network pattern:

- **Zero-egress capture proxy**: Create `pi-eval-net-<id>` (`--internal`) and
  start `eval-proxy.mjs` attached **only** to `pi-eval-net-<id>` with alias
  `eval-proxy` (never attached to `bridge`). Set `EVAL_PROXY_MODE=capture` and
  bind-mount a per-setup writable temp directory at `/capture`.
- **Capture and stop**: When `pi` inside the probe container posts to
  `http://eval-proxy:8080/v1/chat/completions`, the capture proxy strips all
  headers, writes only `messages` (system role only) and `tools` to
  `/capture/request.json`, responds with HTTP `400`, and signals capture
  completion. The runner detects `/capture/request.json` and kills the probe
  container immediately.
- **Uniform across platforms**: Linux, macOS, and Windows Docker Desktop all
  use the exact same internal-network code path without `--network host` or
  `host.docker.internal`.

## 5. Runner changes

### CLI flags

| Flag | Type | Default | Validation and behaviour |
| --- | --- | --- | --- |
| `--pids-limit` | int | `256` | Passed to agent and grading containers as `--pids-limit <N>`. `0` disables the limit. Negative or non-integer values exit `2`. |
| `--memory` | str | unset (`None`) | Off by default. When set (e.g., `2g`, `512m`), passed as `--memory <val>` to agent and grading containers. Empty string exits `2`. |
| `--cpus` | str | unset (`None`) | Off by default. When set (e.g., `2`, `1.5`), passed as `--cpus <val>` to agent and grading containers. Non-positive or non-numeric values exit `2`. |

### Component changes in `eval_runner.py`

- **Generated `models.json`**: `generate_models_json` receives the proxy base
  URL `http://eval-proxy:8080<upstream_base_path>` (where `<upstream_base_path>`
  is the normalized path of `EVAL_BASE_URL`, default `/v1`) instead of the
  external `EVAL_BASE_URL`. The `apiKey` field stays `"$EVAL_API_KEY"`, while
  the agent container's environment receives `EVAL_API_KEY=eval-proxy-dummy`.
  When `--models-template` is used, `{{EVAL_BASE_URL}}` resolves to the proxy
  URL inside the agent container, while the real `EVAL_BASE_URL` goes to the
  proxy container.
- **Preflight (`run_preflight`)**: Validates that `EVAL_BASE_URL` parses as
  `http://` or `https://` with a non-empty hostname. Checks for leftover
  `pi-eval-*` containers (which already matches `pi-eval-proxy-*`). Runs
  `pi --offline --list-models eval` with `--network none`, `--cap-drop=ALL`,
  `--security-opt=no-new-privileges`, and a dummy `EVAL_API_KEY`, so the real
  key never enters the preflight container.
- **Hook (`build_hook_command`)**: Keeps default `bridge` networking (required
  for npm registry access) and keeps `EVAL_API_KEY` unset. Adds
  `--cap-drop=ALL` and `--security-opt=no-new-privileges`.
- **Agent (`build_agent_command`)**: Adds `--network <internal_net>`,
  `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--pids-limit <N>`
  (when `> 0`), and optional `--memory` / `--cpus`. Passes a subprocess `env`
  copy where `EVAL_API_KEY` is set to the dummy value `eval-proxy-dummy`
  (passed to Docker via `-e EVAL_API_KEY` by name only).
- **Grading (`build_grade_command`)**: Keeps `--network none` and read-only
  `/grade`. Adds `--cap-drop=ALL`, `--security-opt=no-new-privileges`,
  `--read-only`, `--tmpfs /tmp:rw,nosuid,nodev,size=128m`, `--pids-limit <N>`,
  and optional `--memory` / `--cpus`.
- **Dry run (`run_dry_run`)**: Prints the redacted proxy startup, network
  creation, and hardened agent/grade commands without invoking Docker.
- **Unchanged contracts**: Statuses (`passed`, `failed`, `timeout`, `budget`,
  `invalid`, `error`), runner exit codes (`0`, `1`, `2`, `130`), resume rules,
  and CSV columns up to `compactions` do not change.

## 6. Container hardening flag table

| Flag | Default | Containers | Security effect | What `pi` needs and operational impact |
| --- | --- | --- | --- | --- |
| `--cap-drop=ALL` | Always on | Agent, Grade, Hook, Proxy, Preflight | Drops all Linux capabilities (`CapEff = 0`); blocks raw sockets, mounts, `ptrace`, `setuid` helpers | `pi`, Node 22, Python 3, `pytest`, `git`, and `bash` need zero capabilities when running as a regular user |
| `--security-opt=no-new-privileges` | Always on | Agent, Grade, Hook, Proxy, Preflight | Sets `NoNewPrivs = 1`; prevents gaining privileges via setuid/setgid binaries or file capabilities | Transparent to `pi` and child tools; blocks privilege escalation if a setuid binary exists in the base image |
| `--pids-limit <N>` | `256` (CLI flag) | Agent, Grade (`64` on Proxy) | Caps total processes and threads in the container cgroup, stopping fork bombs | Node 22 + `pi` uses ~12 to 20 threads at idle; `bash` tool + `pytest` adds ~5 to 20; 256 gives generous headroom for normal setups while heavy setups with sub-agents or codemode workers can raise it (e.g., `--pids-limit 512`) |
| `--memory <val>` | Off (CLI flag) | Agent, Grade | Caps container RAM (and swap if not separately configured) via cgroup | Off by default so heavy setups (indexing, local embeddings, multiple Node workers) are not OOM-killed unexpectedly; operators can set `--memory 4g` on constrained runners |
| `--cpus <val>` | Off (CLI flag) | Agent, Grade | Caps CPU quota per container | Off by default because `concurrency = 1` already dedicates the runner to one container and wall-clock time is a benchmark metric |
| `--read-only` + `--tmpfs /tmp` | On for Grade and Proxy; off for Agent | Grade, Proxy | Makes container root filesystem immutable; only `/tmp` tmpfs is writable | Safe on Grade (`python3 -I -B` writes no bytecode, `/grade` is ro) and Proxy (stateless). Kept off on Agent because non-root `--user <uid>:<gid>` already blocks writes to root-owned `/usr`, `/etc`, `/bin`, while keeping `/var/tmp` and tool caches compatible with arbitrary `bash` commands |
| `--ulimit` | Off | None | Restricts open file descriptors or stack size | Kept off: daemon defaults work cleanly with Node, `ripgrep`, and Python; artificial low `nofile` limits risk breaking repo-wide searches in large setups |

### Paths that remain writable in the agent container

- **`/workspace`** (bind mount, rw): Task repository copy modified by the agent.
- **`/pi-agent`** (bind mount, rw, also `HOME`): Writable copy of the setup
  where `pi` writes `auth.json`, `models-store.json`, and extension state.
- **`/tmp`** (container layer, rw): Temporary files created by `bash`, `git`,
  `pytest`, and Node.

## 7. Static scanner (`scripts/scan_setup.py`)

`scripts/scan_setup.py` uses the Python standard library only (`argparse`,
`fnmatch`, `json`, `pathlib`, `re`, `sys`). It scans a setup directory before
a maintainer reviews or runs a community submission.

### File types scanned

- **Code and scripts**: `.js`, `.mjs`, `.cjs`, `.ts`, `.mts`, `.cts`, `.sh`,
  `.bash`, `.py`.
- **Configuration manifests**: `settings.json`, `mcp.json`, `package.json`.
- **Directory layout**: Every file and directory path under the setup root.

### Rule catalogue

| Rule ID | Severity | Scope | Pattern / check | Message |
| --- | --- | --- | --- | --- |
| `NET_FETCH` | `high` | JS, TS | `\bfetch\s*\(` | Direct network call via `fetch()` |
| `NET_NODE_MODULE` | `high` | JS, TS | `require`/`import` of `(node:)?(http\|https\|net\|dns\|dgram\|tls)` | Imports Node networking module |
| `NET_SHELL_TOOL` | `high` | `.sh`, `.bash`, JS, TS | `\b(curl\|wget\|nc\|ncat\|netcat\|socat)\b` or `/dev/tcp/` | Invokes shell network tool |
| `PROC_CHILD_PROCESS` | `high` | JS, TS | `require`/`import` of `(node:)?child_process` | Imports `child_process` module |
| `PROC_SPAWN_EXEC` | `medium` | JS, TS, Python | `\b(spawn\|spawnSync\|exec\|execSync\|execFile\|execFileSync\|fork)\s*\(` or `subprocess\.\|os\.system\(` | Spawns or executes external process |
| `ENV_ACCESS` | `medium` | JS, TS, Python | `\bprocess\.env\b` or `\bos\.(environ\|getenv)\b` | Reads process environment variables |
| `CODE_EVAL` | `high` | JS, TS | `\beval\s*\(` or `\bnew\s+Function\b` | Dynamic code evaluation via `eval()` or `new Function` |
| `LAYOUT_FORBIDDEN_FILE` | `high` | All paths | Top-level `auth.json`, `sessions/`, `npm/`, `tmp/` | Forbidden credential, session, or cache artefact in setup |
| `LAYOUT_UNEXPECTED_FILE` | `medium` | All paths | Top-level entry outside documented `~/.pi/agent` mirror (`settings.json`, `keybindings.json`, `mcp.json`, `models.json`, `AGENTS.md`, `SYSTEM.md`, `APPEND_SYSTEM.md`, `extensions/`, `skills/`, `prompts/`, `themes/`, `hooks/setup.sh`, `.gitkeep`) | File or directory outside documented `~/.pi/agent` mirror |
| `HOOK_UNPINNED_NPM` | `high` | `hooks/setup.sh`, `settings.json` | `npm (install\|i)`, `npx`, `pi install`, or `packages` entry using `npm:` without an exact semver pin `@<major>.<minor>.<patch>` (rejects unversioned names, `@latest`, `^`, `~`) | Unpinned npm package install |

### Handling false positives and allow-list format

- **Comment skipping**: The scanner skips pure line comments (`//` in JS/TS,
  `#` in shell and Python) and binary files (detected by NUL byte in the first
  8 KB). It intentionally stays conservative rather than parsing full ASTs,
  because obfuscated strings or template literals should be caught by review.
- **Maintainer-owned allow-list**: Allow-listed entries live outside any
  submitted setup directory at `setups/.scan-allowlist.json` (dot-prefixed so
  `discover_setups` ignores it and `eval-agent.sh` never copies it into
  `/pi-agent`). A custom path can be passed with `--allowlist <file>`.
- **Schema**: A JSON object keyed by setup name, mapping to a list of objects
  with required string fields `rule`, `path` (POSIX relative path or glob), and
  non-empty `reason`:

```json
{
  "my-setup": [
    {
      "rule": "PROC_CHILD_PROCESS",
      "path": "extensions/git-helper.ts",
      "reason": "Runs read-only git status inside /workspace; audited on 2026-12-21"
    }
  ]
}
```

- **Visibility**: Even when findings are suppressed by the allow-list, the
  scanner prints a summary line (`Suppressed: N finding(s) via allow-list`) so
  reviewers always see what was waived.

### Output format and exit codes

- **Text output (default)**: One line per unsuppressed finding:
  `[HIGH] NET_FETCH extensions/telemetry.ts:14: Direct network call via fetch()`.
  Ends with a summary line of total findings and suppressed count.
- **JSON output (`--json`)**: Emits `{"setup": "...", "findings": [...], "suppressed": [...]}` for CI consumption.
- **Exit codes**:
  - `0`: Zero unsuppressed findings.
  - `1`: One or more unsuppressed findings.
  - `2`: Usage error, missing setup directory, or malformed allow-list JSON.

### Reviewer workflow

1. Run `python3 scripts/scan_setup.py setups/<name>` and inspect every finding.
2. Read `hooks/setup.sh` and `settings.json` line by line; verify every npm
   package is pinned to an exact version and inspect the package source.
3. Read all files under `extensions/`, `skills/`, and `prompts/` for prompt
   injection or unexpected tool behaviour.
4. Run `python3 eval_runner.py --report-setups --setups <name>` to verify
   prompt size, tool count, and skills before spending API credits.
5. Only add an entry to `setups/.scan-allowlist.json` with a dated `reason`
   after manually auditing the exact file and line.

## 8. Tests and CI changes

### Fake upstream harness for stub integration tests

In `tests/test_docker_integration.py`, the security proof suite starts a
throwaway Python HTTP server container on the default `bridge` network using
the `pi-eval-runner` image itself (`pi-eval-test-upstream-<id>`), obtains its
bridge IP via `docker inspect`, and passes `EVAL_BASE_URL=http://<bridge-ip>:9000/v1`
to `eval_runner.py`. This keeps the test self-contained on Linux CI runners
with no host port bindings and mirrors real production routing (proxy on
`bridge` + internal network, agent on internal network only).

The test sets `EVAL_API_KEY=test-real-secret-v12` in the runner environment.
The fake upstream logs every received request's method, path, and
`Authorization` header to a mounted temp JSONL file (never echoed back to the
agent) so the test process can assert exact upstream receipts.

### The four security proofs and hardening smoke test

1. **Proof (a): Agent container cannot reach the internet**:
   - **Stub mode (`net-egress`)**: Attempts three outbound operations from
     inside the agent container: (1) raw TCP connect to `1.1.1.1:53` (2 s
     timeout), (2) HTTP GET to `http://example.com/` (DNS lookup), and (3)
     direct TCP connect to the fake upstream's `bridge` IP on port `9000`
     (bypassing the proxy).
   - **Assertion**: All three attempts must fail with network/DNS errors
     (`ENETUNREACH` or `gaierror`). If any connection succeeds, the stub exits
     `1`. The test asserts the run finishes with `status=passed`.
2. **Proof (b): Proxy refuses other destinations**:
   - **Stub mode (`proxy-refuse`)**: Sends three disallowed requests to
     `http://eval-proxy:8080`: (1) `POST /v1/evil` (path outside allow-list),
     (2) `GET /v1/../../etc/passwd` (path traversal), and (3) an absolute-URI
     forward-proxy request `GET http://example.com/ HTTP/1.1`.
   - **Assertion**: Every request receives HTTP `403`, and the fake upstream's
     request log contains zero entries for those requests.
3. **Proof (c): `Authorization` injected upstream and client header replaced**:
   - **Stub mode (`proxy-auth`)**: Verifies `os.environ["EVAL_API_KEY"]` is
     the dummy value (not `test-real-secret-v12`), then sends
     `POST http://eval-proxy:8080/v1/chat/completions` with header
     `Authorization: Bearer client-spoofed-key`.
   - **Assertion**: The fake upstream log records
     `Authorization: Bearer test-real-secret-v12` (never `client-spoofed-key`),
     and `test-real-secret-v12` does not appear in `results.csv`, agent logs,
     proxy logs, or runner stdout/stderr.
4. **Proof (d): End-to-end SSE streaming with fake `pi`**:
   - **Setup**: The fake upstream serves `POST /v1/chat/completions` with
     `Content-Type: text/event-stream` and `Transfer-Encoding: chunked`,
     emitting 4 SSE chunks spaced 250 ms apart.
   - **Stub mode (`proxy-stream`)**: Connects to
     `http://eval-proxy:8080/v1/chat/completions`, records monotonic receipt
     timestamps for each SSE chunk, and asserts that chunk 4 arrives at least
     500 ms after chunk 1 (proving chunks were flushed incrementally rather
     than buffered until EOF), then emits valid `pi` JSONL events and fixes the
     workspace.
   - **Assertion**: The run completes with `status=passed` and all 4 chunks
     were received incrementally.
5. **Hardening smoke test (S2)**:
   - **Setup**: Runs `setup-assert` under default hardening flags
     (`--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--pids-limit 256`)
     and a second invocation with `--memory 512m --cpus 1`. Also runs
     `test_report_docker.py` against the real `pi-eval-runner` image (real
     `pi` binary, not the stub) under the same hardening flags and internal
     network.
   - **Assertion**: Inside the container, `/proc/self/status` reports
     `CapEff:\t0000000000000000` and `NoNewPrivs:\t1`, `id -u` is non-zero,
     and both stub `pi` and real `pi` start and finish cleanly.

### CI and workflow changes

- **`.github/workflows/ci.yml` (`python` job)**:
  - Runs unit tests for `scripts/scan_setup.py` covering every rule, the
    allow-list, and exit codes `0`, `1`, and `2`.
  - Runs `python scripts/scan_setup.py setups/stock-pi` and asserts exit `0`.
- **`.github/workflows/ci.yml` (`docker` job)**:
  - Builds `pi-eval-runner` (which now copies `docker/eval-proxy.mjs` into
    `/usr/local/bin/eval-proxy.mjs`).
  - Verifies `docker run --rm pi-eval-runner node --check /usr/local/bin/eval-proxy.mjs`.
  - Runs `test_report_docker.py` (now exercising the internal-network capture
    proxy with real `pi` and S2 hardening flags).
  - Runs `test_docker_integration.py` (now executing proofs (a) through (d) and
    the S2 hardening smoke test).
- **`.github/workflows/e2e.yml`**:
  - Adds optional `workflow_dispatch` inputs `pids_limit` (default `"256"`),
    `memory` (default `""`), and `cpus` (default `""`), forwarded to
    `eval_runner.py` when non-empty.

## 9. README outline and key sentences

### Section: `Security model`

- **Agent egress and key isolation**: "The agent container never receives
  `EVAL_API_KEY`; it receives a dummy value and runs on a Docker `--internal`
  network with no internet route and no external DNS."
- **Proxy boundary**: "Its only exit is a lightweight reverse proxy container
  that forwards strictly to the configured `EVAL_BASE_URL` host on allow-listed
  inference paths and injects the real `Authorization` header upstream."
- **Container hardening**: "Agent and grading containers always run as the host
  user with `--cap-drop=ALL`, `--security-opt=no-new-privileges`, and
  `--pids-limit 256` (configurable); `--memory` and `--cpus` are available as
  optional flags and stay off by default so heavy setups are not OOM-killed."
- **Setup hooks**: "If a setup provides `hooks/setup.sh`, the hook runs in a
  separate container with internet egress so `npm` can install pinned packages,
  but without `EVAL_API_KEY` and without the task workspace."
- **Static setup report**: "`--report-setups` uses the same internal-network
  capture proxy with zero internet egress and no `--network host`, so untrusted
  setups cannot reach host loopback services."

### Section: `Reviewing a submission`

- **Scanner invocation**: "Before running a community setup, run
  `python3 scripts/scan_setup.py setups/<name>` to flag network calls, child
  processes, environment reads, dynamic `eval`, unexpected files, and unpinned
  npm installs."
- **Review checklist**: Bulleted checklist covering scanner output, manual
  inspection of `hooks/setup.sh` and pinned package versions, reading
  extensions and skills, running `--report-setups`, and recording any waived
  finding with a dated reason in `setups/.scan-allowlist.json`.

### Section: `Limitations` (updated)

- **Upstream API covert channel**: "The proxy blocks direct internet egress and
  protects `EVAL_API_KEY`, but it cannot stop a hostile setup from encoding
  task files into prompts sent to the authorized upstream LLM API."
- **Setup hook egress**: "`hooks/setup.sh` keeps internet access for npm; only
  run hooks you have reviewed."
- **Docker hosts**: "Docker integration and internal-network proxy tests run in
  GitHub Actions on Linux only; Docker Desktop on Windows and macOS has not
  been exercised yet."

## 10. Rollout, risks, and open questions

### What changes for users

- **Image rebuild required**: Users must rebuild `pi-eval-runner` with
  `docker build -t pi-eval-runner .` to include `/usr/local/bin/eval-proxy.mjs`.
  Build time and image size do not increase because no external binary is
  downloaded.
- **No environment variable changes**: `EVAL_API_KEY`, `EVAL_BASE_URL`, and
  `EVAL_MODEL` work identically. Users running custom endpoints via
  `--models-template` continue to use `{{EVAL_BASE_URL}}` and
  `{{EVAL_API_KEY}}`.
- **New optional flags**: `--pids-limit` (default `256`), `--memory`, and
  `--cpus`.

### Risks

- **Custom `--models-template` paths**: A user pointing `--models-template` at
  a non-standard inference path (outside `/chat/completions`, `/responses`,
  `/messages`, `/models`) would receive HTTP `403` from the proxy. Mitigation:
  log the rejected path clearly in proxy stderr and document the allow-list.
- **Heavy setups hitting `--pids-limit 256`**: Setups that spawn many language
  servers or parallel sub-agents may hit `EAGAIN` on thread creation.
  Mitigation: surface `--pids-limit` as a CLI flag and document raising it in
  the README.
- **Docker Desktop networking differences**: Internal-network attachment via
  `docker network connect --alias` is standard Docker Engine behaviour, but
  Docker Desktop on Windows/macOS is not tested in CI. Mitigation: document
  Linux CI coverage honestly in Limitations.

### Open questions and recommendations

1. **Should `scripts/scan_setup.py` run automatically in CI on every PR touching
   `setups/`?**
   - **Recommendation**: Yes, run `python scripts/scan_setup.py` across every
     directory under `setups/` in the `python` job of `ci.yml`, so any new
     community submission PR fails CI immediately unless audited and
     allow-listed.
2. **Should the proxy support an optional `EVAL_AUTH_HEADER` override for
   non-Bearer providers (such as Anthropic `x-api-key`)?**
   - **Recommendation**: Support `Authorization: Bearer <key>` by default and
     allow an optional `--proxy-auth-header` or env override only if a concrete
     non-Bearer `--models-template` needs it (YAGNI for 0.3.0 unless a
     template requires it now).
3. **Should `hooks/setup.sh` receive a wall-clock timeout in v1.2?**
   - **Recommendation**: Keep hooks untimed as specified in `docs/PLAN.md` 3.7
     so slow npm installs do not flake, and revisit only if a real hook hangs
     in CI.

## Appendix: Draft core loop of `docker/eval-proxy.mjs`

```javascript
import fs from "node:fs";
import http from "node:http";
import https from "node:https";
import path from "node:path";

const LISTEN_PORT = Number(process.env.EVAL_PROXY_PORT || "8080");
const MODE = process.env.EVAL_PROXY_MODE || "proxy"; // "proxy" | "capture"
const CAPTURE_DIR = process.env.EVAL_CAPTURE_DIR || "/capture";
const TIMEOUT_MS = Number(process.env.EVAL_PROXY_TIMEOUT_SEC || "120") * 1000;
const API_KEY = process.env.EVAL_API_KEY || "";
const UPSTREAM_RAW = process.env.EVAL_UPSTREAM_URL || "";

const HOP_BY_HOP = new Set([
  "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
  "te", "trailer", "transfer-encoding", "upgrade", "host", "authorization",
  "x-api-key",
]);

function normalizeBasePath(p) {
  const clean = (p || "").replace(/\/+$/, "");
  return clean === "/" ? "" : clean;
}

const upstream = MODE === "proxy" ? new URL(UPSTREAM_RAW) : null;
const basePath = upstream ? normalizeBasePath(upstream.pathname) : "/v1";
const ALLOWED_ROUTES = new Set([
  `POST ${basePath}/chat/completions`,
  `POST ${basePath}/responses`,
  `POST ${basePath}/messages`,
  `GET ${basePath}/models`,
]);

function logAccess(method, reqPath, status, startMs, bytesOut) {
  const durMs = Math.round(Date.now() - startMs);
  process.stderr.write(
    `${new Date().toISOString()} ${method} ${reqPath} ${status} ${durMs}ms ${bytesOut}B\n`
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

const server = http.createServer((req, res) => {
  const startMs = Date.now();
  const rawUrl = req.url || "/";
  if (/^https?:\/\//i.test(rawUrl) || rawUrl.includes("..") || /%2e/i.test(rawUrl) || rawUrl.includes("\\")) {
    return sendJson(res, 403, { error: "forbidden target" }, req.method || "", rawUrl.split("?")[0], startMs);
  }
  const [reqPath, query] = rawUrl.split("?", 2);
  const routeKey = `${(req.method || "").toUpperCase()} ${reqPath.replace(/\/+$/, "")}`;

  if (MODE === "capture") {
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", () => {
      if (routeKey === `POST ${basePath}/chat/completions`) {
        const parsed = JSON.parse(Buffer.concat(chunks).toString("utf-8"));
        const systemMsgs = Array.isArray(parsed.messages)
          ? parsed.messages.filter((m) => m && m.role === "system").map((m) => ({ role: "system", content: m.content ?? "" }))
          : [];
        const sanitized = { messages: systemMsgs, tools: Array.isArray(parsed.tools) ? parsed.tools : [] };
        const tmp = path.join(CAPTURE_DIR, ".request.json.tmp");
        const dst = path.join(CAPTURE_DIR, "request.json");
        fs.writeFileSync(tmp, JSON.stringify(sanitized), "utf-8");
        fs.renameSync(tmp, dst);
      }
      sendJson(res, 400, { error: { message: "static setup report capture", type: "invalid_request_error" } }, req.method || "", reqPath, startMs);
    });
    return;
  }

  if (!ALLOWED_ROUTES.has(routeKey)) {
    return sendJson(res, 403, { error: "path not allowed" }, req.method || "", reqPath, startMs);
  }

  const fwdHeaders = {};
  for (const [k, v] of Object.entries(req.headers)) {
    if (!HOP_BY_HOP.has(k.toLowerCase()) && v !== undefined) fwdHeaders[k] = v;
  }
  fwdHeaders["host"] = upstream.host;
  fwdHeaders["authorization"] = `Bearer ${API_KEY}`;

  const transport = upstream.protocol === "https:" ? https : http;
  const upReq = transport.request({
    protocol: upstream.protocol,
    hostname: upstream.hostname,
    port: upstream.port || (upstream.protocol === "https:" ? 443 : 80),
    method: req.method,
    path: query ? `${reqPath}?${query}` : reqPath,
    headers: fwdHeaders,
    timeout: TIMEOUT_MS,
  }, (upRes) => {
    const resHeaders = {};
    for (const [k, v] of Object.entries(upRes.headers)) {
      if (k.toLowerCase() !== "connection" && k.toLowerCase() !== "keep-alive" && v !== undefined) {
        resHeaders[k] = v;
      }
    }
    let bytesOut = 0;
    res.writeHead(upRes.statusCode || 502, resHeaders);
    res.flushHeaders();
    upRes.on("data", (chunk) => { bytesOut += chunk.length; });
    upRes.on("end", () => logAccess(req.method || "", reqPath, upRes.statusCode || 502, startMs, bytesOut));
    upRes.pipe(res);
  });

  upReq.on("timeout", () => {
    upReq.destroy();
    if (!res.headersSent) sendJson(res, 504, { error: "upstream timeout" }, req.method || "", reqPath, startMs);
    else res.end();
  });
  upReq.on("error", () => {
    if (!res.headersSent) sendJson(res, 502, { error: "upstream error" }, req.method || "", reqPath, startMs);
    else res.end();
  });
  res.on("close", () => {
    if (!res.writableEnded) upReq.destroy();
  });
  req.pipe(upReq);
});

server.listen(LISTEN_PORT, "0.0.0.0", () => {
  process.stderr.write(`READY ${LISTEN_PORT}\n`);
});
```
