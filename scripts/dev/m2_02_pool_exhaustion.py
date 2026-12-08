"""Real connection-pool exhaustion regression for M2-02 start/retry.

Start the API under test with a one-connection Hikari pool (DB_POOL_MAX_SIZE=1,
DB_POOL_MIN_IDLE=1, DB_CONNECTION_TIMEOUT_MS=1500). One concurrent task command holds the
only pooled connection on a MySQL global quota lock; a second request then fails while
opening its transaction and must return 503 TASK_QUOTA_BUSY. The task and its dispatch rows
must be unchanged. After the lock is released, replaying the same idempotency key must
create exactly one dispatch set.

Environment mirrors scripts/dev/m2_02_quota_stress.py. Point M2_POOL_PORT at the API
instance started with the small pool.
"""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

PORT = os.environ.get("M2_POOL_PORT") or "31081"
OUT = os.environ.get("M2_POOL_OUT") or "tmp/m2-02-pool-exhaustion.json"
DB = os.environ.get("M2_QUOTA_DB") or "security_model_r4_m2_20261207"
DB_USER = os.environ.get("M2_QUOTA_DB_USER") or "root"
DB_PASSWORD = os.environ.get("M2_QUOTA_DB_PASSWORD")
MYSQL = os.environ.get("M2_QUOTA_MYSQL") or r"C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe"
TIMEOUT = int(os.environ.get("M2_QUOTA_TIMEOUT") or "15")


