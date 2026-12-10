"""Real "commit succeeded, acknowledgement lost" regression (M2-02).

API A connects through scripts/dev/m2_02_commit_ack_proxy.py (DB_PORT points at the proxy);
API B connects directly to MySQL. The proxy drops the OK packet for the COMMIT that follows
the task-intent insert. MySQL commits the task, quota reservation, Outbox and succeeded
idempotency row, but API A sees a connection failure.

Requirements:
- target response is 503 TASK_QUOTA_BUSY (commit outcome unknown);
- the task is running and the idempotency row is succeeded with its stored 200 response;
- replaying the same key on API B returns 200 with the same run/attempt and no new dispatch
  rows; the succeeded row is not deleted by the failed request's cleanup.
"""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

A = os.environ.get("M2_COMMIT_A_PORT") or "31081"
B = os.environ.get("M2_COMMIT_B_PORT") or "31082"
OUT = os.environ.get("M2_COMMIT_OUT") or "tmp/m2-02-commit-ack.json"
PROXY_LOG = os.environ.get("M2_COMMIT_PROXY_LOG") or "tmp/m2-02-commit-proxy.log"
DB = os.environ.get("M2_QUOTA_DB") or "security_model_r4_m2_20261207"
DB_USER = os.environ.get("M2_QUOTA_DB_USER") or "root"
DB_PASSWORD = os.environ.get("M2_QUOTA_DB_PASSWORD")
MYSQL = os.environ.get("M2_QUOTA_MYSQL") or r"C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe"
TIMEOUT = int(os.environ.get("M2_QUOTA_TIMEOUT") or "20")


