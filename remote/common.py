import copy
import json
import subprocess
from dataclasses import dataclass

from command_capture import ProgressCaptureFailure, capture

PROJECT = "dino"
NETWORK = "dino0"
NIC = "eth0"
POOL = "dino"
PROFILE = "dino"
OWNER = "dino-v1"
MARKER = "user.dino.owner"
GIB = 1024 ** 3


class DinoError(Exception):
    pass


class ForeignResourceError(DinoError):
    pass


class ProgressCaptureError(DinoError):
    pass


class RollbackError(RuntimeError):
    pass


@dataclass
class Result:
    code: int
    stdout: str = ""


class Runner:
    def __init__(self, *, lock_fd=None, progress=None):
        self._lock_fd = lock_fd
        self.progress = progress or (lambda stage: None)

    @property
    def lock_fd(self):
        return self._lock_fd

    def with_lock(self, lock_fd):
        if type(self) is Runner:
            return Runner(lock_fd=lock_fd, progress=self.progress)
        clone = copy.copy(self)
        clone._lock_fd = lock_fd
        return clone

    def stage(self, stage):
        self.progress(stage)

    def run(self, args, *, input_text=None, check=True, timeout=1800, guest_progress=False):
        environment = {
            "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "HOME": "/root", "LANG": "C.UTF-8", "DEBIAN_FRONTEND": "noninteractive",
        }
        try:
            result = capture(args, input_text=input_text, environment=environment,
                             timeout=timeout, lock_fd=self._lock_fd,
                             progress=self.progress if guest_progress else (lambda stage: None))
        except ProgressCaptureFailure as error:
            raise ProgressCaptureError(str(error)) from error.__cause__
        except (OSError, subprocess.TimeoutExpired):
            raise DinoError("Command could not complete: " + args[0]) from None
        if check and result.returncode:
            # Subprocess output can contain credential helper errors or secret stdin.
            raise DinoError("Command failed: " + args[0])
        return Result(result.returncode, result.stdout)

    def json(self, args):
        result = self.run(args)
        try:
            return json.loads(result.stdout)
        except (ValueError, TypeError):
            raise DinoError("Invalid JSON from " + args[0]) from None


class Incus:
    def __init__(self, runner):
        self.runner = runner

    def api(self, path, *, method="GET", data=None, project=PROJECT, raw=False):
        separator = "&" if "?" in path else "?"
        url = path + separator + "project=" + project
        args = ["incus", "--force-local", "query", "--wait", "--request", method]
        if data is not None:
            # Incus 6.0 has no stdin support for query data. Only nonsecret resource metadata uses this path.
            args += ["--data", json.dumps(data)]
        if raw:
            args.append("--raw")
        args.append(url)
        result = self.runner.run(args)
        if not result.stdout.strip():
            return None
        try:
            return json.loads(result.stdout)
        except ValueError:
            raise DinoError("Invalid Incus response") from None

    def command(self, *args, input_text=None, guest_progress=False):
        return self.runner.run(
            ["incus", "--force-local", "--project", PROJECT, *args], input_text=input_text,
            guest_progress=guest_progress,
        )

    def instance(self, name):
        instances = self.api("/1.0/instances?recursion=1")
        return next((item for item in instances if item["name"] == name), None)

    def guest(self, name, script, data=None, *, guest_progress=False):
        return self.command(
            "exec", name, "--mode=non-interactive", "--", "python3", "-c", script,
            input_text=json.dumps(data) if data is not None else None,
            guest_progress=guest_progress,
        )


def require_owned(resource, label):
    if resource.get("config", {}).get(MARKER) != OWNER:
        raise ForeignResourceError("Refusing foreign " + label)
