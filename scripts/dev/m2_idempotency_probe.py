import json, sys, time, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1"
KEY = sys.argv[2] if len(sys.argv) > 2 else "m2-01-" + str(int(time.time()))
NAME = sys.argv[3] if len(sys.argv) > 3 else "M2-01 same key " + str(int(time.time()))
N = int(sys.argv[4]) if len(sys.argv) > 4 else 20

def post(url, body, headers=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode(), r.headers.get("X-Security-Model-Instance")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(), e.headers.get("X-Security-Model-Instance")
    except Exception as e:
        return -1, repr(e), None

def login(base):
    s, b, _ = post(base + "/auth/login", {"username": "admin", "password": "123456"})
    if s != 200:
        raise SystemExit("login failed " + str(s) + " " + b)
    return json.loads(b)["token"]

body = {
    "taskName": NAME,
    "description": "M2-01 concurrent idempotency probe",
    "datasetId": 1,
    "algorithmId": 14,
    "customParams": json.dumps({
        "r": 0.75, "seed": 123, "alpha1": 0.1, "alpha2": 0.5, "dataset": "cifar10",
        "lr_poison": 0.001, "batch_size": 128, "num_epochs": 5, "trigger_type": "SIG",
        "poisoned_mode": "all2one", "trigger_label": 0, "poisoned_portion": 0.1
    })
}

tokens = {p: login("http://127.0.0.1:" + p) for p in ("31081", "31082")}

def one(i):
    port = "31081" if i % 2 == 0 else "31082"
    s, b, inst = post("http://127.0.0.1:" + port + "/api/pre-defense", body,
                      {"Authorization": tokens[port], "Idempotency-Key": KEY})
    task_id = None
    try:
        task_id = json.loads(b).get("taskId")
    except Exception:
        pass
    return {"i": i, "port": port, "instance": inst, "status": s, "taskId": task_id, "body": b[:300]}

start = time.time()
with ThreadPoolExecutor(max_workers=N) as ex:
    results = list(ex.map(one, range(N)))
print(json.dumps({"key": KEY, "name": NAME, "elapsed": round(time.time() - start, 2),
                  "results": results}, ensure_ascii=False, indent=2))
