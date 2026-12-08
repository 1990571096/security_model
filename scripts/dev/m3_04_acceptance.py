"""M3-04 same-node Worker crash recovery drill.

Two drills share one stack (DualSlot, two virtual slots, one Python stub per attempt):

Phase A - same-node recovery after a JVM crash:
  1. Task A runs on W1. Only the W1 JVM is killed (``taskkill /F``, no shutdown
     hooks); its Python child must survive because nothing proved it exited.
  2. W1 is restarted from ``topology.json`` with the same executor workspace.
  3. While the old Python is still alive the slot must stay unusable: a new task
     is quarantined (``blocked_at``) and must not start a second Python.
  4. The restarted W1 re-probes the quarantined slot, proves the recorded process
     tree is gone (REAPED, i.e. force-terminated and confirmed), and only then
     releases the slot. A new task then takes the slot with a fresh token and a
     higher fencing token and succeeds. The crashed run started Python once.

Phase B - cannot prove the old process is gone:
  5. E runs on W1, W1's JVM is killed, and W1 is restarted with an *empty*
     executor workspace (another node would not see the local process record).
  6. The recovering instance reports UNKNOWN and keeps the slot quarantined while
     the healthy Worker keeps completing tasks on its own slot.
  7. Once the owning node restarts with its real record, the slot is released and
     reusable within the 120 second gate.

Environment:
  M3_STATE_ROOT          started stack state root (required)
  M3_DB                  MySQL schema
  M3_DB_USER             MySQL user, default root
  M3_DB_PASSWORD         MySQL password (required)
  M3_JWT_SECRET          JWT secret used by the stack (required for restarts)
  M3_RABBIT_PASSWORD     Rabbit password used by the stack (required for restarts)
  M3_MYSQL               mysql.exe path
  M3_OUT                 evidence path
  M3_PHASE               all | same-node | unprovable, default all
  M3_STUB_SECONDS        stub duration, default 60
  M3_KILL_AFTER_SECONDS  seconds after Python start to kill the JVM, default 6
  M3_REUSE_BUDGET_SECONDS reuse gate after exit evidence, default 120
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

# Long drills must stream progress even when stdout is a pipe.
try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:  # noqa: BLE001
    pass

STATE_ROOT = Path(os.environ["M3_STATE_ROOT"])
DB = os.environ.get("M3_DB") or "security_model_r4_m3_20261208"
DB_USER = os.environ.get("M3_DB_USER") or "root"
DB_PASSWORD = os.environ.get("M3_DB_PASSWORD")
JWT_SECRET = os.environ.get("M3_JWT_SECRET") or ""
RABBIT_PASSWORD = os.environ.get("M3_RABBIT_PASSWORD") or ""
MYSQL = os.environ.get("M3_MYSQL") or r"C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe"
DATASET_ID = int(os.environ.get("M3_DATASET_ID") or "6")
ALGORITHM_ID = int(os.environ.get("M3_ALGORITHM_ID") or "14")
OUT = Path(os.environ.get("M3_OUT") or "tmp/m3-04-acceptance.json")
PHASE = (os.environ.get("M3_PHASE") or "all").strip().lower()
STUB_SECONDS = int(os.environ.get("M3_STUB_SECONDS") or "60")
KILL_AFTER_SECONDS = float(os.environ.get("M3_KILL_AFTER_SECONDS") or "6")
REUSE_BUDGET = int(os.environ.get("M3_REUSE_BUDGET_SECONDS") or "120")
PROBE_SECONDS = float(os.environ.get("M3_PROBE_SECONDS") or "8")
KEEP_RUNNING = (os.environ.get("M3_KEEP_RUNNING") or "").lower() == "true"
SCRIPTS = Path(os.environ.get("M3_SCRIPTS") or Path(__file__).resolve().parent)
RESTART_SCRIPT = Path(os.environ.get("M3_RESTART_SCRIPT")
                      or SCRIPTS / "Restart-SecurityModelM3Worker.ps1")
STOP_SCRIPT = Path(os.environ.get("M3_STOP_SCRIPT")
                   or SCRIPTS / "Stop-SecurityModelMultiInstance.ps1")
PS_EXE = os.environ.get("M3_POWERSHELL") or shutil.which("pwsh") or "pwsh"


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
            return response.status, response.read().decode(), response.headers.get(
                "X-Security-Model-Instance")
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


def worker_pid(worker):
    state = read_json(Path(worker["stateRoot"]) / "state.json") or {}
    processes = state.get("processes") or []
    if not processes:
        return None
    return int(processes[0].get("pid") or 0) or None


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
        "SELECT message_id, status, IFNULL(outcome,''), IFNULL(error_code,'') "
        "FROM sys_dispatch_consumption WHERE task_id = %s ORDER BY message_id" % task_id
    )
    return [{"messageId": r[0], "status": r[1], "outcome": r[2], "errorCode": r[3]}
            for r in rows]


def submit_task(token, lb_port, label, stamp, notes):
    status, body, instance = request(
        lb_port, "POST", "/api/pre-defense", payload(label, notes),
        {"Authorization": token, "Idempotency-Key": "m3-04-create-%s-%s" % (label, stamp)},
    )
    try:
        task_id = str(json.loads(body).get("taskId"))
    except Exception:  # noqa: BLE001
        task_id = None
    if status != 201 or not task_id:
        raise RuntimeError("create failed status=%s body=%s" % (status, body[:400]))
    status, body, instance = request(
        lb_port, "POST", "/api/pre-defense/start/%s" % task_id, None,
        {"Authorization": token, "Idempotency-Key": "m3-04-start-%s-%s" % (label, stamp)},
    )
    if status != 200:
        raise RuntimeError("start failed status=%s body=%s" % (status, body[:400]))
    TIMELINE.mark("task-submitted", label=label, taskId=task_id, instance=instance)
    return task_id


def all_events(topology):
    return {worker["id"]: read_markers(worker) for worker in topology.get("workers", [])}


def start_event(topology, task_id, timeout=45):
    def predicate():
        for worker_id, events in all_events(topology).items():
            for event in events:
                if str(event.get("taskId")) == task_id and event.get("event") == "start":
                    return worker_id, event
        return None

    return wait_until(predicate, timeout, 0.2)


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


def wait_status(task_id, statuses, timeout, interval=0.5):
    def predicate():
        state = task_state(task_id)
        return state if state and state["status"] in statuses else None

    return wait_until(predicate, timeout, interval)


def submit_and_probe_owner(token, topology, label, stamp, notes, wait=10):
    """Submit one task and look for a start event; returns (taskId, (workerId, event)|None)."""
    task_id = submit_task(token, topology["lb"]["port"], label, stamp, notes)
    owner = start_event(topology, task_id, timeout=wait)
    TIMELINE.mark("task-owner", label=label, taskId=task_id,
                  workerId=owner[0] if owner else None)
    return task_id, owner


def run_ps(command, log_name, timeout):
    """Run a PowerShell helper with file redirection.

    ``capture_output=True`` would wait for the pipe to close, and a Worker JVM started by
    the helper inherits the write end of that pipe, so the call blocks until the JVM exits.
    Redirecting to files makes completion depend only on the helper process itself.
    """
    log_dir = STATE_ROOT / "probe-logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    out_path = log_dir / ("%s.out.log" % log_name)
    err_path = log_dir / ("%s.err.log" % log_name)
    with open(out_path, "w", encoding="utf-8", errors="replace") as out_handle, \
            open(err_path, "w", encoding="utf-8", errors="replace") as err_handle:
        completed = subprocess.run(command, stdout=out_handle, stderr=err_handle,
                                   timeout=timeout)
    return (completed.returncode,
            out_path.read_text(encoding="utf-8", errors="replace"),
            err_path.read_text(encoding="utf-8", errors="replace"))


def restart_worker(worker_key, workspace_override=None, timeout=420):
    if not JWT_SECRET or not RABBIT_PASSWORD:
        raise RuntimeError("M3_JWT_SECRET / M3_RABBIT_PASSWORD are required to restart a Worker")
    command = [PS_EXE, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
               str(RESTART_SCRIPT), "-StateRoot", str(STATE_ROOT), "-Worker", worker_key,
               "-DbPassword", DB_PASSWORD or "", "-JwtSecret", JWT_SECRET,
               "-RabbitPassword", RABBIT_PASSWORD, "-StubSeconds", str(STUB_SECONDS)]
    if workspace_override:
        command += ["-ExecutorWorkspaceOverride", str(workspace_override)]
    started = time.time()
    code, stdout, stderr = run_ps(command, "restart-%s-%d" % (worker_key, int(started)), timeout)
    if code != 0:
        raise RuntimeError("restart failed code=%s stdout=%s stderr=%s"
                           % (code, stdout[-1500:], stderr[-1500:]))
    summary = None
    for line in reversed((stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                summary = json.loads(line)
                break
            except Exception:  # noqa: BLE001
                continue
    TIMELINE.mark("worker-restarted", worker=worker_key,
                  seconds=round(time.time() - started, 2),
                  workspaceOverride=bool(workspace_override),
                  pid=(summary or {}).get("pid"))
    return summary or {}


def readiness(port):
    status, _, _ = request(str(port), "GET", "/actuator/health/readiness", None, None, timeout=8)
    return status


def stop_stack():
    if KEEP_RUNNING:
        return {"skipped": True, "at": now_iso()}
    if not STOP_SCRIPT.exists():
        return {"skipped": True, "reason": "stop script missing", "path": str(STOP_SCRIPT)}
    started = time.time()
    command = [PS_EXE, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(STOP_SCRIPT),
               "-StateRoot", str(STATE_ROOT), "-Force", "-DbPassword", DB_PASSWORD or ""]
    code, stdout, stderr = run_ps(command, "stop-%d" % int(started), 240)
    return {"at": now_iso(), "exitCode": code,
            "elapsedMs": round((time.time() - started) * 1000, 1),
            "stdout": stdout[-2000:], "stderr": stderr[-1000:]}


class Checks:
    def __init__(self):
        self.items = {}

    def check(self, name, ok, **detail):
        self.items[name] = bool(ok)
        TIMELINE.mark("check", check=name, ok=bool(ok), **detail)
        if not ok:
            print("  !! FAILED %s %s" % (name, json.dumps(detail, ensure_ascii=False)))

    def all(self):
        return all(self.items.values())


def phase_a(token, topology, w1, w2, slot_a, slot_b, checks, result):
    stamp = str(int(time.time()))
    TIMELINE.mark("phase-a-start")

    task_a, owner_a = submit_and_probe_owner(token, topology, "A1", stamp,
                                             "M3-04 same-node JVM crash drill", wait=25)
    if not owner_a or owner_a[0] != w1["id"]:
        raise RuntimeError("task A did not start on W1: %s" % (owner_a,))
    start_a = owner_a[1]
    pid_a = start_a.get("pid")
    lease_a = wait_until(lambda: lease_row(slot_a), 15, 0.2)
    if not lease_a or lease_a["runId"] != start_a.get("runId"):
        raise RuntimeError("slot A lease does not name task A: %s" % lease_a)
    result["taskA"] = {"taskId": task_a, "start": start_a, "leaseBeforeKill": lease_a}
    TIMELINE.mark("python-a-running", pid=pid_a, runId=start_a.get("runId"),
                  leaseToken=lease_a["leaseToken"], fencingToken=lease_a["fencingToken"])

    jvm_pid = worker_pid(w1)
    other_pid = worker_pid(w2)
    time.sleep(max(0.0, KILL_AFTER_SECONDS))
    subprocess.run(["taskkill", "/F", "/PID", str(jvm_pid)], capture_output=True, text=True,
                   encoding="utf-8", errors="replace")
    killed_at = time.time()
    TIMELINE.mark("w1-jvm-killed", pid=jvm_pid)
    dead = wait_until(lambda: not port_listening(w1["port"]), 30, 0.2)
    result["w1JvmKill"] = {"pid": jvm_pid, "portReleased": bool(dead),
                           "pythonAliveAfterKill": pid_alive(pid_a)}
    checks.check("w1JvmCrashConfirmed", bool(dead))
    checks.check("pythonSurvivedJvmKill", pid_alive(pid_a), pid=pid_a)
    checks.check("healthyWorkerUntouched", pid_alive(other_pid) and worker_pid(w2) == other_pid,
                 pid=other_pid)

    restart = restart_worker("worker-1")
    ready_at = time.time()
    wait_until(lambda: readiness(w1["port"]) == 200, 90, 0.5)
    result["w1Restart"] = {"summary": restart, "readyElapsed": round(ready_at - killed_at, 2),
                           "readiness": readiness(w1["port"])}
    checks.check("pythonStillAliveAfterRestart", pid_alive(pid_a), pid=pid_a)
    result["leaseAfterRestart"] = lease_row(slot_a)

    # A new task must be refused by the crashed slot while its orphan is alive. The first task
    # may land on the healthy Worker (busy for the stub duration), so the next one queues on W1
    # and hits the quarantine instead of starting a second Python.
    tasks_c = []
    first_c, owner_c = submit_and_probe_owner(
        token, topology, "C1", stamp, "M3-04 slot recovered after orphan exit", wait=12)
    tasks_c.append(first_c)
    if owner_c and owner_c[0] == w2["id"]:
        tasks_c.append(submit_task(token, topology["lb"]["port"], "C2", stamp,
                                   "M3-04 slot recovered after orphan exit"))
    blocked = wait_until(
        lambda: (lambda row: row if row and row["blockedAt"] else None)(lease_row(slot_a)),
        45, 0.2)
    alive_while_blocked = pid_alive(pid_a)
    # The assertion is about the quarantined slot only: a task may legitimately start on the
    # healthy Worker's own slot while slot A is isolated.
    second_on_slot = [task for task in tasks_c
                      if any(hit.get("gpuSlotId") == slot_a
                             for hit in starts_for(topology, task))]
    not_started = [task for task in tasks_c if not starts_for(topology, task)]
    result["quarantineWhileAlive"] = {"lease": blocked, "orphanAlive": alive_while_blocked,
                                      "tasks": tasks_c, "withoutStart": not_started,
                                      "startedOnSlotA": second_on_slot}
    TIMELINE.mark("slot-quarantined", blockedAt=(blocked or {}).get("blockedAt"),
                  reason=(blocked or {}).get("blockedReason"), orphanAlive=alive_while_blocked)
    checks.check("slotQuarantinedWhileOrphanAlive", bool(blocked) and alive_while_blocked,
                 blockedAt=(blocked or {}).get("blockedAt"))
    checks.check("noSecondPythonWhileQuarantined", not second_on_slot, tasks=tasks_c)

    released = wait_until(
        lambda: (lambda row: row if row and row["releasedAt"] else None)(lease_row(slot_a)),
        150, 0.2)
    release_detected = time.time()
    pid_gone = not pid_alive(pid_a)
    ends_a = ends_for(topology, task_a)
    logs = log_lines(w1)
    result["release"] = {"lease": released, "orphanGone": pid_gone,
                         "secondsAfterRestart": round(release_detected - ready_at, 2),
                         "orphanWroteEndMarker": bool(ends_a),
                         "killedLines": matching(logs, "Killed orphaned executor process tree")[-2:],
                         "releasedLines": matching(logs, "GPU 槽位隔离解除")[-2:]}
    TIMELINE.mark("slot-released", releasedAt=(released or {}).get("releasedAt"),
                  orphanGone=pid_gone, secondsAfterRestart=round(release_detected - ready_at, 2))
    checks.check("slotReleased", bool(released))
    checks.check("orphanGoneAtRelease", pid_gone)
    # The stub always writes an end event before a normal exit. A start without an end plus a
    # dead pid is the recorded forced-termination fact; a natural exit would have both events.
    checks.check("orphanForceTerminated", not ends_a, endMarker=bool(ends_a))

    def started_on_slot_a():
        for task in tasks_c:
            for hit in starts_for(topology, task):
                if hit.get("gpuSlotId") == slot_a:
                    return hit
        return None

    started = wait_until(started_on_slot_a, 120, 0.3)
    lease_new = lease_row(slot_a)
    result["recoveredSlotStart"] = started
    result["leaseAfterReacquire"] = lease_new
    checks.check("newTaskStartedOnRecoveredSlot", bool(started),
                 task=(started or {}).get("taskId"))
    checks.check("newLeaseTokenAndFencing",
                 bool(lease_new) and bool(lease_a)
                 and lease_new["leaseToken"] != lease_a["leaseToken"]
                 and lease_new["fencingToken"] > lease_a["fencingToken"],
                 fencing=(lease_new or {}).get("fencingToken"))
    if started:
        finished = wait_status(str(started.get("taskId")), ("success", "failed"),
                               STUB_SECONDS + 150)
        result["taskCFinal"] = {"taskId": started.get("taskId"), "state": finished}
        checks.check("newTaskSucceeded", bool(finished) and finished["status"] == "success",
                     status=(finished or {}).get("status"))

    starts_a = starts_for(topology, task_a)
    result["taskAStarts"] = starts_a
    checks.check("crashedRunStartedPythonOnce", len(starts_a) == 1, count=len(starts_a))


def phase_b(token, topology, w1, w2, slot_a, slot_b, checks, result):
    stamp = str(int(time.time()))
    TIMELINE.mark("phase-b-start")
    remote_workspace = STATE_ROOT / "worker-1-remote-sim"
    remote_workspace.mkdir(parents=True, exist_ok=True)

    task_e, owner_e = submit_and_probe_owner(token, topology, "E1", stamp,
                                             "M3-04 unprovable orphan drill", wait=25)
    if not owner_e or owner_e[0] != w1["id"]:
        raise RuntimeError("task E did not start on W1: %s" % (owner_e,))
    start_e = owner_e[1]
    pid_e = start_e.get("pid")
    lease_e = wait_until(lambda: lease_row(slot_a), 15, 0.2)
    result["taskE"] = {"taskId": task_e, "start": start_e, "leaseBeforeKill": lease_e}
    TIMELINE.mark("python-e-running", pid=pid_e, leaseToken=(lease_e or {}).get("leaseToken"))

    jvm_pid = worker_pid(w1)
    time.sleep(max(0.0, KILL_AFTER_SECONDS))
    subprocess.run(["taskkill", "/F", "/PID", str(jvm_pid)], capture_output=True, text=True,
                   encoding="utf-8", errors="replace")
    TIMELINE.mark("w1-jvm-killed-again", pid=jvm_pid)
    wait_until(lambda: not port_listening(w1["port"]), 30, 0.2)

    # With W1 down the healthy Worker must keep taking work on its own slot.
    task_f, owner_f = submit_and_probe_owner(token, topology, "F1", stamp,
                                             "M3-04 healthy worker during outage", wait=25)
    if not owner_f or owner_f[0] != w2["id"]:
        raise RuntimeError("healthy worker did not take the outage task: %s" % (owner_f,))
    result["taskF"] = {"taskId": task_f, "start": owner_f[1]}

    # Restart W1 against an empty executor workspace: another node would not see the record.
    restart = restart_worker("worker-1", workspace_override=remote_workspace)
    ready_at = time.time()
    wait_until(lambda: readiness(w1["port"]) == 200, 120, 0.5)
    records = list(remote_workspace.glob("pre_defense-*"))
    result["unprovableRestart"] = {"summary": restart, "workspace": str(remote_workspace),
                                   "readiness": readiness(w1["port"]),
                                   "records": [str(path.name) for path in records]}
    checks.check("unprovableWorkspaceHasNoRecord", not records, records=len(records))

    task_g = submit_task(token, topology["lb"]["port"], "G1", stamp,
                         "M3-04 quarantined slot must reject a new task")
    result["taskG"] = task_g
    blocked = wait_until(
        lambda: (lambda row: row if row and row["blockedAt"] else None)(lease_row(slot_a)),
        60, 0.2)
    TIMELINE.mark("slot-quarantined-unprovable", blockedAt=(blocked or {}).get("blockedAt"),
                  reason=(blocked or {}).get("blockedReason"))
    checks.check("slotQuarantinedWithoutEvidence", bool(blocked),
                 blockedAt=(blocked or {}).get("blockedAt"))

    # Two probe rounds with an empty workspace must neither release the slot nor let the
    # blocked task start (the probe reports UNKNOWN and keeps the quarantine).
    hold_seconds = PROBE_SECONDS * 2 + 6
    time.sleep(hold_seconds)
    held = lease_row(slot_a)
    result["unprovableProbe"] = {"heldSeconds": hold_seconds, "lease": held,
                                 "orphanAlive": pid_alive(pid_e),
                                 "orphanEndMarker": bool(ends_for(topology, task_e)),
                                 "blockedTaskStarted": bool(starts_for(topology, task_g)),
                                 "probeLines": matching(log_lines(w1), "GPU 槽位仍隔离")[-2:]}
    TIMELINE.mark("quarantine-held", heldSeconds=hold_seconds,
                  blockedAt=(held or {}).get("blockedAt"),
                  orphanAlive=result["unprovableProbe"]["orphanAlive"])
    checks.check("quarantineHeldAcrossProbeRounds",
                 bool(held) and bool(held["blockedAt"]) and not held["releasedAt"]
                 and (lease_e is None or held["leaseToken"] == lease_e["leaseToken"]),
                 lease=held)
    checks.check("noSecondPythonWhileQuarantined",
                 not [hit for hit in starts_for(topology, task_g)
                      if hit.get("gpuSlotId") == slot_a])

    # Stop the simulated remote instance first: the owning node has to come back on the same
    # port, and the restart helper refuses to start while something is still listening.
    sim_pid = (restart or {}).get("pid")
    if sim_pid:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(sim_pid)], capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
        wait_until(lambda: not port_listening(w1["port"]), 30, 0.2)
    TIMELINE.mark("simulated-remote-stopped", pid=sim_pid,
                  portReleased=not port_listening(w1["port"]))

    # The owning node returns with its real record: that is the exit evidence. The clock starts
    # before the relaunch, because the slot can already be released during JVM startup — the
    # poll below then sees an older timestamp and would otherwise report a near-zero wait.
    relaunch_at = time.time()
    restart2 = restart_worker("worker-1")
    ready_at = time.time()
    wait_until(lambda: readiness(w1["port"]) == 200, 120, 0.5)
    released = wait_until(
        lambda: (lambda row: row if row and row["releasedAt"] else None)(lease_row(slot_a)),
        REUSE_BUDGET + 90, 0.2)
    release_detected = time.time()
    released_at_text = (released or {}).get("releasedAt") or ""
    restarted_at_text = (restart2 or {}).get("restartedAt") or ""
    result["evidenceRelease"] = {
        "summary": restart2,
        "secondsRelaunchToReady": round(ready_at - relaunch_at, 2),
        "secondsRelaunchToObservedRelease": round(release_detected - relaunch_at, 2),
        "releasedBeforeReady": bool(released_at_text) and bool(restarted_at_text)
        and released_at_text < restarted_at_text[:19].replace("T", " "),
        "lease": released,
        "orphanGone": not pid_alive(pid_e),
        "lines": matching(log_lines(w1), "GPU 槽位隔离解除")[-2:],
    }
    TIMELINE.mark("slot-released-after-evidence", releasedAt=released_at_text,
                  secondsRelaunchToObservedRelease=round(release_detected - relaunch_at, 2),
                  releasedBeforeReady=result["evidenceRelease"]["releasedBeforeReady"])
    wait_seconds = release_detected - relaunch_at
    checks.check("slotReleasedAfterEvidence", bool(released))
    checks.check("reuseWithinBudget", bool(released) and wait_seconds <= REUSE_BUDGET,
                 seconds=round(wait_seconds, 2), budget=REUSE_BUDGET)

    task_h = submit_task(token, topology["lb"]["port"], "H1", stamp,
                         "M3-04 slot reusable after evidence")

    def started_on_slot_a():
        for task in (task_g, task_h):
            for hit in starts_for(topology, task):
                if hit.get("gpuSlotId") == slot_a:
                    return hit
        return None

    started = wait_until(started_on_slot_a, 150, 0.3)
    result["reuse"] = {"g": starts_for(topology, task_g), "h": starts_for(topology, task_h),
                       "started": started, "lease": lease_row(slot_a)}
    checks.check("slotReusableAfterEvidence", bool(started),
                 task=(started or {}).get("taskId"))
    if started:
        finished = wait_status(str(started.get("taskId")), ("success", "failed"),
                               STUB_SECONDS + 150)
        result["reuseTaskFinal"] = {"taskId": started.get("taskId"), "state": finished}
        checks.check("reuseTaskSucceeded", bool(finished) and finished["status"] == "success",
                     status=(finished or {}).get("status"))

    finished_f = wait_status(task_f, ("success", "failed"), STUB_SECONDS + 200)
    result["taskFFinal"] = {"taskId": task_f, "state": finished_f,
                            "consumption": consumption_rows(task_f)}
    checks.check("healthyWorkerStillWorked", bool(finished_f)
                 and finished_f["status"] == "success",
                 status=(finished_f or {}).get("status"))

    result["taskEFinal"] = {"state": task_state(task_e),
                            "consumption": consumption_rows(task_e),
                            "starts": starts_for(topology, task_e),
                            "ends": ends_for(topology, task_e)}
    checks.check("unprovableRunStartedPythonOnce",
                 len(starts_for(topology, task_e)) == 1,
                 count=len(starts_for(topology, task_e)))

    # Nothing may be left running when the stack is torn down, otherwise the final states in the
    # archived evidence would depend on when the probe happened to stop.
    pending = [result["taskA"]["taskId"]]
    pending += list(result.get("quarantineWhileAlive", {}).get("tasks") or [])
    pending += [task_e, task_f, task_g, task_h]
    settled = {}
    for task in pending:
        state = wait_status(str(task), ("failed", "canceled", "success"), STUB_SECONDS + 200)
        settled[str(task)] = state
    result["finalStatuses"] = settled
    checks.check("allSubmittedTasksTerminal",
                 all(bool(state) for state in settled.values()),
                 statuses={key: (state or {}).get("status") for key, state in settled.items()})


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

    checks = Checks()
    result = {
        "passed": False,
        "topology": "m3-04 DualSlot same-node worker crash recovery",
        "schema": DB,
        "stateRoot": str(STATE_ROOT),
        "phase": PHASE,
        "workers": topology.get("workers"),
        "slots": {"w1": slot_a, "w2": slot_b},
        "stubSeconds": STUB_SECONDS,
        "killAfterSeconds": KILL_AFTER_SECONDS,
        "reuseBudgetSeconds": REUSE_BUDGET,
        "probeSeconds": PROBE_SECONDS,
    }
    task_a = None
    try:
        token = login(lb_port)
        validate_status, validate_body, _ = request(
            lb_port, "POST", "/api/dataset/%s/validate" % DATASET_ID, None,
            {"Authorization": token})
        if validate_status not in (200, 201):
            raise RuntimeError("dataset validation failed status=%s body=%s"
                               % (validate_status, validate_body[:400]))
        TIMELINE.mark("preconditions-ok", lb=lb_port, slotA=slot_a, slotB=slot_b)

        if PHASE in ("all", "same-node"):
            phase_a(token, topology, w1, w2, slot_a, slot_b, checks, result)
            task_a = (result.get("taskA") or {}).get("taskId")
        if PHASE in ("all", "unprovable"):
            phase_b(token, topology, w1, w2, slot_a, slot_b, checks, result)

        if task_a:
            state_a = wait_status(task_a, ("failed", "canceled", "success"), 240)
            result["crashedRunFinal"] = {"taskId": task_a, "state": state_a,
                                         "consumption": consumption_rows(task_a)}
            checks.check("crashedRunAttemptUnchanged",
                         bool(state_a) and state_a["attempt"] == "1",
                         attempt=(state_a or {}).get("attempt"))
            checks.check("crashedRunConvergedToFailure",
                         bool(state_a) and state_a["status"] == "failed",
                         status=(state_a or {}).get("status"))
        result["passed"] = checks.all()
    finally:
        result["checks"] = checks.items
        result["timeline"] = TIMELINE.items
        result["stopped"] = stop_stack()
        # The JVM buffers redirected stdout, so the Worker log only becomes readable once the
        # process is gone; it is archived here as supporting evidence, never as a live signal.
        try:
            result["worker1LogTail"] = log_lines(w1)[-25:]
        except Exception:  # noqa: BLE001
            result["worker1LogTail"] = []
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str),
                       encoding="utf-8")
        print("\npassed=%s checks=%s -> %s" % (result.get("passed"), checks.items, OUT))
    if not result.get("passed"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
