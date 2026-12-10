import json, sys, time, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor

PORTS = ("31081", "31082")
BASE = "http://127.0.0.1:"

def request(port, method, path, body=None, headers=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + port + path, data=data, method=method,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode(), r.headers.get("X-Security-Model-Instance")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(), e.headers.get("X-Security-Model-Instance")
    except Exception as e:
        return -1, repr(e), None

def login(user):
    s, b, _ = request("31081", "POST", "/auth/login", {"username": user, "password": "123456"})
    if s != 200:
        raise SystemExit("login failed %s %s %s" % (user, s, b))
    return json.loads(b)["token"]

def payload(name):
    return {
        "taskName": name,
        "description": "M2-02 quota probe",
        "datasetId": 1,
        "algorithmId": 14,
        "customParams": json.dumps({
            "r": 0.75, "seed": 123, "alpha1": 0.1, "alpha2": 0.5, "dataset": "cifar10",
            "lr_poison": 0.001, "batch_size": 128, "num_epochs": 5, "trigger_type": "SIG",
            "poisoned_mode": "all2one", "trigger_label": 0, "poisoned_portion": 0.1
        })
    }

def body_code(text):
    try:
        j = json.loads(text)
    except Exception:
        return None
    return j.get("code")

stamp = str(int(time.time()))
users = {"admin": ("1", login("admin")), "m2user": ("4", login("m2user"))}
created = []
for user, (uid, token) in users.items():
    for i in range(10):
        name = "M2-02 %s %s %02d" % (user, stamp, i)
        port = PORTS[i % 2]
        s, b, inst = request(port, "POST", "/api/pre-defense", payload(name),
                             {"Authorization": token, "Idempotency-Key": "m2-02-create-%s-%s-%02d" % (user, stamp, i)})
        task_id = None
        try:
            task_id = json.loads(b).get("taskId")
        except Exception:
            pass
        created.append({"user": user, "userId": uid, "name": name, "port": port,
                        "status": s, "taskId": task_id, "code": body_code(b), "body": b[:200]})

def start(item):
    port = PORTS[(int(item["taskId"]) if item["taskId"] else 0) % 2]
    s, b, inst = request(port, "POST", "/api/pre-defense/start/%s" % item["taskId"],
                         None, {"Authorization": users[item["user"]][1],
                                "Idempotency-Key": "m2-02-start-%s" % item["taskId"]})
    return {**item, "startPort": port, "startInstance": inst, "startStatus": s,
            "startCode": body_code(b), "startBody": b[:300]}

with ThreadPoolExecutor(max_workers=20) as ex:
    results = list(ex.map(start, created))

summary = {
    "stamp": stamp,
    "created": created,
    "starts": results,
    "created_count": len([c for c in created if c["status"] == 201]),
    "accepted": [r for r in results if r["startStatus"] == 200],
    "rejected": [r for r in results if r["startStatus"] != 200],
}
print(json.dumps(summary, ensure_ascii=False, indent=2))
