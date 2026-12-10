"""M3-01 dual-Worker / dual-slot acceptance probe.

Environment:
  M3_STATE_ROOT        started stack state root (required)
  M3_API_PORTS         API A/B ports, default 31081,31082
  M3_DB                MySQL schema
  M3_DB_USER           MySQL user, default root
  M3_DB_PASSWORD       MySQL password (required)
  M3_MYSQL             mysql.exe path
  M3_TOPOLOGY          DualSlot | SameSlot
  M3_OUT               evidence path
  M3_TIMEOUT           overall task timeout seconds, default 60
  M3_KEEP_RUNNING      true to leave the stack running for diagnosis
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

STATE_ROOT = Path(os.environ["M3_STATE_ROOT"])
PORTS = tuple((os.environ.get("M3_API_PORTS") or "31081,31082").split(","))
DB = os.environ.get("M3_DB") or "security_model_r4_m3_20261208"
DB_USER = os.environ.get("M3_DB_USER") or "root"
DB_PASSWORD = os.environ.get("M3_DB_PASSWORD")
MYSQL = os.environ.get("M3_MYSQL") or r"C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe"
DATASET_ID = int(os.environ.get("M3_DATASET_ID") or "6")
ALGORITHM_ID = int(os.environ.get("M3_ALGORITHM_ID") or "14")
TOPOLOGY = os.environ.get("M3_TOPOLOGY") or "DualSlot"
OUT = Path(os.environ.get("M3_OUT") or "tmp/m3-01-acceptance.json")
TIMEOUT = int(os.environ.get("M3_TIMEOUT") or "60")
MAX_TOTAL_SECONDS = int(os.environ.get("M3_MAX_TOTAL_SECONDS") or "60")
KEEP_RUNNING = (os.environ.get("M3_KEEP_RUNNING") or "").lower() == "true"
STOP_SCRIPT = Path(r"F:\Study\postgraduate\毕业论文\security_model\scripts\dev\Stop-SecurityModelMultiInstance.ps1")
PS_EXE = os.environ.get("M3_POWERSHELL") or shutil.which("pwsh") or "pwsh"


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def request(port, method, path, body=None, headers=None, timeout=10):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(
        "http://127.0.0.1:" + port + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.status, response.read().decode(), response.headers.get("X-Security-Model-Instance")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(), error.headers.get("X-Security-Model-Instance")
    except Exception as error:  # noqa: BLE001 - timeout is evidence
        return -1, repr(error), None


def login():
    status, body, _ = request(PORTS[0], "POST", "/auth/login", {"username": "admin", "password": "123456"})
    if status != 200:
        raise SystemExit("login failed status=%s body=%s" % (status, body))
    return json.loads(body)["token"]


def payload(name):
    return {
        "taskName": name,
        "description": "M3-01 dual-worker slot acceptance",
        "datasetId": DATASET_ID,
        "algorithmId": ALGORITHM_ID,
        "customParams": json.dumps({
            "r": 0.75, "seed": 123, "alpha1": 0.1, "alpha2": 0.5,
            "dataset": "cifar10", "lr_poison": 0.001, "batch_size": 128,
            "num_epochs": 5, "trigger_type": "SIG", "poisoned_mode": "all2one",
            "trigger_label": 0, "poisoned_portion": 0.1,
        }),
    }


def mysql(sql):
    if not DB_PASSWORD:
        raise SystemExit("M3_DB_PASSWORD is required")
    env = dict(os.environ)
    env["MYSQL_PWD"] = DB_PASSWORD
    result = subprocess.run(
        [MYSQL, "-h", "127.0.0.1", "-u", DB_USER, "--batch", "--skip-column-names", DB, "-e", sql],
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


def marker_events():
    topology = read_json(STATE_ROOT / "topology.json") or {}
    result = {}
    for worker in topology.get("workers", []):
        result[worker["id"]] = read_markers(worker)
    return result


def worker_log_text(topology):
    texts = []
    for worker in topology.get("workers", []):
        path = Path(worker["stateRoot"]) / "worker.log"
        if path.exists():
            texts.append(path.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(texts)


def wait_until(predicate, timeout, interval=0.2):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return None


def start_task(item):
    started = time.time()
    status, body, instance = request(
        item["startPort"], "POST", "/api/pre-defense/start/%s" % item["taskId"], None,
        {"Authorization": item["token"], "Idempotency-Key": "m3-01-start-%s" % item["taskId"]},
    )
    try:
        code = json.loads(body).get("code")
    except Exception:  # noqa: BLE001
        code = None
    return {**item, "startStatus": status, "startCode": code, "startInstance": instance,
            "startBody": body[:300], "latencyMs": round((time.time() - started) * 1000, 1)}


def stop_stack():
    if KEEP_RUNNING:
        return {"skipped": True, "at": utc_now()}
    started = time.time()
    command = [
        PS_EXE, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(STOP_SCRIPT),
        "-StateRoot", str(STATE_ROOT), "-Force", "-DbPassword", DB_PASSWORD or "",
    ]
    result = subprocess.run(command, capture_output=True, text=True, timeout=180)
    return {
        "at": utc_now(),
        "exitCode": result.returncode,
        "elapsedMs": round((time.time() - started) * 1000, 1),
        "stdout": result.stdout[-2000:],
        "stderr": result.stderr[-1000:],
    }


def rabbitctl_json(vhost, arguments):
    ctl = os.environ.get("M3_RABBIT_CTL")
    node = os.environ.get("M3_RABBIT_NODE")
    if not ctl or not node:
        return None
    env = dict(os.environ)
    env.setdefault("ERLANG_HOME", r"C:\Program Files\Erlang OTP")
    shell = os.environ.get("COMSPEC", "cmd.exe")
    command = [shell, "/c", ctl, "-q", "-n", node, "-p", vhost] + list(arguments)
    result = subprocess.run(command, capture_output=True, text=True, env=env, timeout=30)
    text = result.stdout
    start = text.find("[")
    if result.returncode != 0 or start < 0:
        raise RuntimeError("rabbitmqctl %s failed for vhost=%s: %s%s"
                           % (" ".join(arguments), vhost, result.stdout[-500:], result.stderr[-500:]))
    try:
        return json.loads(text[start:])
    except Exception as error:  # noqa: BLE001 - malformed broker output is evidence
        raise RuntimeError("rabbitmqctl returned invalid JSON for vhost=%s: %s"
                           % (vhost, text[-500:])) from error


def queue_counts(vhost):
    rows = rabbitctl_json(vhost, ["list_queues", "--formatter", "json", "name", "messages"])
    if rows is None:
        return None
    return {row["name"]: int(row["messages"]) for row in rows}


def queue_bindings(vhost):
    rows = rabbitctl_json(
        vhost,
        ["list_bindings", "--formatter", "json",
         "source_name", "destination_name", "routing_key"],
    )
    return rows or []


def m3_queue_names(topology):
    prefix = topology.get("retryQueuePrefix") or ""
    names = [topology.get("queue"), topology.get("deadLetterQueue")]
    names.extend([prefix + suffix for suffix in ("1s", "5s", "30s", "120s")])
    return [name for name in names if name]


def target_queue_snapshot(label, counts, names):
    if counts is None:
        raise RuntimeError("%s queue snapshot is unavailable" % label)
    missing = [name for name in names if name not in counts]
    if missing:
        raise RuntimeError("%s queue snapshot on target vhost is missing: %s"
                           % (label, ", ".join(missing)))
    return {name: counts[name] for name in names}


def run_m2_fallback(topology):
    """Start the M2 single-Worker launcher and prove one new task is isolated."""
    m2_state = Path(os.environ.get("M3_M2_STATE_ROOT")
                    or (STATE_ROOT.parent / ("m2-fallback-" + str(int(time.time())))))
    m2_port = os.environ.get("M3_M2_API_PORT") or "31080"
    rabbit = topology.get("rabbit") or {}
    rabbit_host = rabbit.get("host") or os.environ.get("M3_RABBIT_HOST") or "127.0.0.1"
    rabbit_port = int(rabbit.get("port") or os.environ.get("M3_RABBIT_PORT") or 5673)
    vhost = os.environ.get("M3_VHOST") or rabbit.get("vhost") or "/"
    target_names = m3_queue_names(topology)
    if len(target_names) != 6:
        raise RuntimeError("M3 topology must expose six target queues, got: %s" % target_names)
    marker = m2_state / "fallback-events.jsonl"
    m2_state.mkdir(parents=True, exist_ok=True)
    start_script = Path(__file__).with_name("Start-SecurityModelMultiInstance.ps1")
    stop_script = Path(__file__).with_name("Stop-SecurityModelMultiInstance.ps1")
    stub = Path(__file__).with_name("m3_01_stub.py")
    python = os.environ.get("M3_PYTHON") or sys.executable
    before_all = queue_counts(vhost)
    before = target_queue_snapshot("before", before_all, target_names)
    bindings_before = queue_bindings(vhost)
    result = {
        "stateRoot": str(m2_state),
        "rabbitTarget": {"host": rabbit_host, "port": rabbit_port, "vhost": vhost},
        "targetQueueNames": target_names,
        "queueCountBefore": before_all,
        "targetQueueCountBefore": before,
        "queueBindingsBefore": bindings_before,
        "task": None,
        "events": [],
        "stopped": None,
    }
    env = dict(os.environ)
    env.update({
        "SECURITY_MODEL_EXECUTOR_PYTHON_SCRIPT": str(stub),
        "M3_STUB_MARKER": str(marker),
        "M3_STUB_WORKER_ID": "worker-m2",
        "M3_STUB_SECONDS": "3",
        "R4_PYTHON_MODE": "sleep",
        "R4_PYTHON_SLEEP_SECONDS": "3",
    })
    try:
        command = [
            PS_EXE, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(start_script),
            "-SchemaName", DB, "-StateRoot", str(m2_state), "-RabbitVhost", vhost,
            "-RabbitHost", rabbit_host, "-RabbitPort", str(rabbit_port),
            "-DbPassword", DB_PASSWORD or "", "-PythonExecutable", python,
        ]
        jwt = os.environ.get("M3_JWT_SECRET") or os.environ.get("SECURITY_MODEL_JWT_SECRET")
        if jwt:
            command.extend(["-JwtSecret", jwt])
        for key, param in (("M3_RABBIT_NODE", "-RabbitNode"), ("M3_RABBIT_CTL", "-RabbitCtl")):
            if os.environ.get(key):
                command.extend([param, os.environ[key]])
        started = None
        start_log = m2_state / "start.log"
        with start_log.open("w", encoding="utf-8") as handle:
            started = subprocess.run(
                command, stdout=handle, stderr=subprocess.STDOUT, env=env, timeout=300
            )
        start_text = start_log.read_text(encoding="utf-8", errors="replace")
        result["start"] = {
            "exitCode": started.returncode,
            "stdout": start_text[-2000:],
            "stderr": "",
        }
        if started.returncode != 0:
            raise RuntimeError("M2 fallback start failed")

        m2_topology = read_json(m2_state / "topology.json") or {}
        m2_rabbit = m2_topology.get("rabbit") or {}
        actual_target = {
            "host": m2_rabbit.get("host"),
            "port": int(m2_rabbit["port"]) if m2_rabbit.get("port") else None,
            "vhost": m2_rabbit.get("vhost"),
        }
        expected_target = {"host": rabbit_host, "port": rabbit_port, "vhost": vhost}
        result["m2ConnectionTarget"] = actual_target
        if actual_target != expected_target:
            raise RuntimeError("M2 fallback connected to %s, expected %s"
                               % (actual_target, expected_target))

        token = None
        deadline = time.time() + 90
        while time.time() < deadline:
            status, body, _ = request(m2_port, "POST", "/auth/login",
                                      {"username": "admin", "password": "123456"})
            if status == 200:
                token = json.loads(body)["token"]
                break
            time.sleep(0.5)
        if not token:
            raise RuntimeError("M2 fallback login did not become ready")

        stamp = str(int(time.time()))
        status, body, instance = request(
            m2_port, "POST", "/api/pre-defense", payload("M3-01 fallback " + stamp),
            {"Authorization": token, "Idempotency-Key": "m3-01-fallback-create-" + stamp},
        )
        task_id = None
        try:
            task_id = str(json.loads(body).get("taskId"))
        except Exception:  # noqa: BLE001
            pass
        if status != 201 or not task_id:
            raise RuntimeError("M2 fallback create failed status=%s body=%s" % (status, body))
        status, body, instance = request(
            m2_port, "POST", "/api/pre-defense/start/%s" % task_id, None,
            {"Authorization": token, "Idempotency-Key": "m3-01-fallback-start-" + stamp},
        )
        result["task"] = {"taskId": task_id, "createStatus": 201,
                          "startStatus": status, "startInstance": instance,
                          "startBody": body[:300]}
        if status != 200:
            raise RuntimeError("M2 fallback start failed status=%s body=%s" % (status, body))

        def terminal():
            rows = mysql("SELECT status FROM sys_pre_defense WHERE task_id = %s" % task_id)
            return rows[0][0] if rows else None

        def terminal_status():
            status = terminal()
            return status if status in ("success", "failed", "canceled") else None

        task_status = wait_until(terminal_status, 30, 0.3)
        if task_status != "success":
            raise RuntimeError("M2 fallback task did not succeed: %s" % terminal())
        result["task"]["status"] = terminal()
        result["task"]["marker"] = str(marker)
        result["events"] = read_markers({"eventLog": str(marker)})
        starts = [e for e in result["events"] if e.get("event") == "start"]
        ends = [e for e in result["events"] if e.get("event") == "end"]
        result["task"]["startCount"] = len(starts)
        result["task"]["endCount"] = len(ends)
        result["task"]["identityMatched"] = (
            len(starts) == 1 and len(ends) == 1
            and (starts[0].get("taskId"), starts[0].get("runId"),
                 str(starts[0].get("attempt")), starts[0].get("pid"))
            == (ends[0].get("taskId"), ends[0].get("runId"),
                str(ends[0].get("attempt")), ends[0].get("pid"))
        )
    finally:
        if m2_state.exists():
            stopped = subprocess.run([
                PS_EXE, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(stop_script),
                "-StateRoot", str(m2_state), "-Force", "-DbPassword", DB_PASSWORD or "",
            ], capture_output=True, text=True, timeout=180)
            result["stopped"] = {
                "exitCode": stopped.returncode,
                "stdout": stopped.stdout[-2000:],
                "stderr": stopped.stderr[-1000:],
            }
    after_all = queue_counts(vhost)
    after = target_queue_snapshot("after", after_all, target_names)
    result["queueCountAfter"] = after_all
    result["targetQueueCountAfter"] = after
    result["m3QueueDelta"] = {
        name: after[name] - before[name]
        for name in target_names
    }
    result["queueBindingsAfter"] = queue_bindings(vhost)
    result["onlyM2Queue"] = bool(
        before_all is not None and after_all is not None
        and all(delta == 0 for delta in result["m3QueueDelta"].values())
    )
    result["passed"] = bool(
        result.get("task")
        and result["task"].get("status") == "success"
        and result["task"].get("startCount") == 1
        and result["task"].get("endCount") == 1
        and result["task"].get("identityMatched")
        and result["onlyM2Queue"]
        and result.get("stopped", {}).get("exitCode") == 0
    )
    return result


def main():
    if not (STATE_ROOT / "topology.json").exists():
        raise SystemExit("topology.json missing under %s" % STATE_ROOT)
    topology = read_json(STATE_ROOT / "topology.json")
    token = login()
    validate_status, validate_body, _ = request(
        PORTS[0], "POST", "/api/dataset/%s/validate" % DATASET_ID, None,
        {"Authorization": token},
    )
    if validate_status not in (200, 201):
        raise SystemExit("dataset validation failed status=%s body=%s"
                         % (validate_status, validate_body[:500]))
    stamp = str(int(time.time()))
    created = []
    for index in range(6):
        port = PORTS[index % len(PORTS)]
        status, body, instance = request(
            port, "POST", "/api/pre-defense", payload("M3-01 %s %s %02d" % (TOPOLOGY, stamp, index)),
            {"Authorization": token, "Idempotency-Key": "m3-01-create-%s-%02d" % (stamp, index)},
        )
        task_id = None
        try:
            task_id = str(json.loads(body).get("taskId"))
        except Exception:  # noqa: BLE001
            pass
        created.append({"taskId": task_id, "createStatus": status, "createPort": port,
                        "createInstance": instance, "startPort": port, "token": token})
    if any(item["createStatus"] != 201 or not item["taskId"] for item in created):
        result = {"passed": False, "stage": "create", "created": created, "stopped": stop_stack()}
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1

    occupancy = {"samples": [], "peakBySlot": {}, "peakTotal": 0, "monotonic": True}
    stop_poll = threading.Event()

    def poll_slots():
        last = time.monotonic()
        while not stop_poll.is_set():
            now = time.monotonic()
            if now - last < 0.2:
                time.sleep(0.02)
                continue
            last = now
            try:
                rows = mysql(
                    "SELECT slot_id, COUNT(*) FROM sys_gpu_lease "
                    "WHERE lease_token IS NOT NULL AND released_at IS NULL AND expires_at >= NOW(3) "
                    "GROUP BY slot_id"
                )
                active = {row[0]: int(row[1]) for row in rows}
                total = sum(active.values())
                for slot, count in active.items():
                    occupancy["peakBySlot"][slot] = max(occupancy["peakBySlot"].get(slot, 0), count)
                occupancy["peakTotal"] = max(occupancy["peakTotal"], total)
                occupancy["samples"].append({"at": utc_now(), "active": active, "total": total})
            except Exception as error:  # noqa: BLE001
                occupancy["samples"].append({"at": utc_now(), "error": str(error)})
            time.sleep(0.1)

    poller = threading.Thread(target=poll_slots, daemon=True)
    poller.start()
    markers_before = marker_events()
    starts = []
    first_submit = time.time()
    try:
        # Start two tasks first so both Workers have a chance to hold their own slot.
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = list(pool.map(start_task, created[:2]))
        starts.extend(first)
        if any(item["startStatus"] != 200 for item in first):
            raise RuntimeError("first two starts were not accepted")
        both_started = wait_until(
            lambda: len([e for events in marker_events().values() for e in events
                         if e.get("event") == "start"]) >= 2,
            15,
        )
        if not both_started:
            raise RuntimeError("first two tasks did not both start within 15s")

        with ThreadPoolExecutor(max_workers=4) as pool:
            rest = list(pool.map(start_task, created[2:]))
        starts.extend(rest)
        if any(item["startStatus"] != 200 for item in rest):
            raise RuntimeError("remaining starts were not accepted")

        task_ids = [item["taskId"] for item in starts]
        def all_terminal():
            rows = mysql(
                "SELECT task_id, status FROM sys_pre_defense WHERE task_id IN (%s)"
                % ",".join(task_ids)
            )
            statuses = {row[0]: row[1] for row in rows}
            return statuses if len(statuses) == len(task_ids) and all(
                value in ("success", "failed", "canceled") for value in statuses.values()
            ) else None
        statuses = wait_until(all_terminal, TIMEOUT, 0.5)
        if not statuses:
            raise RuntimeError("tasks did not reach terminal state within %ss" % TIMEOUT)
        first_submit_to_terminal = round(time.time() - first_submit, 3)
        if first_submit_to_terminal > MAX_TOTAL_SECONDS:
            raise RuntimeError("first submit to all terminal exceeded %ss: %ss"
                               % (MAX_TOTAL_SECONDS, first_submit_to_terminal))

        def all_markers():
            events = marker_events()
            by_task = {}
            for worker_id, worker_events in events.items():
                for event in worker_events:
                    by_task.setdefault(str(event.get("taskId")), []).append((worker_id, event))
            complete = all(
                any(e["event"] == "start" for _, e in by_task.get(task_id, []))
                and any(e["event"] == "end" for _, e in by_task.get(task_id, []))
                for task_id in task_ids
            )
            return by_task if complete else None
        by_task = wait_until(all_markers, 10, 0.3)
        if not by_task:
            raise RuntimeError("task markers did not all contain start/end")
    finally:
        stop_poll.set()
        poller.join(timeout=5)
        stopped = stop_stack()

    events = marker_events()
    per_task = []
    interval_by_slot = {}
    for task_id in [item["taskId"] for item in starts]:
        entries = []
        for worker_id, worker_events in events.items():
            for event in worker_events:
                if str(event.get("taskId")) == task_id:
                    entries.append({"workerId": worker_id, **event})
        starts_events = [e for e in entries if e["event"] == "start"]
        ends = [e for e in entries if e["event"] == "end"]
        launch_count = len(starts_events)
        end_count = len(ends)
        start_at = starts_events[0]["at"] if starts_events else None
        end_at = ends[0]["at"] if ends else None
        slot = starts_events[0].get("gpuSlotId") if starts_events else None
        worker = starts_events[0].get("workerId") if starts_events else None

        def identity(event):
            return (event.get("workerId"), event.get("runId"), str(event.get("attempt")),
                    event.get("pid"), event.get("gpuSlotId"))

        identity_matched = (
            launch_count == 1 and end_count == 1
            and identity(starts_events[0]) == identity(ends[0])
        )
        per_task.append({
            "taskId": task_id, "status": statuses.get(task_id), "workerId": worker,
            "gpuSlotId": slot, "launchCount": launch_count, "endCount": end_count,
            "identityMatched": identity_matched,
            "startedAt": start_at, "finishedAt": end_at,
        })
        if start_at and end_at and slot:
            interval_by_slot.setdefault(slot, []).append((start_at, end_at, task_id))

    max_overlap = {}
    all_intervals = []
    for slot, intervals in interval_by_slot.items():
        all_intervals.extend((start_at, end_at) for start_at, end_at, _ in intervals)
        points = []
        for start_at, end_at, _ in intervals:
            points.append((start_at, 1))
            points.append((end_at, -1))
        points.sort()
        current = peak = 0
        for _, delta in points:
            current += delta
            peak = max(peak, current)
        max_overlap[slot] = peak

    def peak_of(intervals):
        points = []
        for start_at, end_at in intervals:
            points.append((start_at, 1))
            points.append((end_at, -1))
        points.sort()
        current = peak = 0
        for _, delta in points:
            current += delta
            peak = max(peak, current)
        return peak

    max_overlap_all = peak_of(all_intervals)

    worker_activity = {}
    for worker_id, worker_events in events.items():
        worker_activity[worker_id] = {
            "started": len([e for e in worker_events if e.get("event") == "start"]),
            "ended": len([e for e in worker_events if e.get("event") == "end"]),
            "taskIds": sorted({str(e.get("taskId")) for e in worker_events if e.get("taskId")}),
        }

    all_success = all(item["status"] == "success" for item in per_task)
    exactly_once = all(item["launchCount"] == 1 and item["endCount"] == 1
                       and item["identityMatched"] for item in per_task)
    both_workers = all(activity["started"] > 0 for activity in worker_activity.values())
    active_slots = sorted(occupancy["peakBySlot"])
    expected_slots = 2 if TOPOLOGY == "DualSlot" else 1
    expected_peak = 2 if TOPOLOGY == "DualSlot" else 1
    every_slot_peak_one = (
        len(active_slots) == expected_slots
        and occupancy["peakTotal"] == expected_peak
        and all(count == 1 for count in occupancy["peakBySlot"].values())
    )
    slot_peak_ok = every_slot_peak_one
    dual_overlap = max_overlap_all >= 2 if TOPOLOGY == "DualSlot" else False
    same_slot_exclusive = max_overlap_all <= 1 if TOPOLOGY == "SameSlot" else True

    log_text = worker_log_text(topology)
    no_route_count = log_text.count("NO_ROUTE") + log_text.count("RABBIT_UNROUTABLE")
    gpu_busy_count = log_text.count("GPU_BUSY")
    retry_1s_lines = [line for line in log_text.splitlines()
                      if "RabbitMQ 发布已确认" in line
                      and re.search(r"routingKey=.*\.1s(?:\s|$)", line)]
    retry_exhausted_count = log_text.count("DISPATCH_RETRY_EXHAUSTED")
    retry_ok = no_route_count == 0 and retry_exhausted_count == 0
    if TOPOLOGY == "SameSlot":
        retry_ok = retry_ok and gpu_busy_count > 0 and len(retry_1s_lines) > 0
    retry_evidence = {
        "noRouteCount": no_route_count,
        "gpuBusyCount": gpu_busy_count,
        "retry1sPublishCount": len(retry_1s_lines),
        "retryExhaustedCount": retry_exhausted_count,
        "retry1sSamples": retry_1s_lines[:3],
    }

    no_blocked = mysql("SELECT COUNT(*) FROM sys_gpu_lease WHERE blocked_at IS NOT NULL")[0][0] == "0"
    passed = bool(all_success and exactly_once and both_workers and slot_peak_ok
                  and no_blocked and retry_ok and same_slot_exclusive
                  and (dual_overlap if TOPOLOGY == "DualSlot" else True))

    result = {
        "passed": passed,
        "topology": TOPOLOGY,
        "schema": DB,
        "stateRoot": str(STATE_ROOT),
        "queue": topology.get("queue"),
        "workerProcesses": topology.get("workers"),
        "stubDurationSeconds": 3,
        "taskTimeoutSeconds": TIMEOUT,
        "starts": starts,
        "perTask": per_task,
        "workerActivity": worker_activity,
        "slotOccupancy": {
            "peakBySlot": occupancy["peakBySlot"],
            "peakTotal": occupancy["peakTotal"],
            "sampleCount": len(occupancy["samples"]),
            "samples": occupancy["samples"],
        },
        "maxOverlapBySlotFromStub": max_overlap,
        "maxOverlapAllFromStub": max_overlap_all,
        "bothWorkersExecuted": both_workers,
        "everyTaskExactlyOnce": exactly_once,
        "everyTaskExactlyOneMatchedPair": exactly_once,
        "everySlotPeakOne": every_slot_peak_one,
        "firstSubmitToTerminalSeconds": first_submit_to_terminal,
        "maxTotalSeconds": MAX_TOTAL_SECONDS,
        "allTasksSuccess": all_success,
        "slotPeakAssertion": slot_peak_ok,
        "dualOverlapAssertion": dual_overlap if TOPOLOGY == "DualSlot" else None,
        "sameSlotExclusiveAssertion": same_slot_exclusive if TOPOLOGY == "SameSlot" else None,
        "retryEvidence": retry_evidence,
        "retryAssertion": retry_ok,
        "noBlockedLease": no_blocked,
        "stopped": stopped,
        "finishedAt": utc_now(),
    }
    if (os.environ.get("M3_RUN_FALLBACK") or "").lower() == "true":
        try:
            result["fallback"] = run_m2_fallback(topology)
        except Exception as error:  # noqa: BLE001 - failure is acceptance evidence
            result["fallback"] = {"passed": False, "error": repr(error)}
        result["passed"] = bool(result["passed"] and result["fallback"].get("passed"))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in result.items() if key != "slotOccupancy"},
                     ensure_ascii=False, indent=2))
    print("slot occupancy peak=%s bySlot=%s samples=%s"
          % (occupancy["peakTotal"], occupancy["peakBySlot"], len(occupancy["samples"])))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
