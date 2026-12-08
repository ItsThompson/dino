import os
import tempfile
import unittest
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fixtures import rebuild_request, request

import controller
from common import DinoError, GIB, Incus, MARKER, OWNER, Result
from fake_incus import FakeRunner
from health import require_capacity
from host import bootstrap, host_lock


class HealthTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        lock = partial(host_lock, directory=Path(temporary.name).resolve(), owner_uid=os.getuid())
        context = patch("controller.host_lock", new=lock)
        context.start()
        self.addCleanup(context.stop)

    def read_host_file(self, path, *args, **kwargs):
        if str(path) == "/proc/meminfo":
            return "MemTotal: 8388608 kB\nMemAvailable: 7340032 kB\n"
        if str(path) == "/sys/fs/cgroup/cgroup.controllers":
            return "cpu memory io pids"
        files = {"/proc/1/comm": "systemd", "/proc/filesystems": "nodev sysfs\nbtrfs\next4",
                 "/sys/module/apparmor/parameters/enabled": "Y",
                 "/sys/kernel/security/apparmor/profiles": "incus (enforce)\n",
                 "/proc/sys/kernel/osrelease": "6.8.0-generic"}
        if str(path) in files:
            return files[str(path)]
        raise AssertionError("Unexpected host file: " + str(path))

    def test_doctor_checks_native_rex_endpoint_only_for_enabled_running_owned_workspace(self):
        for enabled, pending, boot_state, status in [(True, False, "enabled", "Running"), (True, True, "enabled", "Running"), (True, False, "disabled", "Running"), (True, False, "enabled-runtime", "Running"), (True, False, "masked", "Running"), (True, False, "static", "Running"), (True, False, "indirect", "Running"), (False, False, "disabled", "Running"), (True, False, "enabled", "Stopped")]:
            with self.subTest(enabled=enabled, pending=pending, boot_state=boot_state, status=status):
                boot_enabled = boot_state == "enabled"
                class NativeRexRunner(FakeRunner):
                    def run(inner, args, **kwargs):
                        if "exec" in args and "is-enabled rex.service" in args[-1] and not boot_enabled:
                            inner.calls.append((list(args), kwargs.get("input_text")))
                            raise DinoError("Rex boot startup disabled")
                        if "exec" in args and "tailscale pair" in args[-1] and pending:
                            inner.calls.append((list(args), kwargs.get("input_text")))
                            raise DinoError("native Rex authentication pending")
                        return super().run(args, **kwargs)
                runner = NativeRexRunner()
                payload = request("doctor")
                payload["config"]["rex"]["tailscale"] = enabled
                payload["config"]["user"] = "builder"
                bootstrap(Incus(runner), payload["config"])
                runner.resources["/1.0/instances"] = [{
                    "name": "workspace", "type": "container", "config": {MARKER: OWNER, "user.dino.ready": "true"},
                    "profiles": ["dino"], "devices": {},
                }]
                runner.state["status"] = status
                runner.calls.clear()
                disk = SimpleNamespace(total=100 * GIB, free=80 * GIB)
                with patch("pathlib.Path.read_text", autospec=True, side_effect=self.read_host_file), patch("shutil.which", return_value="/usr/bin/incus"), patch("os.geteuid", return_value=0), patch("os.cpu_count", return_value=4), patch("shutil.disk_usage", return_value=disk):
                    result = controller.dispatch(payload, runner)
                native = [check for check in result["checks"] if check["name"] == "rex-tailscale"]
                probes = [args[-1] for args, _ in runner.calls if "exec" in args and "tailscale pair" in args[-1]]
                if enabled and status == "Running":
                    self.assertEqual(len(native), 1)
                    self.assertEqual(native[0]["ok"], boot_enabled and not pending)
                    self.assertEqual(len(probes), 1)
                    self.assertIn('"$HOME/.local/state/dino/toolbox/bin/rex" --autostart=false server tailscale pair --json >/dev/null', probes[0])
                    self.assertIn('rex_enabled=$(systemctl --user is-enabled rex.service)', probes[0])
                    self.assertIn('test "$rex_enabled" = enabled', probes[0])
                    self.assertLess(probes[0].index('test "$rex_enabled" = enabled'), probes[0].index("tailscale pair"))
                    self.assertIn("user = 'builder'", probes[0])
                    self.assertIn('"/usr/sbin/runuser", "--user", user', probes[0])
                    self.assertEqual(result["workspace"]["ready"], boot_enabled and not pending)
                    if pending or not boot_enabled:
                        self.assertIn("native endpoint is not ready", native[0]["detail"])
                        self.assertIn("enrollment", native[0]["detail"])
                        self.assertIn("startup flags", native[0]["detail"])
                        self.assertIn("rex.service", native[0]["detail"])
                        self.assertIn("boot", native[0]["detail"])
                else:
                    self.assertEqual(native, [])
                    self.assertEqual(probes, [])
                self.assertFalse(any("tailscale on" in " ".join(args) or "restart" in args or "stop" in args or "delete" in args for args, _ in runner.calls))

    def test_preflight_checks_capacity_and_isolation_without_delete(self):
        runner = FakeRunner()
        bootstrap(Incus(runner), request()["config"])
        with patch("pathlib.Path.read_text", autospec=True, side_effect=self.read_host_file), patch("os.cpu_count", return_value=4), patch("os.geteuid", return_value=0):
            result = controller.dispatch(request("preflight"), runner)
        self.assertEqual(result, {"ready": True})
        self.assertFalse(any("delete" in args for args, _ in runner.calls))

    def test_pool_allocation_requires_space_for_pool_and_host_headroom(self):
        disk = SimpleNamespace(total=100 * GIB, free=50 * GIB)
        with patch("pathlib.Path.read_text", autospec=True, side_effect=self.read_host_file), patch("os.cpu_count", return_value=4), patch("shutil.disk_usage", return_value=disk):
            with self.assertRaisesRegex(DinoError, "disk space"):
                require_capacity(Incus(FakeRunner()), request()["config"], creating_pool=True)

    def test_pool_capacity_uses_the_incus_filesystem_instead_of_root(self):
        root_disk = SimpleNamespace(total=200 * GIB, free=150 * GIB)
        pool_disk = SimpleNamespace(total=20 * GIB, free=10 * GIB)
        def disk_usage(path):
            return root_disk if str(path) == "/" else pool_disk
        with patch("pathlib.Path.read_text", autospec=True, side_effect=self.read_host_file), patch("os.cpu_count", return_value=4), patch("shutil.disk_usage", side_effect=disk_usage), patch("pathlib.Path.exists", autospec=True, side_effect=lambda path: str(path) == "/var/lib/incus"):
            with self.assertRaisesRegex(DinoError, "Incus filesystem"):
                require_capacity(Incus(FakeRunner()), request()["config"], creating_pool=True)

    def test_windows_physical_capacity_blocks_pool_even_with_large_virtual_filesystem(self):
        import host_prerequisites
        class WindowsRunner(FakeRunner):
            def run(inner, args, **kwargs):
                if args == ["wslpath", "-w", "/"]:
                    return Result(0, r"\\wsl.localhost\Ubuntu-24.04")
                if args == host_prerequisites.WINDOWS_SPACE_COMMAND:
                    return Result(0, str(50 * GIB))
                return super().run(args, **kwargs)
        disk = SimpleNamespace(total=1000 * GIB, free=900 * GIB)
        runner = WindowsRunner()
        with patch("pathlib.Path.read_text", autospec=True, side_effect=self.read_host_file), patch("os.cpu_count", return_value=4), patch("shutil.disk_usage", return_value=disk):
            with self.assertRaisesRegex(DinoError, "Windows physical disk space"):
                require_capacity(Incus(runner), request()["config"], creating_pool=True, wsl=True)
        self.assertFalse(any(args[0] == "apt-get" or "delete" in args for args, _ in runner.calls))

    def test_memory_or_cpu_shortage_fails_preflight(self):
        with patch("pathlib.Path.read_text", autospec=True, side_effect=self.read_host_file), patch("os.cpu_count", return_value=2):
            with self.assertRaisesRegex(DinoError, "CPUs"):
                require_capacity(Incus(FakeRunner()), request()["config"])
        with patch("pathlib.Path.read_text", return_value="MemTotal: 1024 kB\nMemAvailable: 1024 kB\n"):
            with self.assertRaisesRegex(DinoError, "RAM"):
                require_capacity(Incus(FakeRunner()), request()["config"])

    def test_rebuild_requires_root_before_host_lock_or_commands(self):
        runner = FakeRunner()
        with patch("os.geteuid", return_value=1000), self.assertRaisesRegex(DinoError, "root"):
            controller.dispatch(rebuild_request(), runner)
        self.assertEqual(runner.calls, [])


if __name__ == "__main__":
    unittest.main()
