"""M2-02 cross-instance quota stress regression.

Creates 20 distinct tasks and starts them concurrently across two API instances.
Asserts that at most four are accepted, every other request returns a stable
quota/busy code within the contract time, and rejected requests leave no task,
intent, outbox, reservation or GPU-lease residue.

Environment:
  M2_QUOTA_PORTS        comma-separated API ports, default 31081,31082
  M2_QUOTA_OUT          evidence path, default tmp/m2-02-quota-stress.json
  M2_QUOTA_DB           MySQL schema, default security_model_r4_m2_20261207
  M2_QUOTA_DB_USER      MySQL user, default root
  M2_QUOTA_DB_PASSWORD  MySQL password (required for database assertions)
  M2_QUOTA_MYSQL        mysql.exe path, default Program Files MySQL 8.0
  M2_QUOTA_TIMEOUT      per-request timeout seconds, default 10
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

PORTS = tuple((os.environ.get("M2_QUOTA_PORTS") or "31081,31082").split(","))
OUT = os.environ.get("M2_QUOTA_OUT") or "tmp/m2-02-quota-stress.json"
DB = os.environ.get("M2_QUOTA_DB") or "security_model_r4_m2_20261207"
DB_USER = os.environ.get("M2_QUOTA_DB_USER") or "root"
DB_PASSWORD = os.environ.get("M2_QUOTA_DB_PASSWORD")
MYSQL = os.environ.get("M2_QUOTA_MYSQL") or r"C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe"
TIMEOUT = int(os.environ.get("M2_QUOTA_TIMEOUT") or "10")

QUOTA_CODES = {"TASK_QUOTA_EXCEEDED", "TASK_USER_QUOTA_EXCEEDED", "TASK_QUOTA_BUSY"}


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
        "description": "M2-02 quota stress",
        "datasetId": 1,
        "algorithmId": 14,
        "customParams": json.dumps({
            "r": 0.75, "seed": 123, "alpha1": 0.1, "alpha2": 0.5,
            "dataset": "cifar10", "lr_poison": 0.001, "batch_size": 128,
            "num_epochs": 5, "trigger_type": "SIG", "poisoned_mode": "all2one",
            "trigger_label": 0, "poisoned_portion": 0.1,
        }),
    }


def mysql(sql):
    if not DB_PASSWORD:
        raise SystemExit("M2_QUOTA_DB_PASSWORD is required for database assertions")
    env = dict(os.environ)
    env["MYSQL_PWD"] = DB_PASSWORD
    result = subprocess.run(
        [MYSQL, "-h", "127.0.0.1", "-u", DB_USER, "--batch", "--skip-column-names",
         DB, "-e", sql],
        capture_output=True, text=True, env=env, timeout=30,
    )
    if result.returncode != 0:
        raise SystemExit("mysql failed: %s" % result.stderr.strip())
    return [line.split("\t") for line in result.stdout.splitlines() if line.strip()]


def start(item):
    started = time.time()
    status, body, instance = request(
        item["startPort"], "POST", "/api/pre-defense/start/%s" % item["taskId"],
        None,
        {"Authorization": item["token"],
         "Idempotency-Key": "m2-02-stress-start-%s" % item["taskId"]},
    )
    return {
        **item,
        "startStatus": status,
        "startCode": body_code(body),
        "startInstance": instance,
        "startBody": body[:400],
        "latencyMs": round((time.time() - started) * 1000, 1),
    }


stamp = str(int(time.time()))
users = {
    "admin": {"userId": "1", "token": login("admin")},
    "m2user": {"userId": "4", "token": login("m2user")},
}

created = []
for user_name, user in users.items():
    for index in range(10):
        name = "M2-02 stress %s %s %02d" % (user_name, stamp, index)
        create_port = PORTS[index % len(PORTS)]
        status, body, instance = request(
            create_port, "POST", "/api/pre-defense", payload(name),
            {"Authorization": user["token"],
             "Idempotency-Key": "m2-02-stress-create-%s-%s-%02d"
                               % (user_name, stamp, index)},
        )
        task_id = None
        try:
            task_id = json.loads(body).get("taskId")
        except Exception:  # noqa: BLE001
            pass
        created.append({
            "user": user_name,
            "userId": user["userId"],
            "token": user["token"],
            "name": name,
            "createPort": create_port,
            "createStatus": status,
            "createCode": body_code(body),
            "taskId": task_id,
            "startPort": PORTS[index % len(PORTS)],
        })

if any(item["createStatus"] != 201 or not item["taskId"] for item in created):
    print(json.dumps({"passed": False, "stage": "create", "created": created},
                     ensure_ascii=False, indent=2))
    sys.exit(1)

with ThreadPoolExecutor(max_workers=20) as executor:
    starts = list(executor.map(start, created))

accepted = [item for item in starts if item["startStatus"] == 200]
rejected = [item for item in starts if item["startStatus"] != 200]
failed_task_ids = [item["taskId"] for item in rejected]
all_task_ids = [item["taskId"] for item in starts]

capacity = {
    row[0]: int(row[1])
    for row in mysql(
        "SELECT scope_key, reserved_count FROM sys_task_quota_capacity "
        "WHERE scope_key IN ('global','user:1','user:4')"
    )
}
reserved = {
    row[0]: int(row[1])
    for row in mysql(
        "SELECT owner_user_id, COUNT(*) FROM sys_task_quota_reservation "
        "WHERE status='reserved' GROUP BY owner_user_id"
    )
}
failed_tasks = mysql(
    "SELECT task_id, status, IFNULL(current_run_id,'') FROM sys_pre_defense "
    "WHERE task_id IN (%s)" % ",".join(failed_task_ids)
) if failed_task_ids else []
failed_states = {row[0]: {"status": row[1], "runId": row[2]} for row in failed_tasks}

residue = {}
for table in ("sys_task_dispatch_intent", "sys_dispatch_outbox",
              "sys_task_quota_reservation", "sys_gpu_lease"):
    rows = mysql(
        "SELECT task_id, COUNT(*) FROM %s WHERE task_id IN (%s) GROUP BY task_id"
        % (table, ",".join(failed_task_ids))
    ) if failed_task_ids else []
    residue[table] = {row[0]: int(row[1]) for row in rows}

failures = []
if len(accepted) != 4:
    failures.append("accepted=%d, expected 4" % len(accepted))
for item in rejected:
    if item["startStatus"] == -1:
        failures.append("task %s timed out: %s" % (item["taskId"], item["startBody"]))
    elif item["startStatus"] >= 500:
        failures.append("task %s returned %s %s"
                        % (item["taskId"], item["startStatus"], item["startCode"]))
    elif item["startCode"] not in QUOTA_CODES:
        failures.append("task %s returned unstable code %s"
                        % (item["taskId"], item["startCode"]))
    if item["latencyMs"] > TIMEOUT * 1000:
        failures.append("task %s exceeded contract time" % item["taskId"])
for item in rejected:
    state = failed_states.get(str(item["taskId"]), {})
    if state.get("status") != "pending" or state.get("runId"):
        failures.append("rejected task %s left task state %s"
                        % (item["taskId"], state))
    for table, rows in residue.items():
        if rows.get(str(item["taskId"]), 0) != 0:
            failures.append("rejected task %s left %s rows" % (item["taskId"], table))
if capacity.get("global", 0) > 4:
    failures.append("global capacity %s exceeds 4" % capacity.get("global"))
if capacity.get("user:1", 0) > 2:
    failures.append("user:1 capacity %s exceeds 2" % capacity.get("user:1"))
if capacity.get("user:4", 0) > 2:
    failures.append("user:4 capacity %s exceeds 2" % capacity.get("user:4"))
if sum(reserved.values()) != capacity.get("global", 0):
    failures.append("reserved rows %s disagree with global capacity %s"
                    % (reserved, capacity.get("global")))

# Release accepted slots so a retry of this script starts from a clean ledger.
for item in accepted:
    request(item["startPort"], "POST", "/api/pre-defense/cancel/%s" % item["taskId"],
            None, {"Authorization": item["token"]})
time.sleep(2)
after_cancel = {
    row[0]: int(row[1])
    for row in mysql(
        "SELECT scope_key, reserved_count FROM sys_task_quota_capacity "
        "WHERE scope_key IN ('global','user:1','user:4')"
    )
}
remaining = mysql("SELECT COUNT(*) FROM sys_task_quota_reservation WHERE status='reserved'")[0][0]
if any(value != 0 for value in after_cancel.values()):
    failures.append("capacity did not converge after cancel: %s" % after_cancel)
if int(remaining) != 0:
    failures.append("reserved reservations remain after cancel: %s" % remaining)

evidence = {
    "passed": not failures,
    "stamp": stamp,
    "ports": PORTS,
    "created": [{key: value for key, value in item.items() if key != "token"}
                for item in created],
    "starts": [{key: value for key, value in item.items() if key != "token"}
               for item in starts],
    "accepted": len(accepted),
    "rejected": len(rejected),
    "rejectCodes": {code: len([item for item in rejected if item["startCode"] == code])
                    for code in sorted({item["startCode"] for item in rejected})},
    "maxLatencyMs": max(item["latencyMs"] for item in starts),
    "capacity": capacity,
    "reservedByOwner": reserved,
    "failedTaskStates": failed_states,
    "failedResidue": residue,
    "capacityAfterCancel": after_cancel,
    "reservedAfterCancel": int(remaining),
    "failures": failures,
}
with open(OUT, "w", encoding="utf-8") as handle:
    json.dump(evidence, handle, ensure_ascii=False, indent=2)
print(json.dumps(evidence, ensure_ascii=False, indent=2))
sys.exit(0 if not failures else 1)
