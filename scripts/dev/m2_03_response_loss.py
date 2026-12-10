"""M2-03: lose the response after the database commit, then replay on the peer API."""
import json
import socket
import sys
import time
import urllib.error
import urllib.request

PORTS = (31081, 31082)
BASE = "http://127.0.0.1:"


def call(port, method, path, body=None, headers=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + str(port) + path, data=data, method=method,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read().decode(), r.headers.get("X-Security-Model-Instance")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(), e.headers.get("X-Security-Model-Instance")
    except Exception as e:
        return -1, repr(e), None


def drop_response(port, method, path, body=None, headers=None):
    """Send a fully formed request, then close without reading the response.

    The server has already committed before writing its response, so this models a
    client that lost the response on the wire.
    """
    data = b"" if body is None else json.dumps(body).encode()
    lines = [f"{method} {path} HTTP/1.1", f"Host: 127.0.0.1:{port}",
             "Connection: close", f"Content-Length: {len(data)}"]
    for key, value in (headers or {}).items():
        lines.append(f"{key}: {value}")
    request = ("\r\n".join(lines) + "\r\n\r\n").encode() + data
    started = time.time()
    sock = socket.create_connection(("127.0.0.1", port), timeout=10)
    sock.sendall(request)
    # Give the server time to read the request and commit, then vanish before the
    # response can be consumed. SO_LINGER=0 turns close into an RST.
    time.sleep(1.5)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")
    sock.close()
    return round(time.time() - started, 3)


def login(port, user):
    status, body, _ = call(port, "POST", "/auth/login", {"username": user, "password": "123456"})
    if status != 200:
        raise SystemExit("login failed %s %s" % (status, body))
    return json.loads(body)["token"]


def payload(name):
    return {"taskName": name, "description": "M2-03 response loss probe", "datasetId": 1,
            "algorithmId": 14,
            "customParams": json.dumps({"r": 0.75, "seed": 123, "alpha1": 0.1, "alpha2": 0.5,
                                        "dataset": "cifar10", "lr_poison": 0.001,
                                        "batch_size": 128, "num_epochs": 5,
                                        "trigger_type": "SIG", "poisoned_mode": "all2one",
                                        "trigger_label": 0, "poisoned_portion": 0.1})}


def field(text, name):
    try:
        return json.loads(text).get(name)
    except Exception:
        return None


stamp = str(int(time.time()))
token_a = login(31081, "admin")
token_b = login(31082, "admin")
create_key = "m2-03-loss-create-" + stamp
start_key = "m2-03-loss-start-" + stamp
body = payload("M2-03 response loss " + stamp)
out = {"stamp": stamp, "createKey": create_key, "startKey": start_key}

out["create_a_dropped"] = drop_response(
    31081, "POST", "/api/pre-defense", body,
    {"Authorization": token_a, "Idempotency-Key": create_key})
time.sleep(1.5)
status, text, instance = call(31082, "POST", "/api/pre-defense", body,
                              {"Authorization": token_b, "Idempotency-Key": create_key})
task_id = field(text, "taskId")
out["create_replay_b"] = {"status": status, "taskId": task_id, "instance": instance,
                          "body": text[:300]}
if status != 201 or task_id is None:
    raise SystemExit("create replay failed: %s %s" % (status, text))

out["start_a_dropped"] = drop_response(
    31081, "POST", "/api/pre-defense/start/%s" % task_id, None,
    {"Authorization": token_a, "Idempotency-Key": start_key})
time.sleep(1.5)
status, text, instance = call(31082, "POST", "/api/pre-defense/start/%s" % task_id, None,
                              {"Authorization": token_b, "Idempotency-Key": start_key})
out["start_replay_b"] = {"status": status, "instance": instance, "body": text[:300]}
out["taskId"] = task_id

print(json.dumps(out, ensure_ascii=False, indent=2))
