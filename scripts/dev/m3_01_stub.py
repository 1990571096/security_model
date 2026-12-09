"""M3-01 short-lived executor stub.

Writes one JSONL event when the child starts and another when it exits, then emits the
normal pre_defense result contract. The event file is per Worker so the acceptance harness
can prove which Worker and GPU slot ran each task, and whether intervals overlapped.
"""
import argparse
import base64
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def append_event(path, event):
    line = json.dumps(event, ensure_ascii=False) + "\n"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", required=True)
    parser.add_argument("--request", required=True)
    parser.add_argument("--result", required=True)
    parser.add_argument("--progress-file", required=True)
    args = parser.parse_args()

    request = json.loads(Path(args.request).read_text(encoding="utf-8"))
    task_id = request.get("taskId")
    run_id = request.get("runId")
    attempt = request.get("attempt")
    slot_id = request.get("gpuSlotId") or ""
    worker_id = os.environ.get("M3_STUB_WORKER_ID", "")
    marker = Path(os.environ.get("M3_STUB_MARKER", "m3-01-stub-events.jsonl"))
    marker.parent.mkdir(parents=True, exist_ok=True)
    print(f"stub task={task_id} run={run_id} worker={worker_id}", flush=True)

    started_at = utc_now()
    base = {
        "schemaVersion": 1,
        "workerId": worker_id,
        "taskId": task_id,
        "runId": run_id,
        "attempt": attempt,
        "gpuSlotId": slot_id,
        "pid": os.getpid(),
    }
    append_event(marker, {**base, "event": "start", "at": started_at})

    task_dir = Path(args.progress_file).parent
    task_dir.mkdir(parents=True, exist_ok=True)
    preview = task_dir / "preview.png"
    preview.write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
    ))
    (task_dir / "python-children.json").write_text(
        json.dumps({"pids": [], "updated_at": started_at}, ensure_ascii=False),
        encoding="utf-8",
    )
    Path(args.progress_file).write_text(
        json.dumps({"progress": 30, "run_id": run_id, "attempt": attempt, "stage": args.stage}),
        encoding="utf-8",
    )

    seconds = float(os.environ.get("M3_STUB_SECONDS", "3"))
    time.sleep(max(0.0, seconds))

    finished_at = utc_now()
    result = {
        "executor": "m3-01-stub",
        "stage": args.stage,
        "message": "M3-01 dual-slot protocol stub",
        "status": "success",
        "started_at": started_at,
        "finished_at": finished_at,
        "task_id": task_id,
        "run_id": run_id,
        "attempt": attempt,
        "artifacts": {
            "path": str(task_dir),
            "preview": str(preview),
            "logs": [str(task_dir / "stdout.log")],
            "gpuSlotId": slot_id,
            "workerId": worker_id,
        },
    }
    Path(args.result).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    (task_dir / "python-children.json").write_text(
        json.dumps({"pids": [], "updated_at": finished_at}, ensure_ascii=False),
        encoding="utf-8",
    )
    append_event(marker, {**base, "event": "end", "at": finished_at})


if __name__ == "__main__":
    sys.exit(main())
