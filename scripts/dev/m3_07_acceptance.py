"""M3-07 shared artifact and cross-API authorization acceptance probe."""
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


STATE_ROOT = Path(os.environ["M3_STATE_ROOT"]).resolve()
DB = os.environ["M3_DB"]
OUT = Path(os.environ.get("M3_OUT", "tmp/m3-07-acceptance.json"))
API_A = int(os.environ.get("M3_API_A_PORT", "31081"))
API_B = int(os.environ.get("M3_API_B_PORT", "31082"))
ADMIN_USER = os.environ.get("M3_ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("M3_ADMIN_PASSWORD", "123456")
SECOND_PASSWORD = os.environ.get("M3_SECOND_PASSWORD", "M3acceptance-2026")
DATASET_ID = int(os.environ.get("M3_DATASET_ID", "6"))
ALGORITHM_ID = int(os.environ.get("M3_ALGORITHM_ID", "14"))
SCRIPTS = Path(__file__).resolve().parent


def call(port, method, path, token=None, body=None, timeout=30):
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = token
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, method=method, headers=headers
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read(), response.headers.get("X-Security-Model-Instance")
    except urllib.error.HTTPError as error:
        return error.code, error.read(), error.headers.get("X-Security-Model-Instance")


def login(port, username, password):
    status, raw, _ = call(port, "POST", "/auth/login",
                          body={"username": username, "password": password})
    if status != 200:
        raise RuntimeError(f"login failed for {username}: HTTP {status}")
    return json.loads(raw)["token"]


def prepare_second_user(admin_token, suffix):
    username = "m3user_" + suffix
    status, raw, _ = call(
        API_A, "POST", "/api/admin/accounts", admin_token,
        {"username": username, "nickName": "M3 acceptance user",
         "password": SECOND_PASSWORD},
    )
    if status != 201:
        raise RuntimeError(f"second test account creation failed: HTTP {status}: {raw[:300]!r}")
    return username


def create_task(port, token, name, seed):
    params = {
        "r": 0.75, "seed": seed, "alpha1": 0.1, "alpha2": 0.5,
        "dataset": "cifar10", "lr_poison": 0.001, "batch_size": 128,
        "num_epochs": 5, "trigger_type": "SIG", "poisoned_mode": "all2one",
        "trigger_label": 0, "poisoned_portion": 0.1,
    }
    payload = {
        "taskName": name, "description": "M3-07 shared artifact verification",
        "datasetId": DATASET_ID, "algorithmId": ALGORITHM_ID,
        "customParams": json.dumps(params),
    }
    status, raw, _ = call(port, "POST", "/api/pre-defense", token, payload)
    if status != 201:
        raise RuntimeError(f"task creation failed: HTTP {status}: {raw[:300]!r}")
    return json.loads(raw)["taskId"]


def start_task(port, token, task_id):
    status, raw, _ = call(port, "POST", f"/api/pre-defense/start/{task_id}", token, {})
    if status != 200:
        raise RuntimeError(f"task start failed for {task_id}: HTTP {status}: {raw[:300]!r}")


def wait_success(port, token, task_id, timeout=180):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status, raw, _ = call(port, "GET", f"/api/pre-defense/{task_id}", token)
        if status == 200:
            task = json.loads(raw)
            if task.get("status") in ("success", "failed", "canceled"):
                if task["status"] != "success":
                    raise RuntimeError(f"task {task_id} ended as {task['status']}")
                return task
        time.sleep(1)
    raise TimeoutError(f"task {task_id} did not finish within {timeout}s")


def result_of(task):
    value = task.get("cleaningResult") or task.get("cleaning_result")
    if isinstance(value, str):
        return json.loads(value)
    if isinstance(value, dict):
        return value
    raise RuntimeError("task detail has no cleaning result")


def fetch_artifact(port, task_id, token, artifact_path):
    query = urllib.parse.urlencode({"artifactPath": artifact_path})
    status, raw, _ = call(port, "GET",
                          f"/api/pre-defense/artifact-preview/{task_id}?{query}", token)
    if status != 200:
        raise RuntimeError(f"artifact read failed: HTTP {status}")
    return raw


def canonical_hash(value):
    value = canonical_hash_value(value)
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode("utf-8")).hexdigest()