def request(port, method, path, body=None, headers=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        "http://127.0.0.1:" + port + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    started = time.time()
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
            return response.status, response.read().decode(), round(
                (time.time() - started) * 1000, 1), response.headers.get(
                "X-Security-Model-Instance")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(), round(
            (time.time() - started) * 1000, 1), error.headers.get(
            "X-Security-Model-Instance")
    except Exception as error:  # noqa: BLE001
        return -1, repr(error), round((time.time() - started) * 1000, 1), None


def body_code(text):
    try:
        return json.loads(text).get("code")
    except Exception:  # noqa: BLE001
        return None


def login(port, user):
    status, body, _, _ = request(port, "POST", "/auth/login",
                                 {"username": user, "password": "123456"})
    if status != 200:
        raise SystemExit("login failed %s %s %s" % (user, status, body))
    return json.loads(body)["token"]


def payload(name):
    return {
        "taskName": name,
        "description": "M2-02 commit acknowledgement loss regression",
        "datasetId": 1,
        "algorithmId": 14,
        "customParams": json.dumps({
            "r": 0.75, "seed": 123, "alpha1": 0.1, "alpha2": 0.5,
            "dataset": "cifar10", "lr_poison": 0.001, "batch_size": 128,
            "num_epochs": 1, "trigger_type": "SIG", "poisoned_mode": "all2one",
            "trigger_label": 0, "poisoned_portion": 0.1,
        }),
    }


def mysql(sql):
    if not DB_PASSWORD:
        raise SystemExit("M2_QUOTA_DB_PASSWORD is required")
    env = dict(os.environ)
    env["MYSQL_PWD"] = DB_PASSWORD
    result = subprocess.run(
        [MYSQL, "-h", "127.0.0.1", "-u", DB_USER, "--batch", "--skip-column-names",
         DB, "-e", sql],
        capture_output=True, text=True, env=env, timeout=60,
    )
    if result.returncode != 0:
        raise SystemExit("mysql failed: %s" % result.stderr.strip())
    return [line.split("\t") for line in result.stdout.splitlines() if line.strip()]


def one(rows, default=None):
    return rows[0][0] if rows else default


def lock_global(seconds=600):
    env = dict(os.environ)
    env["MYSQL_PWD"] = DB_PASSWORD
    sql = (
        "START TRANSACTION;\n"
        "SELECT CONNECTION_ID();\n"
        "SELECT reserved_count FROM sys_task_quota_capacity "
        "WHERE scope_key='global' FOR UPDATE;\n"
        "DO SLEEP(%d);\n"
        "COMMIT;\n" % seconds)
    process = subprocess.Popen(
        [MYSQL, "-h", "127.0.0.1", "-u", DB_USER, "--batch", "--skip-column-names",
         "--unbuffered", DB],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env=env,
    )
    process.stdin.write(sql)
    process.stdin.flush()
    connection_id = int(process.stdout.readline().strip())
    time.sleep(0.3)
    return process, connection_id


def release(process, connection_id):
    mysql("KILL %d" % connection_id)
    try:
        process.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate(timeout=5)


def task_state(task_id):
    rows = mysql(
        "SELECT status, IFNULL(current_run_id,''), IFNULL(current_attempt,0) "
        "FROM sys_pre_defense WHERE task_id=%s" % task_id)
    return {"status": rows[0][0] if rows else None,
            "runId": rows[0][1] if rows else "",
            "attempt": int(rows[0][2]) if rows else 0}


def dispatch_rows(task_id):
    return {table: int(one(mysql(
        "SELECT COUNT(*) FROM %s WHERE task_id=%s" % (table, task_id)), 0))
        for table in ("sys_task_dispatch_intent", "sys_dispatch_outbox",
                      "sys_task_quota_reservation", "sys_gpu_lease")}


def idempotency(key):
    rows = mysql(
        "SELECT COUNT(*), IFNULL(MAX(status),''), IFNULL(MAX(response_code),0), "
        "IFNULL(MAX(response_body),'') FROM sys_request_idempotency "
        "WHERE operation='task.start' AND idempotency_key='%s'" % key)
    return {"rows": int(rows[0][0]), "status": rows[0][1],
            "responseCode": int(rows[0][2]) if rows else 0,
            "responseBody": rows[0][3] if rows else ""}


def wait_idempotency(key, seconds=15):
    deadline = time.time() + seconds
    while time.time() < deadline:
        state = idempotency(key)
        if state["rows"] == 1:
            return state
        time.sleep(0.05)
    return idempotency(key)


def proxy_log():
    if not os.path.exists(PROXY_LOG):
        return ""
    return open(PROXY_LOG, encoding="utf-8", errors="replace").read()[-2000:]


stamp = str(int(time.time()))
token_a = login(A, "admin")
token_b = login(B, "admin")
key = "m2-02-commit-ack-%s" % stamp

status, body, _, _ = request(B, "POST", "/api/pre-defense",
                             payload("M2-02 commit ack %s" % stamp),
                             {"Authorization": token_b,
                              "Idempotency-Key": "m2-02-commit-create-%s" % stamp})
if status != 201:
    raise SystemExit("create failed %s %s" % (status, body))
task_id = json.loads(body)["taskId"]
before = task_state(task_id)
before_rows = dispatch_rows(task_id)

lock, lock_id = lock_global()
target = {}


def target_call():
    status_a, body_a, latency_a, instance_a = request(
        A, "POST", "/api/pre-defense/start/%s" % task_id, None,
        {"Authorization": token_a, "Idempotency-Key": key})
    target.update({"status": status_a, "code": body_code(body_a), "latencyMs": latency_a,
                   "instance": instance_a, "body": body_a[:400]})


# Send the start to API A while the global quota row is locked. The intent insert marks
# the proxy connection; COMMIT is forwarded and its OK packet is dropped.
thread = threading.Thread(target=target_call)
thread.start()
claim = wait_idempotency(key)
time.sleep(1.0)
release(lock, lock_id)
thread.join(timeout=TIMEOUT)
time.sleep(0.8)

after = task_state(task_id)
after_rows = dispatch_rows(task_id)
after_idem = idempotency(key)

# Replay on the other API, which is not behind the fault proxy.
status_b, body_b, latency_b, instance_b = request(
    B, "POST", "/api/pre-defense/start/%s" % task_id, None,
    {"Authorization": token_b, "Idempotency-Key": key})
replay_state = task_state(task_id)
replay_rows = dispatch_rows(task_id)
replay_idem = idempotency(key)
replay_body = json.loads(body_b) if status_b == 200 else None

failures = []
if target["status"] != 503:
    failures.append("target status=%s %s" % (target["status"], target["body"]))
if target["code"] != "TASK_QUOTA_BUSY":
    failures.append("target code=%s" % target["code"])
if after["status"] != "running" or not after["runId"]:
    failures.append("database did not commit the task: %s" % (after,))
if after_idem["rows"] != 1 or after_idem["status"] != "succeeded":
    failures.append("succeeded idempotency row missing after unknown commit: %s"
                    % (after_idem,))
if after_idem["responseCode"] != 200:
    failures.append("stored response code=%s" % after_idem["responseCode"])
if status_b != 200:
    failures.append("cross-API replay status=%s %s" % (status_b, body_b[:300]))
if replay_state != after:
    failures.append("replay changed task %s -> %s" % (after, replay_state))
if replay_rows != after_rows:
    failures.append("replay changed dispatch rows %s -> %s" % (after_rows, replay_rows))
if replay_idem["rows"] != 1 or replay_idem["status"] != "succeeded":
    failures.append("replay idempotency=%s" % (replay_idem,))
if replay_body is not None and replay_body.get("taskId") != task_id:
    failures.append("replay returned task %s" % replay_body.get("taskId"))

evidence = {
    "passed": not failures,
    "taskId": task_id,
    "key": key,
    "target": target,
    "claimAfterFault": claim,
    "after": after,
    "afterRows": after_rows,
    "afterIdempotency": after_idem,
    "replay": {"status": status_b, "code": body_code(body_b), "latencyMs": latency_b,
                "instance": instance_b, "body": body_b[:500], "task": replay_state,
                "rows": replay_rows, "idempotency": replay_idem},
    "before": before,
    "beforeRows": before_rows,
    "proxyLog": proxy_log(),
    "failures": failures,
}
with open(OUT, "w", encoding="utf-8") as handle:
    json.dump(evidence, handle, ensure_ascii=False, indent=2)
print(json.dumps(evidence, ensure_ascii=False, indent=2))
sys.exit(0 if evidence["passed"] else 1)
