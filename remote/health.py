import os
import shutil
from pathlib import Path

from common import DinoError, GIB
from guest_scripts import readiness_probe
from host import preflight
from inspect_workspace import host_metrics, inspect


def require_capacity(incus, config, *, creating_pool=False):
    metrics = host_metrics()
    limits = config["limits"]
    if metrics["memoryTotalBytes"] < limits["memoryGiB"] * GIB + 512 * 1024 ** 2:
        raise DinoError("Host needs more RAM than the workspace limit")
    if (os.cpu_count() or 0) < limits["cpus"]:
        raise DinoError("Host has fewer CPUs than the workspace limit")
    controllers = Path("/sys/fs/cgroup/cgroup.controllers").read_text().split()
    if not {"cpu", "memory"}.issubset(controllers):
        raise DinoError("Host cgroup v2 CPU and memory controllers required")
    if metrics["diskAvailableBytes"] < 2 * GIB:
        raise DinoError("Insufficient disk space on the host root filesystem")
    if creating_pool and metrics["incusDiskAvailableBytes"] < (limits["poolGiB"] + 2) * GIB:
        raise DinoError("Insufficient disk space on the Incus filesystem for loop pool")


def doctor(incus, config):
    checks = []
    result = {"host": host_metrics(), "workspace": None}
    installed = bool(shutil.which("incus"))
    checks.append({"name": "incus", "ok": installed, "detail": "installed" if installed else "bootstrap required"})
    if installed:
        try:
            result = inspect(incus, config["instance"])
            preflight(incus, config)
            checks.append({"name": "isolation", "ok": True, "detail": "managed resources and quotas match"})
        except DinoError as error:
            checks.append({"name": "isolation", "ok": False, "detail": str(error)})
    try:
        require_capacity(incus, config)
        checks.append({"name": "capacity", "ok": True, "detail": "CPU, RAM, and cgroup v2 available"})
    except (DinoError, OSError):
        checks.append({"name": "capacity", "ok": False, "detail": "host capacity or cgroup v2 insufficient"})
    workspace = result["workspace"]
    if workspace is not None and workspace["status"] == "Running":
        try:
            incus.guest(config["instance"], readiness_probe(config["user"]))
            checks.append({"name": "tools-and-rex", "ok": True, "detail": "tools found, process signaling works, and Rex server responds"})
        except DinoError:
            checks.append({"name": "tools-and-rex", "ok": False, "detail": "guest tools, process signaling, or Rex server unavailable"})
            workspace["ready"] = False
    ready = workspace is not None and workspace["status"] == "Running" and workspace["ready"]
    if workspace is None:
        detail = "workspace absent; run rebuild"
    elif workspace["status"] != "Running":
        detail = "workspace is not running"
    elif not workspace["ready"]:
        detail = "workspace provisioning or readiness check incomplete"
    else:
        detail = "ready"
    checks.append({"name": "workspace", "ok": ready, "detail": detail})
    result["checks"] = checks
    return result
