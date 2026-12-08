"""M2-02 negative probe: a held global quota lock returns TASK_QUOTA_BUSY.

A helper MySQL session locks the global capacity row for eight seconds. A start
request must return a stable 429 TASK_QUOTA_BUSY within the bounded retry window
and leave no task state, intent, outbox, reservation or GPU-lease residue.
"""
import json
import os
import subprocess
import time
import urllib.error
import urllib.request

PORT = os.environ.get("M2_QUOTA_PORT") or "31081"
OUT = os.environ.get("M2_QUOTA_OUT") or "tmp/m2-02-quota-busy.json"
DB = os.environ.get("M2_QUOTA_DB") or "security_model_r4_m2_20261207"
DB_USER = os.environ.get("M2_QUOTA_DB_USER") or "root"
DB_PASSWORD = os.environ.get("M2_QUOTA_DB_PASSWORD")
MYSQL = os.environ.get("M2_QUOTA_MYSQL") or r"C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe"

if not DB_PASSWORD:
    raise SystemExit("M2_QUOTA_DB_PASSWORD is required")


def mysql(sql, timeout=30):
    env = dict(os.environ)
    env["MYSQL_PWD"] = DB_PASSWORD
    result = subprocess.run(
        [MYSQL, "-h", "127.0.0.1", "-u", DB_USER, "--batch", "--skip-column-names",
         DB, "-e", sql],
        capture_output=True, text=True, env=env, timeout=timeout,
    )
    if result.returncode != 0:
        raise SystemExit("mysql failed: %s" % result.stderr.strip())
    return [line.split("\t") for line in result.stdout.splitlines() if line.strip()]


def request(method, path, body=None, headers=None, timeout=10):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        "http://127.0.0.1:" + PORT + path, data=data, method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()
    except Exception as error:  # noqa: BLE001
        return -1, repr(error)


status, body = request("POST", "/auth/login", {"username": "admin", "password": "123456"})
if status != 200:
    raise SystemExit("login failed: %s %s" % (status, body))
token = json.loads(body)["token"]

stamp = str(int(time.time()))
create_status, create_body = request(
    "POST", "/api/pre-defense", {
        "taskName": "M2-02 busy %s" % stamp,
        "description": "M2-02 busy probe",
        "datasetId": 1,
        "algorithmId": 14,
        "customParams": json.dumps({
            "r": 0.75, "seed": 123, "alpha1": 0.1, "alpha2": 0.5,
            "dataset": "cifar10", "lr_poison": 0.001, "batch_size": 128,
            "num_epochs": 5, "trigger_type": "SIG", "poisoned_mode": "all2one",
            "trigger_label": 0, "poisoned_portion": 0.1,
        }),
    },
    {"Authorization": token, "Idempotency-Key": "m2-02-busy-create-%s" % stamp},
)
task_id = json.loads(create_body).get("taskId")
if create_status != 201 or not task_id:
    raise SystemExit("create failed: %s %s" % (create_status, create_body))

env = dict(os.environ)
env["MYSQL_PWD"] = DB_PASSWORD
locker = subprocess.Popen(
    [MYSQL, "-h", "127.0.0.1", "-u", DB_USER, DB, "-e",
     "START TRANSACTION; SELECT reserved_count FROM sys_task_quota_capacity "
     "WHERE scope_key='global' FOR UPDATE; DO SLEEP(8); COMMIT;"],
    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
)
time.sleep(1.5)
started = time.time()
start_status, start_body = request(
    "POST", "/api/pre-defense/start/%s" % task_id, None,
    {"Authorization": token, "Idempotency-Key": "m2-02-busy-start-%s" % task_id},
    timeout=12,
)
latency_ms = round((time.time() - started) * 1000, 1)
try:
    locker.wait(timeout=15)
except subprocess.TimeoutExpired:
    locker.kill()
    locker.wait(timeout=5)

code = None
try:
    code = json.loads(start_body).get("code")
except Exception:  # noqa: BLE001
    pass

state = mysql("SELECT status, IFNULL(current_run_id,'') FROM sys_pre_defense WHERE task_id=%s"
              % task_id)[0]
residue = {}
for table in ("sys_task_dispatch_intent", "sys_dispatch_outbox",
              "sys_task_quota_reservation", "sys_gpu_lease"):
    residue[table] = int(mysql(
        "SELECT COUNT(*) FROM %s WHERE task_id=%s" % (table, task_id)
    )[0][0])
capacity = {row[0]: int(row[1]) for row in mysql(
    "SELECT scope_key, reserved_count FROM sys_task_quota_capacity "
    "WHERE scope_key IN ('global','user:1')"
)}

failures = []
if start_status != 429 or code != "TASK_QUOTA_BUSY":
    failures.append("expected 429 TASK_QUOTA_BUSY, got %s %s" % (start_status, code))
if latency_ms > 7000:
    failures.append("latency %sms exceeds bounded retry window" % latency_ms)
if state[0] != "pending" or state[1]:
    failures.append("task state not rolled back: %s" % state)
for table, count in residue.items():
    if count:
        failures.append("%s left %s rows" % (table, count))
if capacity.get("global", 0) != 0:
    failures.append("global capacity not zero: %s" % capacity)

evidence = {
    "passed": not failures,
    "taskId": task_id,
    "startStatus": start_status,
    "startCode": code,
    "latencyMs": latency_ms,
    "startBody": start_body[:500],
    "taskState": {"status": state[0], "runId": state[1]},
    "residue": residue,
    "capacity": capacity,
    "failures": failures,
}
with open(OUT, "w", encoding="utf-8") as handle:
    json.dump(evidence, handle, ensure_ascii=False, indent=2)
print(json.dumps(evidence, ensure_ascii=False, indent=2))
raise SystemExit(0 if not failures else 1)
