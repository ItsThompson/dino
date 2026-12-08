import json
import math
import os
import re
import sys
import threading
import time
from datetime import datetime, timezone

STAGES = frozenset({
    "queued", "checking-host", "preparing-host", "fetching-image", "deleting-workspace",
    "configuring-policy", "creating-workspace", "starting-workspace", "waiting-network",
    "checking-confinement", "installing-packages", "installing-nix", "building-toolbox",
    "installing-pi-dependencies", "applying-configuration", "installing-rex",
    "configuring-docker", "checking-readiness", "publishing-connection", "complete",
    "failed", "interrupted",
})
GUEST_STAGES = frozenset({
    "installing-nix", "building-toolbox", "installing-pi-dependencies", "applying-configuration",
    "installing-rex", "configuring-docker", "checking-readiness",
})


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def event(snapshot):
    return {"type": "dino-progress", **{key: snapshot[key] for key in ("stage", "elapsedSeconds", "stageElapsedSeconds")}}


def guest_stage(stage):
    if stage not in GUEST_STAGES:
        raise ValueError("Unknown guest progress stage")
    print(json.dumps({"type": "dino-progress", "stage": stage}), file=sys.stderr, flush=True)


def parse_guest_stage(line):
    try:
        value = json.loads(line)
        if isinstance(value, dict) and set(value) == {"type", "stage"} and value["type"] == "dino-progress" and value["stage"] in GUEST_STAGES:
            return value["stage"]
    except (TypeError, ValueError):
        pass
    return None


def valid_snapshot(value):
    required = {"runId", "status", "target", "instance", "stage", "startedAt", "updatedAt", "elapsedSeconds", "stageElapsedSeconds"}
    if not isinstance(value, dict) or not required <= set(value) or set(value) - required - {"error"}:
        return False
    if not all(isinstance(value[key], str) and 0 < len(value[key]) <= 128 for key in ("runId", "status", "target", "instance", "stage", "startedAt", "updatedAt")):
        return False
    if not re.fullmatch(r"[a-f0-9]{32}", value["runId"]):
        return False
    if value["status"] not in {"running", "succeeded", "failed", "interrupted"} or value["stage"] not in STAGES:
        return False
    for key in ("elapsedSeconds", "stageElapsedSeconds"):
        if type(value[key]) not in (int, float) or not math.isfinite(value[key]) or value[key] < 0:
            return False
    for key in ("startedAt", "updatedAt"):
        try:
            if datetime.fromisoformat(value[key]).tzinfo is None:
                return False
        except ValueError:
            return False
    terminal_stage = {"succeeded": "complete", "failed": "failed", "interrupted": "interrupted"}
    if value["status"] == "running":
        if value["stage"] in terminal_stage.values():
            return False
    elif value["stage"] != terminal_stage[value["status"]]:
        return False
    if value["status"] in {"failed", "interrupted"}:
        safe_errors = {failure_message(stage) for stage in STAGES} | {INTERRUPTED_ERROR, IDLE_ERROR}
        return isinstance(value.get("error"), str) and value["error"] in safe_errors
    return "error" not in value


INTERRUPTED_ERROR = "Rebuild interrupted; inspect host state and retry explicitly."
IDLE_ERROR = "Cannot confirm rebuild is idle; inspect pending Incus operations in project dino before retry."


def failure_message(stage):
    return "Rebuild failed during " + stage + "; inspect host and workspace state before retry."


class Reporter:
    def __init__(self, store, record, interval, progress_fd):
        self.store = store
        self.record = record
        self.started = self.stage_started = time.monotonic()
        self.mutex = threading.Lock()
        self.stopped = threading.Event()
        self.interval = interval
        self.progress_fd = progress_fd
        self.failure = None
        self.thread = threading.Thread(target=self._heartbeat, daemon=True)

    def start(self):
        self.thread.start()

    def _save(self):
        now = time.monotonic()
        self.record["snapshot"].update(updatedAt=timestamp(), elapsedSeconds=now - self.started, stageElapsedSeconds=now - self.stage_started)
        self.store.write("rebuild.json", self.record)
        try:
            os.write(self.progress_fd, (json.dumps(event(self.record["snapshot"])) + "\n").encode())
        except (BrokenPipeError, BlockingIOError):
            # Progress must never keep the worker dependent on its SSH follower.
            pass

    def stage(self, stage):
        if stage not in STAGES:
            raise ValueError("Unknown rebuild progress stage")
        with self.mutex:
            if self.failure is not None:
                raise OSError("Rebuild progress could not be persisted") from self.failure
            if stage != self.record["snapshot"]["stage"]:
                self.stage_started = time.monotonic()
                self.record["snapshot"]["stage"] = stage
                self._save()

    def _heartbeat(self):
        while not self.stopped.wait(self.interval):
            with self.mutex:
                try:
                    self._save()
                except Exception as error:
                    self.failure = error
                    self.stopped.set()

    def finish(self, status, connection=None, *, error=None):
        self.stopped.set()
        self.thread.join()
        with self.mutex:
            if self.failure is not None:
                raise OSError("Rebuild progress could not be persisted") from self.failure
            snapshot = self.record["snapshot"]
            if status == "failed":
                snapshot["error"] = IDLE_ERROR if error == IDLE_ERROR else failure_message(snapshot["stage"])
            snapshot.update(status=status, stage="complete" if status == "succeeded" else status)
            self.stage_started = time.monotonic()
            if connection is not None:
                self.record["connection"] = connection
            self._save()
            self.store.write("result-" + snapshot["runId"] + ".json", self.record)
