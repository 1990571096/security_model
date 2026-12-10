#!/usr/bin/env python
"""Cuttable MySQL TCP proxy for M3-03 single-Worker loss drills.

Only the Worker that is pointed at this proxy loses its database when the control
file says ``sever``; the API and the other Worker keep talking to MySQL directly.
Severing closes every live connection (so a pooled connection and the
``GET_LOCK`` ownership session both die) and refuses new ones until ``forward``.

Control file is polled, so the drill driver only writes one word: ``forward`` or
``sever``. Every state change and connection event is appended as JSON lines so
the acceptance record can prove *when* the link was cut and restored.
"""

import argparse
import datetime
import json
import os
import socket
import sys
import threading
import time

FORWARD = "forward"
SEVER = "sever"


def stamp():
    return datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")


class EventLog:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        directory = os.path.dirname(os.path.abspath(path))
        if directory and not os.path.isdir(directory):
            os.makedirs(directory, exist_ok=True)

    def write(self, event, **fields):
        record = {"at": stamp(), "event": event}
        record.update(fields)
        with self.lock:
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                handle.flush()


class MysqlProxy:
    def __init__(self, listen_host, listen_port, target_host, target_port,
                 control_path, events):
        self.listen = (listen_host, listen_port)
        self.target = (target_host, target_port)
        self.control_path = control_path
        self.events = events
        self.mode = FORWARD
        self.mode_since = stamp()
        self.lock = threading.Lock()
        self.connections = {}
        self.running = True
        self.accepted = 0

    # -- control ---------------------------------------------------------
    def read_control(self):
        try:
            with open(self.control_path, "r", encoding="utf-8") as handle:
                word = handle.read().strip().lower()
        except OSError:
            return self.mode
        if word in (FORWARD, SEVER):
            return word
        return self.mode

    def set_mode(self, mode):
        with self.lock:
            if mode == self.mode:
                return
            self.mode = mode
            self.mode_since = stamp()
            live = list(self.connections.items())
        self.events.write(mode, liveConnections=len(live),
                          target="{}:{}".format(*self.target))
        if mode == SEVER:
            for client, upstream in live:
                self.close_pair(client, upstream, "severed")

    def snapshot(self):
        return {"mode": self.mode, "since": self.mode_since,
                "listen": "{}:{}".format(*self.listen),
                "target": "{}:{}".format(*self.target),
                "liveConnections": len(self.connections),
                "accepted": self.accepted}

    # -- sockets ---------------------------------------------------------
    def close_pair(self, client, upstream, reason):
        with self.lock:
            if client not in self.connections:
                return
            self.connections.pop(client, None)
        for sock in (client, upstream):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        self.events.write("close", reason=reason, liveConnections=len(self.connections))

    def pump(self, source, sink, pair):
        try:
            while True:
                chunk = source.recv(65536)
                if not chunk:
                    break
                sink.sendall(chunk)
        except OSError:
            pass
        finally:
            self.close_pair(pair[0], pair[1], "pump-ended")

    def handle(self, client, address):
        if self.mode == SEVER:
            self.events.write("refuse", peer="{}:{}".format(*address), mode=self.mode)
            try:
                client.close()
            except OSError:
                pass
            return
        try:
            upstream = socket.create_connection(self.target, timeout=10)
            upstream.settimeout(None)
        except OSError as error:
            self.events.write("upstream-failed", peer="{}:{}".format(*address),
                              error=str(error))
            try:
                client.close()
            except OSError:
                pass
            return
        self.accepted += 1
        with self.lock:
            self.connections[client] = upstream
            live = len(self.connections)
        self.events.write("connect", peer="{}:{}".format(*address),
                          liveConnections=live, mode=self.mode)
        pair = (client, upstream)
        threading.Thread(target=self.pump, args=(client, upstream, pair),
                         daemon=True).start()
        threading.Thread(target=self.pump, args=(upstream, client, pair),
                         daemon=True).start()

    def serve(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(self.listen)
        server.listen(128)
        server.settimeout(0.2)
        self.events.write("listen", listen="{}:{}".format(*self.listen),
                          target="{}:{}".format(*self.target),
                          control=self.control_path)
        while self.running:
            self.set_mode(self.read_control())
            try:
                client, address = server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            client.settimeout(None)
            threading.Thread(target=self.handle, args=(client, address),
                             daemon=True).start()
        server.close()
        self.events.write("stop")


def main(argv):
    parser = argparse.ArgumentParser(description="Cuttable MySQL proxy for M3-03")
    parser.add_argument("--listen-host", default="127.0.0.1")
    parser.add_argument("--listen-port", type=int, required=True)
    parser.add_argument("--target-host", default="127.0.0.1")
    parser.add_argument("--target-port", type=int, default=3306)
    parser.add_argument("--control", required=True)
    parser.add_argument("--events", required=True)
    parser.add_argument("--state", default="")
    args = parser.parse_args(argv)

    events = EventLog(args.events)
    proxy = MysqlProxy(args.listen_host, args.listen_port, args.target_host,
                       args.target_port, args.control, events)
    if not os.path.exists(args.control):
        with open(args.control, "w", encoding="utf-8") as handle:
            handle.write(FORWARD)
    if args.state:
        with open(args.state, "w", encoding="utf-8") as handle:
            json.dump(proxy.snapshot(), handle, ensure_ascii=False, indent=2)
    threading.Thread(target=proxy.serve, daemon=True).start()
    try:
        while True:
            time.sleep(0.2)
            if args.state:
                with open(args.state + ".tmp", "w", encoding="utf-8") as handle:
                    json.dump(proxy.snapshot(), handle, ensure_ascii=False, indent=2)
                os.replace(args.state + ".tmp", args.state)
    except KeyboardInterrupt:
        proxy.running = False
        events.write("interrupt")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
