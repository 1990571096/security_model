import json, sys, time, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor

PORTS = ("31081", "31082")
BASE = "http://127.0.0.1:"

def post(port, path, body, headers=None):
    req = urllib.request.Request(BASE + port + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode(), r.headers.get("X-Security-Model-Instance")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(), e.headers.get("X-Security-Model-Instance")
    except Exception as e:
        return -1, repr(e), None

def login(user, password):
    s, b, _ = post("31081", "/auth/login", {"username": user, "password": password})
    if s != 200:
        raise SystemExit("login failed for %s: %s %s" % (user, s, b))
    return json.loads(b)["token"]

def body(name, seed=123):
    return {
        "taskName": name,
        "description": "M2-01 acceptance probe",
        "datasetId": 1,
        "algorithmId": 14,
        "customParams": json.dumps({
            "r": 0.75, "seed": seed, "alpha1": 0.1, "alpha2": 0.5, "dataset": "cifar10",
            "lr_poison": 0.001, "batch_size": 128, "num_epochs": 5, "trigger_type": "SIG",
            "poisoned_mode": "all2one", "trigger_label": 0, "poisoned_portion": 0.1
        })
    }

def task_id(text):
    try:
        return json.loads(text).get("taskId")
    except Exception:
        return None

def code_of(text):
    try:
        return json.loads(text).get("code")
    except Exception:
        return None

stamp = str(int(time.time()))
admin = login("admin", "123456")
user2 = login("m2user", "123456")
out = {"stamp": stamp}

# 1) 20 same-key/same-body requests split across A and B
key = "m2-01-primary-" + stamp
payload = body("M2-01 primary " + stamp)

def one(i):
    port = PORTS[i % 2]
    s, b, inst = post(port, "/api/pre-defense", payload,
                      {"Authorization": admin, "Idempotency-Key": key})
    return {"i": i, "port": port, "instance": inst, "status": s,
            "taskId": task_id(b), "code": code_of(b), "body": b[:300]}

start = time.time()
with ThreadPoolExecutor(max_workers=20) as ex:
    primary = list(ex.map(one, range(20)))
out["primary"] = {"key": key, "elapsed": round(time.time() - start, 2), "results": primary}
out["primary_status_counts"] = {str(s): sum(1 for r in primary if r["status"] == s)
                                for s in sorted({r["status"] for r in primary})}
out["primary_task_ids"] = sorted({str(r["taskId"]) for r in primary if r["taskId"]})
out["primary_instances"] = sorted({r["instance"] for r in primary if r["instance"]})

# 2) same key, different body
s, b, inst = post("31082", "/api/pre-defense", body("M2-01 different body " + stamp),
                  {"Authorization": admin, "Idempotency-Key": key})
out["same_key_diff_body"] = {"status": s, "code": code_of(b), "body": b[:300], "instance": inst}

# 3) another user, same key, same body
s, b, inst = post("31081", "/api/pre-defense", body("M2-01 user2 " + stamp),
                  {"Authorization": user2, "Idempotency-Key": key})
out["other_user_same_key"] = {"status": s, "code": code_of(b), "taskId": task_id(b),
                              "body": b[:300], "instance": inst}

# 4) unauthenticated
s, b, inst = post("31082", "/api/pre-defense", body("M2-01 unauthorized " + stamp),
                  {"Idempotency-Key": "m2-01-unauth-" + stamp})
out["unauthenticated"] = {"status": s, "body": b[:200], "instance": inst}

# 5) replay after success
s, b, inst = post("31081", "/api/pre-defense", payload,
                  {"Authorization": admin, "Idempotency-Key": key})
out["replay_after_success"] = {"status": s, "taskId": task_id(b), "body": b[:300], "instance": inst}

print(json.dumps(out, ensure_ascii=False, indent=2))
