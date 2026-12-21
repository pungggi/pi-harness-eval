#!/usr/bin/env python3
"""Reproducible loopback SSE streaming benchmark for Python stdlib proxy options.

Compares direct upstream SSE delivery against a Python stdlib reverse proxy
using HTTPResponse.read(4096) (buffered) and HTTPResponse.read1(4096)
(unbuffered), verifying Authorization header replacement.
"""

from __future__ import annotations

import http.client
import http.server
import json
import socketserver
import threading
import time


class MockUpstreamHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:  # noqa: N802
        cl = int(self.headers.get("Content-Length", "0"))
        if cl > 0:
            _ = self.rfile.read(cl)
        elif self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            while True:
                line = self.rfile.readline()
                size = int(line.strip(), 16)
                if size == 0:
                    self.rfile.readline()
                    break
                self.rfile.read(size + 2)

        auth = self.headers.get("Authorization", "")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for idx in range(6):
            if idx > 0:
                time.sleep(0.15)
            payload = json.dumps(
                {"chunk": idx, "sent_ts": time.perf_counter(), "auth": auth}
            )
            data = f"data: {payload}\n\n".encode("utf-8")
            frame = f"{len(data):x}\r\n".encode("ascii") + data + b"\r\n"
            self.wfile.write(frame)
            self.wfile.flush()
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


class ThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_py_proxy(upstream_port: int, *, use_read1: bool) -> ThreadingServer:
    class ProxyHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:  # noqa: N802
            cl = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(cl) if cl > 0 else b""
            conn = http.client.HTTPConnection("127.0.0.1", upstream_port, timeout=10)
            fwd_headers = {
                "Host": f"127.0.0.1:{upstream_port}",
                "Content-Type": self.headers.get("Content-Type", "application/json"),
                "Content-Length": str(len(body)),
                "Authorization": "Bearer REAL_UPSTREAM_KEY",
            }
            conn.request("POST", self.path, body=body, headers=fwd_headers)
            resp = conn.getresponse()
            self.send_response(resp.status)
            is_chunked = resp.getheader("Transfer-Encoding", "").lower() == "chunked"
            for key, val in resp.getheaders():
                if key.lower() in (
                    "connection",
                    "keep-alive",
                    "transfer-encoding",
                    "content-length",
                ):
                    continue
                self.send_header(key, val)
            if is_chunked:
                self.send_header("Transfer-Encoding", "chunked")
            elif resp.length is not None:
                self.send_header("Content-Length", str(resp.length))
            self.end_headers()
            try:
                while True:
                    chunk = resp.read1(4096) if use_read1 else resp.read(4096)
                    if not chunk:
                        break
                    if is_chunked:
                        self.wfile.write(
                            f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n"
                        )
                    else:
                        self.wfile.write(chunk)
                    self.wfile.flush()
                if is_chunked:
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
            finally:
                conn.close()

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    srv = ThreadingServer(("127.0.0.1", 0), ProxyHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def measure_sse(port: int, label: str) -> None:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request(
        "POST",
        "/v1/chat/completions",
        body=b'{"stream":true}',
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer CLIENT_DUMMY_KEY",
        },
    )
    resp = conn.getresponse()
    buf = b""
    latencies_ms: list[float] = []
    auth_seen = None
    while True:
        chunk = resp.read1(4096)
        if not chunk:
            break
        recv_ts = time.perf_counter()
        buf += chunk
        while b"\n\n" in buf:
            frame, buf = buf.split(b"\n\n", 1)
            line = frame.decode("utf-8").strip()
            if line.startswith("data: "):
                obj = json.loads(line[6:])
                latencies_ms.append((recv_ts - obj["sent_ts"]) * 1000.0)
                auth_seen = obj["auth"]
    conn.close()
    ordered = sorted(latencies_ms)
    median = ordered[len(ordered) // 2]
    rounded = [round(val, 2) for val in latencies_ms]
    print(
        f"{label}: chunks={len(latencies_ms)}, auth={auth_seen}, "
        f"latencies_ms={rounded}, max_ms={max(latencies_ms):.2f}, "
        f"median_ms={median:.2f}"
    )


def main() -> None:
    upstream = ThreadingServer(("127.0.0.1", 0), MockUpstreamHandler)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    up_port = upstream.server_address[1]
    try:
        measure_sse(up_port, "direct_upstream")
        for label, use_read1 in (
            ("python_stdlib_read4096", False),
            ("python_stdlib_read1", True),
        ):
            proxy = make_py_proxy(up_port, use_read1=use_read1)
            try:
                measure_sse(proxy.server_address[1], label)
            finally:
                proxy.shutdown()
                proxy.server_close()
    finally:
        upstream.shutdown()
        upstream.server_close()


if __name__ == "__main__":
    main()
