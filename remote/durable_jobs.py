import ipaddress
import json
import os
import re
import select
import signal
import sys
import time
import uuid
from pathlib import Path

from common import DinoError, Incus, Runner
from rebuild_progress import IDLE_ERROR, INTERRUPTED_ERROR, Reporter, event, timestamp, valid_snapshot
from state_directory import StateDirectory
from validation import validate

BUSY = "Host operation already running; check rebuild-status and retry after it finishes."


class RecoveryError(DinoError):
    pass


def require_idle_operations(runner):
    try:
        response = Incus(runner).api("/1.0/operations?recursion=1", raw=True)
        if not isinstance(response, dict):
            raise ValueError()
        expected = {"type": "sync", "status": "Success", "status_code": 200,
                    "error_code": 0, "error": "", "operation": ""}
        if any(type(response.get(key)) is not type(value) or response[key] != value for key, value in expected.items()):
            raise ValueError()
        operations = response.get("metadata")
        if not isinstance(operations, dict) or any(not isinstance(items, list) for items in operations.values()):
            raise ValueError()
        if any(items for status, items in operations.items() if status not in {"success", "failure", "cancelled"}):
            raise ValueError()
    except (DinoError, ValueError):
        raise RecoveryError(IDLE_ERROR) from None


def connection_result(value):
    if not isinstance(value, dict) or set(value) != {"ipv4", "hostKey"}:
        raise DinoError("Invalid rebuild connection result")
    ipaddress.IPv4Address(value["ipv4"])
    key = value["hostKey"]
    if not isinstance(key, str) or not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]+={0,2}(?: [^\r\n]*)?", key):
        raise DinoError("Invalid rebuild connection result")
    return {"ipv4": value["ipv4"], "hostKey": " ".join(key.split()[:2])}


