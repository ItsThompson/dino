import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fixtures import rebuild_request
from guest_docker import configure_docker
from runtime_assets import GPU_IMAGE, NVIDIA_KEY_FINGERPRINT, TOOLKIT_VERSION


class GuestDockerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        for relative in ["etc/docker", "etc/ld.so.conf.d", "usr/local/bin", "usr/share/keyrings", "etc/apt/sources.list.d"]:
            (self.root / relative).mkdir(parents=True)
        self.calls = []
        self.fingerprint = NVIDIA_KEY_FINGERPRINT
        def execute(args, **kwargs):
            self.calls.append(args)
            output = ""
            if args[0] == "curl":
                Path(args[args.index("--output") + 1]).write_text("verified key data")
            if args[0] == "gpg":
                output = "pub:::::::::\nfpr:::::::::" + self.fingerprint + ":\n"
            if args[:2] == ["getent", "group"]:
                output = "video:x:44:dev\n"
            return subprocess.CompletedProcess(args, 0, stdout=output, stderr="")
        def filesystem_path(value):
            path = str(value)
            return self.root / path.lstrip("/") if path.startswith(("/etc/", "/usr/")) else Path(value)
        for context in [patch("guest_runtime.subprocess.run", side_effect=execute), patch("guest_docker.Path", side_effect=filesystem_path),
                        patch("os.fchown"), patch("os.chown")]:
            context.start()
            self.addCleanup(context.stop)
        self.config = rebuild_request()["config"]

    def test_none_target_prepares_disposable_docker_storage_without_nvidia_steps(self):
        configure_docker(self.config)
        self.assertEqual(json.loads((self.root / "etc/docker/daemon.json").read_text()), {"features": {"containerd-snapshotter": True}})
        self.assertIn(["usermod", "--append", "--groups", "docker", "dev"], self.calls)
        self.assertIn(["systemctl", "enable", "--now", "containerd", "docker"], self.calls)
        self.assertIn(["docker", "pull", "ubuntu:24.04"], self.calls)
        self.assertFalse(any("nvidia" in " ".join(args) for args in self.calls))
        self.assertEqual(list((self.root / "usr/share/keyrings").iterdir()), [])

    def test_gpu_provision_pins_toolkit_and_image_without_changing_default_runtime(self):
        self.config["gpu"] = "wsl-nvidia"
        configure_docker(self.config)
        self.assertEqual((self.root / "etc/ld.so.conf.d/dino-wsl.conf").read_text(), "/usr/lib/wsl/lib\n")
        self.assertEqual(os.readlink(self.root / "usr/local/bin/nvidia-smi"), "/usr/lib/wsl/lib/nvidia-smi")
        self.assertIn(["ldconfig", "-X"], self.calls)
        self.assertIn(["nvidia-ctk", "runtime", "configure", "--runtime=docker"], self.calls)
        self.assertIn(["nvidia-ctk", "config", "--set", "nvidia-container-cli.load-kmods=false", "--in-place"], self.calls)
        self.assertIn(["docker", "pull", GPU_IMAGE], self.calls)
        install = next(args for args in self.calls if args[:2] == ["apt-get", "install"])
        self.assertEqual(install[5:], [package + "=" + TOOLKIT_VERSION for package in ["nvidia-container-toolkit-base", "libnvidia-container-tools", "libnvidia-container1"]])
        self.assertIn("nvidia-container-toolkit=" + TOOLKIT_VERSION, install)
        self.assertFalse(any("--set-as-default" in args or "no-cgroups" in " ".join(args) or "nvidia-driver" in " ".join(args) for args in self.calls))
        self.assertIn("signed-by=/usr/share/keyrings/dino-nvidia.asc", (self.root / "etc/apt/sources.list.d/dino-nvidia.list").read_text())

    def test_wrong_repository_key_stops_before_source_and_toolkit_install(self):
        self.config["gpu"] = "wsl-nvidia"
        self.fingerprint = "0" * 40
        with self.assertRaisesRegex(RuntimeError, "signing key"):
            configure_docker(self.config)
        self.assertEqual(list((self.root / "etc/apt/sources.list.d").iterdir()), [])
        self.assertFalse(any(args[0] in {"apt-get", "nvidia-ctk"} for args in self.calls))
