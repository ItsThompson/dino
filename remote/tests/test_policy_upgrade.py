import copy
import unittest
from unittest.mock import patch

from fixtures import rebuild_request
from fake_incus import FakeRunner
from common import DinoError, Incus, MARKER, OWNER
import host
import provision
from reload_workspace import reload
from health import doctor
import test_health


OLD_APPARMOR = "signal peer=@{profile_name}//&unconfined,\nptrace (trace,tracedby,read,readby) peer=@{profile_name}//&unconfined,"


def previous_policy(runner):
    profile = runner.resources["/1.0/profiles"][0]["config"]
    profile.update({"security.nesting": "false", "raw.apparmor": OLD_APPARMOR})
    profile.pop("boot.autostart", None)
    project = runner.resources["/1.0/projects"][0]["config"]
    project.update({"restricted.containers.nesting": "block", "restricted.containers.lowlevel": "allow", "restricted.virtual-machines.lowlevel": "allow"})


class PolicyUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.payload = rebuild_request()
        self.runner = FakeRunner()
        self.incus = Incus(self.runner)
        host.bootstrap(self.incus, self.payload["config"])
        previous_policy(self.runner)
        self.runner.resources["/1.0/instances"] = [{
            "name": "workspace", "type": "container", "config": {MARKER: OWNER, "user.dino.ready": "true"},
            "profiles": ["dino"], "devices": {},
        }]
        self.runner.calls.clear()

    def test_read_only_preflight_recognizes_previous_but_reload_requires_rebuild(self):
        original = copy.deepcopy(self.runner.resources)
        self.assertEqual(host.preflight(self.incus, self.payload["config"], allow_previous=True)["policy"], "previous")
        self.payload["operation"] = "reload"
        with self.assertRaisesRegex(DinoError, "rebuild"):
            reload(self.incus, self.payload)
        self.assertEqual(original, self.runner.resources)
        self.assertFalse(any("exec" in args for args, _ in self.runner.calls))

    def test_doctor_distinguishes_previous_policy_from_unsafe_drift_without_mutation(self):
        original = copy.deepcopy(self.runner.resources)
        with patch("pathlib.Path.read_text", autospec=True, side_effect=test_health.HealthTests().read_host_file), patch("shutil.which", return_value="/usr/bin/incus"), patch("os.geteuid", return_value=0), patch("os.cpu_count", return_value=4):
            result = doctor(self.incus, self.payload["config"])
            check = next(item for item in result["checks"] if item["name"] == "isolation")
            self.assertFalse(check["ok"])
            self.assertIn("recognized previous", check["detail"])
            self.assertFalse(result["workspace"]["ready"])
            self.assertEqual(original, self.runner.resources)
            self.runner.resources["/1.0/profiles"][0]["config"]["limits.cpu"] = "8"
            result = doctor(self.incus, self.payload["config"])
            self.assertIn("Unsafe", next(item for item in result["checks"] if item["name"] == "isolation")["detail"])
        self.assertFalse(any("exec" in args or "PUT" in args or "apt-get" in args for args, _ in self.runner.calls))

    def test_explicit_rebuild_upgrades_only_after_old_instance_deletion(self):
        provision.rebuild(self.incus, self.payload)
        delete_index = next(i for i, (args, _) in enumerate(self.runner.calls) if "delete" in args)
        writes = [(i, args) for i, (args, _) in enumerate(self.runner.calls) if "PUT" in args]
        self.assertTrue(writes)
        self.assertTrue(all(i > delete_index for i, _ in writes))
        self.assertTrue(all("/projects/" in args[-1] or "/profiles/" in args[-1] for _, args in writes))
        self.assertEqual(host.preflight(self.incus, self.payload["config"])["ready"], True)
        self.assertEqual(self.runner.resources["/1.0/profiles"][0]["config"][MARKER], "dino-v1")

    def test_previous_policy_with_drift_fails_before_any_mutation(self):
        for collection, key, value in [("profiles", "limits.cpu", "5"), ("profiles", "raw.apparmor", "unconfined"), ("projects", "restricted.devices.disk", "allow")]:
            runner = FakeRunner()
            runner.resources = copy.deepcopy(self.runner.resources)
            runner.resources["/1.0/" + collection][0]["config"][key] = value
            original = copy.deepcopy(runner.resources)
            with self.subTest(key=key), self.assertRaises(DinoError):
                provision.rebuild(Incus(runner), self.payload)
            self.assertEqual(original, runner.resources)
            self.assertFalse(any("delete" in args or "apt-get" in args for args, _ in runner.calls))

    def test_rebuild_rechecks_policy_after_image_copy_before_deletion(self):
        class ChangedDuringCopy(FakeRunner):
            def run(inner, args, **kwargs):
                result = super().run(args, **kwargs)
                if "copy" in args:
                    inner.resources["/1.0/profiles"][0]["config"]["security.privileged"] = "true"
                return result
        runner = ChangedDuringCopy()
        runner.resources = copy.deepcopy(self.runner.resources)
        with self.assertRaisesRegex(DinoError, "Unsafe"):
            provision.rebuild(Incus(runner), self.payload)
        self.assertFalse(any("delete" in args or "PUT" in args for args, _ in runner.calls))

    def test_partial_upgrade_with_existing_instance_is_not_reconciled(self):
        self.runner.resources["/1.0/projects"][0]["config"]["restricted.containers.nesting"] = "allow"
        with self.assertRaisesRegex(DinoError, "partial"):
            provision.rebuild(self.incus, self.payload)
        self.assertFalse(any("delete" in args or "PUT" in args for args, _ in self.runner.calls))

    def test_rebuild_resumes_each_exact_partial_upgrade_after_deletion(self):
        for fail_write in (1, 2, 3):
            class Interrupted(FakeRunner):
                writes = 0
                def run(inner, args, **kwargs):
                    if "PUT" in args:
                        inner.writes += 1
                        if inner.writes == fail_write:
                            raise DinoError("interrupted upgrade")
                    return super().run(args, **kwargs)
            runner = Interrupted()
            runner.resources = copy.deepcopy(self.runner.resources)
            with self.subTest(fail_write=fail_write):
                with self.assertRaisesRegex(DinoError, "interrupted"):
                    provision.rebuild(Incus(runner), self.payload)
                self.assertEqual(runner.resources["/1.0/instances"], [])
                runner.writes = 100
                provision.rebuild(Incus(runner), self.payload)
                self.assertTrue(host.preflight(Incus(runner), self.payload["config"])["ready"])
