"""Real InnoDB deadlock regression for M2-02 start/retry.

The probe holds the global quota row in one MySQL session, lets a start request lock
its task row and wait for the global row, then makes the holder update that same task
row. InnoDB must pick one transaction as the deadlock victim. When the API request is
the victim, the HTTP contract must be a retryable 503 TASK_QUOTA_BUSY, the task must
remain pending, and replaying the same idempotency key must create one dispatch set.

Environment mirrors scripts/dev/m2_02_quota_stress.py.
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

PORTS = tuple((os.environ.get("M2_QUOTA_PORTS") or "31081,31082").split(","))
OUT = os.environ.get("M2_DEADLOCK_OUT") or "tmp/m2-02-deadlock.json"
DB = os.environ.get("M2_QUOTA_DB") or "security_model_r4_m2_20261207"
DB_USER = os.environ.get("M2_QUOTA_DB_USER") or "root"
DB_PASSWORD = os.environ.get("M2_QUOTA_DB_PASSWORD")
MYSQL = os.environ.get("M2_QUOTA_MYSQL") or r"C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe"
TIMEOUT = int(os.environ.get("M2_QUOTA_TIMEOUT") or "15")
ATTEMPTS = int(os.environ.get("M2_DEADLOCK_ATTEMPTS") or "5")


def request(port, method, path, body=None, headers=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        "http://127.0.0.1:" + port + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
            return response.status, response.read().decode(), response.headers.get(
                "X-Security-Model-Instance"
            )
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(), error.headers.get(
            "X-Security-Model-Instance"
        )
    except Exception as error:  # noqa: BLE001 - evidence needs the actual timeout text
        return -1, repr(error), None


def body_code(text):
    try:
        return json.loads(text).get("code")
    except Exception:  # noqa: BLE001
        return None


def login(user):
    status, body, _ = request(PORTS[0], "POST", "/auth/login",
                              {"username": user, "password": "123456"})
    if status != 200:
        raise SystemExit("login failed %s %s %s" % (user, status, body))
    return json.loads(body)["token"]


def payload(name):
    return {
        "taskName": name,
        "description": "M2-02 deadlock regression",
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


def mysql_session(sql):
    """Run a multi-statement transaction in a real mysql session and keep its error."""
    env = dict(os.environ)
    env["MYSQL_PWD"] = DB_PASSWORD
    return subprocess.Popen(
        [MYSQL, "-h", "127.0.0.1", "-u", DB_USER, "--batch", "--skip-column-names",
         "--force", DB],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env=env,
    ), sql


def one(rows, default=None):
    return rows[0][0] if rows else default


def task_state(task_id):
    rows = mysql(
        "SELECT status, IFNULL(current_run_id,''), IFNULL(current_attempt,0) "
        "FROM sys_pre_defense WHERE task_id=%s" % task_id)
    return {"status": rows[0][0] if rows else None,
            "runId": rows[0][1] if rows else None,
            "attempt": int(rows[0][2]) if rows else 0}


def dispatch_rows(task_id):
    result = {}
    for table in ("sys_task_dispatch_intent", "sys_dispatch_outbox",
                  "sys_task_quota_reservation", "sys_gpu_lease"):
        result[table] = int(one(mysql(
            "SELECT COUNT(*) FROM %s WHERE task_id=%s" % (table, task_id)), 0))
    return result


def capacity():
    return {row[0]: int(row[1]) for row in mysql(
        "SELECT scope_key, reserved_count FROM sys_task_quota_capacity "
        "WHERE scope_key IN ('global','user:1','user:4')")}


def idempotency_rows(key):
    rows = mysql(
        "SELECT COUNT(*), IFNULL(MAX(status),'') FROM sys_request_idempotency "
        "WHERE operation='task.start' AND idempotency_key='%s'" % key)
    return {"rows": int(rows[0][0]), "status": rows[0][1]}


stamp = str(int(time.time()))
token = login("admin")


def create_task(attempt):
    name = "M2-02 deadlock %s %s" % (stamp, attempt)
    status, body, _ = request(
        PORTS[0], "POST", "/api/pre-defense", payload(name),
        {"Authorization": token,
         "Idempotency-Key": "m2-02-deadlock-create-%s-%s" % (stamp, attempt)})
    if status != 201:
        raise SystemExit("create failed %s %s" % (status, body))
    return json.loads(body)["taskId"]


task_id = create_task(0)
attempts = []
accepted = None
for attempt in range(1, ATTEMPTS + 1):
    before = task_state(task_id)
    if before["status"] != "pending":
        task_id = create_task(attempt)
        before = task_state(task_id)
    sql = (
        "START TRANSACTION;\n"
        "SELECT reserved_count FROM sys_task_quota_capacity "
        "WHERE scope_key='global' FOR UPDATE;\n"
        "DO SLEEP(3);\n"
        "UPDATE sys_task_quota_reservation SET released_at=NOW() "
        "WHERE status='released';\n"
        "UPDATE sys_pre_defense SET update_time=update_time WHERE task_id=%s;\n"
        "COMMIT;\n" % task_id)
    holder, sql_text = mysql_session(sql)
    holder.stdin.write(sql_text)
    holder.stdin.flush()
    time.sleep(0.6)
    started = time.time()
    http_status, http_body, http_instance = request(
        PORTS[0], "POST", "/api/pre-defense/start/%s" % task_id, None,
        {"Authorization": token,
         "Idempotency-Key": "m2-02-deadlock-start-%s-%s" % (task_id, attempt)})
    latency = round((time.time() - started) * 1000, 1)
    out, err = holder.communicate(timeout=30)
    after = task_state(task_id)
    item = {
        "attempt": attempt,
        "httpStatus": http_status,
        "httpCode": body_code(http_body),
        "httpInstance": http_instance,
        "latencyMs": latency,
        "httpBody": http_body[:500],
        "holderExit": holder.returncode,
        "holderStdout": out.strip()[:500],
        "holderStderr": err.strip()[:1000],
        "taskBefore": before,
        "taskAfter": after,
        "dispatchAfter": dispatch_rows(task_id),
        "capacityAfter": capacity(),
        "idempotencyAfter": idempotency_rows(
            "m2-02-deadlock-start-%s-%s" % (task_id, attempt)),
    }
    attempts.append(item)
    if http_status != 200:
        accepted = item
        break
    # The holder lost the deadlock; release the accepted slot before the next attempt.
    request(PORTS[0], "POST", "/api/pre-defense/cancel/%s" % task_id, None,
            {"Authorization": token})
    time.sleep(1)

if accepted is None:
    evidence = {"passed": False, "reason": "no request-side deadlock victim",
                "taskId": task_id, "attempts": attempts}
else:
    key = "m2-02-deadlock-start-%s-%s" % (task_id, accepted["attempt"])
    replay_status, replay_body, replay_instance = request(
        PORTS[0], "POST", "/api/pre-defense/start/%s" % task_id, None,
        {"Authorization": token, "Idempotency-Key": key})
    replay_state = task_state(task_id)
    replay_rows = dispatch_rows(task_id)
    replay_idempotency = idempotency_rows(key)
    deadlock_text = "\n".join(row[-1] for row in mysql("SHOW ENGINE INNODB STATUS")
                              if len(row) > 1 and "LATEST DETECTED DEADLOCK" in row[-1])
    failures = []
    if accepted["httpStatus"] not in (429, 503):
        failures.append("deadlock status=%s" % accepted["httpStatus"])
    if accepted["httpCode"] != "TASK_QUOTA_BUSY":
        failures.append("deadlock code=%s" % accepted["httpCode"])
    if accepted["taskAfter"]["status"] != "pending" or accepted["taskAfter"]["runId"]:
        failures.append("deadlock changed task state %s" % accepted["taskAfter"])
    if any(accepted["dispatchAfter"].values()):
        failures.append("deadlock left dispatch rows %s" % accepted["dispatchAfter"])
    if replay_status != 200:
        failures.append("replay status=%s %s" % (replay_status, replay_body[:300]))
    if replay_state["status"] != "running":
        failures.append("replay did not start task %s" % replay_state)
    if replay_rows["sys_task_dispatch_intent"] != 1:
        failures.append("replay intent rows=%s" % replay_rows["sys_task_dispatch_intent"])
    if replay_rows["sys_dispatch_outbox"] != 1:
        failures.append("replay outbox rows=%s" % replay_rows["sys_dispatch_outbox"])
    if replay_rows["sys_task_quota_reservation"] != 1:
        failures.append("replay reservation rows=%s"
                        % replay_rows["sys_task_quota_reservation"])
    if replay_rows["sys_gpu_lease"] > 1:
        failures.append("replay gpu lease rows=%s" % replay_rows["sys_gpu_lease"])
    if replay_idempotency["rows"] != 1 or replay_idempotency["status"] != "succeeded":
        failures.append("replay idempotency=%s" % replay_idempotency)
    evidence = {
        "passed": not failures,
        "taskId": task_id,
        "deadlockVictim": "request",
        "deadlock": accepted,
        "replay": {
            "status": replay_status,
            "code": body_code(replay_body),
            "instance": replay_instance,
            "body": replay_body[:500],
            "task": replay_state,
            "dispatch": replay_rows,
            "idempotency": replay_idempotency,
        },
        "innodbLatestDeadlock": deadlock_text,
        "failures": failures,
        "attempts": attempts,
    }
    # Leave no running task behind for later acceptance runs.
    request(PORTS[0], "POST", "/api/pre-defense/cancel/%s" % task_id, None,
            {"Authorization": token})

with open(OUT, "w", encoding="utf-8") as handle:
    json.dump(evidence, handle, ensure_ascii=False, indent=2)
print(json.dumps(evidence, ensure_ascii=False, indent=2))
sys.exit(0 if evidence.get("passed") else 1)
