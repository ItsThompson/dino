import re
import platform
import time

from common import DinoError, MARKER, OWNER, PROFILE
from guest_bundle import apply_guest
from guest_scripts import NIX_INSTALL_URL, PROFILE as PROFILE_SCRIPT, READINESS, install_script
from host import preflight, upgrade_after_deletion
from inspect_workspace import private_ipv4
from workspace_readiness import require_confinement, require_readiness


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
    preflight(incus, config, allow_previous=True)
    incus.runner.stage("fetching-image")
    image = resolve_image(incus, config["image"])
    fingerprint = image.get("fingerprint", "")
    if not re.fullmatch(r"[a-f0-9]{64}", fingerprint):
        raise DinoError("Invalid image fingerprint")
    incus.command("image", "copy", "images:" + fingerprint, "local:")
    name = config["instance"]
    preflight(incus, config, allow_previous=True)
    if incus.instance(name) is not None:
        incus.runner.stage("deleting-workspace")
        incus.command("delete", name, "--force")
    try:
        return provision_replacement(incus, request, fingerprint)
    except DinoError as error:
        raise DinoError(config["target"] + "/" + name + " is unavailable after rebuild failure; fix the reported issue and retry rebuild. " + str(error)) from error


def provision_replacement(incus, request, fingerprint):
    config = request["config"]
    name = config["instance"]
    incus.runner.stage("configuring-policy")
    upgrade_after_deletion(incus, config)
    incus.runner.stage("creating-workspace")
    incus.command("init", fingerprint, name, "--profile", PROFILE, "--config", MARKER + "=" + OWNER)
    incus.runner.stage("starting-workspace")
    incus.command("start", name)
    incus.runner.stage("waiting-network")
    address = await_address(incus, name)
    incus.runner.stage("checking-confinement")
    require_confinement(incus, config)
    incus.runner.stage("installing-packages")
    incus.command("exec", name, "--env", "DEBIAN_FRONTEND=noninteractive", "--", "apt-get", "update")
    incus.command("exec", name, "--env", "DEBIAN_FRONTEND=noninteractive", "--", "apt-get", "install", "-y", "--no-install-recommends", "sudo", "openssh-server", "curl", "ca-certificates", "xz-utils", "git", "python3-minimal", "dbus-user-session", "docker.io", "apparmor", "gnupg")
    payload = {
        **request, "profileScript": PROFILE_SCRIPT, "installerUrl": NIX_INSTALL_URL,
        "installScript": install_script(),
        "readinessScript": READINESS,
    }
    apply_guest(incus, name, payload)
    incus.runner.stage("checking-readiness")
    require_readiness(incus, config)
    incus.runner.stage("publishing-connection")
    key_script = "from pathlib import Path; print(Path('/etc/ssh/ssh_host_ed25519_key.pub').read_text().strip())"
    host_key = incus.guest(name, key_script).stdout.strip()
    if not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]+={0,2}(?: [^\r\n]*)?", host_key):
        raise DinoError("Invalid workspace SSH host key")
    incus.command("config", "set", name, "user.dino.ready=true")
    return {"ipv4": address, "hostKey": host_key}
