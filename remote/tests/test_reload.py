import json
import os
import subprocess
import sys
import tempfile
import unittest
from functools import partial
from pathlib import Path
from unittest.mock import patch

from fixtures import rebuild_request
from common import DinoError, Incus, MARKER, OWNER, Result
from fake_incus import FakeRunner
import controller
import host
from guest_bundle import guest_source
import test_health


class ReloadTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.lock = partial(host.host_lock, directory=Path(temporary.name).resolve(), owner_uid=os.getuid())
        read_text = Path.read_text
        def host_file(path, *args, **kwargs):
            if str(path).startswith(("/proc/", "/sys/")):
                return test_health.HealthTests().read_host_file(path)
            return read_text(path, *args, **kwargs)
        for context in [patch("controller.host_lock", new=self.lock), patch("os.geteuid", return_value=0),
                        patch("pathlib.Path.read_text", autospec=True, side_effect=host_file)]:
            context.start()
            self.addCleanup(context.stop)

    def payload(self):
        payload = rebuild_request()
        payload["operation"] = "reload"
        del payload["authorizedKey"]
        return payload

    def runner(self, runner=None):
        runner = runner or FakeRunner()
        host.bootstrap(Incus(runner), self.payload()["config"])
        runner.resources["/1.0/instances"] = [{
            "name": "workspace", "type": "container", "profiles": ["dino"], "devices": {},
            "config": {MARKER: OWNER, "user.dino.ready": "true"},
        }]
        runner.calls.clear()
        return runner

    def test_reload_preserves_container_and_passes_secrets_only_over_stdin(self):
        runner = self.runner()
        payload = self.payload()
        payload["credentials"] = {"environment": {"GH_TOKEN": "secret-token"}, "files": []}
        result = controller.dispatch(payload, runner)
        self.assertTrue(result["restartRequired"])
        self.assertEqual(len(runner.resources["/1.0/instances"]), 1)
        self.assertFalse(any(any(word in args for word in ["delete", "init", "start", "stop", "restart"]) for args, _ in runner.calls))
        self.assertFalse(any("secret-token" in " ".join(args) for args, _ in runner.calls))
        uploads = [json.loads(stdin) for args, stdin in runner.calls if "exec" in args and stdin]
        self.assertEqual(uploads, [payload])
        self.assertFalse(any("user.dino.ready=false" in " ".join(args) for args, _ in runner.calls))

    def test_reload_rejects_missing_stopped_unready_and_foreign_instances(self):
        for state in ["missing", "stopped", "unready", "foreign"]:
            runner = self.runner()
            if state == "missing":
                runner.resources["/1.0/instances"] = []
            elif state == "stopped":
                runner.state["status"] = "Stopped"
            elif state == "unready":
                runner.resources["/1.0/instances"][0]["config"]["user.dino.ready"] = "false"
            else:
                runner.resources["/1.0/instances"][0]["config"][MARKER] = "foreign"
            with self.subTest(state=state), self.assertRaises(DinoError):
                controller.dispatch(self.payload(), runner)
            self.assertFalse(any("exec" in args for args, _ in runner.calls))

    def test_failed_apply_does_not_clear_readiness_and_retry_is_non_destructive(self):
        class FailingRunner(FakeRunner):
            fail = True
            def run(self, args, **options):
                if "exec" in args and "sys.exit(guest.main())" in args[-1] and self.fail:
                    self.calls.append((args, options.get("input_text")))
                    return Result(0, json.dumps({"error": self.failure_message}))
                return super().run(args, **options)
        for message in ["Nix build failed", "Apply failed and rollback incomplete; recovery directory: /home/dev/.config/dino/staging-recovery"]:
            with self.subTest(message=message):
                runner = self.runner(FailingRunner())
                runner.failure_message = message
                with self.assertRaises(DinoError) as failed:
                    controller.dispatch(self.payload(), runner)
                self.assertEqual(str(failed.exception), message)
                self.assertEqual(runner.resources["/1.0/instances"][0]["config"]["user.dino.ready"], "true")
                runner.fail = False
                self.assertTrue(controller.dispatch(self.payload(), runner)["restartRequired"])
                self.assertFalse(any("delete" in args or "init" in args for args, _ in runner.calls))

    def test_guest_bundle_imports_all_modules_inside_an_isolated_python_process(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [sys.executable, "-I", "-c", guest_source()], input="{}", cwd=directory,
                capture_output=True, text=True, check=True,
            )
        self.assertEqual(result.stderr, "")
        self.assertIn("error", json.loads(result.stdout))
        self.assertNotIn("ModuleNotFoundError", result.stdout)
        self.assertLess(len(guest_source().encode()), 128 * 1024)