class DurableJobs:
    def __init__(self, directory=Path("/var/lib/dino"), *, owner_uid=0, poll_interval=0.2, heartbeat_interval=10, runner_factory=Runner):
        self.directory = directory
        self.owner_uid = owner_uid
        self.poll_interval = poll_interval
        self.heartbeat_interval = heartbeat_interval
        self.runner_factory = runner_factory

    def _read_record(self, store, name):
        record = store.read(name)
        if record is None:
            return None
        if not isinstance(record, dict) or set(record) - {"snapshot", "connection"} or not valid_snapshot(record.get("snapshot")):
            raise DinoError("Invalid rebuild state; inspect host before retry")
        if record["snapshot"]["status"] == "succeeded":
            try:
                connection_result(record.get("connection"))
            except (DinoError, ValueError, TypeError):
                raise DinoError("Invalid rebuild state; inspect host before retry") from None
        elif "connection" in record:
            raise DinoError("Invalid rebuild state; inspect host before retry")
        return record

    def _record(self, store, name="rebuild.json"):
        record = self._read_record(store, name)
        if record is not None and record["snapshot"]["status"] == "running":
            worker = store.lock("worker.lock")
            if worker is not None:
                try:
                    # Completion can publish between the initial read and this lock probe.
                    record = self._read_record(store, name)
                    if record is None or record["snapshot"]["status"] != "running":
                        return record
                    # A dead worker can leave a live subprocess holding host.lock.
                    record["snapshot"].update(status="interrupted", stage="interrupted", updatedAt=timestamp(), stageElapsedSeconds=0, error=INTERRUPTED_ERROR)
                    store.write("result-" + record["snapshot"]["runId"] + ".json", record)
                    store.write("rebuild.json", record)
                finally:
                    os.close(worker)
        return record

    def execute(self, request, operation):
        validate(request)
        if os.geteuid() != self.owner_uid:
            raise DinoError("Host controller requires root or sudo -n")
        store = StateDirectory(self.directory, self.owner_uid)
        host_fd = worker_fd = None
        try:
            # The same mutex protects stale-record reconciliation and publication.
            metadata_fd = store.lock("metadata.lock")
            if metadata_fd is None:
                # Publication is atomic. Never wait for a lifecycle lock or queue a mutation.
                record = store.read("rebuild.json")
                if isinstance(record, dict) and valid_snapshot(record.get("snapshot")):
                    snapshot = record["snapshot"]
                    same = all(snapshot[key] == request["config"][key] for key in ("target", "instance"))
                    if same and snapshot["status"] == "running" and request["operation"] in {"rebuild", "preflight"}:
                        return {"rebuilding": True, "rebuild": snapshot}
                raise DinoError(BUSY)
            try:
                record = self._record(store)
                snapshot = record["snapshot"] if record else None
                same = snapshot is not None and all(snapshot[key] == request["config"][key] for key in ("target", "instance"))
                name = request["operation"]
                if name == "rebuild-status":
                    return {"rebuild": snapshot if same else None}
                if name == "status" and snapshot and snapshot["status"] == "running":
                    return {"workspace": None, "rebuild": snapshot if same else None}
                host_fd = store.lock("host.lock")
                if host_fd is None:
                    if same and snapshot["status"] == "running" and name in {"rebuild", "preflight"}:
                        return {"rebuilding": True, "rebuild": snapshot}
                    if name == "status":
                        return {"workspace": None, "rebuild": snapshot if same else None}
                    raise DinoError(BUSY)
                runner = self.runner_factory(lock_fd=host_fd)
                if snapshot and snapshot["status"] in {"interrupted", "failed"} and name not in {"status", "doctor", "repos", "rebuild"}:
                    require_idle_operations(runner)
                if name != "rebuild":
                    # Keep lifecycle serialization, but release metadata for status callers.
                    os.close(metadata_fd)
                    metadata_fd = None
                    try:
                        result = operation(request, runner)
                    except Exception:
                        if name != "status" or not same:
                            raise
                        return {"workspace": None, "rebuild": snapshot,
                                "inspectionError": "Workspace inspection unavailable; inspect Incus on the host."}
                    return {**result, "rebuild": snapshot if same else None} if name == "status" else result
                worker_fd = store.lock("worker.lock")
                if worker_fd is None:
                    raise DinoError(BUSY)
                now = timestamp()
                record = {"snapshot": {
                    "runId": uuid.uuid4().hex, "status": "running", "target": request["config"]["target"],
                    "instance": request["config"]["instance"], "stage": "queued", "startedAt": now,
                    "updatedAt": now, "elapsedSeconds": 0, "stageElapsedSeconds": 0,
                }}
                store.write("rebuild.json", record)
                progress_read, progress_write = os.pipe()
                os.set_blocking(progress_write, False)
                previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGHUP})
                try:
                    pid = os.fork()
                    if pid == 0:
                        os.close(metadata_fd)
                        os.close(progress_read)
                        self._worker(store, host_fd, worker_fd, record, request, operation, previous_mask, progress_write)
                except BaseException:
                    os.close(progress_read)
                    raise
                finally:
                    os.close(progress_write)
                    signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
                os.close(worker_fd)
                worker_fd = None
                os.close(host_fd)
                host_fd = None
            finally:
                if metadata_fd is not None:
                    os.close(metadata_fd)
            try:
                return self._follow(store, record["snapshot"]["runId"], pid, progress_read)
            finally:
                os.close(progress_read)
                try:
                    os.waitpid(pid, os.WNOHANG)
                except ChildProcessError:
                    pass
        finally:
            for fd in (host_fd, worker_fd):
                if fd is not None:
                    os.close(fd)
            store.close()

    def _worker(self, store, host_fd, worker_fd, record, request, operation, previous_mask, progress_write):
        try:
            signal.signal(signal.SIGHUP, signal.SIG_IGN)
            os.setsid()
            signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
            with open(os.devnull, "r+b", buffering=0) as null:
                for fd in (0, 1, 2):
                    os.dup2(null.fileno(), fd)
            reporter = Reporter(store, record, self.heartbeat_interval, progress_write)
            reporter.start()
            try:
                runner = self.runner_factory(lock_fd=host_fd, progress=reporter.stage)
                reporter.stage("checking-host")
                require_idle_operations(runner)
                connection = connection_result(operation(request, runner))
            except BaseException as error:
                reporter.finish("failed", error=IDLE_ERROR if isinstance(error, RecoveryError) else None)
            else:
                reporter.finish("succeeded", connection)
        finally:
            os.close(progress_write)
            os.close(worker_fd)
            os.close(host_fd)
            store.close()
            os._exit(0)

    def _follow(self, store, run_id, pid, progress_read):
        previous = None
        pending = b""
        pipe_open = True
        while True:
            if pipe_open and select.select([progress_read], [], [], self.poll_interval)[0]:
                chunk = os.read(progress_read, 4096)
                pipe_open = bool(chunk)
                pending += chunk
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    self._emit(json.loads(line))
            elif not pipe_open:
                time.sleep(self.poll_interval)
            metadata_fd = store.lock("metadata.lock")
            if metadata_fd is None:
                time.sleep(self.poll_interval)
                continue
            try:
                record = self._record(store, "result-" + run_id + ".json") or self._record(store)
            finally:
                os.close(metadata_fd)
            if record is None or record["snapshot"]["runId"] != run_id:
                raise DinoError("Rebuild result replaced; check rebuild-status")
            snapshot = record["snapshot"]
            if snapshot["updatedAt"] != previous:
                self._emit(event(snapshot))
                previous = snapshot["updatedAt"]
            if snapshot["status"] != "running":
                os.waitpid(pid, 0)
                if snapshot["status"] == "succeeded":
                    return {**record["connection"], "runId": run_id}
                raise DinoError(snapshot["error"])

    def _emit(self, progress):
        try:
            print(json.dumps(progress, separators=(",", ":")), file=sys.stderr, flush=True)
        except (BrokenPipeError, OSError):
            pass
