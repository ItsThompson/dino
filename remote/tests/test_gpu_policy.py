import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fixtures import rebuild_request
from fake_incus import FakeRunner
from common import DinoError, Incus
import host
import provision


DRIVER = "/usr/lib/wsl/drivers/nv_dispig.inf_amd64_cc526ccc3287f5cd"


class GpuFilesystem:
    def __init__(self, root):
        self.root = Path(root).resolve()
        for path in ["usr/lib/wsl/lib", DRIVER.lstrip("/"), "dev", "proc/sys/kernel"]:
            (self.root / path).mkdir(parents=True, exist_ok=True)
        for name in ["nvidia-smi", "libcuda.so.1", "libnvidia-ml.so.1", "libdxcore.so"]:
            (self.root / "usr/lib/wsl/lib" / name).write_text("fixture")
        for name in ["libnvidia-ml.so.1", "libnvidia-ml_loader.so", "libcuda.so.1.1", "libcuda_loader.so", "libnvdxgdmal.so.1", "libnvidia-ptxjitcompiler.so.1", "nvcubins.bin", "nvidia-smi"]:
            (self.root / DRIVER.lstrip("/") / name).write_text("fixture")
        (self.root / "dev/dxg").write_text("fixture")
        (self.root / (DRIVER.lstrip("/") + ".ini")).write_text("Windows driver metadata")
        (self.root / "proc/sys/kernel/osrelease").write_text("6.18.58.1-microsoft-standard-WSL2")
        self.original_stat = Path.stat

    def path(self, value):
        return self.root / str(value).lstrip("/")

    def stat(self, path, *args, **kwargs):
        result = self.original_stat(path, *args, **kwargs)
        if str(path) == str(self.root / "dev/dxg"):
            fields = list(result)
            fields[0] = stat.S_IFCHR | 0o666
            return os.stat_result(fields)
        return result

    def patches(self):
        return [patch("gpu_capability.Path", side_effect=self.path), patch("pathlib.Path.stat", autospec=True, side_effect=self.stat)]


class GpuPolicyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.fs = GpuFilesystem(temporary.name)
        for context in self.fs.patches():
            context.start()
            self.addCleanup(context.stop)
        self.payload = rebuild_request()
        self.payload["config"].update(target="gaming-pc", gpu="wsl-nvidia")
        self.runner = FakeRunner()
        self.incus = Incus(self.runner)

    def test_gpu_policy_exposes_only_dxg_and_exact_read_only_driver_sources(self):
        host.bootstrap(self.incus, self.payload["config"])
        profile = self.runner.resources["/1.0/profiles"][0]
        self.assertEqual(profile["devices"]["wsl-dxg"], {"type": "unix-char", "source": "/dev/dxg", "path": "/dev/dxg", "gid": "44", "mode": "0660"})
        sources = {device["source"] for device in profile["devices"].values() if device["type"] == "disk" and "source" in device}
        self.assertEqual(sources, {"/usr/lib/wsl/lib", DRIVER})
        self.assertTrue(all(device["readonly"] == "true" for device in profile["devices"].values() if device.get("source") in sources))
        project = self.runner.resources["/1.0/projects"][0]["config"]
        self.assertEqual(project["restricted.devices.disk.paths"], "/usr/lib/wsl/lib," + DRIVER)
        self.assertEqual(project["restricted.devices.unix-char"], "allow")

    def test_missing_vendor_loader_blocks_rebuild_before_deletion(self):
        host.bootstrap(self.incus, self.payload["config"])
        self.fs.path(DRIVER + "/libcuda_loader.so").unlink()
        with self.assertRaisesRegex(DinoError, "libcuda_loader"):
            provision.rebuild(self.incus, self.payload)
        self.assertFalse(any("delete" in args or "PUT" in args for args, _ in self.runner.calls))

    def test_driver_change_and_writable_mount_reject_before_deletion(self):
        host.bootstrap(self.incus, self.payload["config"])
        profile = self.runner.resources["/1.0/profiles"][0]
        mount = next(device for device in profile["devices"].values() if device.get("source") == DRIVER)
        mount["readonly"] = "false"
        with self.assertRaises(DinoError):
            provision.rebuild(self.incus, self.payload)
        mount["readonly"] = "true"
        self.fs.path(DRIVER).rename(self.fs.path(DRIVER + "a"))
        with self.assertRaisesRegex(DinoError, "Windows driver"):
            provision.rebuild(self.incus, self.payload)
        self.assertFalse(any("delete" in args for args, _ in self.runner.calls))

    def test_missing_or_ambiguous_libraries_fail_before_any_incus_mutation(self):
        self.fs.path("/usr/lib/wsl/lib/libcuda.so.1").unlink()
        with self.assertRaisesRegex(DinoError, "libcuda"):
            host.bootstrap(self.incus, self.payload["config"])
        self.assertEqual(self.runner.calls, [])
        self.fs.path("/usr/lib/wsl/lib/libcuda.so.1").write_text("fixture")
        self.fs.path(DRIVER + "a").mkdir()
        with self.assertRaisesRegex(DinoError, "one NVIDIA"):
            host.bootstrap(self.incus, self.payload["config"])

    def test_direct_and_docker_gpu_failures_are_distinct_and_block_ready_marker(self):
        for failure, diagnostic in [("gpu_output=$(nvidia-smi -L)", "Direct NVIDIA"), ("--runtime=nvidia", "Docker NVIDIA")]:
            class FailedGpu(FakeRunner):
                def run(inner, args, **kwargs):
                    if "exec" in args and "sys.exit(guest.main())" not in args[-1] and failure in args[-1]:
                        inner.calls.append((list(args), kwargs.get("input_text")))
                        raise DinoError("GPU unavailable")
                    return super().run(args, **kwargs)
            runner = FailedGpu()
            host.bootstrap(Incus(runner), self.payload["config"])
            with self.subTest(failure=failure), self.assertRaisesRegex(DinoError, diagnostic):
                provision.rebuild(Incus(runner), self.payload)
            self.assertFalse(any("user.dino.ready=true" in args for args, _ in runner.calls))
            probes = [args[-1] for args, _ in runner.calls if "exec" in args and "sys.exit(guest.main())" not in args[-1]]
            gpu = next(script for script in probes if "--runtime=nvidia" in script) if failure != "--runtime=nvidia" else None
            if gpu:
                self.assertIn("--pull=never", gpu)
                self.assertIn("--gpus all", gpu)
                self.assertIn("--user", gpu)
                self.assertIn("sha256:", gpu)

    def test_symlinked_driver_directory_and_escaping_library_are_rejected(self):
        driver = self.fs.path(DRIVER)
        outside = self.fs.root / "outside"
        driver.rename(outside)
        driver.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(DinoError, "unsafe WSL driver directory"):
            host.bootstrap(self.incus, self.payload["config"])
        driver.unlink()
        outside.rename(driver)
        library = self.fs.path("/usr/lib/wsl/lib/libcuda.so.1")
        library.unlink()
        library.symlink_to(driver / "libnvidia-ml.so.1")
        with self.assertRaisesRegex(DinoError, "unsafe WSL library"):
            host.bootstrap(self.incus, self.payload["config"])
        self.assertEqual(self.runner.calls, [])

    def test_none_capability_never_probes_wsl_or_adds_gpu_devices(self):
        with patch("gpu_capability.Path", side_effect=AssertionError("No GPU probe allowed")):
            host.bootstrap(self.incus, rebuild_request()["config"])
        self.assertEqual(set(self.runner.resources["/1.0/profiles"][0]["devices"]), {"root", "eth0"})
        self.assertNotIn("restricted.devices.unix-char", self.runner.resources["/1.0/projects"][0]["config"])
