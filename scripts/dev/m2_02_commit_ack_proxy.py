"""MySQL TCP proxy that drops the acknowledgement of one COMMIT.

It targets the connection that prepares/executes SQL mentioning
``sys_task_dispatch_intent``. When that connection sends ``COMMIT``, the proxy forwards it
to MySQL, waits for the server's OK packet, then closes the client connection without
forwarding the OK. MySQL has committed; the JDBC client sees a connection failure.

This is used by scripts/dev/m2_02_pool_exhaustion.py to reproduce "database committed but
the application lost the commit acknowledgement" without mocking transaction code.
"""
import argparse
import socket
import socketserver
import threading


def _packet_length(header):
    return header[0] | (header[1] << 8) | (header[2] << 16)


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        upstream = socket.create_connection(
            (self.server.upstream_host, self.server.upstream_port), timeout=10)
        self.request.settimeout(None)
        upstream.settimeout(None)
        stop = threading.Event()
        state = {"target": False, "drop_commit_ack": False}
        lock = threading.Lock()

        def client_to_server():
            pending = b""
            try:
                while not stop.is_set():
                    data = self.request.recv(65536)
                    if not data:
                        break
                    pending += data
                    while len(pending) >= 4:
                        length = _packet_length(pending[:3])
                        if len(pending) < 4 + length:
                            break
                        payload = pending[4:4 + length]
                        pending = pending[4 + length:]
                        if payload[:1] == b"\x03":
                            command_sql = (payload[1:].replace(b"\x00", b"")
                                           .replace(b"\x01", b"").strip().upper())
                        else:
                            command_sql = b""
                        if payload[:1] == b"\x03" and (
                                b"insert" in payload.lower() or b"commit" in payload.lower()):
                            print("query %r" % payload[:160], flush=True)
                        if (payload[:1] in (b"\x16", b"\x03")
                                and b"sys_task_dispatch_intent" in payload.lower()):
                            with lock:
                                state["target"] = True
                            print("mark-target", flush=True)
                        if command_sql == b"COMMIT":
                            with lock:
                                drop = state["target"]
                            print("commit target=%s" % drop, flush=True)
                            if drop:
                                print("drop-branch-enter", flush=True)
                                with lock:
                                    state["drop_commit_ack"] = True
                                upstream.sendall(data)
                                print("drop-branch-sent", flush=True)
                                # Let MySQL execute and durably commit, then close both
                                # sockets without delivering any post-COMMIT response to
                                # JDBC. The client sees a connection failure with an
                                # unknown commit outcome.
                                time.sleep(0.3)
                                print("drop-commit-ack", flush=True)
                                try:
                                    self.request.shutdown(socket.SHUT_RDWR)
                                except OSError:
                                    pass
                                try:
                                    upstream.shutdown(socket.SHUT_RDWR)
                                except OSError:
                                    pass
                                stop.set()
                                return
                    upstream.sendall(data)
            except OSError:
                pass
            finally:
                stop.set()
                try:
                    upstream.shutdown(socket.SHUT_WR)
                except OSError:
                    pass

        def server_to_client():
            try:
                while not stop.is_set():
                    data = upstream.recv(65536)
                    if not data:
                        break
                    with lock:
                        drop = state["drop_commit_ack"]
                    if drop:
                        print("server-after-commit-discard %r" % data[:12], flush=True)
                        continue
                    self.request.sendall(data)
            except OSError:
                pass
            finally:
                stop.set()
                try:
                    self.request.shutdown(socket.SHUT_WR)
                except OSError:
                    pass

        first = threading.Thread(target=client_to_server, daemon=True)
        second = threading.Thread(target=server_to_client, daemon=True)
        first.start()
        second.start()
        first.join()
        second.join()
        upstream.close()


class Proxy(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, upstream_host, upstream_port):
        super().__init__(address, Handler)
        self.upstream_host = upstream_host
        self.upstream_port = upstream_port


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--listen-port", type=int, required=True)
    parser.add_argument("--upstream-host", default="127.0.0.1")
    parser.add_argument("--upstream-port", type=int, default=3306)
    args = parser.parse_args()
    with Proxy(("127.0.0.1", args.listen_port), args.upstream_host,
               args.upstream_port) as server:
        server.serve_forever()
