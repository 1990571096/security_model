import json, subprocess, sys, time, urllib.request, urllib.error

BASE = "http://127.0.0.1:"
STATE = r"F:\Study\postgraduate\毕业论文\security_model\tmp\deploy-stack\m2-final\api-a\state.json"

def call(port, method, path, body=None, headers=None, timeout=20):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + str(port) + path, data=data, method=method,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode(), r.headers.get("X-Security-Model-Instance")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(), e.headers.get("X-Security-Model-Instance")
    except Exception as e:
        return -1, repr(e), None

def login(port, user):
    s, b, _ = call(port, "POST", "/auth/login", {"username": user, "password": "123456"})
    if s != 200:
        raise SystemExit("login failed %s %s" % (s, b))
    return json.loads(b)["token"]

def payload(name):
    return {"taskName": name, "description": "M2-03 failover probe", "datasetId": 1, "algorithmId": 14,
            "customParams": json.dumps({"r": 0.75, "seed": 123, "alpha1": 0.1, "alpha2": 0.5,
                                        "dataset": "cifar10", "lr_poison": 0.001, "batch_size": 128,
                                        "num_epochs": 5, "trigger_type": "SIG", "poisoned_mode": "all2one",
                                        "trigger_label": 0, "poisoned_portion": 0.1})}

def tid(text):
    try:
        return json.loads(text).get("taskId")
    except Exception:
        return None

stamp = str(int(time.time()))
token_a = login(31081, "admin")
token_b = login(31082, "admin")
key = "m2-03-" + stamp
body = payload("M2-03 failover " + stamp)

out = {"stamp": stamp, "key": key}
s, b, inst = call(31081, "POST", "/api/pre-defense", body,
                  {"Authorization": token_a, "Idempotency-Key": key})
out["create_a"] = {"status": s, "taskId": tid(b), "instance": inst, "body": b[:300]}
task_id = tid(b)
s, b, inst = call(31081, "POST", "/api/pre-defense/start/%s" % task_id, None,
                  {"Authorization": token_a, "Idempotency-Key": key + "-start"})
out["start_a"] = {"status": s, "instance": inst, "body": b[:300]}

# Response-loss replay against the other instance with the same key.
s, b, inst = call(31082, "POST", "/api/pre-defense", body,
                  {"Authorization": token_b, "Idempotency-Key": key})
out["create_replay_b"] = {"status": s, "taskId": tid(b), "instance": inst, "body": b[:300]}
s, b, inst = call(31082, "POST", "/api/pre-defense/start/%s" % task_id, None,
                  {"Authorization": token_b, "Idempotency-Key": key + "-start"})
out["start_replay_b"] = {"status": s, "instance": inst, "body": b[:300]}

state = json.load(open(STATE, encoding="utf-8-sig"))
pid = int(state["processes"][0]["pid"])
start_kill = time.time()
subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, text=True)
out["killed"] = {"pid": pid, "at": round(time.time(), 2)}

removed_after = None
last_status = None
while time.time() - start_kill < 30:
    try:
        status = json.loads(urllib.request.urlopen(BASE + "31080/__lb/status", timeout=3).read().decode())
        last_status = status
        for backend in status.get("backends", []):
            if backend.get("name") == "api-a" and not backend.get("up"):
                removed_after = round(time.time() - start_kill, 2)
                break
        if removed_after is not None:
            break
    except Exception:
        pass
    time.sleep(0.5)
out["lb_removed_a_after_seconds"] = removed_after
out["lb_status_at_detect"] = last_status

# B must still serve valid JWT reads and new writes through the LB.
s, b, inst = call(31080, "GET", "/api/pre-defense/%s" % task_id, None,
                  {"Authorization": token_a})
out["read_old_task_via_lb"] = {"status": s, "instance": inst, "body": b[:400]}
new_body = payload("M2-03 after failover " + stamp)
s, b, inst = call(31080, "POST", "/api/pre-defense", new_body,
                  {"Authorization": token_a, "Idempotency-Key": key + "-new"})
out["new_write_via_lb"] = {"status": s, "taskId": tid(b), "instance": inst, "body": b[:300]}

print(json.dumps(out, ensure_ascii=False, indent=2))
