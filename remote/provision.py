import re
import platform
import time
from pathlib import Path

from common import DinoError, MARKER, OWNER, PROFILE
from guest_scripts import NIX_INSTALL_URL, PROFILE as PROFILE_SCRIPT, READINESS, install_script, readiness_probe
from host import preflight
from inspect_workspace import private_ipv4


def await_address(incus, name, attempts=90):
    for _ in range(attempts):
        state = incus.api("/1.0/instances/" + name + "/state")
        address = private_ipv4(state)
        if address:
            return address
        time.sleep(2)
    raise DinoError("Workspace DHCP address did not become available")


def resolve_image(incus, reference):
    remote, alias = reference.split(":", 1)
    images = incus.runner.json(["incus", "--force-local", "--project", "dino", "image", "list", remote + ":", alias, "--format=json"])
    architecture = {"arm64": "aarch64", "amd64": "x86_64"}.get(platform.machine(), platform.machine())
    matches = []
    for image in images:
        if image.get("type") != "container" or image.get("architecture") != architecture:
            continue
        architecture_alias = image.get("properties", {}).get("architecture", "")
        names = {alias, alias + "/" + architecture_alias}
        if any(item.get("name") in names for item in image.get("aliases", [])):
            matches.append(image)
    if len(matches) != 1:
        raise DinoError("Expected one matching Ubuntu container image for the host architecture")
    return matches[0]


def rebuild(incus, request):
    config = request["config"]
    preflight(incus, config)
    image = resolve_image(incus, config["image"])
    fingerprint = image.get("fingerprint", "")
    if not re.fullmatch(r"[a-f0-9]{64}", fingerprint):
        raise DinoError("Invalid image fingerprint")
    incus.command("image", "copy", "images:" + fingerprint, "local:")
    name = config["instance"]
    if incus.instance(name) is not None:
        incus.command("delete", name, "--force")
    incus.command("init", fingerprint, name, "--profile", PROFILE, "--config", MARKER + "=" + OWNER)
    incus.command("start", name)
    address = await_address(incus, name)
    incus.command("exec", name, "--env", "DEBIAN_FRONTEND=noninteractive", "--", "apt-get", "update")
    incus.command("exec", name, "--env", "DEBIAN_FRONTEND=noninteractive", "--", "apt-get", "install", "-y", "--no-install-recommends", "sudo", "openssh-server", "curl", "ca-certificates", "xz-utils", "git", "python3-minimal", "dbus-user-session")
    payload = {
        **request, "profileScript": PROFILE_SCRIPT, "installerUrl": NIX_INSTALL_URL,
        "installScript": install_script(config["pi"]["repository"], config["pi"]["branch"]),
        "readinessScript": READINESS,
    }
    guest_source = Path(__file__).with_name("guest.py").read_text()
    incus.guest(name, guest_source, payload)
    incus.guest(name, readiness_probe(config["user"]))
    home = "/home/" + config["user"]
    git_command = ["/usr/sbin/runuser", "--user", config["user"], "--", home + "/.local/bin/git", "-C", home + "/.pi", "rev-parse", "HEAD"]
    commit_script = "import subprocess; print(subprocess.check_output(" + repr(git_command) + ", text=True).strip())"
    commit = incus.guest(name, commit_script).stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise DinoError("Invalid Pi commit")
    key_script = "from pathlib import Path; print(Path('/etc/ssh/ssh_host_ed25519_key.pub').read_text().strip())"
    host_key = incus.guest(name, key_script).stdout.strip()
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]+={0,2}(?: [^\r\n]*)?", host_key):
        raise DinoError("Invalid workspace SSH host key")
    incus.command("config", "set", name, "user.dino.ready=true")
    return {"ipv4": address, "hostKey": host_key, "piCommit": commit}
