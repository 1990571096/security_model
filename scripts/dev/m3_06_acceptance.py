"""M3-06 drill: one Worker loses its MySQL link for ten minutes under bounded intake.

Topology: two JVMs on one host, virtual slots (``m3-slot-a`` / ``m3-slot-b``), stub
executor. Only W1 is pointed at a cuttable MySQL proxy (``scripts/dev/m3_mysql_proxy.py``);
the APIs and W2 keep a direct connection.

Phases:

  baseline   submit V0, wait until W1 runs it on slot A, take one sample
  outage     write ``sever``; for M3_OUTAGE_SECONDS sample every M3_SAMPLE_INTERVAL and
             submit one task every M3_SUBMIT_INTERVAL; the quota makes further submissions
             fail with a stable code once the cap is held by queued work
  recovery   write ``forward``; sample every 5 s until the state is explainable
             (M3_RECOVERY_BUDGET seconds, default 120)
  drain      wait until every accepted task is terminal
  after      submit new tasks and require at least one to run on slot A again

Environment:
  M3_STATE_ROOT / M3_DB / M3_DB_USER / M3_DB_PASSWORD / M3_MYSQL / M3_OUT
  M3_PROXY_CONTROL / M3_PROXY_STATE / M3_PROXY_EVENTS
  M3_OUTAGE_SECONDS (600) / M3_RECOVERY_BUDGET (120) / M3_SAMPLE_INTERVAL (30)
  M3_SUBMIT_INTERVAL (30) / M3_DATASET_ID (6) / M3_ALGORITHM_ID (14) / M3_KEEP_RUNNING
"""
import json
import os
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
DB = os.environ.get("M3_DB") or "security_model_r4_m3_20261209"
DB_USER = os.environ.get("M3_DB_USER") or "root"
DB_PASSWORD = os.environ.get("M3_DB_PASSWORD")
MYSQL = os.environ.get("M3_MYSQL") or r"C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe"
DATASET_ID = int(os.environ.get("M3_DATASET_ID") or "6")
ALGORITHM_ID = int(os.environ.get("M3_ALGORITHM_ID") or "14")
OUT = Path(os.environ.get("M3_OUT") or "tmp/m3-06-acceptance.json")
PROXY_CONTROL = Path(os.environ.get("M3_PROXY_CONTROL") or "")
PROXY_STATE = Path(os.environ.get("M3_PROXY_STATE") or "")
PROXY_EVENTS = Path(os.environ.get("M3_PROXY_EVENTS") or "")
OUTAGE_SECONDS = float(os.environ.get("M3_OUTAGE_SECONDS") or "600")
RECOVERY_BUDGET = float(os.environ.get("M3_RECOVERY_BUDGET") or "120")
SAMPLE_INTERVAL = float(os.environ.get("M3_SAMPLE_INTERVAL") or "30")
SUBMIT_INTERVAL = float(os.environ.get("M3_SUBMIT_INTERVAL") or "30")
DRAIN_TIMEOUT = float(os.environ.get("M3_DRAIN_TIMEOUT") or "1200")
STUB_SECONDS = float(os.environ.get("M3_STUB_SECONDS") or "60")
KEEP_RUNNING = (os.environ.get("M3_KEEP_RUNNING") or "").lower() == "true"
SCRIPTS = Path(os.environ.get("M3_SCRIPTS") or Path(__file__).resolve().parent)
STOP_SCRIPT = Path(os.environ.get("M3_STOP_SCRIPT")
                   or SCRIPTS / "Stop-SecurityModelMultiInstance.ps1")
PS_EXE = os.environ.get("M3_POWERSHELL") or "pwsh"
QUOTA_LIMIT = int(os.environ.get("M3_QUOTA_LIMIT") or "10")
QUOTA_USER_LIMIT = int(os.environ.get("M3_QUOTA_USER_LIMIT") or "10")
KNOWN_REJECT_CODES = {"TASK_QUOTA_BUSY", "TASK_QUOTA_LIMIT", "QUOTA_EXCEEDED",
                      "TASK_QUOTA_EXCEEDED"}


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
        self.detail = {}

    def check(self, name, ok, **detail):
        self.items[name] = bool(ok)
        self.detail[name] = detail
        print("[%8.2fs] check %s" % (time.time() - TIMELINE.started,
                                     json.dumps({"check": name, "ok": bool(ok), **detail},
                                                ensure_ascii=False, default=str)))
        return bool(ok)

    def all(self):
        return bool(self.items) and all(self.items.values())


def request(port, method, path, body=None, headers=None, timeout=15):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        "http://127.0.0.1:" + str(port) + path, data=data, method=method,
        headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.status, response.read().decode(), \
                response.headers.get("X-Security-Model-Instance")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(), error.headers.get("X-Security-Model-Instance")
    except Exception as error:  # noqa: BLE001
        return -1, repr(error), None


def login(port):
    status, body, _ = request(port, "POST", "/auth/login",
                              {"username": "admin", "password": "123456"})
    if status != 200:
        raise SystemExit("login failed status=%s body=%s" % (status, body[:300]))
    return json.loads(body)["token"]


def task_payload(name, notes):
    return {
        "taskName": name, "description": notes,
        "datasetId": DATASET_ID, "algorithmId": ALGORITHM_ID,
        "customParams": json.dumps({
            "r": 0.75, "seed": 123, "alpha1": 0.1, "alpha2": 0.5,
            "dataset": "cifar10", "lr_poison": 0.001, "batch_size": 128,
            "num_epochs": 5, "trigger_type": "SIG", "poisoned_mode": "all2one",
            "trigger_label": 0, "poisoned_portion": 0.1}),
    }


