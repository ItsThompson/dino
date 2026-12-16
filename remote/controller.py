import os
import shutil
from contextlib import nullcontext

from common import DinoError, Incus, POOL, Runner
from health import doctor, require_capacity
from host import bootstrap, host_lock, preflight, validate_bootstrap
from host_prerequisites import check_host, prepare_host
from inspect_workspace import inspect, repositories
from provision import rebuild
from reload_workspace import reload
from update_lock import update
from validation import validate


def dispatch(request, runner=None, *, validated=False):
    if not validated:
        validate(request)
    runner = runner or Runner()
    incus = Incus(runner)
    config = request["config"]
    operation = request["operation"]
    if operation == "status":
        return inspect(incus, config["instance"])
    if operation == "doctor":
        return doctor(incus, config)
    if operation == "repos":
        state = inspect(incus, config["instance"])
        if state["workspace"] is None:
            return {"repositories": []}
        return repositories(incus, config["instance"], config["user"])
    if operation == "rebuild-status":
        raise DinoError("rebuild-status must run through DurableJobs")
    if os.geteuid() != 0:
        raise DinoError("Host initialization requires root or sudo -n")
    inherited_lock = getattr(runner, "lock_fd", None)
    with (nullcontext(inherited_lock) if inherited_lock is not None else host_lock()) as lock_fd:
        locked_runner = runner if inherited_lock is not None or not hasattr(runner, "with_lock") else runner.with_lock(lock_fd)
        return dispatch_locked(request, locked_runner, Incus(locked_runner))


def dispatch_locked(request, runner, incus):
    config = request["config"]
    operation = request["operation"]
    if operation == "preflight":
        preflight(incus, config, allow_previous=True)
        capabilities = check_host(runner, config, allow_package_upgrade=True)
        require_capacity(incus, config, wsl=capabilities["wsl"])
        return {"ready": True}
    if operation == "update":
        return update(incus, request)
    if operation == "reload":
        return reload(incus, request)
    if operation == "bootstrap":
        existing = validate_bootstrap(incus, config) if shutil.which("incus") else {}
        creating_pool = ("storage-pools", POOL) not in existing
        require_capacity(incus, config, creating_pool=creating_pool, wsl=config["gpu"] == "wsl-nvidia")
        capabilities = prepare_host(runner, config)
        # Recheck resources after package installation and daemon startup.
        existing = validate_bootstrap(incus, config)
        require_capacity(incus, config, creating_pool=("storage-pools", POOL) not in existing, wsl=capabilities["wsl"])
        return bootstrap(incus, config)
    runner.stage("checking-host")
    preflight(incus, config, allow_previous=True)
    capabilities = check_host(runner, config, allow_package_upgrade=True)
    require_capacity(incus, config, wsl=capabilities["wsl"])
    runner.stage("preparing-host")
    prepare_host(runner, config)
    return rebuild(incus, request)
