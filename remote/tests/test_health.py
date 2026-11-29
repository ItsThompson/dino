import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fixtures import rebuild_request, request

import controller
from common import DinoError, GIB, Incus
from fake_incus import FakeRunner
from health import require_capacity
from host import bootstrap


class HealthTests(unittest.TestCase):
    def read_host_file(self, path, *args, **kwargs):
        if str(path) == "/proc/meminfo":
            return "MemTotal: 8388608 kB\nMemAvailable: 7340032 kB\n"
        if str(path) == "/sys/fs/cgroup/cgroup.controllers":
            return "cpu memory io pids"
        raise AssertionError("Unexpected host file: " + str(path))

    def test_preflight_checks_capacity_and_isolation_without_delete(self):
        runner = FakeRunner()
        bootstrap(Incus(runner), request()["config"])
        with patch("pathlib.Path.read_text", autospec=True, side_effect=self.read_host_file), patch("os.cpu_count", return_value=4):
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
