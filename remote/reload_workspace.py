from common import DinoError, require_owned
from guest_bundle import apply_guest
from host import preflight
from host_prerequisites import check_host
from workspace_readiness import require_confinement


def reload(incus, request):
    config = request["config"]
    preflight(incus, config)
    name = config["instance"]
    instance = incus.instance(name)
    if instance is None:
        raise DinoError("Reload requires an existing running workspace")
    require_owned(instance, "workspace")
    state = incus.api("/1.0/instances/" + name + "/state")
    if state.get("status") != "Running" or instance["config"].get("user.dino.ready") != "true":
        raise DinoError("Reload requires a ready running workspace")
    check_host(incus.runner, config)
    require_confinement(incus, config)
    return apply_guest(incus, name, request)