def mysql(sql):
    if not DB_PASSWORD:
        raise SystemExit("M3_DB_PASSWORD is required")
    env = dict(os.environ)
    env["MYSQL_PWD"] = DB_PASSWORD
    result = subprocess.run(
        [MYSQL, "-h", "127.0.0.1", "-u", DB_USER, "--batch", "--skip-column-names",
         "--default-character-set=utf8mb4", DB, "-e", sql],
        capture_output=True, env=env, timeout=60)
    stderr = (result.stderr or b"").decode("utf-8", "replace").strip()
    if result.returncode != 0:
        raise RuntimeError("mysql failed: %s" % stderr[:300])
    # The client writes rows in the connection charset; decode leniently so one
    # legacy byte in a stored message cannot abort the whole drill.
    text = (result.stdout or b"").decode("utf-8", "replace")
    return [line.split("\t") for line in text.splitlines() if line.strip()]


def scalar(sql, default=None):
    rows = mysql(sql)
    return rows[0][0] if rows else default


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
    path = Path(worker["stateRoot"]) / "worker.log"
    if not path.exists():
        return []
    raw = path.read_bytes()
    for encoding in ("utf-8", "gbk"):
        try:
            return raw.decode(encoding).splitlines()
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace").splitlines()


def wait_until(predicate, timeout, interval=0.25):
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


def starts_for(topology, task_id):
    hits = []
    for worker in topology.get("workers", []):
        for event in read_markers(worker):
            if str(event.get("taskId")) == task_id and event.get("event") == "start":
                hits.append({"workerId": worker["id"], **event})
    return hits


def all_starts(topology):
    hits = []
    for worker in topology.get("workers", []):
        for event in read_markers(worker):
            if event.get("event") == "start":
                hits.append({"workerId": worker["id"], **event})
    return hits


# ---------------------------------------------------------------- proxy control
def link_mode():
    if not PROXY_STATE or not PROXY_STATE.exists():
        return None
    return (read_json(PROXY_STATE) or {}).get("mode")


def set_link(word):
    if not PROXY_CONTROL:
        raise RuntimeError("M3_PROXY_CONTROL is required")
    PROXY_CONTROL.parent.mkdir(parents=True, exist_ok=True)
    PROXY_CONTROL.write_text(word, encoding="utf-8")
    return TIMELINE.mark("link-" + word, word=word)


def proxy_event_count(kind):
    if not PROXY_EVENTS or not PROXY_EVENTS.exists():
        return 0
    total = 0
    for line in PROXY_EVENTS.read_text(encoding="utf-8").splitlines():
        try:
            if json.loads(line).get("event") == kind:
                total += 1
        except Exception:  # noqa: BLE001
            pass
    return total


# ---------------------------------------------------------------- observations
def obs(port, token):
    status, body, _ = request(port, "GET", "/api/observability/dispatch", None,
                              {"Authorization": token})
    if status != 200:
        return {"httpStatus": status, "error": body[:200]}
    try:
        return json.loads(body)
    except Exception:  # noqa: BLE001
        return {"httpStatus": status, "error": "unparsable"}


def health(port, suffix="/actuator/health/readiness"):
    status, body, _ = request(port, "GET", suffix)
    try:
        parsed = json.loads(body)
        state = parsed.get("status")
    except Exception:  # noqa: BLE001
        state = body[:40]
    return {"httpStatus": status, "status": state}


def queue_depths(topology):
    ctl = (topology.get("rabbit") or {}).get("ctl")
    vhost = (topology.get("rabbit") or {}).get("vhost")
    if not ctl or not vhost:
        return {}
    env = dict(os.environ)
    env.setdefault("ERLANG_HOME", "C:\\Program Files\\Erlang OTP")
    result = subprocess.run(
        [ctl, "-n", (topology.get("rabbit") or {}).get("node", "r4test@localhost"),
         "-q", "list_queues", "-p", vhost, "name", "messages", "consumers"],
        capture_output=True, text=True, env=env, timeout=60,
        encoding="utf-8", errors="replace")
    queues = {}
    for line in (result.stdout or "").splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        name, messages, consumers = parts
        try:
            queues[name] = {"messages": int(messages), "consumers": int(consumers)}
        except ValueError:
            continue
    worker_queue = topology.get("queue") or ""
    retry_prefix = topology.get("retryQueuePrefix") or ""
    dlq = topology.get("deadLetterQueue") or ""
    relevant = {name: item for name, item in queues.items()
                if name == worker_queue or name == dlq
                or (retry_prefix and name.startswith(retry_prefix))}
    total = sum(item["messages"] for item in relevant.values())
    return {"queues": queues, "dispatchQueues": relevant, "dispatchBacklog": total}


