import base64
import json
import os
from functools import partial
import threading
from unittest.mock import patch
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fixtures import rebuild_request, request

import controller
import host
import update_lock
from common import DinoError, Incus, MARKER, OWNER
from fake_incus import FakeRunner


class UpdateLockTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.lock = partial(host.host_lock, directory=Path(directory.name).resolve(), owner_uid=os.getuid())
        lock_patch = patch("controller.host_lock", new=self.lock)
        root_patch = patch("os.geteuid", return_value=0)
        lock_patch.start()
        root_patch.start()
        self.addCleanup(lock_patch.stop)
        self.addCleanup(root_patch.stop)

    def test_update_holds_lifecycle_lock_until_guest_finishes(self):
        started = threading.Event()
        release = threading.Event()
        acquired = threading.Event()
        errors = []

        class BlockingRunner(FakeRunner):
            def run(self, args, **options):
                if "exec" in args and options.get("input_text"):
                    if "files" in json.loads(options["input_text"]):
                        started.set()
                        if not release.wait(3):
                            raise AssertionError("Update was not released")
                return super().run(args, **options)

        runner = BlockingRunner()
        host.bootstrap(Incus(runner), request()["config"])
        runner.resources["/1.0/instances"] = [{
            "name": "workspace", "type": "container", "profiles": ["dino"], "devices": {},
            "config": {MARKER: OWNER, "user.dino.ready": "true"},
        }]
        def update_in_thread():
            try:
                controller.dispatch(self.update_request(), runner)
            except BaseException as error:
                errors.append(error)
        def lifecycle_in_thread():
            try:
                with self.lock():
                    acquired.set()
            except BaseException as error:
                errors.append(error)
        updater = threading.Thread(target=update_in_thread)
        waiter = threading.Thread(target=lifecycle_in_thread)
        updater.start()
        self.assertTrue(started.wait(2))
        waiter.start()
        try:
            self.assertFalse(acquired.wait(0.1))
        finally:
            release.set()
            updater.join(2)
            waiter.join(2)
        self.assertFalse(updater.is_alive())
        self.assertFalse(waiter.is_alive())
        self.assertFalse(acquired.is_set())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], DinoError)
        self.assertIn("already running", str(errors[0]))
        with self.lock():
            acquired.set()
        self.assertTrue(acquired.is_set())

    def ready_runner(self):
        runner = FakeRunner()
        host.bootstrap(Incus(runner), request()["config"])
        runner.resources["/1.0/instances"] = [{
            "name": "workspace", "type": "container", "profiles": ["dino"], "devices": {},
            "config": {MARKER: OWNER, "user.dino.ready": "true"},
        }]
        return runner

    def update_request(self):
        payload = rebuild_request()
        payload["operation"] = "update"
        del payload["authorizedKey"]
        del payload["credentials"]
        return payload

    def test_update_returns_lock_without_deploying_or_deleting(self):
        runner = self.ready_runner()
        payload = self.update_request()
        result = controller.dispatch(payload, runner)
        self.assertEqual(base64.b64decode(result["lock"]), b'{"version":7}')
        self.assertFalse(any("delete" in args or "config" in args for args, _ in runner.calls))
        uploads = [json.loads(stdin) for args, stdin in runner.calls if "exec" in args and stdin]
        self.assertEqual(uploads, [{"user": "dev", "files": payload["nixFiles"]}])

    def test_update_requires_existing_ready_running_workspace(self):
        for state in ["missing", "unready", "stopped"]:
            with self.subTest(state=state):
                runner = self.ready_runner()
                if state == "missing":
                    runner.resources["/1.0/instances"] = []
                elif state == "unready":
                    runner.resources["/1.0/instances"][0]["config"]["user.dino.ready"] = "false"
                else:
                    runner.state["status"] = "Stopped"
                with self.assertRaisesRegex(DinoError, "ready running workspace"):
                    controller.dispatch(self.update_request(), runner)
                self.assertFalse(any("exec" in args for args, _ in runner.calls))

    def test_guest_update_uses_temp_directory_and_preserves_existing_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            existing = home / "workspace"
            existing.mkdir()
            (existing / "flake.lock").write_text("original")
            nix = home / ".nix-profile/bin/nix"
            nix.parent.mkdir(parents=True)
            nix.write_text("#!" + sys.executable + "\nimport json, pathlib, sys\nassert sys.argv[1:] == ['--extra-experimental-features', 'nix-command flakes', 'flake', 'update']\nassert pathlib.Path('flake.nix').read_text() == '{}'\npathlib.Path('flake.lock').write_text(json.dumps({'updated': True, 'cwd': str(pathlib.Path.cwd())}))\n")
            nix.chmod(0o755)
            result = subprocess.run(
                [sys.executable, "-c", update_lock.GUEST_UPDATE],
                input=json.dumps({"files": self.update_request()["nixFiles"]}),
                cwd=existing, env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
                capture_output=True, text=True, check=True,
            )
            updated = json.loads(base64.b64decode(json.loads(result.stdout)["lock"]))
            self.assertTrue(updated["updated"])
            self.assertNotEqual(updated["cwd"], str(existing))
            self.assertIn("dino-lock-update-", updated["cwd"])
            self.assertFalse(Path(updated["cwd"]).exists())
            self.assertEqual((existing / "flake.lock").read_text(), "original")
            self.assertFalse((existing / "flake.nix").exists())

    def test_guest_update_reports_missing_nix_without_raw_process_output(self):
        with tempfile.TemporaryDirectory() as home:
            result = subprocess.run(
                [sys.executable, "-c", update_lock.GUEST_UPDATE],
                input=json.dumps({"files": []}), env={"HOME": home, "PATH": "/usr/bin:/bin"},
                capture_output=True, text=True, check=True,
            )
        self.assertEqual(json.loads(result.stdout), {"error": "Package update requires installed Nix"})

    def test_guest_update_discards_nix_error_output(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            nix = home / ".nix-profile/bin/nix"
            nix.parent.mkdir(parents=True)
            nix.write_text("#!" + sys.executable + "\nimport sys\nprint('private-substring')\nprint('private-substring', file=sys.stderr)\nsys.exit(1)\n")
            nix.chmod(0o755)
            result = subprocess.run(
                [sys.executable, "-c", update_lock.GUEST_UPDATE],
                input=json.dumps({"files": self.update_request()["nixFiles"]}),
                env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
                capture_output=True, text=True, check=True,
            )
        self.assertEqual(json.loads(result.stdout), {"error": "Nix flake update failed"})
        self.assertNotIn("private-substring", result.stdout + result.stderr)

    def test_update_rejects_missing_files_and_credentials(self):
        payload = request("update")
        with self.assertRaisesRegex(DinoError, "Pinned workspace files"):
            controller.dispatch(payload, FakeRunner())
        payload = self.update_request()
        payload["credentials"] = {"environment": {"GH_TOKEN": "not-accepted"}, "files": []}
        with self.assertRaisesRegex(DinoError, "does not accept credentials"):
            controller.dispatch(payload, FakeRunner())


if __name__ == "__main__":
    unittest.main()
