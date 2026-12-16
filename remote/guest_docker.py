import json
import os
import tempfile
from pathlib import Path

from guest_fs import SafeTree
from guest_runtime import command
from runtime_assets import (
    DOCKER_IMAGE, GPU_IMAGE, NVIDIA_KEY_FINGERPRINT, NVIDIA_KEY_URL, NVIDIA_REPOSITORY, TOOLKIT_VERSION,
)

APT_ENV = {
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "HOME": "/root",
    "LANG": "C.UTF-8",
    "DEBIAN_FRONTEND": "noninteractive",
}


def configure_docker(config, *, system_root=Path("/")):
    root = Path(system_root)
    uid, gid = os.getuid(), os.getgid()
    user = config["user"]
    command(["usermod", "--append", "--groups", "docker", user])
    SafeTree(root / "etc/docker", uid, gid).write(
        "daemon.json", json.dumps({"features": {"containerd-snapshotter": True}}).encode(), 0o644,
    )
    if config["gpu"] == "wsl-nvidia":
        configure_nvidia(user, system_root=root)
    command(["systemctl", "enable", "--now", "containerd", "docker"])
    # Apt can start Docker before its declared runtime and snapshotter settings exist.
    command(["systemctl", "restart", "docker"])
    image = GPU_IMAGE if config["gpu"] == "wsl-nvidia" else DOCKER_IMAGE
    command(["docker", "pull", image])


def configure_nvidia(user, *, system_root=Path("/")):
    root = Path(system_root)
    uid, gid = os.getuid(), os.getgid()
    command(["usermod", "--append", "--groups", "video", user])
    group_fields = command(["getent", "group", "video"]).strip().split(":")
    if len(group_fields) < 3 or group_fields[2] != "44":
        raise RuntimeError("WSL GPU requires the Ubuntu video group with GID 44")
    SafeTree(root / "etc/ld.so.conf.d", uid, gid).write("dino-wsl.conf", b"/usr/lib/wsl/lib\n", 0o644)
    command(["ldconfig", "-X"])
    bin_tree = SafeTree(root / "usr/local/bin", uid, gid)
    try:
        existing = bin_tree.readlink("nvidia-smi")
    except ValueError:
        raise RuntimeError("Unexpected nvidia-smi executable") from None
    if existing is None:
        bin_tree.write_symlink("nvidia-smi", "/usr/lib/wsl/lib/nvidia-smi")
    elif existing != "/usr/lib/wsl/lib/nvidia-smi":
        raise RuntimeError("Unexpected nvidia-smi executable")
    with tempfile.TemporaryDirectory(prefix="dino-nvidia-") as directory:
        key = Path(directory) / "nvidia.asc"
        command([
            "curl", "--fail", "--silent", "--show-error", "--location",
            "--proto", "=https", "--output", str(key), NVIDIA_KEY_URL,
        ])
        listing = command(["gpg", "--batch", "--with-colons", "--show-keys", str(key)])
        fingerprints = []
        pub_count = 0
        for line in listing.splitlines():
            fields = line.split(":")
            if line.startswith("pub:"):
                pub_count += 1
            elif line.startswith("fpr:") and len(fields) > 9:
                fingerprints.append(fields[9])
        if not fingerprints or fingerprints[0] != NVIDIA_KEY_FINGERPRINT or pub_count != 1:
            raise RuntimeError("Unexpected NVIDIA repository signing key")
        SafeTree(root / "usr/share/keyrings", uid, gid).write("dino-nvidia.asc", key.read_bytes(), 0o644)
    source = "deb [arch=amd64 signed-by=/usr/share/keyrings/dino-nvidia.asc] " + NVIDIA_REPOSITORY + " /\n"
    SafeTree(root / "etc/apt/sources.list.d", uid, gid).write("dino-nvidia.list", source.encode(), 0o644)
    command(["apt-get", "update"], env=APT_ENV)
    packages = ["nvidia-container-toolkit", "nvidia-container-toolkit-base", "libnvidia-container-tools", "libnvidia-container1"]
    command(
        ["apt-get", "install", "-y", "--no-install-recommends", *[package + "=" + TOOLKIT_VERSION for package in packages]],
        env=APT_ENV,
    )
    command(["nvidia-ctk", "runtime", "configure", "--runtime=docker"])
    command(["nvidia-ctk", "config", "--set", "nvidia-container-cli.load-kmods=false", "--in-place"])