def db_snapshot():
    return {
        "drillTasks": {row[0]: int(row[1]) for row in mysql(
            "SELECT status, COUNT(*) FROM sys_pre_defense WHERE task_name LIKE 'm3-06-%' "
            "GROUP BY status")},
        "runningAll": int(scalar("SELECT COUNT(*) FROM sys_pre_defense WHERE status='running'", 0)),
        "intents": {row[0]: int(row[1]) for row in mysql(
            "SELECT status, COUNT(*) FROM sys_task_dispatch_intent GROUP BY status")},
        "outbox": {row[0]: int(row[1]) for row in mysql(
            "SELECT status, COUNT(*) FROM sys_dispatch_outbox GROUP BY status")},
        "consumption": {row[0]: int(row[1]) for row in mysql(
            "SELECT status, COUNT(*) FROM sys_dispatch_consumption GROUP BY status")},
        "quota": {row[0]: int(row[1]) for row in mysql(
            "SELECT scope_key, reserved_count FROM sys_task_quota_capacity ORDER BY scope_key")},
        "leases": [{"slotId": r[0], "taskId": r[1], "runId": r[2], "attempt": r[3],
                    "fencingToken": int(r[4]), "leaseToken": r[5], "acquiredAt": r[6],
                    "expiresAt": r[7], "releasedAt": r[8], "blockedAt": r[9],
                    "blockedReason": r[10]}
                   for r in mysql(
                       "SELECT slot_id, IFNULL(task_id,''), IFNULL(run_id,''), "
                       "IFNULL(attempt,''), fencing_token, IFNULL(lease_token,''), "
                       "IFNULL(acquired_at,''), IFNULL(expires_at,''), IFNULL(released_at,''), "
                       "IFNULL(blocked_at,''), IFNULL(blocked_reason,'') "
                       "FROM sys_gpu_lease ORDER BY slot_id")],
    }


def db_backlog(item):
    intents = item["db"]["intents"]
    consumption = item["db"]["consumption"]
    outbox = item["db"]["outbox"]
    intents_open = sum(v for k, v in intents.items() if k in ("pending", "submitting"))
    consumption_open = sum(v for k, v in consumption.items() if k != "terminal")
    outbox_open = sum(v for k, v in outbox.items() if k not in ("published", "dead"))
    return {"intentsOpen": intents_open, "consumptionOpen": consumption_open,
            "outboxOpen": outbox_open,
            "total": intents_open + consumption_open + outbox_open}


def sample(phase, topology, token, extra=None):
    ports = {"w1": topology["workers"][0]["port"], "w2": topology["workers"][1]["port"]}
    item = {"at": now_iso(), "elapsedSeconds": round(time.time() - TIMELINE.started, 2),
            "phase": phase, "linkMode": link_mode(),
            "workers": {"w1": obs(ports["w1"], token), "w2": obs(ports["w2"], token)},
            "health": {"w1": health(ports["w1"]), "w2": health(ports["w2"])},
            "queues": queue_depths(topology), "db": db_snapshot()}
    item["dbBacklog"] = db_backlog(item)
    if extra:
        item.update(extra)
    print("[%8.2fs] sample %s link=%s q=%s quota=%s leasA=%s w1ready=%s w1owned=%s" % (
        time.time() - TIMELINE.started, phase, item["linkMode"],
        item["queues"].get("dispatchBacklog"),
        item["db"]["quota"],
        next((l["taskId"] or "idle" for l in item["db"]["leases"]
              if l["slotId"] == topology["workers"][0]["gpuSlotId"]), "?"),
        item["workers"]["w1"].get("dispatchReady"),
        item["workers"]["w1"].get("workerOwned")))
    return item


def submit(token, port, label, notes):
    status, body, instance = request(
        port, "POST", "/api/pre-defense", task_payload(label, notes),
        {"Authorization": token, "Idempotency-Key": "m3-06-create-%s-%s" % (label, int(time.time()))})
    payload = {}
    try:
        payload = json.loads(body)
    except Exception:  # noqa: BLE001
        pass
    record = {"label": label, "status": status, "code": payload.get("code"),
              "message": payload.get("message"), "apiInstance": instance,
              "createStatus": status, "createCode": payload.get("code"),
              "taskId": str(payload.get("taskId")) if payload.get("taskId") else None}
    if status != 201 or not record["taskId"]:
        return record, False
    status, body, instance = request(
        port, "POST", "/api/pre-defense/start/%s" % record["taskId"], None,
        {"Authorization": token,
         "Idempotency-Key": "m3-06-start-%s-%s" % (label, int(time.time()))})
    if status != 200:
        start_payload = {}
        try:
            start_payload = json.loads(body)
        except Exception:  # noqa: BLE001
            pass
        record["status"] = status
        record["code"] = start_payload.get("code")
        record["message"] = start_payload.get("message") or body[:200]
        record["startStatus"] = status
        record["startCode"] = start_payload.get("code")
        return record, False
    record["started"] = True
    record["startStatus"] = status
    return record, True


def task_row(task_id):
    rows = mysql(
        "SELECT status, IFNULL(current_run_id,''), IFNULL(current_attempt,''), "
        "IFNULL(progress,''), IFNULL(cleaning_result,''), IFNULL(end_time,'') "
        "FROM sys_pre_defense WHERE task_id = %s" % task_id)
    if not rows:
        return None
    row = rows[0]
    return {"status": row[0], "runId": row[1], "attempt": row[2], "progress": row[3],
            "cleaningResult": row[4], "endTime": row[5]}


def consumption_rows(task_id):
    rows = mysql(
        "SELECT message_id, status, IFNULL(outcome,''), IFNULL(error_code,'') "
        "FROM sys_dispatch_consumption WHERE task_id = %s ORDER BY message_id" % task_id)
    return [{"messageId": r[0], "status": r[1], "outcome": r[2], "errorCode": r[3]}
            for r in rows]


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
    except Exception:  # noqa: BLE001
        code = -1
    return {"stopped": code == 0, "code": code, "seconds": round(time.time() - started, 2)}