def canonical_hash_value(value):
    if isinstance(value, dict):
        return {key: canonical_hash_value(item) for key, item in value.items()
                if key != "reportGeneratedAt"}
    if isinstance(value, list):
        return [canonical_hash_value(item) for item in value]
    return value


def main():
    if not os.environ.get("M3_DB_PASSWORD"):
        raise RuntimeError("M3_DB_PASSWORD is required")
    token_admin = login(API_A, ADMIN_USER, ADMIN_PASSWORD)
    dataset_status, dataset_raw, _ = call(
        API_A, "POST", f"/api/dataset/{DATASET_ID}/validate", token_admin)
    if dataset_status != 200 or json.loads(dataset_raw).get("parseStatus") != "success":
        raise RuntimeError(f"CIFAR-10 validation failed: HTTP {dataset_status}")
    stamp = str(int(time.time()))
    second_user = prepare_second_user(token_admin, stamp[-10:])
    token_user = login(API_B, second_user, SECOND_PASSWORD)
    task_admin = create_task(API_A, token_admin, "M3-07 admin " + stamp, int(stamp) % 100000)
    task_user = create_task(API_B, token_user, "M3-07 user " + stamp, (int(stamp) + 1) % 100000)
    start_task(API_A, token_admin, task_admin)
    start_task(API_B, token_user, task_user)
    completed = [
        wait_success(API_A, token_admin, task_admin),
        wait_success(API_B, token_user, task_user),
    ]

    results = [result_of(task) for task in completed]
    artifact_roots = [Path(item["artifacts"]["path"]).resolve() for item in results]
    previews = [str(Path(item["artifacts"]["preview"]).resolve()) for item in results]
    logs = [item["artifacts"]["logs"] for item in results]
    first_report_status, first_report_raw, _ = call(
        API_A, "GET", f"/api/pre-defense/report/{task_admin}", token_admin)
    if first_report_status != 200:
        raise RuntimeError(f"API A report read failed: HTTP {first_report_status}")
    first_report_hash = canonical_hash(json.loads(first_report_raw))
    first_preview = fetch_artifact(API_A, task_admin, token_admin, previews[0])

    denied_status, _, _ = call(API_A, "GET",
                               f"/api/pre-defense/report/{task_admin}", token_user)
    if denied_status not in (403, 404):
        raise RuntimeError(f"cross-user report unexpectedly returned HTTP {denied_status}")

    stop = subprocess.run(
        ["pwsh", "-NoProfile", "-File", str(SCRIPTS / "Stop-SecurityModelStack.ps1"),
         "-StateRoot", str(STATE_ROOT / "api-a"), "-Force",
         "-DbPassword", os.environ["M3_DB_PASSWORD"]],
        capture_output=True, text=True, timeout=90,
    )
    if stop.returncode:
        raise RuntimeError("API A stop failed: " + stop.stderr[-1000:])
    api_a_stopped = False
    for _ in range(60):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{API_A}/actuator/health", timeout=1):
                time.sleep(0.5)
        except Exception:
            api_a_stopped = True
            break
    if not api_a_stopped:
        raise RuntimeError("API A still responds after stop command")

    second_report_status, second_report_raw, _ = call(
        API_B, "GET", f"/api/pre-defense/report/{task_admin}", token_admin)
    if second_report_status != 200:
        raise RuntimeError(f"API B report read failed: HTTP {second_report_status}")
    second_report_hash = canonical_hash(json.loads(second_report_raw))
    second_preview = fetch_artifact(API_B, task_admin, token_admin, previews[0])
    log_status, log_raw, _ = call(API_B, "GET", f"/api/pre-defense/logs/{task_admin}", token_admin)
    if log_status != 200:
        raise RuntimeError(f"API B log read failed: HTTP {log_status}")

    shared_root = STATE_ROOT / "shared-artifacts"
    private_names = {"request.json", "result.json", "progress.json", "process.json",
                     "python-children.json", "manifest.json"}
    leaked = []
    for root in artifact_roots:
        if not root.is_dir():
            leaked.append(str(root) + " missing")
            continue
        for path in root.rglob("*"):
            if path.name in private_names or path.name.endswith((".part", ".tmp")):
                leaked.append(str(path))
    worker_events = {}
    topology_path = STATE_ROOT / "topology.json"
    topology = json.loads(topology_path.read_text(encoding="utf-8-sig"))
    for worker in topology["workers"]:
        marker = Path(worker["eventLog"])
        events = []
        if marker.is_file():
            for line in marker.read_text(encoding="utf-8").splitlines():
                try:
                    event = json.loads(line)
                    if event.get("event") == "start":
                        events.append(event)
                except json.JSONDecodeError:
                    continue
        worker_events[worker["id"]] = events
    task_worker_ids = [str(item["artifacts"].get("workerId", "")) for item in results]
    result_worker_ids = set(task_worker_ids)
    local_paths_in_result = []

    def inspect_result_paths(value):
        if isinstance(value, dict):
            for child in value.values():
                inspect_result_paths(child)
        elif isinstance(value, list):
            for child in value:
                inspect_result_paths(child)
        elif isinstance(value, str):
            candidate = Path(value)
            if candidate.is_absolute():
                try:
                    candidate.resolve().relative_to(shared_root.resolve())
                except ValueError:
                    local_paths_in_result.append(value)

    for result in results:
        inspect_result_paths(result.get("artifacts", {}))
    observed_task_workers = {
        str(event.get("taskId")): worker_id
        for worker_id, events in worker_events.items()
        for event in events
        if str(event.get("taskId")) in {str(task_admin), str(task_user)}
    }
    both_workers_processed_tasks = (
        len(result_worker_ids) == 2
        and set(observed_task_workers) == {str(task_admin), str(task_user)}
        and set(observed_task_workers.values()) == result_worker_ids
    )

    out = {
        "checkId": "M3-07",
        "schema": DB,
        "datasetValidationStatus": dataset_status,
        "datasetId": DATASET_ID,
        "tasks": [
            {"taskId": task_admin, "runId": results[0].get("run_id"),
             "attempt": results[0].get("attempt"), "artifactRoot": str(artifact_roots[0])},
            {"taskId": task_user, "runId": results[1].get("run_id"),
             "attempt": results[1].get("attempt"), "artifactRoot": str(artifact_roots[1])},
        ],
        "apiAReportStatus": first_report_status,
        "apiBReportStatus": second_report_status,
        "apiAReportSha256": first_report_hash,
        "apiBReportSha256": second_report_hash,
        "apiAArtifactSha256": hashlib.sha256(first_preview).hexdigest(),
        "apiBArtifactSha256": hashlib.sha256(second_preview).hexdigest(),
        "apiBLogsStatus": log_status,
        "apiBLogsAvailable": json.loads(log_raw).get("available"),
        "crossUserReportStatus": denied_status,
        "apiAStopped": api_a_stopped,
        "workerStartEvents": {key: len(value) for key, value in worker_events.items()},
        "taskWorkerIds": task_worker_ids,
        "resultWorkerIds": sorted(result_worker_ids),
        "observedTaskWorkers": observed_task_workers,
        "workerLocalPathsInResults": local_paths_in_result,
        "privateOrTemporaryFilesFound": leaked,
        "distinctArtifactRoots": len(set(map(str, artifact_roots))) == 2,
        "checks": {
            "crossApiReportConsistent": first_report_hash == second_report_hash,
            "crossApiArtifactConsistent": hashlib.sha256(first_preview).digest()
            == hashlib.sha256(second_preview).digest(),
            "crossUserDenied": denied_status in (403, 404),
            "apiAStoppedBeforeApiBRead": api_a_stopped,
            "privateFilesExcluded": not leaked,
            "noWorkerLocalPathsInResult": not local_paths_in_result,
            "distinctAttemptPaths": len(set(map(str, artifact_roots))) == 2,
            "logsReadableFromApiB": log_status == 200 and json.loads(log_raw).get("available"),
            "bothWorkersProcessedTasks": both_workers_processed_tasks,
        },
    }
    out["outcome"] = "passed" if all(out["checks"].values()) else "failed"
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["outcome"] == "passed" else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        print(f"M3-07 acceptance failed: {error}", file=sys.stderr)
        sys.exit(1)
