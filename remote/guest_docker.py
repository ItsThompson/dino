import json
import os
import tempfile
from pathlib import Path

from guest_fs import safe_write
from guest_runtime import command
from runtime_assets import DOCKER_IMAGE, GPU_IMAGE, NVIDIA_KEY_FINGERPRINT, NVIDIA_KEY_URL, NVIDIA_REPOSITORY, TOOLKIT_VERSION


def configure_docker(config):
    user = config["user"]
    command(["usermod", "--append", "--groups", "docker", user])
    safe_write(Path("/etc/docker"), "daemon.json", json.dumps({"features": {"containerd-snapshotter": True}}).encode(), 0, 0, 0o644)
    if config["gpu"] == "wsl-nvidia":
        configure_nvidia(user)
    command(["systemctl", "enable", "--now", "containerd", "docker"])
    # Apt can start Docker before its declared runtime and snapshotter settings exist.
    command(["systemctl", "restart", "docker"])
    image = GPU_IMAGE if config["gpu"] == "wsl-nvidia" else DOCKER_IMAGE
    command(["docker", "pull", image])


def configure_nvidia(user):
    command(["usermod", "--append", "--groups", "video", user])
    if command(["getent", "group", "video"]).split(":")[2] != "44":
        raise RuntimeError("WSL GPU requires the Ubuntu video group with GID 44")
    safe_write(Path("/etc/ld.so.conf.d"), "dino-wsl.conf", b"/usr/lib/wsl/lib\n", 0, 0, 0o644)
    command(["ldconfig", "-X"])
    link = Path("/usr/local/bin/nvidia-smi")
    if link.exists() or link.is_symlink():
        if not link.is_symlink() or os.readlink(link) != "/usr/lib/wsl/lib/nvidia-smi":
            raise RuntimeError("Unexpected nvidia-smi executable")
    else:
        link.symlink_to("/usr/lib/wsl/lib/nvidia-smi")
    with tempfile.TemporaryDirectory(prefix="dino-nvidia-") as directory:
        key = Path(directory) / "nvidia.asc"
        command(["curl", "--fail", "--silent", "--show-error", "--location", "--proto", "=https", "--output", str(key), NVIDIA_KEY_URL])
        listing = command(["gpg", "--batch", "--with-colons", "--show-keys", str(key)])
        fingerprints = [line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:")]
        if not fingerprints or fingerprints[0] != NVIDIA_KEY_FINGERPRINT or sum(line.startswith("pub:") for line in listing.splitlines()) != 1:
            raise RuntimeError("Unexpected NVIDIA repository signing key")
        safe_write(Path("/usr/share/keyrings"), "dino-nvidia.asc", key.read_bytes(), 0, 0, 0o644)
    source = "deb [arch=amd64 signed-by=/usr/share/keyrings/dino-nvidia.asc] " + NVIDIA_REPOSITORY + " /\n"
    safe_write(Path("/etc/apt/sources.list.d"), "dino-nvidia.list", source.encode(), 0, 0, 0o644)
    command(["apt-get", "update"])
    packages = ["nvidia-container-toolkit", "nvidia-container-toolkit-base", "libnvidia-container-tools", "libnvidia-container1"]
    command(["apt-get", "install", "-y", "--no-install-recommends", *[package + "=" + TOOLKIT_VERSION for package in packages]])
    command(["nvidia-ctk", "runtime", "configure", "--runtime=docker"])
    command(["nvidia-ctk", "config", "--set", "nvidia-container-cli.load-kmods=false", "--in-place"])
