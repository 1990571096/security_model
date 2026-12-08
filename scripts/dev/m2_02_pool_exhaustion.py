"""Real business-transaction start failure under Hikari exhaustion (M2-02).

The API under test must run with DB_POOL_MAX_SIZE=1, DB_POOL_MIN_IDLE=1,
DB_CONNECTION_TIMEOUT_MS=1500 and SECURITY_MODEL_IDEMPOTENCY_PRE_BUSINESS_DELAY_MS=1500.
The delay only widens the window between the committed idempotency claim and the business
transaction; it defaults to 0 in production.

For each endpoint:
1. send the target request and wait until its idempotency claim is committed (processing);
2. take the global quota row lock and send a holder request, which occupies the only pooled
   connection while waiting on that row;
3. the target wakes from the observation window and fails while opening its business
   transaction (Hikari connection timeout), returning 503 TASK_QUOTA_BUSY;
4. release the row lock, verify the target task and dispatch rows did not change and the
   processing claim was removed;
5. replay the same key and require exactly one new dispatch set plus one succeeded
   idempotency row for the endpoint's operation (task.start or task.retry).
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
LOG = os.environ.get("M2_POOL_LOG") or "tmp/m2-p1-stage/api-a/api.log"
DB = os.environ.get("M2_QUOTA_DB") or "security_model_r4_m2_20261207"
DB_USER = os.environ.get("M2_QUOTA_DB_USER") or "root"
DB_PASSWORD = os.environ.get("M2_QUOTA_DB_PASSWORD")
MYSQL = os.environ.get("M2_QUOTA_MYSQL") or r"C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe"
TIMEOUT = int(os.environ.get("M2_QUOTA_TIMEOUT") or "20")
DELAY_MS = int(os.environ.get("M2_POOL_DELAY_MS") or "1500")


def request(method, path, body=None, headers=None, port=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        "http://127.0.0.1:" + (port or PORT) + path,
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
        "description": "M2-02 business transaction start regression",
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


def lock_global():
    env = dict(os.environ)
    env["MYSQL_PWD"] = DB_PASSWORD
    sql = (
        "START TRANSACTION;\n"
        "SELECT CONNECTION_ID();\n"
        "SELECT reserved_count FROM sys_task_quota_capacity "
        "WHERE scope_key='global' FOR UPDATE;\n"
        "DO SLEEP(60);\n"
        "COMMIT;\n")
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


def idempotency_for(operation, key):
    rows = mysql(
        "SELECT COUNT(*), IFNULL(MAX(status),''), IFNULL(MAX(response_code),0) "
        "FROM sys_request_idempotency "
        "WHERE operation='%s' AND idempotency_key='%s'" % (operation, key))
    return {"rows": int(rows[0][0]), "status": rows[0][1],
            "responseCode": int(rows[0][2]) if rows else 0}


def create_task(name, key):
    status, body, _, _ = request("POST", "/api/pre-defense", payload(name),
                                 {"Authorization": token, "Idempotency-Key": key})
    if status != 201:
        raise SystemExit("create failed %s %s" % (status, body))
    return json.loads(body)["taskId"]


def call_task(endpoint, task_id, key):
    status, body, latency, instance = request(
        "POST", "/api/pre-defense/%s/%s" % (endpoint, task_id), None,
        {"Authorization": token, **({"Idempotency-Key": key} if key else {})})
    return {"status": status, "code": body_code(body), "latencyMs": latency,
            "instance": instance, "body": body[:400], "key": key}


def wait_claim(operation, key, seconds=8):
    deadline = time.time() + seconds
    while time.time() < deadline:
        state = idempotency_for(operation, key)
        if state["rows"] == 1 and state["status"] == "processing":
            return state
        time.sleep(0.05)
    return idempotency_for(operation, key)


def cancel(task_id):
    request("POST", "/api/pre-defense/cancel/%s" % task_id, None,
            {"Authorization": token})


def log_stage(task_id):
    if not os.path.exists(LOG):
        return {"marker": False, "exception": ""}
    text = open(LOG, encoding="utf-8", errors="replace").read()
    marker = "taskId=%s stage=business-transaction-start" % task_id
    index = text.rfind(marker)
    snippet = text[index:index + 16000] if index >= 0 else ""
    exception = ""
    for needle in ("CannotCreateTransactionException",
                   "Could not open JDBC Connection",
                   "Connection is not available",
                   "request timed out after 1500ms"):
        if needle in snippet:
            exception = needle
            break
    return {"marker": index >= 0, "exception": exception,
            "snippet": snippet[:4000]}


def run_case(label, operation, task_id, endpoint, holder_task, key_prefix):
    before = task_state(task_id)
    before_rows = dispatch_rows(task_id)
    key = key_prefix + "-target"
    target_result = {}

    def target_call():
        target_result.update(call_task(endpoint, task_id, key))

    target = threading.Thread(target=target_call)
    target.start()
    claim = wait_claim(operation, key)
    if claim["status"] != "processing":
        raise SystemExit("%s target did not reach processing claim: %s" % (label, claim))

    lock, lock_id = lock_global()
    time.sleep(0.2)
    holder_result = {}

    def holder_call():
        holder_result.update(call_task("start", holder_task, None))

    holder_thread = threading.Thread(target=holder_call)
    holder_thread.start()
    # The target's observation window is 1500 ms; its transaction-open wait is another
    # 1500 ms. Keep the only connection occupied through that wait so the failure occurs
    # while opening the business transaction, then release before cleanup tries again.
    time.sleep(max(2.8, DELAY_MS / 1000.0 + 1.6))
    release(lock, lock_id)
    holder_thread.join(timeout=TIMEOUT)
    target.join(timeout=TIMEOUT)
    time.sleep(1.2)
    stage = log_stage(task_id)
    after = task_state(task_id)
    after_rows = dispatch_rows(task_id)
    after_idem = idempotency_for(operation, key)

    replay = request("POST", "/api/pre-defense/%s/%s" % (endpoint, task_id), None,
                     {"Authorization": token, "Idempotency-Key": key})
    replay_state = task_state(task_id)
    replay_rows = dispatch_rows(task_id)
    replay_idem = idempotency_for(operation, key)

    failures = []
    if target_result.get("status") != 503:
        failures.append("%s target status=%s %s" % (label, target_result.get("status"),
                                                    target_result.get("body")))
    if target_result.get("code") != "TASK_QUOTA_BUSY":
        failures.append("%s target code=%s" % (label, target_result.get("code")))
    if not stage["marker"]:
        failures.append("%s log has no business-transaction-start marker" % label)
    if not stage["exception"]:
        failures.append("%s log has no transaction/pool exception" % label)
    if after != before:
        failures.append("%s changed task %s -> %s" % (label, before, after))
    for table, count in before_rows.items():
        if after_rows.get(table) != count:
            failures.append("%s changed %s rows %s -> %s"
                            % (label, table, count, after_rows.get(table)))
    if after_idem["rows"] != 0:
        failures.append("%s left idempotency claim %s" % (label, after_idem))
    if replay[0] != 200:
        failures.append("%s replay status=%s %s" % (label, replay[0], replay[1][:300]))
    if replay_state["status"] != "running":
        failures.append("%s replay task=%s" % (label, replay_state))
    if replay_state["attempt"] != before["attempt"] + 1:
        failures.append("%s replay attempt=%s, expected %s"
                        % (label, replay_state["attempt"], before["attempt"] + 1))
    for table, count in before_rows.items():
        expected = count if table == "sys_gpu_lease" else count + 1
        if replay_rows.get(table) != expected:
            failures.append("%s replay %s=%s, expected %s"
                            % (label, table, replay_rows.get(table), expected))
    if replay_idem["rows"] != 1 or replay_idem["status"] != "succeeded":
        failures.append("%s replay idempotency=%s" % (label, replay_idem))

    # Free this case's quota before the next case.
    cancel(task_id)
    cancel(holder_task)
    time.sleep(1.0)

    return {
        "label": label,
        "operation": operation,
        "taskId": task_id,
        "holderTaskId": holder_task,
        "before": before,
        "beforeRows": before_rows,
        "claim": claim,
        "target": target_result,
        "holder": holder_result,
        "stage": stage,
        "after": after,
        "afterRows": after_rows,
        "afterIdempotency": after_idem,
        "replay": {"status": replay[0], "code": body_code(replay[1]),
                    "body": replay[1][:400], "task": replay_state,
                    "rows": replay_rows, "idempotency": replay_idem},
        "failures": failures,
    }


stamp = str(int(time.time()))
token = login("admin")

start_task = create_task("M2-02 stage start %s" % stamp,
                         "m2-02-stage-create-start-%s" % stamp)
start_holder = create_task("M2-02 stage holder start %s" % stamp,
                           "m2-02-stage-holder-start-%s" % stamp)
start_case = run_case("start", "task.start", start_task, "start", start_holder,
                      "m2-02-stage-start-%s" % stamp)

retry_task = create_task("M2-02 stage retry %s" % stamp,
                         "m2-02-stage-create-retry-%s" % stamp)
status, body, _, _ = request("POST", "/api/pre-defense/start/%s" % retry_task, None,
                             {"Authorization": token,
                              "Idempotency-Key": "m2-02-stage-retry-seed-%s" % stamp})
if status != 200:
    raise SystemExit("retry seed start failed %s %s" % (status, body))
request("POST", "/api/pre-defense/cancel/%s" % retry_task, None,
        {"Authorization": token})
mysql("UPDATE sys_pre_defense SET status='failed', cleaning_result='{\"status\":\"failed\"}', "
      "end_time=NOW() WHERE task_id=%s" % retry_task)
retry_holder = create_task("M2-02 stage holder retry %s" % stamp,
                           "m2-02-stage-holder-retry-%s" % stamp)
retry_case = run_case("retry", "task.retry", retry_task, "retry", retry_holder,
                      "m2-02-stage-retry-%s" % stamp)

evidence = {
    "passed": not start_case["failures"] and not retry_case["failures"],
    "port": PORT,
    "poolMaximumSize": 1,
    "connectionTimeoutMs": 1500,
    "preBusinessDelayMs": DELAY_MS,
    "start": start_case,
    "retry": retry_case,
    "capacityAfter": capacity(),
}
with open(OUT, "w", encoding="utf-8") as handle:
    json.dump(evidence, handle, ensure_ascii=False, indent=2)
print(json.dumps(evidence, ensure_ascii=False, indent=2))
sys.exit(0 if evidence["passed"] else 1)