def main():
    topology = read_json(STATE_ROOT / "topology.json")
    if not topology:
        raise SystemExit("topology.json missing under %s" % STATE_ROOT)
    workers = {worker["id"]: worker for worker in topology.get("workers", [])}
    w1 = workers.get("worker-m3-w1")
    w2 = workers.get("worker-m3-w2")
    if not w1 or not w2:
        raise SystemExit("topology must contain worker-m3-w1 and worker-m3-w2")
    slot_a = w1["gpuSlotId"]
    slot_b = w2["gpuSlotId"]
    lb = topology["lb"]["port"]
    proxy_port = (read_json(PROXY_STATE) or {}).get("listen") if PROXY_STATE else None

    checks = Checks()
    result = {"passed": False, "schema": DB, "stateRoot": str(STATE_ROOT),
              "topology": "m3-06 ten-minute single-Worker DB outage",
              "outageSeconds": OUTAGE_SECONDS, "recoveryBudgetSeconds": RECOVERY_BUDGET,
              "sampleIntervalSeconds": SAMPLE_INTERVAL, "stubSeconds": STUB_SECONDS,
              "workers": topology.get("workers"), "slots": {"w1": slot_a, "w2": slot_b},
              "samples": [], "submissions": [], "proxy": {"listen": proxy_port}}
    accepted = []
    victim = None
    v0_row_after_recovery = None
    try:
        if not PROXY_CONTROL or not PROXY_STATE:
            raise RuntimeError("M3_PROXY_CONTROL / M3_PROXY_STATE are required")
        if str(w1.get("dbPort")) != (proxy_port.split(":")[-1] if proxy_port else ""):
            raise RuntimeError("W1 dbPort=%s but proxy listens %s: the cut would not be scoped "
                               "to W1" % (w1.get("dbPort"), proxy_port))
        if str(w2.get("dbPort")) != "3306":
            raise RuntimeError("W2 must keep the direct connection, dbPort=%s" % w2.get("dbPort"))
        if link_mode() != "forward":
            raise RuntimeError("proxy is not forwarding at start: mode=%s" % link_mode())
        checks.check("proxyScopedToW1", True, w1DbPort=w1.get("dbPort"),
                     w2DbPort=w2.get("dbPort"), proxy=proxy_port)

        token = login(lb)
        status, body, _ = request(lb, "POST", "/api/dataset/%s/validate" % DATASET_ID, None,
                                  {"Authorization": token})
        if status not in (200, 201):
            raise RuntimeError("dataset validation failed status=%s body=%s" % (status, body[:300]))

        baseline = sample("baseline", topology, token)
        result["samples"].append(baseline)
        checks.check("bothWorkersReadyAtStart",
                     baseline["workers"]["w1"].get("dispatchReady") is True
                     and baseline["workers"]["w2"].get("dispatchReady") is True)

        # ---- victim task on W1 -----------------------------------------
        stamp = str(int(time.time()))
        record, ok = submit(token, lb, "m3-06-victim-%s" % stamp,
                            "M3-06 victim task on W1 before the outage")
        result["submissions"].append({"phase": "baseline", **record})
        if not ok:
            raise RuntimeError("victim submission failed: %s" % record)
        victim = record["taskId"]
        started = wait_until(
            lambda: next((hit for hit in starts_for(topology, victim)), None), 45, 0.25)
        if not started or started.get("workerId") != w1["id"]:
            raise RuntimeError("victim did not start on W1: %s" % started)
        victim_pid = started.get("pid")
        result["victim"] = {"taskId": victim, "start": started}
        TIMELINE.mark("victim-running", pid=victim_pid, runId=started.get("runId"))
        checks.check("victimStartedOnW1", True, pid=victim_pid)

        lease_a = next((row for row in db_snapshot()["leases"] if row["slotId"] == slot_a), None)
        result["victim"]["leaseBeforeSever"] = lease_a
        checks.check("victimLeaseOnSlotA", bool(lease_a) and lease_a["taskId"] == victim,
                     lease=lease_a)

        # ---- sever ------------------------------------------------------
        time.sleep(3.0)
        checks.check("victimAliveBeforeSever", pid_alive(victim_pid), pid=victim_pid)
        set_link("sever")
        severed_at = time.time()
        result["severedAt"] = now_iso()
        TIMELINE.mark("link-severed")

        # ---- outage window ---------------------------------------------
        detected = {}

        def severed_detected():
            info = obs(w1["port"], token)
            # Either the control-plane read itself fails (its admin lookup needs MySQL, so it
            # answers 503 while the link is cut) or the gate/heartbeat already reports the loss.
            if info.get("httpStatus", 200) != 200 or info.get("dispatchReady") is False \
                    or info.get("workerOwned") is False:
                detected.update(info)
                return True
            return False

        got = wait_until(severed_detected, 30, 1.0)
        detect_seconds = round(time.time() - severed_at, 2)
        result["severDetectedSeconds"] = detect_seconds
        checks.check("severDetected", bool(got), seconds=detect_seconds,
                     httpStatus=detected.get("httpStatus"),
                     dispatchReady=detected.get("dispatchReady"),
                     workerOwned=detected.get("workerOwned"))

        next_submit = time.time() + 2
        next_sample = time.time() + SAMPLE_INTERVAL
        index = 0
        while time.time() - severed_at < OUTAGE_SECONDS:
            now = time.time()
            if now >= next_submit:
                index += 1
                record, ok = submit(token, lb, "m3-06-outage-%02d-%d" % (index, int(now)),
                                    "M3-06 outage submission %d" % index)
                entry = {"phase": "outage", "atSeconds": round(now - severed_at, 2), **record}
                result["submissions"].append(entry)
                TIMELINE.mark("submit", label=record["label"], status=record["status"],
                              code=record.get("code"))
                if ok:
                    accepted.append(record["taskId"])
                next_submit = now + SUBMIT_INTERVAL
            if now >= next_sample:
                result["samples"].append(sample("outage", topology, token))
                next_sample = now + SAMPLE_INTERVAL
            time.sleep(0.5)

        result["outageActualSeconds"] = round(time.time() - severed_at, 2)
        checks.check("outageWindowHeld", result["outageActualSeconds"] >= OUTAGE_SECONDS - 5,
                     seconds=result["outageActualSeconds"])

        # Cap pressure: keep the link cut and push submissions until the quota refuses one,
        # so the refusal path is exercised rather than merely assumed.
        for attempt_index in range(3):
            refused = any(item.get("status") not in (200, 201)
                          for item in result["submissions"] if item.get("phase") == "cap-pressure")
            if refused:
                break
            now = time.time()
            extra, extra_ok = submit(token, lb, "m3-06-cap-%02d-%d" % (attempt_index, int(now)),
                                     "M3-06 cap pressure after the quota cap was reached")
            result["submissions"].append({"phase": "cap-pressure",
                                          "atSeconds": round(now - severed_at, 2), **extra})
            TIMELINE.mark("cap-pressure", label=extra["label"], status=extra["status"],
                          code=extra.get("code"), message=(extra.get("message") or "")[:80])
            if extra_ok:
                accepted.append(extra["taskId"])
        result["samples"].append(sample("outage-end", topology, token))
        result["submissionsAtSeverEnd"] = len(result["submissions"])

        # ---- recovery ---------------------------------------------------
        set_link("forward")
        forwarded_at = time.time()
        result["forwardedAt"] = now_iso()
        recovered = {}

        def explainable():
            info = obs(w1["port"], token)
            if info.get("dispatchReady") is True and info.get("workerOwned") is True \
                    and info.get("workerConsumerStarted") is True:
                recovered.update(info)
                return True
            return False

        got = wait_until(explainable, RECOVERY_BUDGET, 1.0)
        recovery_seconds = round(time.time() - forwarded_at, 2)
        result["recoverySeconds"] = recovery_seconds
        checks.check("workerRecoveredWithinBudget", bool(got), seconds=recovery_seconds,
                     budget=RECOVERY_BUDGET)
        result["samples"].append(sample("recovery", topology, token))

        victim_fencing = int((result["victim"].get("leaseBeforeSever") or {}).get("fencingToken") or 0)

        def slot_a_row():
            return next((row for row in db_snapshot()["leases"] if row["slotId"] == slot_a), None)

        def slot_a_explainable():
            row = slot_a_row()
            if not row:
                return None
            if row["releasedAt"]:
                return {"reason": "released", **row}
            if row["blockedAt"]:
                return {"reason": "blocked", **row}
            if row["taskId"] and row["taskId"] != victim \
                    and row["fencingToken"] > victim_fencing:
                return {"reason": "superseded-by-higher-fencing", **row}
            return None

        lease_after = wait_until(slot_a_explainable, RECOVERY_BUDGET, 1.0)
        result["slotAAfterRecovery"] = lease_after
        checks.check("slotAExplainableAfterRecovery", bool(lease_after), lease=lease_after)
        result["victimFencing"] = victim_fencing
        result["forwardedAtEpoch"] = forwarded_at

        # ---- drain ------------------------------------------------------
        def all_terminal():
            rows = mysql(
                "SELECT COUNT(*) FROM sys_pre_defense WHERE task_id IN (%s) "
                "AND status IN ('pending','running')"
                % ",".join([victim] + accepted)) if accepted else \
                mysql("SELECT COUNT(*) FROM sys_pre_defense WHERE task_id = %s "
                      "AND status IN ('pending','running')" % victim)
            return int(rows[0][0]) == 0

        drained = wait_until(all_terminal, DRAIN_TIMEOUT, 2.0)
        result["drained"] = bool(drained)
        result["samples"].append(sample("drained", topology, token))
        TIMELINE.mark("drained", ok=bool(drained))

        # The quarantine may only end once the old executor is recorded as finished.
        def local_naive(value):
            if not value:
                return None
            try:
                parsed = datetime.fromisoformat(str(value))
            except ValueError:
                return None
            return parsed.astimezone().replace(tzinfo=None) if parsed.tzinfo else parsed

        exit_event = None
        for worker in topology.get("workers", []):
            for event in read_markers(worker):
                if str(event.get("taskId")) == str(victim) and event.get("event") == "end":
                    exit_event = event
        released_at = None
        release_candidates = [lease["releasedAt"] for item in result["samples"]
                              for lease in item["db"]["leases"]
                              if lease["slotId"] == slot_a and lease["releasedAt"]]
        if release_candidates:
            released_at = max(release_candidates, key=local_naive)
        reuse_candidates = [lease["acquiredAt"] for item in result["samples"]
                            for lease in item["db"]["leases"]
                            if lease["slotId"] == slot_a and lease["acquiredAt"]
                            and lease["fencingToken"] > int(
                                (result["victim"].get("leaseBeforeSever") or {}
                                 ).get("fencingToken") or 0)]
        reuse_at = min(reuse_candidates, key=local_naive) if reuse_candidates else None
        exit_at = local_naive((exit_event or {}).get("at"))
        reuse_dt = local_naive(reuse_at)
        release_dt = local_naive(released_at)
        anchor = reuse_dt or release_dt
        result["slotRelease"] = {"exitAt": (exit_event or {}).get("at"),
                                 "exitPid": (exit_event or {}).get("pid"),
                                 "reusedAt": reuse_at,
                                 "lastReleasedAt": released_at,
                                 "delaySeconds": round((anchor - exit_at).total_seconds(), 2)
                                 if exit_at and anchor else None}
        checks.check("slotReleasedOnlyAfterExitEvidence",
                     exit_at is not None and anchor is not None and anchor >= exit_at,
                     exitAt=result["slotRelease"]["exitAt"],
                     reusedAt=reuse_at,
                     delaySeconds=result["slotRelease"]["delaySeconds"])

        # ---- late writeback against the victim's old lease --------------
        if victim and result["victim"].get("leaseBeforeSever"):
            old = result["victim"]["leaseBeforeSever"]
            run = result["victim"]["start"].get("runId")
            attempt = result["victim"]["start"].get("attempt")
            old_token = old.get("leaseToken")
            result["victim"]["oldLeaseToken"] = old_token
            if not old_token:
                checks.check("lateWritebackRejected", False, reason="old lease token not captured")
                checks.check("victimNotOverwrittenAsSuccess", False,
                             reason="old lease token not captured")
                checks.check("lateReleaseRejected", False, reason="old lease token not captured")
            else:
                late = mysql(
                    "UPDATE sys_pre_defense SET status='success', progress=100, end_time=NOW(), "
                    "update_time=NOW() WHERE task_id=%s AND current_run_id='%s' "
                    "AND current_attempt=%s AND status='running' AND EXISTS ("
                    "SELECT 1 FROM sys_gpu_lease l WHERE l.slot_id='%s' AND l.lease_token='%s' "
                    "AND l.released_at IS NULL AND l.blocked_at IS NULL AND l.expires_at>=NOW()); "
                    "SELECT ROW_COUNT();" % (victim, run, attempt, slot_a, old_token))
                late_rows = late[-1][0] if late else "-"
                release = mysql(
                    "UPDATE sys_gpu_lease SET released_at=NOW() "
                    "WHERE slot_id='%s' AND lease_token='%s' AND released_at IS NULL "
                    "AND blocked_at IS NULL; SELECT ROW_COUNT();" % (slot_a, old_token))
                release_rows = release[-1][0] if release else "-"
                v0_row_after_recovery = task_row(victim)
                result["lateWriteback"] = {"rows": late_rows, "releaseRows": release_rows,
                                           "leaseToken": old_token,
                                           "state": v0_row_after_recovery}
                checks.check("lateWritebackRejected", late_rows == "0", rows=late_rows)
                checks.check("lateReleaseRejected", release_rows == "0", rows=release_rows)
                checks.check("victimNotOverwrittenAsSuccess",
                             bool(v0_row_after_recovery)
                             and v0_row_after_recovery["status"] != "success",
                             status=(v0_row_after_recovery or {}).get("status"))

        # ---- post-recovery slot A reuse --------------------------------
        post = []
        reuse = None
        for index in range(6):
            record, ok = submit(token, lb, "m3-06-after-%02d-%d" % (index, int(time.time())),
                                "M3-06 post-recovery submission %d" % index)
            post.append({"phase": "after", **record})
            result["submissions"].append(post[-1])
            if not ok:
                continue
            task_id = record["taskId"]
            hit = wait_until(lambda: next((item for item in starts_for(topology, task_id)
                                           if item["workerId"] == w1["id"]), None), 60, 0.5)
            if hit:
                reuse = {"taskId": task_id, "start": hit}
                accepted.append(task_id)
                break
            accepted.append(task_id)
        result["postRecovery"] = {"submissions": post, "reuse": reuse}
        lease_for_reuse = None
        if reuse:
            lease_for_reuse = next((row for row in db_snapshot()["leases"]
                                    if row["slotId"] == slot_a
                                    and str(row["taskId"]) == str(reuse["taskId"])), None)
        checks.check("slotAReusedAfterRecovery", bool(reuse),
                     taskId=(reuse or {}).get("taskId"),
                     fencing=(lease_for_reuse or {}).get("fencingToken"))
        if reuse:
            lease_reuse = next((row for row in db_snapshot()["leases"]
                                if row["slotId"] == slot_a), None)
            result["postRecovery"]["lease"] = lease_reuse
            checks.check("slotAReuseFencingIncreased",
                         bool(lease_reuse) and lease_reuse["fencingToken"] >= 2,
                         fencing=(lease_reuse or {}).get("fencingToken"))
            final = wait_until(lambda: (lambda row: row if row and row["status"] in
                                        ("success", "failed") else None)(task_row(reuse["taskId"])),
                               180, 1.0)
            result["postRecovery"]["final"] = final
            checks.check("slotAReuseSucceeded",
                         bool(final) and final["status"] == "success",
                         status=(final or {}).get("status"))

        # ---- final consistency ----------------------------------------
        def all_terminal_again():
            rows = mysql(
                "SELECT COUNT(*) FROM sys_pre_defense WHERE task_id IN (%s) "
                "AND status IN ('pending','running')"
                % ",".join(str(task_id) for task_id in [victim] + accepted))
            return int(rows[0][0]) == 0

        drained_again = wait_until(all_terminal_again, DRAIN_TIMEOUT, 2.0)
        result["drainedAfterPost"] = bool(drained_again)
        final_state = sample("final", topology, token)
        result["samples"].append(final_state)
        drill_tasks = [victim] + accepted
        starts = all_starts(topology)
        per_task = {}
        for hit in starts:
            per_task.setdefault(str(hit["taskId"]), []).append(hit)

        # Assertions over the whole outage window.
        outage_samples = [item for item in result["samples"] if item["phase"] in
                          ("outage", "outage-end")]
        slot_a_owners = set()
        for item in outage_samples:
            for lease in item["db"]["leases"]:
                if lease["slotId"] == slot_a and lease["taskId"]:
                    slot_a_owners.add(lease["taskId"])
        checks.check("slotANeverLeasedElsewhere",
                     slot_a_owners.issubset({victim}),
                     owners=sorted(slot_a_owners))

        blocked_owners = set()
        for item in outage_samples:
            for lease in item["db"]["leases"]:
                if lease["slotId"] == slot_a and lease["blockedAt"] and lease["taskId"]:
                    blocked_owners.add(lease["taskId"])
        checks.check("slotBlockedDuringOutage", blocked_owners == {victim},
                     blockedOwners=sorted(blocked_owners),
                     blockedAt=next((lease["blockedAt"] for item in outage_samples
                                     for lease in item["db"]["leases"]
                                     if lease["slotId"] == slot_a and lease["blockedAt"]), None))

        w2_starts = [hit for hit in starts if hit["workerId"] == w2["id"]]
        cutoff = result.get("forwardedAtEpoch") or time.time()
        w2_done = []
        for hit in w2_starts:
            row = task_row(str(hit["taskId"])) or {}
            try:
                started_epoch = datetime.fromisoformat(hit["at"]).timestamp() if hit.get("at") else None
            except ValueError:
                started_epoch = None
            if row.get("status") == "success" and (started_epoch is None or started_epoch <= cutoff):
                w2_done.append({"taskId": hit["taskId"], "startedAt": hit.get("at"),
                                "pid": hit.get("pid")})
        result["w2Completed"] = len(w2_done)
        result["w2CompletedDetail"] = w2_done[:12]
        checks.check("healthyWorkerProcessedDuringOutage", len(w2_done) >= 3,
                     completed=len(w2_done))

        quotas = [item["db"]["quota"] for item in result["samples"]]
        max_global = max([q.get("global", 0) for q in quotas] + [0])
        max_user = max([q.get("user:1", q.get("user", 0)) for q in quotas] + [0])
        max_any = max([max(q.values()) if q else 0 for q in quotas] + [0])
        result["quotaPeak"] = {"global": max_global, "user": max_user, "anyScope": max_any}
        checks.check("quotaNeverExceeded", max_any <= max(QUOTA_LIMIT, QUOTA_USER_LIMIT),
                     peak=max_any, limit=max(QUOTA_LIMIT, QUOTA_USER_LIMIT))

        rejects = [item for item in result["submissions"]
                   if item.get("status") not in (200, 201)
                   and item.get("phase") in ("outage", "cap-pressure")]
        reject_evidence = [{"label": item.get("label"), "status": item.get("status"),
                            "code": item.get("code"),
                            "createStatus": item.get("createStatus"),
                            "startStatus": item.get("startStatus"),
                            "message": (item.get("message") or "")[:120]} for item in rejects]
        result["rejections"] = reject_evidence
        checks.check("rejectionsExplainable",
                     all(item.get("status") < 500 for item in rejects)
                     and all(item.get("code") in KNOWN_REJECT_CODES for item in rejects),
                     rejected=len(rejects), evidence=reject_evidence)
        checks.check("backpressureObserved", len(rejects) >= 1, rejected=len(rejects))

        backlog_peaks = {
            "queue": max([(item["queues"] or {}).get("dispatchBacklog") or 0
                          for item in result["samples"]] + [0]),
            "db": max([(item.get("dbBacklog") or {}).get("total", 0)
                       for item in result["samples"]] + [0]),
            "outbox": max([sum((item["db"]["outbox"] or {}).values())
                           for item in result["samples"]] + [0]),
        }
        result["backlogPeak"] = backlog_peaks

        duplicates = {task: len(hits) for task, hits in per_task.items()
                      if str(task) in drill_tasks and len(hits) > 1}
        checks.check("noDuplicateExecution", not duplicates, duplicates=duplicates)

        attempts = {}
        for task_id in drill_tasks:
            row = task_row(task_id)
            if row:
                attempts[task_id] = row["attempt"]
        checks.check("attemptsStayedOne",
                     all(value in ("1", 1) for value in attempts.values()) and attempts,
                     attempts=attempts)

        ledgers = {task_id: len(consumption_rows(task_id)) for task_id in drill_tasks}
        checks.check("singleLedgerPerTask",
                     all(count <= 1 for count in ledgers.values()), ledgers=ledgers)

        states = {task_id: (task_row(task_id) or {}).get("status") for task_id in drill_tasks}
        result["finalStates"] = states
        checks.check("allTasksTerminal",
                     all(value in ("success", "failed", "canceled") for value in states.values()),
                     states=states)

        final_leases = final_state["db"]["leases"]
        checks.check("noUnreleasedLease",
                     all(bool(lease["releasedAt"]) or not lease["leaseToken"]
                         for lease in final_leases),
                     leases=final_leases)
        checks.check("quotaRecycled",
                     all(value == 0 for value in final_state["db"]["quota"].values()),
                     quota=final_state["db"]["quota"])

        def no_orphan_running():
            running = mysql("SELECT task_id FROM sys_pre_defense WHERE status='running'")
            if not running:
                return True
            ids = [row[0] for row in running]
            leases = {lease["taskId"] for lease in db_snapshot()["leases"]
                      if not lease["releasedAt"] and not lease["blockedAt"]}
            return all(task_id in leases for task_id in ids)

        checks.check("noUnknownRunning", no_orphan_running())

        victim_row = task_row(victim) or {}
        victim_starts = per_task.get(victim, [])
        victim_code = ""
        try:
            victim_code = json.loads(victim_row.get("cleaningResult") or "{}").get("error_code") or ""
        except Exception:  # noqa: BLE001
            victim_code = ""
        checks.check("victimConvergedUncertain",
                     victim_row.get("status") == "failed"
                     and victim_code == "DISPATCH_UNCERTAIN_RECOVERY"
                     and victim_row.get("attempt") in ("1", 1),
                     status=victim_row.get("status"), errorCode=victim_code,
                     attempt=victim_row.get("attempt"))
        checks.check("victimNoSecondExecution", len(victim_starts) == 1,
                     starts=len(victim_starts),
                     pid=(victim_starts[0].get("pid") if victim_starts else None))
    finally:
        if victim:
            result["victimFinal"] = {"state": task_row(victim),
                                     "consumption": consumption_rows(victim),
                                     "starts": starts_for(topology, victim)}
        result["stopped"] = stop_stack()
        try:
            w1_lines = log_lines(w1) if w1 else []
        except Exception:  # noqa: BLE001
            w1_lines = []
        try:
            w2_lines = log_lines(w2) if w2 else []
        except Exception:  # noqa: BLE001
            w2_lines = []
        result["w1Log"] = {
            "ownershipLost": [line for line in w1_lines if "归属租约已丢失" in line][:3],
            "ownershipClosed": [line for line in w1_lines if "保持消费关闭并等待数据库恢复" in line][:2],
            "ownershipRecovered": [line for line in w1_lines if "归属连接已恢复" in line][:3],
            "recoveryScan": [line for line in w1_lines if "启动调度恢复完成" in line][:3],
            "isolationCleared": [line for line in w1_lines if "GPU 槽位隔离解除" in line][:3],
            "dbError": [line for line in w1_lines if "WORKER_DB_ERROR" in line][:5],
            "leaseReleaseDeferred": [line for line in w1_lines
                                     if "release deferred until the database recovers" in line][:3],
            "dbErrorCount": sum(1 for line in w1_lines if "Connection is not available" in line),
            "tail": w1_lines[-15:],
        }
        result["w2Log"] = {
            "isolationHeld": [line for line in w2_lines
                              if "GPU 槽位仍隔离" in line and victim and str(victim) in line][:2],
            "isolationHeldCount": sum(1 for line in w2_lines
                                      if "GPU 槽位仍隔离" in line and victim
                                      and str(victim) in line),
            "tail": w2_lines[-10:],
        }

        def log_epoch(line):
            try:
                return time.mktime(datetime.strptime(
                    line[:23], "%Y-%m-%d %H:%M:%S.%f").timetuple()) \
                    + datetime.strptime(line[:23], "%Y-%m-%d %H:%M:%S.%f").microsecond / 1e6
            except ValueError:
                return None

        cleared = next((line for line in result["w1Log"]["isolationCleared"]
                        if victim and str(victim) in line and "outcome=EXITED" in line), None)
        cleared_epoch = log_epoch(cleared) if cleared else None
        forwarded_epoch = result.get("forwardedAtEpoch")
        result["isolation"] = {
            "clearedLine": cleared,
            "secondsAfterForward": round(cleared_epoch - forwarded_epoch, 2)
            if cleared_epoch and forwarded_epoch else None,
            "heldByHealthyWorker": bool(result["w2Log"]["isolationHeld"]),
        }
        result["backpressureObserved"] = bool(
            [item for item in result["submissions"]
             if item.get("status") not in (200, 201)])
        checks.check("holdObservedByHealthyWorker",
                     result["w2Log"]["isolationHeldCount"] >= 1 or bool(cleared),
                     heldLines=result["w2Log"]["isolationHeldCount"])
        checks.check("ownershipClosedDuringOutage",
                     bool(result["w1Log"]["ownershipLost"])
                     and bool(result["w1Log"]["ownershipClosed"]),
                     closedLines=len(result["w1Log"]["ownershipClosed"]))
        checks.check("recoveryScanConverged",
                     any("errors=0" in line for line in result["w1Log"]["recoveryScan"]),
                     scans=result["w1Log"]["recoveryScan"][:1])

        result["passed"] = checks.all()
        result["checks"] = checks.items
        result["checksDetail"] = checks.detail
        result["timeline"] = TIMELINE.items
        result["proxyEvents"] = {"sever": proxy_event_count("sever"),
                                 "forward": proxy_event_count("forward")}
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str),
                       encoding="utf-8")
        print("\npassed=%s -> %s" % (result.get("passed"), OUT))
    if not result.get("passed"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
