import copy

from common import DinoError, MARKER, NETWORK, NIC, OWNER, POOL, PROFILE, PROJECT
from gpu_capability import gpu_policy

OLD_APPARMOR = "signal peer=@{profile_name}//&unconfined,\nptrace (trace,tracedby,read,readby) peer=@{profile_name}//&unconfined,"


def definitions(config):
    limits = config["limits"]
    profile_config = {
        MARKER: OWNER, "limits.cpu": str(limits["cpus"]),
        "limits.memory": str(limits["memoryGiB"]) + "GiB",
        "security.privileged": "false", "security.nesting": "true",
        "security.idmap.isolated": "true", "boot.autostart": "true",
    }
    project_config = {
        MARKER: OWNER, "features.images": "false", "features.profiles": "true",
        "features.storage.volumes": "true", "features.storage.buckets": "true", "features.networks": "false",
        "restricted": "true", "restricted.containers.privilege": "isolated",
        "restricted.containers.nesting": "allow", "restricted.containers.lowlevel": "block",
        "restricted.virtual-machines.lowlevel": "block",
        "restricted.devices.disk": "block", "restricted.devices.nic": "managed",
        "restricted.networks.access": NETWORK, "limits.instances": "1",
        "limits.containers": "1", "limits.virtual-machines": "0",
        "limits.cpu": str(limits["cpus"]), "limits.memory": profile_config["limits.memory"],
        "limits.disk": str(limits["diskGiB"]) + "GiB",
    }
    devices = {
        "root": {"type": "disk", "path": "/", "pool": POOL, "size": str(limits["diskGiB"]) + "GiB"},
        NIC: {"type": "nic", "network": NETWORK, "name": NIC},
    }
    gpu_devices, gpu_restrictions = gpu_policy(config)
    devices.update(gpu_devices)
    project_config.update(gpu_restrictions)
    return [
        ("storage-pools", POOL, "default", {"name": POOL, "driver": "btrfs", "config": {
            MARKER: OWNER, "size": str(limits["poolGiB"]) + "GiB", "btrfs.mount_options": "user_subvol_rm_allowed",
        }}),
        # Bridge networks belong to the default project; network separation requires OVN.
        ("networks", NETWORK, "default", {"name": NETWORK, "type": "bridge", "config": {
            MARKER: OWNER, "ipv4.address": "auto", "ipv4.nat": "true", "ipv6.address": "none",
        }}),
        ("projects", PROJECT, "default", {"name": PROJECT, "config": project_config}),
        ("profiles", PROFILE, PROJECT, {"name": PROFILE, "config": profile_config, "devices": devices}),
    ]


def assert_shape(resource, desired, label):
    for key in ("driver", "type", "devices"):
        if key in desired and resource.get(key) != desired[key]:
            raise DinoError("Unsafe or changed " + label + ": " + key)
    actual = resource.get("config", {})
    if label == "storage-pools" and actual.get("source") != "/var/lib/incus/disks/dino.img":
        raise DinoError("Refusing pool that is not the managed loop file")
    for key, value in desired["config"].items():
        if key == "ipv4.address":
            if actual.get(key) in (None, "", "none"):
                raise DinoError("Invalid network IPv4 address")
            continue
        if actual.get(key) != value:
            raise DinoError("Unsafe or changed " + label + ": " + key)
    extra = set(actual) - set(desired["config"])
    permitted = {"source"} if label == "storage-pools" else set()
    if extra - permitted:
        raise DinoError("Unexpected " + label + " configuration")


def policy_states(desired):
    current_project, current_profile = desired[-2][3], desired[-1][3]
    old_project, old_profile = copy.deepcopy(current_project), copy.deepcopy(current_profile)
    old_project["config"].update({
        "restricted.containers.nesting": "block", "restricted.containers.lowlevel": "allow",
        "restricted.virtual-machines.lowlevel": "allow",
    })
    old_profile["config"].update({"security.nesting": "false", "raw.apparmor": OLD_APPARMOR})
    old_profile["config"].pop("boot.autostart")
    transition = copy.deepcopy(old_project)
    transition["config"]["restricted.containers.nesting"] = "allow"
    return [(old_project, old_profile), (transition, old_profile), (transition, current_profile), (current_project, current_profile)]


def recognize_policy(found, desired, *, has_instance, allow_previous, gpu):
    for collection, name, _, resource in desired:
        actual = found.get((collection, name))
        if actual is None:
            raise DinoError("Bootstrap required: missing " + collection + "/" + name)
        if collection not in {"projects", "profiles"}:
            assert_shape(actual, resource, collection)
    states = policy_states(desired)
    candidates = [3] if gpu != "none" else [3, 0, 1, 2]
    for index in candidates:
        project, profile = states[index]
        try:
            assert_shape(found[("projects", PROJECT)], project, "projects")
            assert_shape(found[("profiles", PROFILE)], profile, "profile")
        except DinoError:
            continue
        if index in {1, 2} and has_instance:
            raise DinoError("Unsafe partial policy upgrade with an existing instance")
        if index != 3 and not allow_previous:
            raise DinoError("Previous Dino policy requires explicit rebuild for Docker support")
        return index
    if gpu == "wsl-nvidia":
        actual_driver = found[("profiles", PROFILE)].get("devices", {}).get("wsl-driver", {})
        expected_driver = desired[-1][3]["devices"]["wsl-driver"]
        if actual_driver.get("source") != expected_driver["source"]:
            raise DinoError("WSL GPU source differs from the managed profile after a possible Windows driver update; review the driver path before any rebuild")
    raise DinoError("Unsafe or changed managed project/profile policy")


def upgrade_policy(incus, config, found, desired):
    if incus.api("/1.0/instances?recursion=1"):
        raise DinoError("Policy upgrade requires an empty managed project")
    index = recognize_policy(found, desired, has_instance=False, allow_previous=True, gpu=config["gpu"])
    states = policy_states(desired)
    for next_index in range(index + 1, len(states)):
        project, profile = states[next_index]
        if next_index == 2:
            incus.api("/1.0/profiles/" + PROFILE, method="PUT", data={"config": profile["config"], "devices": profile["devices"]})
        else:
            incus.api("/1.0/projects/" + PROJECT, method="PUT", data={"config": project["config"]}, project="default")
