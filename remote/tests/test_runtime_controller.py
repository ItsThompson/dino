import copy
import os
import unittest
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fixtures import rebuild_request, request
from common import DinoError, GIB, Incus, MARKER, OWNER, Result
from fake_incus import FakeRunner
import controller
import host
import test_host_prerequisites
from test_policy_upgrade import previous_policy


class IntegratedRunner(FakeRunner):
    def __init__(self, host_runner):
        super().__init__()
        self.host_runner = host_runner

    def run(self, args, **kwargs):
        if tuple(args) in self.host_runner.responses:
            self.calls.append((list(args), kwargs.get("input_text")))
            return self.host_runner.run(args, **kwargs)
        return super().run(args, **kwargs)


class RuntimeControllerTests(unittest.TestCase):
    def setUp(self):
        self.files = test_host_prerequisites.HostPrerequisitesTests()
        self.files.setUp()
        self.addCleanup(self.files.doCleanups)
        self.files.setup_install_processes()
        self.files.put_approved_source()
        self.runner = IntegratedRunner(self.files.runner)
        self.config = request()["config"]
        host.bootstrap(Incus(self.runner), self.config)
        previous_policy(self.runner)
        self.runner.resources["/1.0/instances"] = [{
            "name": "workspace", "type": "container", "profiles": ["dino"], "devices": {},
            "config": {MARKER: OWNER, "user.dino.ready": "true"},
        }]
        self.runner.calls.clear()
        read_text = Path.read_text
        def read(path, *args, **kwargs):
            if str(path) == "/proc/meminfo":
                return "MemTotal: 8388608 kB\nMemAvailable: 7340032 kB\n"
            if str(path) == "/sys/fs/cgroup/cgroup.controllers":
                return "cpu memory pids"
            return read_text(path, *args, **kwargs)
        lock = partial(host.host_lock, directory=self.files.root / "dino-state", owner_uid=os.getuid())
        for context in [patch("pathlib.Path.read_text", autospec=True, side_effect=read), patch("os.cpu_count", return_value=4),
                        patch("shutil.disk_usage", return_value=SimpleNamespace(total=1000 * GIB, free=500 * GIB)),
                        patch("shutil.which", return_value="/usr/bin/incus"), patch("controller.host_lock", new=lock)]:
            context.start()
            self.addCleanup(context.stop)

    def test_readonly_preflight_accepts_exact_previous_policy_and_upgradeable_package_without_changes(self):
        self.files.runner.responses[("incus", "--version")] = Result(0, "6.0.0")
        original = copy.deepcopy(self.runner.resources)
        self.assertEqual(controller.dispatch(request("preflight"), self.runner), {"ready": True})
        self.assertEqual(original, self.runner.resources)
        self.assertFalse(any(args[0] in {"apt-get", "curl", "systemctl"} or "delete" in args or "PUT" in args for args, _ in self.runner.calls))

    def test_confirmed_rebuild_upgrades_package_before_delete_and_policy_after_delete(self):
        self.files.runner.responses[("incus", "--version")] = Result(0, "6.0.0")
        self.files.runner.responses[("incus", "--force-local", "query", "/1.0")] = Result(0, '{"environment":{"server_version":"6.0.0"}}')
        self.files.runner.responses[("systemctl", "restart", "incus.service")] = Result(0)
        result = controller.dispatch(rebuild_request(), self.runner)
        self.assertEqual(result["ipv4"], "10.1.2.3")
        commands = [args for args, _ in self.runner.calls]
        delete = next(index for index, args in enumerate(commands) if "delete" in args)
        install = next(index for index, args in enumerate(commands) if "incus=6.0.7-1" in args)
        restart = commands.index(["systemctl", "restart", "incus.service"])
        self.assertLess(install, restart)
        self.assertLess(restart, delete)
        self.assertTrue(all(index > delete for index, args in enumerate(commands) if "PUT" in args))
        self.assertIn("user.dino.ready=true", commands[-1])

    def test_foreign_resources_and_policy_drift_block_package_changes(self):
        for key, value in [(MARKER, "foreign"), ("security.privileged", "true"), ("limits.cpu", "16")]:
            original = copy.deepcopy(self.runner.resources)
            self.runner.resources["/1.0/profiles"][0]["config"][key] = value
            self.files.runner.responses[("incus", "--version")] = Result(0, "6.0.0")
            self.runner.calls.clear()
            with self.subTest(key=key), self.assertRaises(DinoError):
                controller.dispatch(rebuild_request(), self.runner)
            self.assertFalse(any(args[0] in {"apt-get", "curl", "systemctl"} or "delete" in args or "PUT" in args for args, _ in self.runner.calls))
            self.runner.resources = original

    def test_failed_host_upgrade_keeps_old_workspace_and_policy(self):
        self.files.runner.responses[("incus", "--version")] = Result(0, "6.0.0")
        self.files.runner.responses[("apt-get", "install", "-y", "--no-install-recommends", "incus=6.0.7-1", "incus-client=6.0.7-1")] = Result(1)
        original = copy.deepcopy(self.runner.resources)
        with self.assertRaisesRegex(DinoError, "apt-get"):
            controller.dispatch(rebuild_request(), self.runner)
        self.assertEqual(original, self.runner.resources)
        self.assertFalse(any("delete" in args or "PUT" in args for args, _ in self.runner.calls))

    def test_revalidation_under_lock_rejects_drift_after_readonly_preflight(self):
        controller.dispatch(request("preflight"), self.runner)
        self.runner.resources["/1.0/profiles"][0]["devices"]["host"] = {"type": "disk", "source": "/", "path": "/host"}
        self.runner.calls.clear()
        with self.assertRaisesRegex(DinoError, "Unsafe"):
            controller.dispatch(rebuild_request(), self.runner)
        self.assertFalse(any(args[0] == "apt-get" or "delete" in args for args, _ in self.runner.calls))

    def test_bootstrap_rejects_foreign_instance_before_package_mutations(self):
        self.runner.resources["/1.0/instances"][0]["config"][MARKER] = "foreign"
        # A current policy isolates the instance-ownership guard from policy drift.
        current = FakeRunner()
        host.bootstrap(Incus(current), self.config)
        for path in ["/1.0/profiles", "/1.0/projects"]:
            self.runner.resources[path] = current.resources[path]
        with self.assertRaisesRegex(DinoError, "foreign instance"):
            controller.dispatch(request("bootstrap"), self.runner)
        self.assertFalse(any(args[0] in {"apt-get", "systemctl"} for args, _ in self.runner.calls))
