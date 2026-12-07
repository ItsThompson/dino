import fcntl
import os
import stat
from contextlib import contextmanager
from pathlib import Path

from common import DinoError, MARKER, NETWORK, POOL, PROFILE, PROJECT, require_owned
from host_policy import assert_shape, definitions, recognize_policy, upgrade_policy


def inventory(incus, config, desired=None):
    found = {}
    for collection, name, project, _ in desired or definitions(config):
        if project == PROJECT and ("projects", PROJECT) not in found:
            continue
        resources = incus.api("/1.0/" + collection + "?recursion=1", project=project)
        resource = next((item for item in resources if item["name"] == name), None)
        if resource is not None:
            require_owned(resource, collection + "/" + name)
            found[(collection, name)] = resource
    return found


def validate_bootstrap(incus, config):
    desired = definitions(config)
    existing = inventory(incus, config, desired)
    for collection, name, _, resource in desired:
        actual = existing.get((collection, name))
        if actual is not None:
            assert_shape(actual, resource, "profile" if collection == "profiles" else collection)
    if ("projects", PROJECT) in existing:
        validate_instances(incus, config)
    return existing


def bootstrap(incus, config):
    existing = validate_bootstrap(incus, config)
    for collection, name, project, desired in definitions(config):
        if (collection, name) not in existing:
            incus.api("/1.0/" + collection, method="POST", data=desired, project=project)
    return {"project": PROJECT, "network": NETWORK, "pool": POOL}


def validate_instances(incus, config):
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
    return instances


def preflight(incus, config, *, allow_previous=False):
    desired = definitions(config)
    found = inventory(incus, config, desired)
    instances = validate_instances(incus, config) if ("projects", PROJECT) in found else []
    index = recognize_policy(found, desired, has_instance=bool(instances), allow_previous=allow_previous, gpu=config["gpu"])
    mount = incus.runner.run(["findmnt", "-n", "-o", "FSTYPE,OPTIONS", "--mountpoint", "/var/lib/incus/storage-pools/" + POOL], check=False)
    fields = mount.stdout.split()
    if mount.code or len(fields) != 2 or fields[0] != "btrfs" or "user_subvol_rm_allowed" not in fields[1].split(","):
        raise DinoError("Managed Btrfs mount requires user_subvol_rm_allowed")
    if allow_previous:
        return {"ready": True, "policy": "current" if index == 3 else "previous"}
    return {"ready": True}


def upgrade_after_deletion(incus, config):
    desired = definitions(config)
    upgrade_policy(incus, config, inventory(incus, config, desired), desired)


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
