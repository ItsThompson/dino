import ipaddress
import json
import shutil
from pathlib import Path

from common import PROJECT, require_owned


def pool_filesystem_path():
    path = Path("/var/lib/incus/disks")
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def host_metrics():
    memory = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, value = line.split(":", 1)
        memory[key] = int(value.split()[0]) * 1024
    disk = shutil.disk_usage("/")
    storage_path = pool_filesystem_path()
    storage_disk = shutil.disk_usage(storage_path)
    return {
        "memoryTotalBytes": memory["MemTotal"],
        "memoryAvailableBytes": memory["MemAvailable"],
        "diskTotalBytes": disk.total, "diskAvailableBytes": disk.free,
        "incusStoragePath": str(storage_path), "incusDiskTotalBytes": storage_disk.total,
        "incusDiskAvailableBytes": storage_disk.free,
    }


def private_ipv4(state):
    for name, interface in state.get("network", {}).items():
        if name == "lo":
            continue
        for address in interface.get("addresses", []):
            if address.get("family") != "inet" or address.get("scope") != "global":
                continue
            try:
                candidate = ipaddress.IPv4Address(address["address"])
            except (ValueError, KeyError):
                continue
            if candidate.is_private and not candidate.is_loopback and not candidate.is_link_local:
                return str(candidate)
    return None


def inspect(incus, name):
    result = {"host": host_metrics(), "workspace": None}
    if not shutil.which("incus"):
        return result
    projects = incus.api("/1.0/projects?recursion=1", project="default")
    project = next((p for p in projects if p["name"] == PROJECT), None)
    if project is None:
        return result
    require_owned(project, "project")
    instance = incus.instance(name)
    if instance is None:
        return result
    require_owned(instance, "instance")
    state = incus.api("/1.0/instances/" + name + "/state")
    disk = state.get("disk", {}).get("root", {})
    config = instance.get("config", {})
    result["workspace"] = {
        "name": name, "status": state["status"],
        "memoryBytes": state.get("memory", {}).get("usage", 0),
        "diskBytes": disk.get("usage", 0), "ipv4": private_ipv4(state),
        "ready": config.get("user.dino.ready") == "true" and state["status"] == "Running",
    }
    return result


def repositories(incus, name, user):
    instance = incus.instance(name)
    if instance is None:
        return {"repositories": []}
    require_owned(instance, "instance")
    script = '''import json, os
from pathlib import Path
root = Path(HOME) / "code"
found = []
for directory, children, files in os.walk(root, followlinks=False):
    if ".git" in children or ".git" in files:
        found.append(str(Path(directory).resolve()))
        children[:] = []
    else:
        children[:] = [name for name in children if not name.startswith(".")]
print(json.dumps(sorted(found)))
'''
    script = script.replace("HOME", repr("/home/" + user))
    return {"repositories": json.loads(incus.guest(name, script).stdout)}
