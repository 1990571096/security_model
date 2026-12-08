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


def main():
    if not (STATE_ROOT / "topology.json").exists():
        raise SystemExit("topology.json missing under %s" % STATE_ROOT)
    topology = read_json(STATE_ROOT / "topology.json")
    token = login()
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
        start_at = starts_events[0]["at"] if starts_events else None
        end_at = ends[0]["at"] if ends else None
        slot = starts_events[0].get("gpuSlotId") if starts_events else None
        worker = starts_events[0].get("workerId") if starts_events else None
        per_task.append({
            "taskId": task_id, "status": statuses.get(task_id), "workerId": worker,
            "gpuSlotId": slot, "launchCount": launch_count,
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
    exactly_once = all(item["launchCount"] == 1 for item in per_task)
    both_workers = all(activity["started"] > 0 for activity in worker_activity.values())
    active_slots = sorted(occupancy["peakBySlot"])
    if TOPOLOGY == "SameSlot":
        slot_peak_ok = occupancy["peakTotal"] <= 1 and max_overlap_all <= 1
        dual_overlap = False
    else:
        slot_peak_ok = occupancy["peakTotal"] == 2 and len(active_slots) == 2
        dual_overlap = max_overlap_all >= 2
    no_blocked = mysql("SELECT COUNT(*) FROM sys_gpu_lease WHERE blocked_at IS NOT NULL")[0][0] == "0"
    passed = bool(all_success and exactly_once and both_workers and slot_peak_ok
                  and no_blocked and (dual_overlap if TOPOLOGY == "DualSlot" else True))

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
        "allTasksSuccess": all_success,
        "slotPeakAssertion": slot_peak_ok,
        "dualOverlapAssertion": dual_overlap if TOPOLOGY == "DualSlot" else None,
        "noBlockedLease": no_blocked,
        "stopped": stopped,
        "finishedAt": utc_now(),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in result.items() if key != "slotOccupancy"},
                     ensure_ascii=False, indent=2))
    print("slot occupancy peak=%s bySlot=%s samples=%s"
          % (occupancy["peakTotal"], occupancy["peakBySlot"], len(occupancy["samples"])))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
