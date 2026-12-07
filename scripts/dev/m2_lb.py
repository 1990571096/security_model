#!/usr/bin/env python3
"""Minimal round-robin HTTP load balancer for M2 evidence.

The script intentionally keeps POST semantics strict: it never retries a request after
bytes were written to an upstream, because only the caller's idempotency key can prove a
committed write is safe to replay. GET/HEAD/OPTIONS may be retried once on a connect
failure. Health checks remove a dead API within a couple of seconds.
"""
from __future__ import annotations

import argparse
import http.client
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "host",
}
RETRYABLE_METHODS = {"GET", "HEAD", "OPTIONS"}
LOCK = threading.Lock()


class Backend:
    def __init__(self, name: str, host: str, port: int):
        self.name = name
        self.host = host
        self.port = port
        self.up = False
        self.last_error = None
        self.last_ok = None


class Balancer:
    def __init__(self, backends: list[Backend], health_path: str, log_path: str):
        self.backends = backends
        self.health_path = health_path
        self.log_path = log_path
        self.cursor = 0
        self.log_lock = threading.Lock()

    def healthy(self) -> list[Backend]:
        with LOCK:
            return [b for b in self.backends if b.up]

    def choose(self) -> Backend | None:
        with LOCK:
            candidates = [b for b in self.backends if b.up]
            if not candidates:
                return None
            backend = candidates[self.cursor % len(candidates)]
            self.cursor = (self.cursor + 1) % max(1, len(candidates))
            return backend

    def mark_down(self, backend: Backend, reason: str) -> None:
        with LOCK:
            if backend.up:
                print(f"backend down name={backend.name} reason={reason}", flush=True)
            backend.up = False
            backend.last_error = reason

    def mark_up(self, backend: Backend) -> None:
        with LOCK:
            if not backend.up:
                print(f"backend up name={backend.name}", flush=True)
            backend.up = True
            backend.last_ok = time.time()
            backend.last_error = None

    def health_loop(self) -> None:
        while True:
            for backend in self.backends:
                try:
                    conn = http.client.HTTPConnection(backend.host, backend.port, timeout=2)
                    conn.request("GET", self.health_path)
                    response = conn.getresponse()
                    response.read()
                    conn.close()
                    if response.status == 200:
                        self.mark_up(backend)
                    else:
                        self.mark_down(backend, f"health-{response.status}")
                except Exception as exc:  # noqa: BLE001 - health probe must never kill LB
                    self.mark_down(backend, type(exc).__name__)
            time.sleep(2)

    def log(self, entry: dict) -> None:
        line = json.dumps(entry, ensure_ascii=False)
        with self.log_lock:
            with open(self.log_path, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")

    def status(self) -> dict:
        with LOCK:
            return {
                "backends": [
                    {"name": b.name, "host": b.host, "port": b.port, "up": b.up,
                     "lastError": b.last_error}
                    for b in self.backends
                ]
            }


class Handler(BaseHTTPRequestHandler):
    server_version = "M2LB/1.0"
    protocol_version = "HTTP/1.1"
    balancer: Balancer

    def log_message(self, fmt, *args):  # noqa: A003
        return

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", "0") or "0")
        return self.rfile.read(length) if length else b""

    def _proxy(self) -> None:
        if urlsplit(self.path).path == "/__lb/status":
            payload = json.dumps(self.balancer.status(), ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        body = self._read_body()
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP_BY_HOP}
        headers["Host"] = "security-model.local"
        tried = set()
        attempts = 2 if self.command in RETRYABLE_METHODS else 1
        last_error = None
        for _ in range(attempts):
            backend = self.balancer.choose()
            if backend is None:
                break
            if backend.name in tried:
                break
            tried.add(backend.name)
            started = time.time()
            try:
                conn = http.client.HTTPConnection(backend.host, backend.port, timeout=30)
                conn.request(self.command, self.path, body=body, headers=headers)
                response = conn.getresponse()
                payload = response.read()
                self.send_response(response.status, response.reason)
                for key, value in response.getheaders():
                    if key.lower() not in HOP_BY_HOP and key.lower() != "content-length":
                        self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("X-M2-Backend", backend.name)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(payload)
                self.balancer.log({
                    "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                    "backend": backend.name,
                    "method": self.command,
                    "path": self.path,
                    "status": response.status,
                    "durationMs": round((time.time() - started) * 1000, 1),
                })
                conn.close()
                return
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                self.balancer.mark_down(backend, type(exc).__name__)
                if self.command not in RETRYABLE_METHODS:
                    break
        self.send_response(503)
        self.send_header("Content-Type", "application/json")
        payload = json.dumps({"error": "NO_HEALTHY_API", "detail": str(last_error)},
                             ensure_ascii=False).encode()
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = _proxy
    do_HEAD = _proxy
    do_POST = _proxy
    do_PUT = _proxy
    do_PATCH = _proxy
    do_DELETE = _proxy
    do_OPTIONS = _proxy


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--listen", default="127.0.0.1:31080")
    parser.add_argument("--backend", action="append", required=True,
                        help="name=host:port; repeat for each API")
    parser.add_argument("--health-path", default="/actuator/health/readiness")
    parser.add_argument("--log", default="tmp/m2-lb.jsonl")
    args = parser.parse_args()

    host, port_text = args.listen.rsplit(":", 1)
    backends = []
    for spec in args.backend:
        name, address = spec.split("=", 1)
        bhost, bport = address.rsplit(":", 1)
        backends.append(Backend(name, bhost, int(bport)))
    balancer = Balancer(backends, args.health_path, args.log)
    threading.Thread(target=balancer.health_loop, daemon=True).start()
    Handler.balancer = balancer
    server = ThreadingHTTPServer((host, int(port_text)), Handler)
    print(f"m2-lb listening={args.listen} backends={','.join(b.name for b in backends)}",
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
