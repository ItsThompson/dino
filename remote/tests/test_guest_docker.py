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
        self.getent_output = "video:x:44:dev\n"
        self.gpg_output = None

        def execute(args, **kwargs):
            self.calls.append((list(args), dict(kwargs)))
            output = ""
            if args[0] == "curl":
                Path(args[args.index("--output") + 1]).write_text("verified key data")
            if args[0] == "gpg":
                output = self.gpg_output if self.gpg_output is not None else "pub:::::::::\nfpr:::::::::" + self.fingerprint + ":\n"
            if args[:2] == ["getent", "group"]:
                output = self.getent_output
            return subprocess.CompletedProcess(args, 0, stdout=output, stderr="")

        process_patch = patch("guest_runtime.subprocess.run", side_effect=execute)
        process_patch.start()
        self.addCleanup(process_patch.stop)
        self.config = rebuild_request()["config"]

    def test_none_target_prepares_disposable_docker_storage_without_nvidia_steps(self):
        configure_docker(self.config, system_root=self.root)
        self.assertEqual(json.loads((self.root / "etc/docker/daemon.json").read_text()), {"features": {"containerd-snapshotter": True}})
        argvs = [args for args, _ in self.calls]
        self.assertIn(["usermod", "--append", "--groups", "docker", "dev"], argvs)
        self.assertIn(["systemctl", "enable", "--now", "containerd", "docker"], argvs)
        self.assertIn(["docker", "pull", "ubuntu:24.04"], argvs)
        self.assertFalse(any("nvidia" in " ".join(args) for args in argvs))
        self.assertEqual(list((self.root / "usr/share/keyrings").iterdir()), [])

    def test_gpu_provision_pins_toolkit_sets_noninteractive_apt_and_uses_safetree(self):
        self.config["gpu"] = "wsl-nvidia"
        configure_docker(self.config, system_root=self.root)
        self.assertEqual((self.root / "etc/ld.so.conf.d/dino-wsl.conf").read_text(), "/usr/lib/wsl/lib\n")
        self.assertEqual(os.readlink(self.root / "usr/local/bin/nvidia-smi"), "/usr/lib/wsl/lib/nvidia-smi")
        argvs = [args for args, _ in self.calls]
        self.assertIn(["ldconfig", "-X"], argvs)
        self.assertIn(["nvidia-ctk", "runtime", "configure", "--runtime=docker"], argvs)
        self.assertIn(["nvidia-ctk", "config", "--set", "nvidia-container-cli.load-kmods=false", "--in-place"], argvs)
        self.assertIn(["docker", "pull", GPU_IMAGE], argvs)

        apt_calls = [(args, kwargs) for args, kwargs in self.calls if args[0] == "apt-get"]
        self.assertEqual(len(apt_calls), 2)
        for _, kwargs in apt_calls:
            self.assertEqual(kwargs["env"]["DEBIAN_FRONTEND"], "noninteractive")

        install = next(args for args in argvs if args[:2] == ["apt-get", "install"])
        self.assertEqual(install[5:], [package + "=" + TOOLKIT_VERSION for package in ["nvidia-container-toolkit-base", "libnvidia-container-tools", "libnvidia-container1"]])
        self.assertIn("nvidia-container-toolkit=" + TOOLKIT_VERSION, install)
        self.assertFalse(any("--set-as-default" in args or "no-cgroups" in " ".join(args) or "nvidia-driver" in " ".join(args) for args in argvs))
        self.assertIn("signed-by=/usr/share/keyrings/dino-nvidia.asc", (self.root / "etc/apt/sources.list.d/dino-nvidia.list").read_text())

    def test_wrong_or_malformed_repository_key_and_group_fail_cleanly(self):
        self.config["gpu"] = "wsl-nvidia"
        self.fingerprint = "0" * 40
        with self.assertRaisesRegex(RuntimeError, "signing key"):
            configure_docker(self.config, system_root=self.root)
        self.assertEqual(list((self.root / "etc/apt/sources.list.d").iterdir()), [])
        self.assertFalse(any(args[0] in {"apt-get", "nvidia-ctk"} for args, _ in self.calls))

        # Truncated colon-delimited gpg output must not raise IndexError.
        self.gpg_output = "pub::\nfpr:short\n"
        with self.assertRaisesRegex(RuntimeError, "signing key"):
            configure_docker(self.config, system_root=self.root)

        # Truncated getent output must not raise IndexError.
        self.gpg_output = None
        self.getent_output = "malformed\n"
        with self.assertRaisesRegex(RuntimeError, "GID 44"):
            configure_docker(self.config, system_root=self.root)

    def test_foreign_regular_nvidia_smi_is_rejected(self):
        self.config["gpu"] = "wsl-nvidia"
        (self.root / "usr/local/bin/nvidia-smi").write_text("#!/bin/sh\n")
        with self.assertRaisesRegex(RuntimeError, "Unexpected nvidia-smi executable"):
            configure_docker(self.config, system_root=self.root)


if __name__ == "__main__":
    unittest.main()
