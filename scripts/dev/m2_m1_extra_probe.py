"""M2-01/02 supplemental probe: 20-way start and retry idempotency across A/B.

Run with the worker stopped so the dispatch intent, outbox row and quota
reservation stay inspectable after the API calls return.
"""
import json
import sys
import time
import urllib.error
import urllib.request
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


def login(user, password="123456"):
    status, body, _ = request("31081", "POST", "/auth/login",
                              {"username": user, "password": password})
    if status != 200:
        raise SystemExit("login failed for %s: %s %s" % (user, status, body))
    return json.loads(body)["token"]


def payload(name):
    return {
        "taskName": name,
        "description": "M2-01 supplemental concurrency probe",
        "datasetId": 1,
        "algorithmId": 14,
        "customParams": json.dumps({
            "r": 0.75, "seed": 123, "alpha1": 0.1, "alpha2": 0.5, "dataset": "cifar10",
            "lr_poison": 0.001, "batch_size": 128, "num_epochs": 5, "trigger_type": "SIG",
            "poisoned_mode": "all2one", "trigger_label": 0, "poisoned_portion": 0.1
        })
    }


def json_field(text, name):
    try:
        return json.loads(text).get(name)
    except Exception:
        return None


def concurrent_start(task_id, key, token, count=20):
    def one(i):
        port = PORTS[i % 2]
        status, body, instance = request(
            port, "POST", "/api/pre-defense/start/%s" % task_id, None,
            {"Authorization": token, "Idempotency-Key": key})
        return {"i": i, "port": port, "instance": instance, "status": status,
                "code": json_field(body, "code"), "body": body[:240]}
    with ThreadPoolExecutor(max_workers=count) as pool:
        return list(pool.map(one, range(count)))


def concurrent_retry(task_id, key, token, count=20):
    def one(i):
        port = PORTS[i % 2]
        status, body, instance = request(
            port, "POST", "/api/pre-defense/retry/%s" % task_id, None,
            {"Authorization": token, "Idempotency-Key": key})
        return {"i": i, "port": port, "instance": instance, "status": status,
                "code": json_field(body, "code"), "body": body[:240]}
    with ThreadPoolExecutor(max_workers=count) as pool:
        return list(pool.map(one, range(count)))


def summarize(results):
    return {
        "status_counts": {str(s): sum(1 for r in results if r["status"] == s)
                          for s in sorted({r["status"] for r in results})},
        "instances": sorted({r["instance"] for r in results if r["instance"]}),
        "codes": sorted({str(r["code"]) for r in results}),
    }


action = sys.argv[1] if len(sys.argv) > 1 else "start"
stamp = str(int(time.time()))
admin = login("admin")
user2 = login("m2user")
out = {"stamp": stamp, "action": action}

if action == "start":
    name = "M2-01 start concurrency " + stamp
    status, body, instance = request(
        "31081", "POST", "/api/pre-defense", payload(name),
        {"Authorization": admin, "Idempotency-Key": "m2-01-create-" + stamp})
    task_id = json_field(body, "taskId")
    out["created"] = {"status": status, "taskId": task_id, "instance": instance,
                      "body": body[:300]}
    if status != 201 or task_id is None:
        raise SystemExit("create failed: %s %s" % (status, body))

    start_key = "m2-01-start-" + stamp
    starts = concurrent_start(task_id, start_key, admin)
    out["start"] = {"taskId": task_id, "key": start_key,
                    "results": starts, "summary": summarize(starts)}

    # Same endpoint, another user: ownership must reject before any reservation.
    s, b, inst = request("31082", "POST", "/api/pre-defense/start/%s" % task_id, None,
                         {"Authorization": user2, "Idempotency-Key": "m2-01-unauth-" + stamp})
    out["unauthorized_start"] = {"status": s, "code": json_field(b, "code"),
                                 "instance": inst, "body": b[:240]}

    # A known failed task; its run id is replaced exactly once by the retry.
    failed_task = 2129849735643189249
    retry_key = "m2-01-retry-" + stamp
    retries = concurrent_retry(failed_task, retry_key, admin)
    out["retry"] = {"taskId": failed_task, "key": retry_key,
                    "results": retries, "summary": summarize(retries)}
    out["cancelTaskIds"] = [task_id, failed_task]

elif action == "cancel":
    def concurrent_cancel(task_id):
        def one(i):
            port = PORTS[i % 2]
            status, body, instance = request(
                port, "POST", "/api/pre-defense/cancel/%s" % task_id, None,
                {"Authorization": admin})
            return {"i": i, "port": port, "instance": instance, "status": status,
                    "code": json_field(body, "code"), "body": body[:240]}
        with ThreadPoolExecutor(max_workers=20) as pool:
            results = list(pool.map(one, range(20)))
        return {"taskId": task_id, "results": results, "summary": summarize(results)}

    out["cancels"] = [concurrent_cancel(int(t)) for t in sys.argv[2:]]

print(json.dumps(out, ensure_ascii=False, indent=2))
