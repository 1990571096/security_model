"""M3-05 cancellation drill: local attempt query under a flooded global cancel window.

Scenario (one stack, DualSlot, one 60s stub per attempt):

  1. Task A starts on W1 (slot A); task B starts on W2 (slot B) as the independent task.
  2. Cancel A through *another* API instance than the one that created it.
  3. Immediately insert 60 newer canceled rows so a "latest 50 canceled tasks" query
     (the previous monitor design) no longer contains A. The legacy SQL is replayed to
     prove the window really excludes A.
  4. W1 must interrupt A's run within 10 seconds of the cancel commit, terminate the
     process tree, keep the task ``canceled`` against a late result writeback, and only
     then release slot A.
  5. B keeps running on its own slot and succeeds.

Environment:
  M3_STATE_ROOT          started stack state root (required)
  M3_DB                  MySQL schema
  M3_DB_USER             MySQL user, default root
  M3_DB_PASSWORD         MySQL password (required)
  M3_MYSQL               mysql.exe path
  M3_OUT                 evidence path
  M3_CANCEL_BUDGET_SECONDS  interrupt budget after commit, default 10
  M3_DECOYS              number of newer canceled rows, default 60 (must exceed 50)
  M3_DATASET_ID          dataset id, default 6
  M3_ALGORITHM_ID        algorithm id, default 14
  M3_KEEP_RUNNING        true to leave the stack running for diagnosis
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:  # noqa: BLE001
    pass

STATE_ROOT = Path(os.environ["M3_STATE_ROOT"])
DB = os.environ.get("M3_DB") or "security_model_r4_m3_20261208"
DB_USER = os.environ.get("M3_DB_USER") or "root"
DB_PASSWORD = os.environ.get("M3_DB_PASSWORD")
MYSQL = os.environ.get("M3_MYSQL") or r"C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe"
DATASET_ID = int(os.environ.get("M3_DATASET_ID") or "6")
ALGORITHM_ID = int(os.environ.get("M3_ALGORITHM_ID") or "14")
OUT = Path(os.environ.get("M3_OUT") or "tmp/m3-05-acceptance.json")
CANCEL_BUDGET = float(os.environ.get("M3_CANCEL_BUDGET_SECONDS") or "10")
DECOYS = int(os.environ.get("M3_DECOYS") or "60")
KEEP_RUNNING = (os.environ.get("M3_KEEP_RUNNING") or "").lower() == "true"
SCRIPTS = Path(os.environ.get("M3_SCRIPTS") or Path(__file__).resolve().parent)
STOP_SCRIPT = Path(os.environ.get("M3_STOP_SCRIPT")
                   or SCRIPTS / "Stop-SecurityModelMultiInstance.ps1")
PS_EXE = os.environ.get("M3_POWERSHELL") or shutil.which("pwsh") or "pwsh"
LEGACY_WINDOW = 50


def now_iso():
    return datetime.now(timezone.utc).isoformat()


class Timeline:
    def __init__(self):
        self.started = time.time()
        self.items = []

    def mark(self, name, **fields):
        entry = {"at": now_iso(), "elapsedSeconds": round(time.time() - self.started, 2),
                 "event": name}
        entry.update(fields)
        self.items.append(entry)
        print("[%8.2fs] %s %s" % (time.time() - self.started, name,
                                  "" if not fields else json.dumps(fields, ensure_ascii=False)))
        return entry


TIMELINE = Timeline()


class Checks:
    def __init__(self):
        self.items = {}

    def check(self, name, ok, **detail):
        self.items[name] = bool(ok)
        payload = {"check": name, "ok": bool(ok)}
        payload.update(detail)
        print("[%8.2fs] check %s" % (time.time() - TIMELINE.started,
                                     json.dumps(payload, ensure_ascii=False, default=str)))
        return bool(ok)

    def all(self):
        return bool(self.items) and all(self.items.values())


def request(port, method, path, body=None, headers=None, timeout=20):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        "http://127.0.0.1:" + str(port) + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return (response.status, response.read().decode(),
                    response.headers.get("X-Security-Model-Instance"))
    except urllib.error.HTTPError as error:
        return (error.code, error.read().decode(),
                error.headers.get("X-Security-Model-Instance"))
    except Exception as error:  # noqa: BLE001
        return -1, repr(error), None


def login(port):
    status, body, _ = request(port, "POST", "/auth/login",
                              {"username": "admin", "password": "123456"})
    if status != 200:
        raise SystemExit("login failed status=%s body=%s" % (status, body))
    return json.loads(body)["token"]


def task_payload(name, notes):
    return {
        "taskName": name,
        "description": notes,
        "datasetId": DATASET_ID,
        "algorithmId": ALGORITHM_ID,
        "customParams": json.dumps({
            "r": 0.75, "seed": 123, "alpha1": 0.1, "alpha2": 0.5,
            "dataset": "cifar10", "lr_poison": 0.001, "batch_size": 128,
            "num_epochs": 5, "trigger_type": "SIG", "poisoned_mode": "all2one",
            "trigger_label": 0, "poisoned_portion": 0.1,
        }),
    }


def mysql(sql, schema=None):
    if not DB_PASSWORD:
        raise SystemExit("M3_DB_PASSWORD is required")
    env = dict(os.environ)
    env["MYSQL_PWD"] = DB_PASSWORD
    result = subprocess.run(
        [MYSQL, "-h", "127.0.0.1", "-u", DB_USER, "--batch", "--skip-column-names",
         schema or DB, "-e", sql],
        capture_output=True, text=True, env=env, timeout=60,
    )
    if result.returncode != 0:
        raise RuntimeError("mysql failed: %s" % result.stderr.strip())
    return [line.split("\t") for line in result.stdout.splitlines() if line.strip()]


def scalar(sql):
    rows = mysql(sql)
    return rows[0][0] if rows else None


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def read_markers(worker):
    path = Path(worker["eventLog"])
    if not path.exists():
        return []
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            events.append(json.loads(line))
        except Exception:  # noqa: BLE001
            pass
    return events


def log_lines(worker):
    log_path = Path(worker["stateRoot"]) / "worker.log"
    if not log_path.exists():
        return []
    raw = log_path.read_bytes()
    for encoding in ("utf-8", "gbk"):
        try:
            return raw.decode(encoding).splitlines()
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace").splitlines()


def matching(lines, needle):
    return [line.strip() for line in lines if needle in line]


def wait_until(predicate, timeout, interval=0.2):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return None


def pid_alive(pid):
    if not pid:
        return False
    result = subprocess.run(["tasklist", "/FI", "PID eq %s" % pid, "/NH"],
                            capture_output=True, text=True, timeout=30,
                            encoding="utf-8", errors="replace")
    return str(pid) in (result.stdout or "")


def port_listening(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1.0)
        return sock.connect_ex(("127.0.0.1", int(port))) == 0


def all_events(topology):
    return {worker["id"]: read_markers(worker) for worker in topology.get("workers", [])}


def starts_for(topology, task_id):
    hits = []
    for worker_id, events in all_events(topology).items():
        for event in events:
            if str(event.get("taskId")) == task_id and event.get("event") == "start":
                hits.append({"workerId": worker_id, **event})
    return hits


def ends_for(topology, task_id):
    hits = []
    for worker_id, events in all_events(topology).items():
        for event in events:
            if str(event.get("taskId")) == task_id and event.get("event") == "end":
                hits.append({"workerId": worker_id, **event})
    return hits


def start_event(topology, task_id, timeout=45):
    def predicate():
        for hit in starts_for(topology, task_id):
            return hit["workerId"], hit
        return None

    return wait_until(predicate, timeout, 0.2)


def submit_task(token, port, label, stamp, notes):
    status, body, instance = request(
        port, "POST", "/api/pre-defense", task_payload(label, notes),
        {"Authorization": token, "Idempotency-Key": "m3-05-create-%s-%s" % (label, stamp)},
    )
    try:
        task_id = str(json.loads(body).get("taskId"))
    except Exception:  # noqa: BLE001
        task_id = None
    if status != 201 or not task_id:
        raise RuntimeError("create failed status=%s body=%s" % (status, body[:400]))
    status, body, instance = request(
        port, "POST", "/api/pre-defense/start/%s" % task_id, None,
        {"Authorization": token, "Idempotency-Key": "m3-05-start-%s-%s" % (label, stamp)},
    )
    if status != 200:
        raise RuntimeError("start failed status=%s body=%s" % (status, body[:400]))
    TIMELINE.mark("task-submitted", label=label, taskId=task_id, apiInstance=instance)
    return task_id, instance


def cancel_task(token, port, task_id):
    committed = time.time()
    status, body, instance = request(
        port, "POST", "/api/pre-defense/cancel/%s" % task_id, None,
        {"Authorization": token, "Idempotency-Key": "m3-05-cancel-%s" % task_id},
    )
    return {"status": status, "body": body[:300], "apiInstance": instance,
            "requestStartedAt": committed, "committedAt": time.time()}


def task_row(task_id):
    rows = mysql(
        "SELECT status, IFNULL(current_run_id,''), IFNULL(current_attempt,''), "
        "IFNULL(progress,''), IFNULL(cleaning_result,''), IFNULL(end_time,''), "
        "IFNULL(update_time,'') FROM sys_pre_defense WHERE task_id = %s" % task_id
    )
    if not rows:
        return None
    row = rows[0]
    return {"status": row[0], "runId": row[1], "attempt": row[2], "progress": row[3],
            "cleaningResult": row[4], "endTime": row[5], "updateTime": row[6]}


def lease_row(slot):
    rows = mysql(
        "SELECT slot_id, IFNULL(lease_token,''), IFNULL(task_id,''), IFNULL(run_id,''), "
        "IFNULL(attempt,''), fencing_token, IFNULL(acquired_at,''), IFNULL(heartbeat_at,''), "
        "IFNULL(expires_at,''), IFNULL(released_at,''), IFNULL(blocked_at,''), "
        "IFNULL(blocked_reason,'') FROM sys_gpu_lease WHERE slot_id = '%s'" % slot
    )
    if not rows:
        return None
    row = rows[0]
    return {"slotId": row[0], "leaseToken": row[1], "taskId": row[2], "runId": row[3],
            "attempt": row[4], "fencingToken": int(row[5]), "acquiredAt": row[6],
            "heartbeatAt": row[7], "expiresAt": row[8], "releasedAt": row[9],
            "blockedAt": row[10], "blockedReason": row[11]}


def consumption_rows(task_id):
    rows = mysql(
        "SELECT message_id, status, IFNULL(outcome,''), IFNULL(error_code,'') "
        "FROM sys_dispatch_consumption WHERE task_id = %s ORDER BY message_id" % task_id
    )
    return [{"messageId": r[0], "status": r[1], "outcome": r[2], "errorCode": r[3]}
            for r in rows]


def insert_decoys(count):
    """Newer canceled rows: a bounded 'latest N canceled' window can no longer contain A."""
    values = []
    for index in range(1, count + 1):
        name = "m3-05-decoy-%02d" % index
        values.append(
            "('%s','M3-05 cancel window decoy','canceled',%d,%d,0,'decoy-run-%02d',1,"
            "NOW(),DATE_ADD(NOW(), INTERVAL %d SECOND),'{}',"
            "DATE_ADD(NOW(), INTERVAL %d SECOND))" % (name, DATASET_ID, ALGORITHM_ID,
                                                      index, index, index))
    mysql("INSERT INTO sys_pre_defense (task_name, description, status, dataset_id, "
          "algorithm_id, progress, current_run_id, current_attempt, start_time, end_time, "
          "cleaning_result, update_time) VALUES " + ",".join(values))
    return [name for name in ("m3-05-decoy-%02d" % i for i in range(1, count + 1))]


def legacy_window_ids():
    rows = mysql(
        "SELECT task_id FROM sys_pre_defense "
        "WHERE status = 'canceled' AND update_time >= DATE_SUB(NOW(), INTERVAL 3600 SECOND) "
        "ORDER BY update_time DESC LIMIT %d" % LEGACY_WINDOW
    )
    return [row[0] for row in rows]


def parse_log_time(line):
    try:
        return datetime.strptime(line[:23], "%Y-%m-%d %H:%M:%S.%f")
    except Exception:  # noqa: BLE001
        return None


def parse_db_time(text):
    for pattern in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, pattern)
        except Exception:  # noqa: BLE001
            continue
    return None


def stop_stack():
    if KEEP_RUNNING:
        return {"stopped": False, "reason": "M3_KEEP_RUNNING"}
    command = [PS_EXE, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
               str(STOP_SCRIPT), "-StateRoot", str(STATE_ROOT), "-Force"]
    started = time.time()
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=300,
                                   encoding="utf-8", errors="replace")
        code = completed.returncode
    except Exception as error:  # noqa: BLE001
        code = -1
    return {"stopped": code == 0, "code": code,
            "seconds": round(time.time() - started, 2)}


def main():
    topology_path = STATE_ROOT / "topology.json"
    if not topology_path.exists():
        raise SystemExit("topology.json missing under %s" % STATE_ROOT)
    topology = read_json(topology_path)
    workers = {worker["id"]: worker for worker in topology.get("workers", [])}
    w1 = workers.get("worker-m3-w1")
    w2 = workers.get("worker-m3-w2")
    if not w1 or not w2:
        raise SystemExit("topology must contain worker-m3-w1 and worker-m3-w2")
    slot_a = w1["gpuSlotId"]
    slot_b = w2["gpuSlotId"]
    lb = topology["lb"]["port"]
    instance_ids = topology.get("instanceIds") or {}
    apis = [
        {"instanceId": instance_ids.get("apiA") or "api-a", "port": topology["apiA"]["port"]},
        {"instanceId": instance_ids.get("apiB") or "api-b", "port": topology["apiB"]["port"]},
    ]
    if len(apis) < 2:
        raise SystemExit("M3-05 needs two API instances to cancel through another instance")

    checks = Checks()
    result = {
        "passed": False,
        "topology": "m3-05 cancellation under a flooded global cancel window",
        "schema": DB,
        "stateRoot": str(STATE_ROOT),
        "workers": topology.get("workers"),
        "slots": {"w1": slot_a, "w2": slot_b},
        "cancelBudgetSeconds": CANCEL_BUDGET,
        "decoys": DECOYS,
        "legacyWindow": LEGACY_WINDOW,
    }
    target = None
    other = None
    try:
        token = login(lb)
        validate_status, validate_body, _ = request(
            lb, "POST", "/api/dataset/%s/validate" % DATASET_ID, None,
            {"Authorization": token})
        if validate_status not in (200, 201):
            raise RuntimeError("dataset validation failed status=%s body=%s"
                               % (validate_status, validate_body[:400]))
        TIMELINE.mark("preconditions-ok", lb=lb, apis=[api["port"] for api in apis])

        stamp = str(int(time.time()))
        target, create_instance = submit_task(token, lb, "A1", stamp,
                                              "M3-05 cancel target on W1")
        started = start_event(topology, target, timeout=40)
        if not started or started[0] != w1["id"]:
            raise RuntimeError("task A did not start on W1: %s" % (started,))
        start_a = started[1]
        pid_a = start_a.get("pid")
        lease_a = wait_until(lambda: lease_row(slot_a), 15, 0.2)
        if not lease_a or lease_a["runId"] != start_a.get("runId"):
            raise RuntimeError("slot A lease does not name task A: %s" % lease_a)
        result["target"] = {"taskId": target, "start": start_a, "leaseBeforeCancel": lease_a}
        TIMELINE.mark("target-running", pid=pid_a, runId=start_a.get("runId"),
                      leaseToken=lease_a["leaseToken"], fencingToken=lease_a["fencingToken"])
        checks.check("targetStartedOnW1", True, pid=pid_a)
        checks.check("targetLeaseFencingOne", lease_a["fencingToken"] == 1,
                     fencing=lease_a["fencingToken"])

        other, _ = submit_task(token, lb, "B1", stamp, "M3-05 independent task on W2")
        started_b = start_event(topology, other, timeout=40)
        if not started_b or started_b[0] != w2["id"]:
            raise RuntimeError("independent task did not start on W2: %s" % (started_b,))
        result["independent"] = {"taskId": other, "start": started_b[1]}

        # Let the target run a couple of seconds so the cancel hits a live process.
        time.sleep(2.0)
        checks.check("pythonAliveBeforeCancel", pid_alive(pid_a), pid=pid_a)
        cancel_api = next((api for api in apis if api["instanceId"] != create_instance), apis[0])
        before_cancel = task_row(target)
        cancel = cancel_task(token, cancel_api["port"], target)
        TIMELINE.mark("cancel-committed", status=cancel["status"], apiInstance=cancel["apiInstance"],
                      apiPort=cancel_api["port"], createdBy=create_instance)
        if cancel["status"] != 200:
            raise RuntimeError("cancel failed status=%s body=%s"
                               % (cancel["status"], cancel["body"]))
        checks.check("cancelAcceptedByAnotherApi",
                     cancel["apiInstance"] == cancel_api["instanceId"]
                     and cancel_api["instanceId"] != create_instance,
                     apiInstance=cancel["apiInstance"], createdBy=create_instance)
        after_commit = task_row(target)
        result["cancel"] = {"apiPort": cancel_api["port"], "response": cancel,
                            "before": before_cancel, "afterCommit": after_commit}
        checks.check("taskCanceledAtCommit",
                     bool(after_commit) and after_commit["status"] == "canceled",
                     status=(after_commit or {}).get("status"))

        decoy_names = insert_decoys(DECOYS)
        window = legacy_window_ids()
        result["cancelWindow"] = {"inserted": len(decoy_names), "legacyWindowSize": len(window),
                                  "targetInLegacyWindow": str(target) in window}
        TIMELINE.mark("decoy-cancels-inserted", inserted=len(decoy_names),
                      targetInLegacyWindow=str(target) in window)
        checks.check("decoyWindowFloodsLegacyQuery", len(window) >= LEGACY_WINDOW,
                     window=len(window))
        checks.check("legacyWindowExcludesTarget", str(target) not in window,
                     window=len(window), decoys=len(decoy_names))

        found = scalar(
            "SELECT COUNT(*) FROM sys_pre_defense WHERE task_id = %s AND status = 'canceled' "
            "AND current_run_id = '%s' AND current_attempt = %s"
            % (target, start_a.get("runId"), start_a.get("attempt")))
        checks.check("pointQueryStillFindsTarget", str(found) == "1", rows=found)

        # Interrupt evidence: the recorded Python of this run must die inside the budget.
        death = wait_until(lambda: not pid_alive(pid_a), CANCEL_BUDGET + 5, 0.1)
        death_detected = time.time()
        latency_probe = round(death_detected - cancel["requestStartedAt"], 2)
        ends_a = ends_for(topology, target)
        result["interrupt"] = {"pid": pid_a, "died": bool(death),
                               "latencySeconds": latency_probe,
                               "endMarker": bool(ends_a)}
        TIMELINE.mark("python-dead", pid=pid_a, latencySeconds=latency_probe,
                      endMarker=bool(ends_a))
        checks.check("pythonKilledWithinCancelBudget",
                     bool(death) and latency_probe <= CANCEL_BUDGET,
                     seconds=latency_probe, budget=CANCEL_BUDGET)
        checks.check("killedRunStartedPythonOnce", len(starts_for(topology, target)) == 1,
                     count=len(starts_for(topology, target)))

        # Late writeback: same fenced SQL as the mapper, with the run identity of A.
        token_a = lease_a["leaseToken"]
        run_a = start_a.get("runId")
        attempt_a = start_a.get("attempt")
        state_before_probe = task_row(target)
        progress_rows = mysql(
            "UPDATE sys_pre_defense SET progress = 99, update_time = NOW() "
            "WHERE task_id = %s AND current_run_id = '%s' AND current_attempt = %s "
            "AND status = 'running' AND EXISTS (SELECT 1 FROM sys_gpu_lease l "
            "WHERE l.slot_id = '%s' AND l.lease_token = '%s' AND l.released_at IS NULL "
            "AND l.blocked_at IS NULL AND l.expires_at >= NOW()); SELECT ROW_COUNT();"
            % (target, run_a, attempt_a, slot_a, token_a))
        result_rows = mysql(
            "UPDATE sys_pre_defense SET cleaning_result = '{\"late\":true}', "
            "status = 'success', progress = 100, end_time = NOW(), update_time = NOW() "
            "WHERE task_id = %s AND current_run_id = '%s' AND current_attempt = %s "
            "AND status = 'running' AND EXISTS (SELECT 1 FROM sys_gpu_lease l "
            "WHERE l.slot_id = '%s' AND l.lease_token = '%s' AND l.released_at IS NULL "
            "AND l.blocked_at IS NULL AND l.expires_at >= NOW()); SELECT ROW_COUNT();"
            % (target, run_a, attempt_a, slot_a, token_a))
        fail_rows = mysql(
            "UPDATE sys_pre_defense SET status = 'failed', progress = 0, end_time = NOW(), "
            "update_time = NOW() WHERE task_id = %s AND current_run_id = '%s' "
            "AND current_attempt = %s AND status = 'running' AND EXISTS ("
            "SELECT 1 FROM sys_gpu_lease l WHERE l.slot_id = '%s' AND l.lease_token = '%s' "
            "AND l.released_at IS NULL AND l.blocked_at IS NULL AND l.expires_at >= NOW()); "
            "SELECT ROW_COUNT();" % (target, run_a, attempt_a, slot_a, token_a))
        control = scalar(
            "SELECT COUNT(*) FROM sys_pre_defense WHERE task_id = %s AND current_run_id = '%s' "
            "AND current_attempt = %s" % (target, run_a, attempt_a))
        state_after_probe = task_row(target)
        late = {"progress": progress_rows[-1][0] if progress_rows else "-",
                "result": result_rows[-1][0] if result_rows else "-",
                "fail": fail_rows[-1][0] if fail_rows else "-",
                "controlMatches": control,
                "before": state_before_probe, "after": state_after_probe}
        result["lateWriteback"] = late
        TIMELINE.mark("late-writeback-probed", progress=late["progress"], result=late["result"],
                      fail=late["fail"], control=control)
        checks.check("lateWritebackAffectsZeroRows",
                     all(late[key] == "0" for key in ("progress", "result", "fail")),
                     rows={key: late[key] for key in ("progress", "result", "fail")})
        checks.check("lateWritebackControlNotEmpty", str(control) == "1", rows=control)
        unchanged = (bool(state_after_probe) and bool(after_commit)
                     and state_after_probe["status"] == "canceled"
                     and state_after_probe["cleaningResult"] == after_commit["cleaningResult"])
        checks.check("taskStillCanceledAfterLateWrite", unchanged,
                     status=(state_after_probe or {}).get("status"),
                     cleaningResult=(state_after_probe or {}).get("cleaningResult"))

        released = wait_until(
            lambda: (lambda row: row if row and row["releasedAt"] else None)(lease_row(slot_a)),
            40, 0.2)
        release_detected = time.time()
        result["slotRelease"] = {"lease": released,
                                 "secondsAfterDeath": round(release_detected - death_detected, 2)}
        TIMELINE.mark("slot-released", releasedAt=(released or {}).get("releasedAt"),
                      secondsAfterDeath=round(release_detected - death_detected, 2))
        checks.check("slotReleased", bool(released))
        checks.check("slotReleasedAfterProcessExit",
                     bool(released) and bool(death) and release_detected >= death_detected,
                     releasedAt=(released or {}).get("releasedAt"))

        finished_b = wait_until(
            lambda: (lambda row: row if row and row["status"] in ("success", "failed") else None)(
                task_row(other)), 180, 0.5)
        result["independentFinal"] = {"state": finished_b,
                                      "consumption": consumption_rows(other)}
        checks.check("healthyWorkerTaskSucceeded",
                     bool(finished_b) and finished_b["status"] == "success",
                     status=(finished_b or {}).get("status"))
        checks.check("canceledTaskLedgerTerminal",
                     all(row["status"] == "terminal" for row in consumption_rows(target)),
                     consumption=consumption_rows(target))
        checks.check("targetAttemptUnchanged", state_after_probe["attempt"] == "1",
                     attempt=(state_after_probe or {}).get("attempt"))
        checks.check("allTasksTerminal",
                     bool(finished_b) and finished_b["status"] == "success"
                     and state_after_probe["status"] == "canceled")
        result["passed"] = checks.all()
    finally:
        result["checks"] = checks.items
        result["timeline"] = TIMELINE.items
        if target:
            result["targetFinal"] = {"state": task_row(target),
                                     "consumption": consumption_rows(target),
                                     "starts": starts_for(topology, target) if topology else [],
                                     "ends": ends_for(topology, target) if topology else []}
        result["stopped"] = stop_stack()
        for worker in (w1, w2):
            try:
                lines = log_lines(worker)
            except Exception:  # noqa: BLE001
                lines = []
            signals = matching(lines, "Worker 取消信号")
            if worker is w1:
                result["w1CancelSignals"] = signals[-3:]
                result["w1LogTail"] = lines[-20:]
                parsed = [parse_log_time(line) for line in signals]
                parsed = [item for item in parsed if item]
                commit = None
                if target and result.get("cancel"):
                    commit = parse_db_time((task_row(target) or {}).get("updateTime") or "")
                if parsed and commit:
                    best = min(parsed, key=lambda item: abs((item - commit).total_seconds()))
                    result["cancelSignalLatencySeconds"] = round(
                        (best - commit).total_seconds(), 2)
        latency = result.get("cancelSignalLatencySeconds")
        if latency is not None and result.get("passed") is not None:
            result["checks"]["cancelSignalLoggedWithinBudget"] = latency <= CANCEL_BUDGET
            result["passed"] = bool(result["checks"]) and all(result["checks"].values())
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str),
                       encoding="utf-8")
        print("\npassed=%s checks=%s -> %s" % (result.get("passed"), checks.items, OUT))
    if not result.get("passed"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
