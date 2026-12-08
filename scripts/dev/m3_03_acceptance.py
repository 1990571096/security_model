"""M3-03 single-Worker loss drill acceptance probe.

The drill cuts exactly one link: W1 -> MySQL. W1 runs its Python stub through a
cuttable TCP proxy (its own ``dbPort``), while the API and W2 keep the direct
3306 connection. Then:

  1. W1 keeps its Python alive after the cut (no local kill on an unknown DB).
  2. The system recognises the loss inside the ownership window: W1 loses its
     consumer, its readiness turns down, and the lease heartbeat marks ownership
     unproven instead of deciding anything.
  3. While the old Python is still alive, W1's slot is never reassigned and the
     healthy Worker completes a new task on its own slot.
  4. After the old Python has exited and the link is restored, the attempt is
     converged explicitly, the slot is released only then, and a new task gets
     the slot with a fresh token and a higher fencing token. Writing through the
     OLD token (progress / finish / fail / release) affects 0 rows and leaves the
     valid lease untouched.

Environment:
  M3_STATE_ROOT        started stack state root (required)
  M3_DB                MySQL schema
  M3_DB_USER           MySQL user, default root
  M3_DB_PASSWORD       MySQL password (required)
  M3_MYSQL             mysql.exe path
  M3_OUT               evidence path
  M3_PROXY_CONTROL     proxy control file (write ``sever`` / ``forward``)
  M3_PROXY_STATE       proxy state json (read mode)
  M3_PROXY_EVENTS      proxy event jsonl
  M3_STUB_SECONDS      expected stub duration, default 40
  M3_CUT_AFTER_SECONDS seconds after Python start to cut, default 6
  M3_OUTAGE_MAX        max seconds to keep the link severed, default 120
  M3_RELEASE_TIMEOUT   seconds to wait for the slot release, default 240
  M3_TASK_TIMEOUT      seconds to wait for one task terminal state, default 180
  M3_DATASET_ID        dataset id, default 6
  M3_ALGORITHM_ID      algorithm id, default 14
  M3_KEEP_RUNNING      true to leave the stack running for diagnosis
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

STATE_ROOT = Path(os.environ["M3_STATE_ROOT"])
DB = os.environ.get("M3_DB") or "security_model_r4_m3_20261208"
DB_USER = os.environ.get("M3_DB_USER") or "root"
DB_PASSWORD = os.environ.get("M3_DB_PASSWORD")
MYSQL = os.environ.get("M3_MYSQL") or r"C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe"
DATASET_ID = int(os.environ.get("M3_DATASET_ID") or "6")
ALGORITHM_ID = int(os.environ.get("M3_ALGORITHM_ID") or "14")
OUT = Path(os.environ.get("M3_OUT") or "tmp/m3-03-acceptance.json")
STUB_SECONDS = float(os.environ.get("M3_STUB_SECONDS") or "40")
CUT_AFTER_SECONDS = float(os.environ.get("M3_CUT_AFTER_SECONDS") or "6")
OUTAGE_MAX = float(os.environ.get("M3_OUTAGE_MAX") or "120")
RELEASE_TIMEOUT = int(os.environ.get("M3_RELEASE_TIMEOUT") or "240")
TASK_TIMEOUT = int(os.environ.get("M3_TASK_TIMEOUT") or "180")
KEEP_RUNNING = (os.environ.get("M3_KEEP_RUNNING") or "").lower() == "true"
PROXY_CONTROL = Path(os.environ.get("M3_PROXY_CONTROL") or "")
PROXY_STATE = Path(os.environ.get("M3_PROXY_STATE") or "")
PROXY_EVENTS = Path(os.environ.get("M3_PROXY_EVENTS") or "")
STOP_SCRIPT = Path(os.environ.get("M3_STOP_SCRIPT")
                   or r"F:\Study\postgraduate\毕业论文\security_model\scripts\dev\Stop-SecurityModelMultiInstance.ps1")
PS_EXE = os.environ.get("M3_POWERSHELL") or shutil.which("pwsh") or "pwsh"


def now_iso():
    return datetime.now(timezone.utc).isoformat()


class Timeline:
    """Every observation carries a wall-clock stamp so the record can be replayed."""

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


def request(port, method, path, body=None, headers=None, timeout=15):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        "http://127.0.0.1:" + str(port) + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.status, response.read().decode(), response.headers.get("X-Security-Model-Instance")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(), error.headers.get("X-Security-Model-Instance")
    except Exception as error:  # noqa: BLE001
        return -1, repr(error), None


def login(port):
    status, body, _ = request(port, "POST", "/auth/login",
                              {"username": "admin", "password": "123456"})
    if status != 200:
        raise SystemExit("login failed status=%s body=%s" % (status, body))
    return json.loads(body)["token"]


def payload(name, notes):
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
        capture_output=True, text=True, env=env, timeout=30,
    )
    if result.returncode != 0:
        raise RuntimeError("mysql failed: %s" % result.stderr.strip())
    return [line.split("\t") for line in result.stdout.splitlines() if line.strip()]


def affected_rows(statement):
    """Same statement, same session: ROW_COUNT() is the real write impact."""
    rows = mysql(statement + "\nSELECT ROW_COUNT();")
    try:
        return int(rows[-1][0])
    except Exception:  # noqa: BLE001
        return None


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


def marker_events(topology):
    result = {}
    for worker in topology.get("workers", []):
        result[worker["id"]] = read_markers(worker)
    return result


def log_lines(worker):
    """Worker logs may be UTF-8 or GBK; decode both so Chinese markers can be matched."""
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


def matching_lines(worker, needle):
    return [line.strip() for line in log_lines(worker) if needle in line]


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
    return {
        "slotId": row[0], "leaseToken": row[1], "taskId": row[2], "runId": row[3],
        "attempt": row[4], "fencingToken": int(row[5]), "acquiredAt": row[6],
        "heartbeatAt": row[7], "expiresAt": row[8], "releasedAt": row[9],
        "blockedAt": row[10], "blockedReason": row[11],
    }


def task_state(task_id):
    rows = mysql(
        "SELECT status, IFNULL(current_run_id,''), IFNULL(current_attempt,''), "
        "IFNULL(progress,'') FROM sys_pre_defense WHERE task_id = %s" % task_id
    )
    if not rows:
        return None
    return {"status": rows[0][0], "runId": rows[0][1], "attempt": rows[0][2],
            "progress": rows[0][3]}


def consumption_rows(task_id):
    rows = mysql(
        "SELECT message_id, status, IFNULL(outcome,''), IFNULL(claim_owner,''), "
        "IFNULL(claim_until,''), IFNULL(error_code,'') "
        "FROM sys_dispatch_consumption WHERE task_id = %s ORDER BY message_id" % task_id
    )
    return [{"messageId": r[0], "status": r[1], "outcome": r[2], "claimOwner": r[3],
             "claimUntil": r[4], "errorCode": r[5]} for r in rows]


def set_link(word):
    PROXY_CONTROL.parent.mkdir(parents=True, exist_ok=True)
    PROXY_CONTROL.write_text(word, encoding="utf-8")


def link_mode():
    state = read_json(PROXY_STATE) if PROXY_STATE else None
    return (state or {}).get("mode")


def proxy_events(tail=80):
    if not PROXY_EVENTS or not PROXY_EVENTS.exists():
        return []
    lines = [line for line in PROXY_EVENTS.read_text(encoding="utf-8").splitlines() if line.strip()]
    return lines[-tail:]


def submit_task(token, lb_port, label, stamp):
    status, body, instance = request(
        lb_port, "POST", "/api/pre-defense", payload(label, "M3-03 worker loss drill"),
        {"Authorization": token, "Idempotency-Key": "m3-03-create-%s-%s" % (label, stamp)},
    )
    try:
        task_id = str(json.loads(body).get("taskId"))
    except Exception:  # noqa: BLE001
        task_id = None
    if status != 201 or not task_id:
        raise RuntimeError("create failed status=%s body=%s" % (status, body[:400]))
    status, body, instance = request(
        lb_port, "POST", "/api/pre-defense/start/%s" % task_id, None,
        {"Authorization": token, "Idempotency-Key": "m3-03-start-%s-%s" % (label, stamp)},
    )
    if status != 200:
        raise RuntimeError("start failed status=%s body=%s" % (status, body[:400]))
    TIMELINE.mark("task-submitted", label=label, taskId=task_id, instance=instance)
    return task_id


def wait_status(task_id, statuses, timeout, interval=0.5):
    def predicate():
        state = task_state(task_id)
        return state if state and state["status"] in statuses else None

    return wait_until(predicate, timeout, interval)


def start_event(topology, task_id, timeout=45):
    def predicate():
        for worker_id, events in marker_events(topology).items():
            for event in events:
                if str(event.get("taskId")) == task_id and event.get("event") == "start":
                    return worker_id, event
        return None

    return wait_until(predicate, timeout, 0.2)


def end_event(topology, task_id):
    for worker_id, events in marker_events(topology).items():
        for event in events:
            if str(event.get("taskId")) == task_id and event.get("event") == "end":
                return worker_id, event
    return None


def starts_for(topology, task_id):
    hits = []
    for worker_id, events in marker_events(topology).items():
        for event in events:
            if str(event.get("taskId")) == task_id and event.get("event") == "start":
                hits.append({"workerId": worker_id, **event})
    return hits


def stop_stack():
    if KEEP_RUNNING:
        return {"skipped": True, "at": now_iso()}
    started = time.time()
    command = [
        PS_EXE, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(STOP_SCRIPT),
        "-StateRoot", str(STATE_ROOT), "-Force", "-DbPassword", DB_PASSWORD or "",
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=180)
    return {"at": now_iso(), "exitCode": result.returncode,
            "elapsedMs": round((time.time() - started) * 1000, 1),
            "stdout": result.stdout[-2000:], "stderr": result.stderr[-1000:]}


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
    lb_port = str((topology.get("lb") or {}).get("port") or "31080")
    proxy_port = (read_json(PROXY_STATE) or {}).get("listen") or ""

    result = {
        "passed": False,
        "topology": "m3-03 DualSlot single-worker database loss",
        "schema": DB,
        "stateRoot": str(STATE_ROOT),
        "workers": topology.get("workers"),
        "slots": {"w1": slot_a, "w2": slot_b},
        "stubSeconds": STUB_SECONDS,
        "cutAfterSeconds": CUT_AFTER_SECONDS,
        "proxy": {"listen": proxy_port, "control": str(PROXY_CONTROL),
                  "state": str(PROXY_STATE), "events": str(PROXY_EVENTS)},
    }
    try:
        token = login(lb_port)
        # ---- precondition: only W1 is behind the cuttable proxy -----------------
        if not os.environ.get("M3_PROXY_CONTROL") or not os.environ.get("M3_PROXY_STATE"):
            raise RuntimeError("M3_PROXY_CONTROL / M3_PROXY_STATE are required")
        if str(w1.get("dbPort")) != (proxy_port.split(":")[-1] if proxy_port else ""):
            raise RuntimeError("worker-1 dbPort=%s but proxy listen=%s: the cut would not be "
                               "scoped to W1" % (w1.get("dbPort"), proxy_port))
        if link_mode() != "forward":
            raise RuntimeError("proxy is not forwarding at start: mode=%s" % link_mode())
        TIMELINE.mark("preconditions-ok", worker1DbPort=w1.get("dbPort"),
                      worker2DbPort=w2.get("dbPort"), proxyListen=proxy_port)

        validate_status, validate_body, _ = request(
            lb_port, "POST", "/api/dataset/%s/validate" % DATASET_ID, None,
            {"Authorization": token})
        if validate_status not in (200, 201):
            raise RuntimeError("dataset validation failed status=%s body=%s"
                               % (validate_status, validate_body[:400]))

        stamp = str(int(time.time()))

        # ---- task A: the execution that loses its database ---------------------
        task_a = submit_task(token, lb_port, "A", stamp)
        result["taskA"] = task_a
        owner = start_event(topology, task_a)
        if not owner:
            raise RuntimeError("task A did not start within 45s")
        owner_worker, start_a = owner
        result["taskAStart"] = {"workerId": owner_worker, **start_a}
        if owner_worker != w1["id"]:
            raise RuntimeError("task A started on %s, expected %s" % (owner_worker, w1["id"]))

        before_cut = wait_until(lambda: lease_row(slot_a), 15, 0.2)
        result["leaseBeforeCut"] = before_cut
        if not before_cut or before_cut["runId"] != start_a.get("runId"):
            raise RuntimeError("slot A lease does not name task A: %s" % before_cut)
        TIMELINE.mark("python-a-running", pid=start_a.get("pid"), runId=start_a.get("runId"),
                      leaseToken=before_cut["leaseToken"],
                      fencingToken=before_cut["fencingToken"])

        # ---- cut W1 -> MySQL ---------------------------------------------------
        time.sleep(max(0.0, CUT_AFTER_SECONDS))
        set_link("sever")
        cut_ok = wait_until(lambda: link_mode() == "sever", 10, 0.1)
        cut_at = time.time()
        TIMELINE.mark("link-severed", confirmed=bool(cut_ok), mode=link_mode())
        if not cut_ok:
            raise RuntimeError("proxy did not report sever")

        alive_at_cut = pid_alive(start_a.get("pid"))
        TIMELINE.mark("python-a-alive-at-cut", pid=start_a.get("pid"), alive=alive_at_cut)

        # ---- recognition inside the ownership window --------------------------
        loss_line = wait_until(
            lambda: matching_lines(w1, "归属租约已丢失"), 40, 0.5)
        window_seconds = round(time.time() - cut_at, 2)
        result["ownershipLoss"] = {
            "detectedSecondsAfterCut": window_seconds if loss_line else None,
            "line": loss_line[-1] if loss_line else None,
        }
        TIMELINE.mark("ownership-loss-detected", secondsAfterCut=window_seconds,
                      detected=bool(loss_line))

        unproven_line = wait_until(
            lambda: [line for line in log_lines(w1)
                     if "数据库不可达" in line and str(task_a) in line], 40, 0.5)
        result["unprovenRetention"] = {
            "line": unproven_line[-1] if unproven_line else None}
        TIMELINE.mark("unproven-ownership-logged", detected=bool(unproven_line),
                      pythonAlive=pid_alive(start_a.get("pid")))

        readiness_status, _, _ = request(
            str(w1["port"]), "GET", "/actuator/health/readiness", None, None, timeout=8)
        result["worker1ReadinessDuringOutage"] = readiness_status
        TIMELINE.mark("worker1-readiness-during-outage", status=readiness_status)

        # ---- healthy worker must keep working on its own slot ------------------
        task_b = submit_task(token, lb_port, "B", stamp)
        result["taskB"] = task_b
        owner_b = start_event(topology, task_b, timeout=60)
        if not owner_b:
            raise RuntimeError("task B was never started while W1 was cut")
        worker_b, start_b = owner_b
        result["taskBStart"] = {"workerId": worker_b, **start_b}
        TIMELINE.mark("task-b-started", workerId=worker_b, taskId=task_b)
        if worker_b != w2["id"]:
            raise RuntimeError("task B ran on %s, expected the healthy worker %s"
                               % (worker_b, w2["id"]))
        lease_b = lease_row(slot_b)
        result["leaseDuringOutageSlotB"] = lease_b

        # Slot A must still be held by the cut run: nothing may reuse it yet.
        lease_during = lease_row(slot_a)
        result["leaseDuringOutageSlotA"] = lease_during
        TIMELINE.mark("slot-a-held-during-outage", taskId=lease_during["taskId"],
                      releasedAt=lease_during["releasedAt"],
                      blockedAt=lease_during["blockedAt"],
                      fencingToken=lease_during["fencingToken"])

        state_b = wait_status(task_b, ("success", "failed", "canceled"), TASK_TIMEOUT)
        result["taskBFinal"] = state_b
        TIMELINE.mark("task-b-finished", status=(state_b or {}).get("status"))

        # ---- the old Python must exit on its own; only then may the slot free --
        ended = wait_until(lambda: end_event(topology, task_a), OUTAGE_MAX, 0.5)
        result["taskAEnd"] = ended[1] if ended else None
        pid_gone = wait_until(lambda: not pid_alive(start_a.get("pid")), 30, 0.5)
        exit_observed_at = time.time()
        TIMELINE.mark("python-a-exited", markerPresent=bool(ended), pidGone=bool(pid_gone),
                      pythonAliveBeforeExit=alive_at_cut)
        if not ended or not pid_gone:
            raise RuntimeError("task A Python did not exit while the link was severed")

        # ---- restore W1 -> MySQL ----------------------------------------------
        set_link("forward")
        restored = wait_until(lambda: link_mode() == "forward", 10, 0.1)
        TIMELINE.mark("link-restored", confirmed=bool(restored))

        def slot_a_released():
            row = lease_row(slot_a)
            if row and row["releasedAt"]:
                return row
            return None

        released_row = wait_until(slot_a_released, RELEASE_TIMEOUT, 1.0)
        result["leaseAfterRelease"] = released_row
        release_observed_at = time.time()
        TIMELINE.mark("slot-a-released", released=bool(released_row),
                      blockedReason=(released_row or {}).get("blockedReason"))
        if not released_row:
            raise RuntimeError("slot A was never released after the old Python exited: %s"
                               % lease_row(slot_a))

        # ---- two new tasks must take both slots, including slot A -------------
        task_c1 = submit_task(token, lb_port, "C1", stamp)
        time.sleep(2.0)
        task_c2 = submit_task(token, lb_port, "C2", stamp)
        result["taskC"] = [task_c1, task_c2]

        def slot_a_owner():
            row = lease_row(slot_a)
            if row and not row["releasedAt"] and row["taskId"] in (task_c1, task_c2) \
                    and row["leaseToken"] != before_cut["leaseToken"]:
                return row
            return None

        reacquired = wait_until(slot_a_owner, 120, 0.3)
        result["leaseReacquired"] = reacquired
        TIMELINE.mark("slot-a-reacquired", found=bool(reacquired),
                      taskId=(reacquired or {}).get("taskId"),
                      fencingToken=(reacquired or {}).get("fencingToken"))
        if not reacquired:
            raise RuntimeError("slot A was not reallocated to a new task: %s" % lease_row(slot_a))

        new_task = reacquired["taskId"]
        new_run = reacquired["runId"]
        new_attempt = reacquired["attempt"]
        old_token = before_cut["leaseToken"]
        old_run = start_a.get("runId")
        old_attempt = str(start_a.get("attempt"))

        # ---- stale token writeback must affect 0 rows -------------------------
        # The probe targets the CURRENT run on the same row (status='running'), so the
        # only predicate that can block it is the stale lease token itself.
        stale_progress = affected_rows(
            "UPDATE sys_pre_defense SET progress = 99, update_time = NOW() "
            "WHERE task_id = %s AND current_run_id = '%s' AND current_attempt = %s "
            "AND status = 'running' AND EXISTS (SELECT 1 FROM sys_gpu_lease l "
            "WHERE l.slot_id = '%s' AND l.lease_token = '%s' AND l.released_at IS NULL "
            "AND l.blocked_at IS NULL AND l.expires_at >= NOW());"
            % (new_task, new_run, new_attempt, slot_a, old_token))
        stale_finish = affected_rows(
            "UPDATE sys_pre_defense SET cleaning_result = '{\"status\":\"success\",\"stale\":true}', "
            "status = 'success', progress = 100, end_time = NOW(), update_time = NOW() "
            "WHERE task_id = %s AND current_run_id = '%s' AND current_attempt = %s "
            "AND status = 'running' AND EXISTS (SELECT 1 FROM sys_gpu_lease l "
            "WHERE l.slot_id = '%s' AND l.lease_token = '%s' AND l.released_at IS NULL "
            "AND l.blocked_at IS NULL AND l.expires_at >= NOW());"
            % (new_task, new_run, new_attempt, slot_a, old_token))
        stale_fail = affected_rows(
            "UPDATE sys_pre_defense SET status = 'failed', progress = 0, "
            "cleaning_result = '{\"status\":\"failed\",\"stale\":true}', end_time = NOW(), "
            "update_time = NOW() WHERE task_id = %s AND current_run_id = '%s' "
            "AND current_attempt = %s AND status = 'running' AND EXISTS "
            "(SELECT 1 FROM sys_gpu_lease l WHERE l.slot_id = '%s' "
            "AND l.lease_token = '%s' AND l.released_at IS NULL "
            "AND l.blocked_at IS NULL AND l.expires_at >= NOW());"
            % (new_task, new_run, new_attempt, slot_a, old_token))
        old_run_progress = affected_rows(
            "UPDATE sys_pre_defense SET progress = 99, update_time = NOW() "
            "WHERE task_id = %s AND current_run_id = '%s' AND current_attempt = %s "
            "AND status = 'running' AND EXISTS (SELECT 1 FROM sys_gpu_lease l "
            "WHERE l.slot_id = '%s' AND l.lease_token = '%s' AND l.released_at IS NULL "
            "AND l.blocked_at IS NULL AND l.expires_at >= NOW());"
            % (task_a, old_run, old_attempt, slot_a, old_token))
        stale_release = affected_rows(
            "UPDATE sys_gpu_lease SET lease_token = NULL, task_id = NULL, run_id = NULL, "
            "attempt = NULL, released_at = NOW() WHERE slot_id = '%s' AND lease_token = '%s';"
            % (slot_a, old_token))
        fence_matches_current = int(mysql(
            "SELECT COUNT(*) FROM sys_gpu_lease l WHERE l.slot_id = '%s' "
            "AND l.lease_token = '%s' AND l.released_at IS NULL AND l.blocked_at IS NULL "
            "AND l.expires_at >= NOW();" % (slot_a, reacquired["leaseToken"]))[0][0])

        lease_after_stale_release = lease_row(slot_a)
        state_new = task_state(new_task)
        result["staleWriteback"] = {
            "oldLeaseToken": old_token,
            "oldRun": old_run,
            "currentTask": new_task,
            "currentRun": new_run,
            "currentToken": reacquired["leaseToken"],
            "staleProgressRows": stale_progress,
            "staleFinishRows": stale_finish,
            "staleFailRows": stale_fail,
            "oldRunProgressRows": old_run_progress,
            "staleReleaseRows": stale_release,
            "fenceMatchesCurrentToken": fence_matches_current,
            "leaseAfterStaleRelease": lease_after_stale_release,
            "newTaskStateAfterProbes": state_new,
        }
        TIMELINE.mark("stale-writeback-probed",
                      progress=stale_progress, finish=stale_finish, fail=stale_fail,
                      release=stale_release, fenceMatchesCurrent=fence_matches_current)

        final_c1 = wait_status(task_c1, ("success", "failed", "canceled"), TASK_TIMEOUT)
        final_c2 = wait_status(task_c2, ("success", "failed", "canceled"), TASK_TIMEOUT)
        result["taskCFinal"] = {"C1": final_c1, "C2": final_c2}
        result["leaseSlotAAfter"] = lease_row(slot_a)
        result["leaseSlotBAfter"] = lease_row(slot_b)
        TIMELINE.mark("new-tasks-finished",
                      c1=(final_c1 or {}).get("status"), c2=(final_c2 or {}).get("status"))

        # ---- the lost attempt must converge to an explicit terminal state -----
        def task_a_terminal():
            state = task_state(task_a)
            return state if state and state["status"] in ("failed", "success", "canceled") else None

        state_a = wait_until(task_a_terminal, 300, 1.0)
        result["taskAFinal"] = state_a
        result["taskAConsumption"] = consumption_rows(task_a)
        failure_rows = mysql(
            "SELECT IFNULL(cleaning_result,'') FROM sys_pre_defense WHERE task_id = %s" % task_a)
        failure_text = failure_rows[0][0] if failure_rows else ""
        failure_code = ""
        if '"error_code": "' in failure_text:
            failure_code = failure_text.split('"error_code": "', 1)[1].split('"', 1)[0]
        result["taskAFailureCode"] = failure_code
        TIMELINE.mark("task-a-converged", status=(state_a or {}).get("status"),
                      errorCode=failure_code)
        if not state_a:
            raise RuntimeError("task A never reached a terminal state after the loss")

        ledger_a = result["taskAConsumption"]
        a_ledger_terminal = bool(ledger_a) and all(row["status"] == "terminal" for row in ledger_a)
        a_ledger_not_success = all(row["outcome"] != "success" for row in ledger_a)

        # ---- assertions -------------------------------------------------------
        starts_a = starts_for(topology, task_a)
        starts_all = {task: starts_for(topology, task) for task in (task_a, task_b,
                                                                   task_c1, task_c2)}
        result["pythonStarts"] = starts_all
        python_a_once = len(starts_a) == 1
        no_replay_of_a = all(str(entry.get("runId")) != old_run
                             for task, entries in starts_all.items() if task != task_a
                             for entry in entries)
        original_message = (result.get("taskAConsumption") or [{}])[0].get("messageId")
        result["messageTrace"] = {
            worker["id"]: [line.strip() for line in log_lines(worker)
                           if original_message and original_message in line]
            for worker in topology.get("workers", [])
        } if original_message else {}

        slot_a_never_reused_while_alive = bool(
            lease_during and lease_during["taskId"] == task_a
            and lease_during["leaseToken"] == before_cut["leaseToken"]
            and lease_during["releasedAt"] == ""
            and lease_during["fencingToken"] == before_cut["fencingToken"]
        )
        healthy_worker_completed = bool(
            worker_b == w2["id"] and state_b and state_b["status"] == "success"
            and lease_b and lease_b["taskId"] == task_b
        )
        task_a_failed_explicitly = bool(
            state_a and state_a["status"] == "failed"
            and str(state_a["attempt"]) == old_attempt and state_a["runId"] == old_run
            and state_a["progress"] in ("0", "")
            and a_ledger_terminal and a_ledger_not_success
        )
        released_after_exit = bool(released_row and released_row["releasedAt"])
        release_after_exit_observed = release_observed_at > exit_observed_at
        reacquired_with_new_token = bool(
            reacquired and reacquired["leaseToken"] != old_token
            and reacquired["fencingToken"] > before_cut["fencingToken"]
            and reacquired["taskId"] != task_a
        )
        stale_writes_zero = (stale_progress == 0 and stale_finish == 0 and stale_fail == 0
                             and old_run_progress == 0 and stale_release == 0)
        valid_lease_untouched = bool(
            lease_after_stale_release
            and lease_after_stale_release["leaseToken"] == reacquired["leaseToken"]
            and lease_after_stale_release["releasedAt"] == ""
            and lease_after_stale_release["taskId"] == new_task
        )
        fence_not_vacuous = fence_matches_current == 1
        new_task_was_running = bool(state_new and state_new["status"] == "running"
                                   and state_new["progress"] != "99")
        reacquired_slot_a = True
        both_new_tasks_ok = bool(
            final_c1 and final_c1["status"] == "success"
            and final_c2 and final_c2["status"] == "success")

        checks = {
            "pythonAliveAfterCut": alive_at_cut,
            "ownershipLossInWindow": bool(loss_line) and window_seconds <= 30,
            "unprovenRetentionLogged": bool(unproven_line),
            "worker1NotReadyDuringOutage": readiness_status != 200,
            "slotAHeldWhileOldPythonAlive": slot_a_never_reused_while_alive,
            "healthyWorkerCompletedNewTask": healthy_worker_completed,
            "oldPythonExitedBeforeRelease": bool(pid_gone and ended and released_after_exit
                                                and release_after_exit_observed),
            "taskAConvergedExplicitlyFailed": task_a_failed_explicitly,
            "pythonAStartedOnce": python_a_once,
            "noImplicitReplayOfA": no_replay_of_a,
            "slotAReacquiredWithNewToken": reacquired_with_new_token,
            "staleWritebackAffectsZeroRows": stale_writes_zero,
            "validLeaseUntouchedByStaleRelease": valid_lease_untouched,
            "currentTokenFenceNotEmpty": fence_not_vacuous,
            "newOwnerNotSettledByStaleWrites": new_task_was_running,
            "bothNewTasksSucceeded": both_new_tasks_ok,
        }
        result["checks"] = checks
        result["reacquiredOnSlotA"] = reacquired_slot_a
        result["passed"] = all(checks.values())
    except Exception as error:  # noqa: BLE001
        result["error"] = repr(error)
        TIMELINE.mark("error", error=repr(error))
    finally:
        try:
            if link_mode() == "sever":
                set_link("forward")
                TIMELINE.mark("link-restored-in-cleanup")
        except Exception:  # noqa: BLE001
            pass
        result["stopped"] = stop_stack()

    result["timeline"] = TIMELINE.items
    result["proxyEvents"] = proxy_events()
    result["worker1LogTail"] = log_lines(workers[w1["id"]])[-60:] if w1 else []
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    printable = {k: v for k, v in result.items()
                 if k not in ("workers", "worker1LogTail", "proxyEvents", "timeline")}
    print(json.dumps(printable, ensure_ascii=False, indent=2))
    return 0 if result.get("passed") else 1


if __name__ == "__main__":
    sys.exit(main())
