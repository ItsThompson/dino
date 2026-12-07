import os
import shutil
from pathlib import Path

from common import DinoError, GIB
from host import preflight
from host_prerequisites import check_host, windows_free_bytes
from inspect_workspace import host_metrics, inspect
from workspace_readiness import runtime_checks, user_probe


def require_capacity(incus, config, *, creating_pool=False, wsl=False):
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
    required = (limits["poolGiB"] + 2) * GIB if creating_pool else 2 * GIB
    if creating_pool and metrics["incusDiskAvailableBytes"] < required:
        raise DinoError("Insufficient disk space on the Incus filesystem for loop pool")
    if wsl and windows_free_bytes(incus.runner) < required:
        raise DinoError("Insufficient Windows physical disk space for the WSL workspace")


def doctor(incus, config):
    checks = []
    result = {"host": host_metrics(), "workspace": None}
    installed = bool(shutil.which("incus"))
    checks.append({"name": "incus", "ok": installed, "detail": "installed" if installed else "bootstrap required"})
    policy_ready = False
    if installed:
        try:
            result = inspect(incus, config["instance"])
            state = preflight(incus, config, allow_previous=True)
            policy_ready = state["policy"] == "current"
            detail = "managed resources and quotas match" if policy_ready else "recognized previous Dino policy; explicit rebuild required for Docker support"
            checks.append({"name": "isolation", "ok": policy_ready, "detail": detail})
        except DinoError as error:
            checks.append({"name": "isolation", "ok": False, "detail": str(error)})
    prerequisites = None
    try:
        prerequisites = check_host(incus.runner, config)
        checks.append({"name": "host-capabilities", "ok": True, "detail": "systemd, Btrfs, AppArmor enforcement, cgroups, and supported Incus available"})
    except (DinoError, OSError) as error:
        checks.append({"name": "host-capabilities", "ok": False, "detail": str(error)})
    try:
        require_capacity(incus, config, wsl=bool(prerequisites and prerequisites["wsl"]) or config["gpu"] == "wsl-nvidia")
        checks.append({"name": "capacity", "ok": True, "detail": "CPU, RAM, filesystem space, and physical backing capacity available"})
    except (DinoError, OSError) as error:
        checks.append({"name": "capacity", "ok": False, "detail": str(error)})
    workspace = result["workspace"]
    if workspace is not None and workspace["status"] == "Running" and policy_ready:
        checks.extend(runtime_checks(incus, config))
        if config["rex"]["tailscale"]:
            try:
                incus.guest(config["instance"], user_probe(config["user"], 'rex_enabled=$(systemctl --user is-enabled rex.service)\ntest "$rex_enabled" = enabled\n"$HOME/.local/state/dino/toolbox/bin/rex" --autostart=false server tailscale pair --json >/dev/null'))
                checks.append({"name": "rex-tailscale", "ok": True, "detail": "Rex boot startup is enabled and native Tailscale HTTPS endpoint is ready"})
            except (DinoError, OSError):
                checks.append({"name": "rex-tailscale", "ok": False, "detail": "Rex native endpoint is not ready or boot startup is disabled; check rex.service enablement, rex server status, manual Tailscale enrollment, or pending startup flags"})
    elif config["gpu"] == "none":
        checks.append({"name": "gpu", "ok": True, "detail": "not applicable: target has no GPU capability"})
    ready = bool(workspace and workspace["status"] == "Running" and workspace["ready"] and all(check["ok"] for check in checks))
    if workspace is not None and not ready:
        workspace["ready"] = False
    detail = "ready" if ready else "workspace absent or required readiness checks failed; inspect diagnostics before rebuild"
    checks.append({"name": "workspace", "ok": ready, "detail": detail})
    result["checks"] = checks
    return result
