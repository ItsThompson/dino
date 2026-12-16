import inspect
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

from common import DinoError, ForeignResourceError, Incus, Runner
from rebuild_progress import (
    IDLE_ERROR, INTERRUPTED_ERROR, METADATA_LOCK_TIMEOUT,
    Reporter, event, publish_terminal, timestamp, valid_snapshot,
)
from state_directory import StateDirectory
from validation import validate

BUSY = "Host operation already running; check rebuild-status and retry after it finishes."
READ_ONLY_OPERATIONS = frozenset({"rebuild-status", "status", "doctor", "repos"})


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
    ipv4 = value["ipv4"]
    if not isinstance(ipv4, str):
        raise DinoError("Invalid rebuild connection result")
    try:
        normalized_ip = str(ipaddress.IPv4Address(ipv4))
    except (ValueError, TypeError):
        raise DinoError("Invalid rebuild connection result") from None
    key = value["hostKey"]
    if not isinstance(key, str) or not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]+={0,2}(?: [^\r\n]*)?", key):
        raise DinoError("Invalid rebuild connection result")
    return {"ipv4": normalized_ip, "hostKey": " ".join(key.split()[:2])}


def _same_target(snapshot, request):
    return snapshot is not None and all(snapshot[key] == request["config"][key] for key in ("target", "instance"))


def _active_rebuild(snapshot, request):
    if _same_target(snapshot, request) and snapshot["status"] == "running" and request["operation"] in {"rebuild", "preflight"}:
        return {"rebuilding": True, "rebuild": snapshot}
    return None


def _invoke_operation(operation, request, runner):
    parameters = inspect.signature(operation).parameters
    if "validated" in parameters or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values()):
        return operation(request, runner, validated=True)
    return operation(request, runner)


class DurableJobs:
    def __init__(self, directory=Path("/var/lib/dino"), *, owner_uid=0, poll_interval=0.2,
                 heartbeat_interval=10, metadata_lock_timeout=METADATA_LOCK_TIMEOUT, runner_factory=Runner):
        self.directory = directory
        self.owner_uid = owner_uid
        self.poll_interval = poll_interval
        self.heartbeat_interval = heartbeat_interval
        self.metadata_lock_timeout = metadata_lock_timeout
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
            except DinoError:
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
                    publish_terminal(store, record)
                finally:
                    os.close(worker)
        return record

    def _execute_read_only(self, request, operation, snapshot, same):
        name = request["operation"]
        if name == "rebuild-status":
            return {"rebuild": snapshot if same else None}
        if name == "status" and snapshot is not None and snapshot["status"] == "running":
            return {"workspace": None, "rebuild": snapshot if same else None}
        runner = self.runner_factory()
        if name != "status":
            return _invoke_operation(operation, request, runner)
        try:
            result = _invoke_operation(operation, request, runner)
        except ForeignResourceError:
            raise
        except DinoError:
            if not same:
                raise
            return {"workspace": None, "rebuild": snapshot,
                    "inspectionError": "Workspace inspection unavailable; inspect Incus on the host."}
        return {**result, "rebuild": snapshot if same else None}

    def execute(self, request, operation):
        validate(request)
        if os.geteuid() != self.owner_uid:
            raise DinoError("Host controller requires root or sudo -n")
        store = StateDirectory(self.directory, self.owner_uid)
        host_fd = worker_fd = None
        try:
            # The same mutex protects stale-record reconciliation and publication.
            metadata_fd = store.lock("metadata.lock", timeout=self.metadata_lock_timeout)
            if metadata_fd is None:
                # Publication is atomic. Never wait for a lifecycle lock or queue a mutation.
                record = store.read("rebuild.json")
                active = _active_rebuild(record.get("snapshot"), request) if isinstance(record, dict) and valid_snapshot(record.get("snapshot")) else None
                if active is not None:
                    return active
                raise DinoError(BUSY)
            try:
                record = self._record(store)
                snapshot = record["snapshot"] if record else None
                same = _same_target(snapshot, request)
                name = request["operation"]
                if name in READ_ONLY_OPERATIONS:
                    os.close(metadata_fd)
                    metadata_fd = None
                    return self._execute_read_only(request, operation, snapshot, same)
                host_fd = store.lock("host.lock")
                if host_fd is None:
                    active = _active_rebuild(snapshot, request)
                    if active is not None:
                        return active
                    raise DinoError(BUSY)
                if name != "rebuild":
                    # Release metadata before any subprocess or Incus call while keeping host.lock.
                    os.close(metadata_fd)
                    metadata_fd = None
                    runner = self.runner_factory(lock_fd=host_fd)
                    if snapshot and snapshot["status"] in {"interrupted", "failed"}:
                        require_idle_operations(runner)
                    return _invoke_operation(operation, request, runner)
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
                        try:
                            os.close(metadata_fd)
                            os.close(progress_read)
                            self._worker(store, host_fd, worker_fd, record, request, operation, previous_mask, progress_write)
                        finally:
                            os._exit(1)
                except BaseException:
                    os.close(progress_read)
                    raise
                finally:
                    os.close(progress_write)
                    signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
                os.close(worker_fd)
                os.close(host_fd)
                worker_fd = host_fd = None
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
        exit_code = 0
        try:
            signal.signal(signal.SIGHUP, signal.SIG_IGN)
            os.setsid()
            signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
            with open(os.devnull, "r+b", buffering=0) as null:
                for fd in (0, 1, 2):
                    os.dup2(null.fileno(), fd)
            reporter = Reporter(store, record, self.heartbeat_interval, progress_write, lock_timeout=self.metadata_lock_timeout)
            reporter.start()
            try:
                runner = self.runner_factory(lock_fd=host_fd, progress=reporter.stage)
                reporter.stage("checking-host")
                require_idle_operations(runner)
                connection = connection_result(_invoke_operation(operation, request, runner))
            except BaseException as error:
                reporter.finish("failed", error=IDLE_ERROR if isinstance(error, RecoveryError) else None)
            else:
                reporter.finish("succeeded", connection)
        except BaseException:
            exit_code = 1
        finally:
            for fd in (progress_write, worker_fd, host_fd):
                try:
                    os.close(fd)
                except OSError:
                    pass
            store.close()
            os._exit(exit_code)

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
                    try:
                        self._emit(json.loads(line))
                    except (ValueError, UnicodeError):
                        continue
            elif not pipe_open:
                time.sleep(self.poll_interval)
            metadata_fd = store.lock("metadata.lock", timeout=self.metadata_lock_timeout)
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
                try:
                    os.waitpid(pid, 0)
                except ChildProcessError:
                    pass
                if snapshot["status"] == "succeeded":
                    return {**record["connection"], "runId": run_id}
                raise DinoError(snapshot["error"])

    def _emit(self, progress):
        try:
            print(json.dumps(progress, separators=(",", ":")), file=sys.stderr, flush=True)
        except (BrokenPipeError, OSError):
            pass
