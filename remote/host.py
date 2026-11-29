import fcntl
import os
import stat
from contextlib import contextmanager
from pathlib import Path

from common import DinoError, MARKER, NETWORK, OWNER, POOL, PROFILE, PROJECT, require_owned


def definitions(config):
    limits = config["limits"]
    profile_config = {
        MARKER: OWNER, "limits.cpu": str(limits["cpus"]),
        "limits.memory": str(limits["memoryGiB"]) + "GiB",
        "security.privileged": "false", "security.nesting": "false",
        "security.idmap.isolated": "true",
        # Ubuntu's stacked unconfined labels must retain same-container signal and ptrace permissions.
        "raw.apparmor": "signal peer=@{profile_name}//&unconfined,\n"
                        "ptrace (trace,tracedby,read,readby) peer=@{profile_name}//&unconfined,",
    }
    project_config = {
        MARKER: OWNER, "features.images": "false", "features.profiles": "true",
        "features.storage.volumes": "true", "features.networks": "false",
        "restricted": "true", "restricted.containers.privilege": "isolated",
        "restricted.containers.nesting": "block", "restricted.containers.lowlevel": "allow",
        # Profiles are checked against both types, even though this project forbids VMs.
        "restricted.virtual-machines.lowlevel": "allow",
        "restricted.devices.disk": "block", "restricted.devices.nic": "managed",
        "restricted.networks.access": NETWORK, "limits.instances": "1",
        "limits.containers": "1", "limits.virtual-machines": "0",
        "limits.cpu": str(limits["cpus"]), "limits.memory": profile_config["limits.memory"],
        "limits.disk": str(limits["diskGiB"]) + "GiB",
    }
    devices = {
        "root": {"type": "disk", "path": "/", "pool": POOL,
                 "size": str(limits["diskGiB"]) + "GiB"},
        "eth0": {"type": "nic", "network": NETWORK, "name": "eth0"},
    }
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


def inventory(incus, config):
    found = {}
    for collection, name, project, desired in definitions(config):
        if project == PROJECT and ("projects", PROJECT) not in found:
            continue
        resources = incus.api("/1.0/" + collection + "?recursion=1", project=project)
        resource = next((item for item in resources if item["name"] == name), None)
        if resource is not None:
            require_owned(resource, collection + "/" + name)
            found[(collection, name)] = resource
    return found


def assert_shape(resource, desired, label):
    for key in ("driver", "type", "devices"):
        if key in desired and resource.get(key) != desired[key]:
            raise DinoError("Unsafe or changed " + label + ": " + key)
    actual_config = resource.get("config", {})
    if label == "storage-pools" and actual_config.get("source") != "/var/lib/incus/disks/dino.img":
        raise DinoError("Refusing pool that is not the managed loop file")
    for key, value in desired["config"].items():
        if key == "ipv4.address":
            if actual_config.get(key) in (None, "", "none"):
                raise DinoError("Invalid network IPv4 address")
            continue
        if key == "btrfs.mount_options" and key not in actual_config:
            raise DinoError("Unsafe pool mount options")
        if actual_config.get(key) != value:
            raise DinoError("Unsafe or changed " + label + ": " + key)
    extra = set(actual_config) - set(desired["config"])
    if label == "profile" and extra:
        raise DinoError("Unexpected profile configuration")
    if label == "projects" and any(key.startswith("restricted.") for key in extra):
        raise DinoError("Unexpected project restrictions")
    if label == "networks" and extra:
        raise DinoError("Unexpected network configuration")


def bootstrap(incus, config):
    existing = inventory(incus, config)
    for collection, name, project, desired in definitions(config):
        resource = existing.get((collection, name))
        if resource is not None:
            assert_shape(resource, desired, "profile" if collection == "profiles" else collection)
    for collection, name, project, desired in definitions(config):
        if (collection, name) not in existing:
            incus.api("/1.0/" + collection, method="POST", data=desired, project=project)
    return {"project": PROJECT, "network": NETWORK, "pool": POOL}


def preflight(incus, config):
    found = inventory(incus, config)
    for collection, name, project, desired in definitions(config):
        resource = found.get((collection, name))
        if resource is None:
            raise DinoError("Bootstrap required: missing " + collection + "/" + name)
        assert_shape(resource, desired, "profile" if collection == "profiles" else collection)
    instances = incus.api("/1.0/instances?recursion=1")
    for instance in instances:
        require_owned(instance, "instance")
        if instance["name"] != config["instance"]:
            raise DinoError("Another managed instance exists in project")
        if instance.get("type") != "container":
            raise DinoError("Refusing to delete a non-container instance")
        if instance.get("profiles") != [PROFILE] or instance.get("devices"):
            raise DinoError("Unsafe instance profile or devices")
        allowed = {MARKER, "user.dino.ready"}
        extra = [key for key in instance.get("config", {}) if key not in allowed and not key.startswith(("volatile.", "image."))]
        if extra:
            raise DinoError("Unexpected instance configuration")
    return {"ready": True}


def install_host(runner):
    os_release = Path("/etc/os-release").read_text()
    if 'ID=ubuntu' not in os_release and 'ID="ubuntu"' not in os_release:
        raise DinoError("Bootstrap requires an Ubuntu host")
    runner.run(["apt-get", "update"])
    runner.run(["apt-get", "install", "-y", "--no-install-recommends", "incus", "btrfs-progs", "uidmap", "dnsmasq-base", "nftables", "kmod"])
    runner.run(["modprobe", "btrfs"])
    runner.run(["systemctl", "enable", "--now", "incus"])


@contextmanager
def host_lock(directory=Path("/var/lib/dino"), owner_uid=0):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != owner_uid:
        raise DinoError("Unsafe controller state directory")
    os.chmod(directory, 0o700)
    fd = os.open(str(directory / "host.lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if info.st_uid != owner_uid or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise DinoError("Unsafe controller lock")
        os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)
