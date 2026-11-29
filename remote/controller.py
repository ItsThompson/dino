import os

from common import DinoError, Incus, POOL, Runner
from health import doctor, require_capacity
from host import bootstrap, host_lock, install_host, inventory, preflight
from inspect_workspace import inspect, repositories
from provision import rebuild
from reload_workspace import reload
from update_lock import update
from validation import validate


def dispatch(request, runner=None):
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
    if operation == "preflight":
        require_capacity(incus, config)
        return preflight(incus, config)
    if os.geteuid() != 0:
        raise DinoError("Host initialization requires root or sudo -n")
    with host_lock():
        if operation == "update":
            return update(incus, request)
        if operation == "reload":
            return reload(incus, request)
        if operation == "bootstrap":
            require_capacity(incus, config)
            install_host(runner)
            existing = inventory(incus, config)
            require_capacity(incus, config, creating_pool=("storage-pools", POOL) not in existing)
            return bootstrap(incus, config)
        require_capacity(incus, config)
        return rebuild(incus, request)
