"""M3-02 cross-Worker redelivery acceptance probe.

Two independent Worker JVMs (DualSlot) run a 75 s stub. The claim TTL is 15 s.
After the claim expires we inject, straight to the M3 exchange:
  * the original message (same business messageId, M0);
  * a same-round replay with a fresh messageId (M1).

The remote Worker must NOT start Python again, must NOT settle the task/ledger
prematurely, and must NOT start an implicit retry round. It defers both events
(IN_PROGRESS for M0, DISPATCH_EXECUTION_ALIVE_REMOTE for M1) until the trusted
result from the owner Worker lands, then the ledger converges to success.

Environment:
  M3_STATE_ROOT        started stack state root (required)
  M3_DB                MySQL schema
  M3_DB_USER           MySQL user, default root
  M3_DB_PASSWORD       MySQL password (required)
  M3_MYSQL             mysql.exe path
  M3_OUT               evidence path
  M3_STUB_SECONDS      expected stub duration (75)
  M3_CLAIM_SECONDS     consumption claim TTL (15)
  M3_RABBIT_USER       RabbitMQ user for the injector
  M3_RABBIT_PASSWORD   RabbitMQ password for the injector
  M3_JAVAC / M3_JAVA   compilers, default from JAVA_HOME
  M3_AMQP_JAR          amqp-client jar for the injector
  M3_SLF4J_API_JAR     slf4j-api jar for the injector
  M3_DATASET_ID        dataset id, default 6
  M3_ALGORITHM_ID      algorithm id, default 14
  M3_TASK_TIMEOUT      seconds to wait for task success, default 150
  M3_SETTLE_TIMEOUT    seconds to wait for both ledgers to converge, default 240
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
import uuid
from datetime import datetime, timezone
from pathlib import Path

STATE_ROOT = Path(os.environ["M3_STATE_ROOT"])
DB = os.environ.get("M3_DB") or "security_model_r4_m3_20261208"
DB_USER = os.environ.get("M3_DB_USER") or "root"
DB_PASSWORD = os.environ.get("M3_DB_PASSWORD")
MYSQL = os.environ.get("M3_MYSQL") or r"C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe"
DATASET_ID = int(os.environ.get("M3_DATASET_ID") or "6")
ALGORITHM_ID = int(os.environ.get("M3_ALGORITHM_ID") or "14")
OUT = Path(os.environ.get("M3_OUT") or "tmp/m3-02-acceptance.json")
STUB_SECONDS = float(os.environ.get("M3_STUB_SECONDS") or "75")
CLAIM_SECONDS = float(os.environ.get("M3_CLAIM_SECONDS") or "15")
TASK_TIMEOUT = int(os.environ.get("M3_TASK_TIMEOUT") or "150")
SETTLE_TIMEOUT = int(os.environ.get("M3_SETTLE_TIMEOUT") or "240")
RABBIT_USER = os.environ.get("M3_RABBIT_USER") or "guest"
RABBIT_PASSWORD = os.environ.get("M3_RABBIT_PASSWORD") or "guest"
AMQP_JAR = os.environ.get("M3_AMQP_JAR")
SLF4J_JAR = os.environ.get("M3_SLF4J_API_JAR")
JAVA_HOME = os.environ.get("JAVA_HOME")
JAVAC = os.environ.get("M3_JAVAC") or (os.path.join(JAVA_HOME, "bin", "javac.exe") if JAVA_HOME else "javac")
JAVA = os.environ.get("M3_JAVA") or (os.path.join(JAVA_HOME, "bin", "java.exe") if JAVA_HOME else "java")
KEEP_RUNNING = (os.environ.get("M3_KEEP_RUNNING") or "").lower() == "true"
STOP_SCRIPT = Path(os.environ.get("M3_STOP_SCRIPT")
                   or r"F:\Study\postgraduate\毕业论文\security_model\scripts\dev\Stop-SecurityModelMultiInstance.ps1")
PS_EXE = os.environ.get("M3_POWERSHELL") or shutil.which("pwsh") or "pwsh"
REPO_ROOT = Path(__file__).resolve().parents[1]
INJECTOR_SRC = Path(__file__).with_name("M3RedeliveryInjector.java")


def utc_now():
    return datetime.now(timezone.utc).isoformat()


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


def payload(name):
    return {
        "taskName": name,
        "description": "M3-02 cross-worker redelivery acceptance",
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


def worker_log_lines(worker, patterns):
    log_path = Path(worker["stateRoot"]) / "worker.log"
    if not log_path.exists():
        return []
    matched = []
    for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if any(pattern in line for pattern in patterns):
            matched.append(line.strip())
    return matched


def wait_until(predicate, timeout, interval=0.2):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return None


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


def consumption_rows(task_id):
    return mysql(
        "SELECT message_id, status, outcome, claim_owner, claim_until, error_code "
        "FROM sys_dispatch_consumption WHERE task_id = %s ORDER BY message_id" % task_id
    )


def task_state(task_id):
    rows = mysql(
        "SELECT status, current_run_id, current_attempt FROM sys_pre_defense WHERE task_id = %s"
        % task_id
    )
    return rows[0] if rows else None


def outbox_event(task_id):
    rows = mysql(
        "SELECT message_id, payload_json FROM sys_dispatch_outbox "
        "WHERE task_id = %s AND event_type = 'task.dispatch' "
        "ORDER BY outbox_id DESC LIMIT 1" % task_id
    )
    if not rows:
        raise RuntimeError("no dispatch outbox row for task %s" % task_id)
    return rows[0][0], json.loads(rows[0][1])


def run_injector(topology, message_id, payload_path):
    if not AMQP_JAR or not Path(AMQP_JAR).exists():
        raise SystemExit("M3_AMQP_JAR is required and must exist")
    rabbit = topology.get("rabbit") or {}
    host = rabbit.get("host") or "127.0.0.1"
    port = str(rabbit.get("port") or 5673)
    vhost = rabbit.get("vhost") or "/"
    exchange = topology.get("dispatchExchange")
    routing_key = topology.get("dispatchRoutingKey")
    work = OUT.parent / "injector-classes"
    work.mkdir(parents=True, exist_ok=True)
    compile_cmd = [JAVAC, "-encoding", "UTF-8", "-d", str(work), "-cp", AMQP_JAR, str(INJECTOR_SRC)]
    compiled = subprocess.run(compile_cmd, capture_output=True, text=True, timeout=120,
                              encoding="utf-8", errors="replace")
    if compiled.returncode != 0:
        raise RuntimeError("injector compile failed: %s"
                           % ((compiled.stderr or "")[-2000:]))
    classpath = str(work) + os.pathsep + AMQP_JAR
    if SLF4J_JAR and Path(SLF4J_JAR).exists():
        classpath += os.pathsep + SLF4J_JAR
    run_cmd = [JAVA, "-cp", classpath, "M3RedeliveryInjector",
               host, port, vhost, RABBIT_USER, RABBIT_PASSWORD, exchange, routing_key,
               message_id, str(payload_path)]
    result = subprocess.run(run_cmd, capture_output=True, text=True, timeout=120,
                            encoding="utf-8", errors="replace")
    text = (result.stdout or "").strip()
    if result.returncode != 0:
        raise RuntimeError("injector failed exit=%s stdout=%s stderr=%s"
                           % (result.returncode, text, (result.stderr or "")[-2000:]))
    try:
        return json.loads(text)
    except Exception as error:  # noqa: BLE001
        raise RuntimeError("injector returned invalid JSON: %s" % text) from error


def main():
    if not (STATE_ROOT / "topology.json").exists():
        raise SystemExit("topology.json missing under %s" % STATE_ROOT)
    topology = read_json(STATE_ROOT / "topology.json")
    lb_port = str((topology.get("lb") or {}).get("port") or "31080")
    rabbit = topology.get("rabbit") or {}
    result = {
        "passed": False,
        "topology": "m3-02 DualSlot cross-worker redelivery",
        "schema": DB,
        "stateRoot": str(STATE_ROOT),
        "rabbitTarget": rabbit,
        "exchange": topology.get("dispatchExchange"),
        "routingKey": topology.get("dispatchRoutingKey"),
        "queue": topology.get("queue"),
        "stubSeconds": STUB_SECONDS,
        "claimSeconds": CLAIM_SECONDS,
        "workers": topology.get("workers"),
    }

    stopped = None
    try:
        token = login(lb_port)
        validate_status, validate_body, _ = request(
            lb_port, "POST", "/api/dataset/%s/validate" % DATASET_ID, None,
            {"Authorization": token},
        )
        if validate_status not in (200, 201):
            raise RuntimeError("dataset validation failed status=%s body=%s"
                               % (validate_status, validate_body[:500]))
        stamp = str(int(time.time()))
        status, body, _ = request(
            lb_port, "POST", "/api/pre-defense", payload("M3-02 redelivery " + stamp),
            {"Authorization": token, "Idempotency-Key": "m3-02-create-" + stamp},
        )
        try:
            task_id = str(json.loads(body).get("taskId"))
        except Exception:  # noqa: BLE001
            task_id = None
        if status != 201 or not task_id:
            raise RuntimeError("create failed status=%s body=%s" % (status, body))
        result["taskId"] = task_id

        status, body, instance = request(
            lb_port, "POST", "/api/pre-defense/start/%s" % task_id, None,
            {"Authorization": token, "Idempotency-Key": "m3-02-start-" + stamp},
        )
        result["start"] = {"status": status, "instance": instance, "body": body[:300]}
        if status != 200:
            raise RuntimeError("start failed status=%s body=%s" % (status, body))

        def owner_start():
            events = marker_events()
            for worker_id, worker_events in events.items():
                for event in worker_events:
                    if str(event.get("taskId")) == task_id and event.get("event") == "start":
                        return worker_id, event
            return None

        owner = wait_until(owner_start, 30, 0.3)
        if not owner:
            raise RuntimeError("owner Worker did not start the stub within 30s")
        owner_worker, start_event = owner
        result["ownerWorker"] = owner_worker
        result["ownerStartEvent"] = start_event
        detected_at = time.time()

        # The consumption claim is written before Python starts, so waiting this long
        # after the start marker guarantees the 15 s claim has already expired.
        margin = 5.0
        time.sleep(max(0.0, CLAIM_SECONDS + margin))

        original_message_id, original_event = outbox_event(task_id)
        replay_event = dict(original_event)
        replay_event["messageId"] = uuid.uuid4().hex
        original_payload_path = OUT.parent / "m3-02-original-message.json"
        replay_payload_path = OUT.parent / "m3-02-replay-message.json"
        original_payload_path.write_text(
            json.dumps(original_event, ensure_ascii=False), encoding="utf-8")
        replay_payload_path.write_text(
            json.dumps(replay_event, ensure_ascii=False), encoding="utf-8")
        result["originalMessageId"] = original_message_id
        result["replayMessageId"] = replay_event["messageId"]

        inject = run_injector(topology, original_message_id, original_payload_path)
        inject_replay = run_injector(topology, replay_event["messageId"], replay_payload_path)
        result["injection"] = {"original": inject, "replay": inject_replay}
        injected_at = time.time()
        result["injectedAt"] = utc_now()

        # Mid snapshot: the remote Worker has just seen both events. The task must still
        # be running (not failed by W2), M0 must still be processing (not reclaimed) and M1
        # must be deferred as retry (not terminal).
        def mid_rows():
            rows = consumption_rows(task_id)
            by_id = {row[0]: row for row in rows}
            if original_message_id in by_id and replay_event["messageId"] in by_id \
                    and by_id[replay_event["messageId"]][1] == "retry":
                return by_id
            return None

        by_id = wait_until(mid_rows, 15, 0.3)
        if not by_id:
            by_id = {row[0]: row for row in consumption_rows(task_id)}
        result["midSnapshot"] = {
            "task": task_state(task_id),
            "originalLedger": by_id.get(original_message_id),
            "replayLedger": by_id.get(replay_event["messageId"]),
        }

        def task_success():
            state = task_state(task_id)
            return state if state and state[0] == "success" else None

        final_task = wait_until(task_success, TASK_TIMEOUT, 0.5)
        result["taskSuccessAfterSeconds"] = round(time.time() - detected_at, 3) if final_task else None
        if not final_task:
            raise RuntimeError("task did not reach success within %ss: %s"
                               % (TASK_TIMEOUT, task_state(task_id)))

        # The replay ledger converges only after its 120 s defer returns. Wait for both
        # consumption rows to become terminal success.
        def both_terminal():
            rows = consumption_rows(task_id)
            by_id = {row[0]: row for row in rows}
            both = by_id.get(original_message_id), by_id.get(replay_event["messageId"])
            if not all(both):
                return None
            if both[0][1] == "terminal" and both[0][2] == "success" \
                    and both[1][1] == "terminal" and both[1][2] == "success":
                return by_id
            return None

        final_by_id = wait_until(both_terminal, SETTLE_TIMEOUT, 1.0)
        result["settledAfterSeconds"] = round(time.time() - detected_at, 3) if final_by_id else None
        if not final_by_id:
            final_by_id = {row[0]: row for row in consumption_rows(task_id)}

        result["finalSnapshot"] = {
            "task": task_state(task_id),
            "originalLedger": final_by_id.get(original_message_id),
            "replayLedger": final_by_id.get(replay_event["messageId"]),
            "allConsumptionRows": consumption_rows(task_id),
        }

        # ---- assertions -----------------------------------------------------
        events = marker_events()
        starts_by_worker = {}
        for worker_id, worker_events in events.items():
            starts = [e for e in worker_events if str(e.get("taskId")) == task_id
                      and e.get("event") == "start"]
            if starts:
                starts_by_worker[worker_id] = starts
        total_starts = sum(len(v) for v in starts_by_worker.values())
        python_started_once = total_starts == 1 and owner_worker in starts_by_worker \
            and len(starts_by_worker[owner_worker]) == 1
        remote_workers = {w["id"] for w in topology.get("workers", [])} - {owner_worker}
        remote_never_started = all(worker not in starts_by_worker for worker in remote_workers)

        # The remote Worker must actually receive BOTH the original message and the
        # same-round replay and defer each to the 120 s retry queue. Grep its app log for
        # the two businessMessageIds being published onto the .120s queue.
        defer_patterns = [original_message_id, replay_event["messageId"]]
        worker_log_evidence = {
            worker["id"]: worker_log_lines(worker, defer_patterns)
            for worker in topology.get("workers", [])
        }
        result["workerLogEvidence"] = worker_log_evidence
        remote_deferred_both = False
        for remote_worker in remote_workers:
            lines = worker_log_evidence.get(remote_worker, [])
            if any(original_message_id in line and "120s" in line for line in lines) \
                    and any(replay_event["messageId"] in line and "120s" in line for line in lines):
                remote_deferred_both = True

        final_task_state = result["finalSnapshot"]["task"]
        attempt_unchanged = bool(
            final_task_state and str(final_task_state[2]) == str(start_event.get("attempt"))
        )

        mid_task = result["midSnapshot"]["task"]
        mid_replay = result["midSnapshot"]["replayLedger"]
        w2_did_not_prematurely_settle = bool(
            mid_task and mid_task[0] == "running"
            and mid_replay and mid_replay[1] == "retry"
            and (mid_replay[5] or "").startswith("DISPATCH_EXECUTION_ALIVE_REMOTE")
        )

        replay_terminal_ok = bool(
            final_by_id.get(replay_event["messageId"])
            and final_by_id[replay_event["messageId"]][1] == "terminal"
            and final_by_id[replay_event["messageId"]][2] == "success"
        )
        original_terminal_ok = bool(
            final_by_id.get(original_message_id)
            and final_by_id[original_message_id][1] == "terminal"
            and final_by_id[original_message_id][2] == "success"
        )
        final_consistent = bool(
            final_task_state and final_task_state[0] == "success"
            and original_terminal_ok and replay_terminal_ok
        )

        no_unroutable = bool(
            inject.get("unroutable") == 0 and inject_replay.get("unroutable") == 0
        )

        checks = {
            "pythonStartedOnce": python_started_once,
            "remoteWorkerNeverStarted": remote_never_started,
            "remoteWorkerDeferredBoth": remote_deferred_both,
            "attemptUnchanged": attempt_unchanged,
            "w2DidNotPrematurelySettle": w2_did_not_prematurely_settle,
            "replayDeferredNotRetried": w2_did_not_prematurely_settle,
            "originalLedgerTerminalSuccess": original_terminal_ok,
            "replayLedgerTerminalSuccess": replay_terminal_ok,
            "finalLedgerMatchesTask": final_consistent,
            "noUnroutable": no_unroutable,
        }
        result["checks"] = checks
        result["workerStartCounts"] = {k: len(v) for k, v in starts_by_worker.items()}
        result["totalPythonStarts"] = total_starts
        result["passed"] = all(checks.values())
    except Exception as error:  # noqa: BLE001
        result["error"] = repr(error)
    finally:
        stopped = stop_stack()
        result["stopped"] = stopped

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    printable = {k: v for k, v in result.items() if k not in ("workers",)}
    print(json.dumps(printable, ensure_ascii=False, indent=2))
    return 0 if result.get("passed") else 1


if __name__ == "__main__":
    sys.exit(main())
