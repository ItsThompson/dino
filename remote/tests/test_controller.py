import json
import os
import tempfile
import unittest
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fixtures import rebuild_request, request

import controller
import host
from common import DinoError, GIB, Incus, MARKER, OWNER, Result, Runner
from durable_jobs import DurableJobs
from fake_incus import FakeRunner


class ControllerTests(unittest.TestCase):
    def test_status_before_bootstrap_reports_absent_workspace(self):
        with patch("shutil.which", return_value=None), patch(
            "pathlib.Path.read_text", return_value="MemTotal: 8388608 kB\nMemAvailable: 7340032 kB\n"
        ):
            result = controller.dispatch(request())
        self.assertIsNone(result["workspace"])
        self.assertGreater(result["host"]["memoryTotalBytes"], 0)
        self.assertGreater(result["host"]["diskTotalBytes"], 0)

    def test_rejects_destructive_names_before_any_command(self):
        for name, pattern in [
            ("../other", "Invalid instance name"),
            ("foreign:workspace", "Invalid instance name"),
            ("-force", "Invalid instance name"),
            ("default", "Reserved instance name"),
            ("a/b", "Invalid instance name"),
            ("x\n", "Invalid instance name"),
        ]:
            payload = rebuild_request()
            payload["config"]["instance"] = name
            with self.subTest(name=name), self.assertRaisesRegex(DinoError, pattern):
                controller.dispatch(payload)

    def test_rejects_credential_traversal_and_reserved_paths(self):
        cases = [
            ("../root/key", "Path traversal rejected"),
            ("/etc/passwd", "Absolute path rejected"),
            (".ssh/authorized_keys", "Reserved home destination"),
            (".profile", "Reserved home destination"),
            (".config/dino/environment", "Reserved home destination"),
        ]
        for destination, pattern in cases:
            payload = rebuild_request()
            payload["credentials"] = {"environment": {}, "files": [
                {"destination": destination, "content": "c2VjcmV0"}
            ]}
            with self.subTest(destination=destination), self.assertRaisesRegex(DinoError, pattern):
                controller.dispatch(payload)

    def test_rejects_environment_injection_and_invalid_limits(self):
        for key in [
            "BASH_ENV", "PATH", "HOME", "NODE_OPTIONS", "NIX_CONFIG",
            "LD_PRELOAD", "DYLD_INSERT_LIBRARIES", "PYTHONSTARTUP",
            "GIT_SSH_COMMAND", "NIX_PATH", "BASH_FUNC_INJECT",
        ]:
            payload = rebuild_request()
            payload["credentials"] = {"environment": {key: "/bad"}, "files": []}
            with self.subTest(key=key), self.assertRaisesRegex(DinoError, "Reserved environment key"):
                controller.dispatch(payload)
        payload = rebuild_request()
        payload["config"]["limits"]["diskGiB"] = 80
        with self.assertRaisesRegex(DinoError, "Pool requires 10 GiB of headroom"):
            controller.dispatch(payload)

    def test_rebuild_status_does_not_reenter_durable_jobs(self):
        with self.assertRaisesRegex(DinoError, "DurableJobs"):
            controller.dispatch(request("rebuild-status"))

    def test_repos_returns_discovered_repositories_for_existing_workspace(self):
        class ReposRunner(FakeRunner):
            def run(self, args, **kwargs):
                if "exec" in args and "os.walk" in args[-1]:
                    self.calls.append((list(args), kwargs.get("input_text")))
                    return Result(0, json.dumps(["/home/dev/code/alpha", "/home/dev/code/beta"]))
                return super().run(args, **kwargs)

        runner = ReposRunner()
        host.bootstrap(Incus(runner), request()["config"])
        runner.resources["/1.0/instances"] = [{
            "name": "workspace", "type": "container", "profiles": ["dino"], "devices": {},
            "config": {MARKER: OWNER, "user.dino.ready": "true"},
        }]
        with patch("shutil.which", return_value="/usr/bin/incus"), patch(
            "pathlib.Path.read_text", return_value="MemTotal: 8388608 kB\nMemAvailable: 7340032 kB\n"
        ):
            result = controller.dispatch(request("repos"), runner)
        self.assertEqual(result, {"repositories": ["/home/dev/code/alpha", "/home/dev/code/beta"]})

    def test_bootstrap_runs_under_host_lock_without_mutating_caller_runner(self):
        observed_lock_fds = []

        class ScopedFakeRunner(Runner):
            def __init__(self, fake, *, lock_fd=None, progress=None):
                super().__init__(lock_fd=lock_fd, progress=progress)
                self.fake = fake

            def run(self, args, **kwargs):
                observed_lock_fds.append(self.lock_fd)
                return self.fake.run(args, **kwargs)

        fake = FakeRunner()
        runner = ScopedFakeRunner(fake)
        disk = SimpleNamespace(total=200 * GIB, free=150 * GIB)
        real_read_text = Path.read_text

        def read_host_file(path, *args, **kwargs):
            if str(path) == "/proc/meminfo":
                return "MemTotal: 8388608 kB\nMemAvailable: 7340032 kB\n"
            if str(path) == "/sys/fs/cgroup/cgroup.controllers":
                return "cpu memory io pids"
            return real_read_text(path, *args, **kwargs)

        with tempfile.TemporaryDirectory() as temporary:
            lock = partial(host.host_lock, directory=Path(temporary).resolve(), owner_uid=os.getuid())
            with patch("controller.host_lock", new=lock), patch("os.geteuid", return_value=0), patch(
                "shutil.which", return_value=None
            ), patch("shutil.disk_usage", return_value=disk), patch(
                "os.cpu_count", return_value=4
            ), patch(
                "pathlib.Path.read_text", autospec=True, side_effect=read_host_file
            ), patch("controller.prepare_host", return_value={"wsl": False}):
                result = controller.dispatch(request("bootstrap"), runner)
        self.assertEqual(result, {"project": "dino", "network": "dino0", "pool": "dino"})
        self.assertIsNone(runner.lock_fd)
        self.assertTrue(observed_lock_fds and all(fd is not None for fd in observed_lock_fds))
        with self.assertRaises(AttributeError):
            runner.lock_fd = 99

    def test_durable_jobs_skips_redundant_controller_validation(self):
        with tempfile.TemporaryDirectory() as temporary:
            jobs = DurableJobs(Path(temporary).resolve() / "state", owner_uid=os.getuid())
            with patch("controller.validate") as controller_validate, patch(
                "shutil.which", return_value=None
            ), patch(
                "pathlib.Path.read_text", return_value="MemTotal: 8388608 kB\nMemAvailable: 7340032 kB\n"
            ):
                result = jobs.execute(request("status"), controller.dispatch)
        self.assertIsNone(result["workspace"])
        self.assertIsNone(result["rebuild"])
        controller_validate.assert_not_called()


if __name__ == "__main__":
    unittest.main()