def request(method, path, body=None, headers=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        "http://127.0.0.1:" + PORT + path,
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


def login(user):
    status, body, _, _ = request("POST", "/auth/login",
                                 {"username": user, "password": "123456"})
    if status != 200:
        raise SystemExit("login failed %s %s %s" % (user, status, body))
    return json.loads(body)["token"]


def payload(name):
    return {
        "taskName": name,
        "description": "M2-02 pool exhaustion regression",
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


def mysql_lock_holder(seconds):
    env = dict(os.environ)
    env["MYSQL_PWD"] = DB_PASSWORD
    sql = (
        "START TRANSACTION;\n"
        "SELECT reserved_count FROM sys_task_quota_capacity "
        "WHERE scope_key='global' FOR UPDATE;\n"
        "DO SLEEP(%d);\n"
        "COMMIT;\n" % seconds)
    process = subprocess.Popen(
        [MYSQL, "-h", "127.0.0.1", "-u", DB_USER, "--batch", "--skip-column-names",
         DB],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env=env,
    )
    process.stdin.write(sql)
    process.stdin.flush()
    return process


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


def create_task(name, key):
    status, body, _, _ = request("POST", "/api/pre-defense", payload(name),
                                 {"Authorization": token, "Idempotency-Key": key})
    if status != 201:
        raise SystemExit("create failed %s %s" % (status, body))
    return json.loads(body)["taskId"]


def concurrent(commands):
    results = [None] * len(commands)

    def run(index, command):
        results[index] = command()

    threads = [threading.Thread(target=run, args=(index, command))
               for index, command in enumerate(commands)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


def run_case(label, task_id, endpoint, key_prefix):
    before = task_state(task_id)
    before_rows = dispatch_rows(task_id)
    holder = mysql_lock_holder(9)
    time.sleep(0.5)

    def command(key):
        def call():
            status, body, latency, instance = request(
                "POST", "/api/pre-defense/%s/%s" % (endpoint, task_id), None,
                {"Authorization": token, **({"Idempotency-Key": key} if key else {})})
            return {"status": status, "code": body_code(body), "latencyMs": latency,
                    "instance": instance, "body": body[:400], "key": key}
        return call

    # Two commands occupy both pooled connections while they wait on the global row.
    holders = concurrent([command(None), command(None)])
    time.sleep(0.5)
    # Third request cannot open its transaction; fourth cannot even read its idempotency
    # claim. Both must return the retryable 503 instead of 500.
    starved = concurrent([command(None), command(key_prefix + "-waiting")])
    out, err = holder.communicate(timeout=30)
    time.sleep(0.8)

    after = task_state(task_id)
    after_rows = dispatch_rows(task_id)

    key = key_prefix + "-waiting"
    replay = request("POST", "/api/pre-defense/%s/%s" % (endpoint, task_id), None,
                     {"Authorization": token, "Idempotency-Key": key})
    replay_state = task_state(task_id)
    replay_rows = dispatch_rows(task_id)
    replay_idem = idempotency_rows(key)

    failures = []
    responses = holders + starved
    for item in responses:
        if item["status"] not in (429, 503):
            failures.append("%s unexpected status=%s %s"
                            % (label, item["status"], item["body"]))
        if item["code"] != "TASK_QUOTA_BUSY":
            failures.append("%s unexpected code=%s" % (label, item["code"]))
    if not any(item["status"] == 503 for item in responses):
        failures.append("%s no request hit transaction-start pool exhaustion (503)" % label)
    if after["status"] != before["status"] or after["runId"] != before["runId"] \
            or after["attempt"] != before["attempt"]:
        failures.append("%s changed task %s -> %s" % (label, before, after))
    for table, count in before_rows.items():
        if after_rows.get(table) != count:
            failures.append("%s changed %s rows %s -> %s"
                            % (label, table, count, after_rows.get(table)))
    if replay[0] != 200:
        failures.append("%s replay status=%s %s" % (label, replay[0], replay[1][:300]))
    if replay_state["status"] != "running":
        failures.append("%s replay task=%s" % (label, replay_state))
    # Replay must add exactly one intent/outbox/reservation set over the pre-fault rows.
    expected_attempt = before["attempt"] + 1
    if replay_state["attempt"] != expected_attempt:
        failures.append("%s replay attempt=%s, expected %s"
                        % (label, replay_state["attempt"], expected_attempt))
    for table, count in before_rows.items():
        if table == "sys_gpu_lease":
            expected = count
        else:
            expected = count + 1
        if replay_rows.get(table) != expected:
            failures.append("%s replay %s=%s, expected %s"
                            % (label, table, replay_rows.get(table), expected))
    # start records an idempotency row; retry currently does not. Either way, a replay must
    # not create a second one, and a recorded row must be terminal.
    if replay_idem["rows"] not in (0, 1):
        failures.append("%s replay idempotency rows=%s" % (label, replay_idem["rows"]))
    if replay_idem["rows"] == 1 and replay_idem["status"] != "succeeded":
        failures.append("%s replay idempotency=%s" % (label, replay_idem))

    return {
        "label": label,
        "taskId": task_id,
        "before": before,
        "beforeRows": before_rows,
        "holder": {"exit": holder.returncode, "stdout": out.strip()[:300],
                    "stderr": err.strip()[:500]},
        "holders": holders,
        "starved": starved,
        "after": after,
        "afterRows": after_rows,
        "replay": {"status": replay[0], "code": body_code(replay[1]),
                    "body": replay[1][:400], "task": replay_state,
                    "rows": replay_rows, "idempotency": replay_idem},
        "failures": failures,
    }


stamp = str(int(time.time()))
token = login("admin")

start_task = create_task("M2-02 pool start %s" % stamp,
                         "m2-02-pool-create-start-%s" % stamp)
start_case = run_case("start", start_task, "start", "m2-02-pool-start-%s" % stamp)

# A failed task is a clean retry fixture. Create/start/cancel it first, then mark it failed
# in the same shape the retry endpoint expects. The previous attempt is already terminal and
# its quota reservation is released, so the retry case starts from a zero-capacity ledger.
retry_task = create_task("M2-02 pool retry %s" % stamp,
                         "m2-02-pool-create-retry-%s" % stamp)
status, body, _, _ = request("POST", "/api/pre-defense/start/%s" % retry_task, None,
                             {"Authorization": token,
                              "Idempotency-Key": "m2-02-pool-retry-seed-%s" % stamp})
if status != 200:
    raise SystemExit("retry seed start failed %s %s" % (status, body))
request("POST", "/api/pre-defense/cancel/%s" % retry_task, None,
        {"Authorization": token})
mysql("UPDATE sys_pre_defense SET status='failed', cleaning_result='{\"status\":\"failed\"}', "
      "end_time=NOW() WHERE task_id=%s" % retry_task)
retry_case = run_case("retry", retry_task, "retry", "m2-02-pool-retry-%s" % stamp)

evidence = {
    "passed": not start_case["failures"] and not retry_case["failures"],
    "port": PORT,
    "start": start_case,
    "retry": retry_case,
    "capacityAfter": capacity(),
}
with open(OUT, "w", encoding="utf-8") as handle:
    json.dump(evidence, handle, ensure_ascii=False, indent=2)
print(json.dumps(evidence, ensure_ascii=False, indent=2))
sys.exit(0 if evidence["passed"] else 1)
