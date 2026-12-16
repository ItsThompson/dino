import subprocess
import unittest
from unittest.mock import patch

import host
import provision
from common import DinoError, Incus, MARKER, OWNER
from fake_incus import FakeRunner
from fixtures import rebuild_request
from guest_scripts import READINESS, install_script


class ProvisionTests(unittest.TestCase):
    def test_rebuild_selects_the_exact_container_image_on_incus_six(self):
        class LegacyRunner(FakeRunner):
            def run(self, args, **options):
                if "image" in args and "info" in args and "--format=json" in args:
                    raise DinoError("Incus 6 image info does not support --format")
                return super().run(args, **options)

        runner = LegacyRunner()
        incus = Incus(runner)
        payload = rebuild_request()
        host.bootstrap(incus, payload["config"])
        with patch("platform.machine", return_value="x86_64"):
            result = provision.rebuild(incus, payload)
        self.assertEqual(result["ipv4"], "10.1.2.3")
        initialize = next(args for args, _ in runner.calls if "init" in args)
        self.assertEqual(initialize[initialize.index("init") + 1], "b" * 64)

    def test_rebuild_refuses_foreign_instance_before_deletion(self):
        runner = FakeRunner()
        incus = Incus(runner)
        payload = rebuild_request()
        host.bootstrap(incus, payload["config"])
        runner.resources["/1.0/instances"] = [{"name": "workspace", "config": {}}]
        with self.assertRaisesRegex(DinoError, "foreign instance"):
            provision.rebuild(incus, payload)
        self.assertFalse(any("delete" in args for args, _ in runner.calls))

    def test_rebuild_refuses_marked_virtual_machine(self):
        runner = FakeRunner()
        incus = Incus(runner)
        payload = rebuild_request()
        host.bootstrap(incus, payload["config"])
        runner.resources["/1.0/instances"] = [{
            "name": "workspace", "type": "virtual-machine", "config": {MARKER: OWNER},
            "profiles": ["dino"], "devices": {},
        }]
        with self.assertRaisesRegex(DinoError, "non-container"):
            provision.rebuild(incus, payload)
        self.assertFalse(any("delete" in args for args, _ in runner.calls))

    def test_rebuild_passes_secrets_only_on_stdin_and_returns_trusted_keys(self):
        runner = FakeRunner()
        incus = Incus(runner)
        payload = rebuild_request()
        payload["credentials"] = {"environment": {"GH_TOKEN": "secret-token"}, "files": []}
        host.bootstrap(incus, payload["config"])
        runner.resources["/1.0/instances"] = [{
            "name": "workspace", "type": "container", "config": {MARKER: OWNER}, "profiles": ["dino"], "devices": {},
        }]
        result = provision.rebuild(incus, payload)
        self.assertEqual(result["ipv4"], "10.1.2.3")
        self.assertTrue(result["hostKey"].startswith("ssh-ed25519 "))
        self.assertEqual(set(result), {"ipv4", "hostKey"})
        deletes = [args for args, _ in runner.calls if "delete" in args]
        self.assertEqual(deletes, [["incus", "--force-local", "--project", "dino", "delete", "workspace", "--force"]])
        self.assertFalse(any("secret-token" in " ".join(args) for args, _ in runner.calls))
        self.assertTrue(any(stdin and "secret-token" in stdin for _, stdin in runner.calls))
        copy_index = next(i for i, (args, _) in enumerate(runner.calls) if "copy" in args)
        delete_index = next(i for i, (args, _) in enumerate(runner.calls) if "delete" in args)
        self.assertLess(copy_index, delete_index)

    def test_rebuild_applies_uploaded_pi_files_without_repository_operations(self):
        runner = FakeRunner()
        payload = rebuild_request()
        payload["configFiles"] = [{"destination": ".pi/agent/settings.json", "content": "e30=", "mode": 420}]
        host.bootstrap(Incus(runner), payload["config"])
        provision.rebuild(Incus(runner), payload)
        uploads = [stdin for args, stdin in runner.calls if "exec" in args and stdin]
        self.assertTrue(any('"configFiles"' in stdin and "settings.json" in stdin for stdin in uploads))
        self.assertFalse(any("rev-parse" in " ".join(args) or "git clone" in " ".join(args) for args, _ in runner.calls))

    def test_install_script_bootstraps_nix_without_repository_or_profile_changes(self):
        script = install_script()
        self.assertIn("--no-daemon --yes", script)
        self.assertNotIn("git clone", script)
        self.assertNotIn("profile install", script)
        self.assertNotIn("import-environment", script)
        self.assertIn("os.kill(os.getpid(), 0)", READINESS)
        for source in [script, READINESS]:
            subprocess.run(["bash", "-n"], input=source, text=True, capture_output=True, check=True)


if __name__ == "__main__":
    unittest.main()
