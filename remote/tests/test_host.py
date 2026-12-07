import json
import unittest

from fixtures import request

import host
from common import DinoError, Incus
from fake_incus import FakeRunner


class HostTests(unittest.TestCase):
    def setUp(self):
        self.runner = FakeRunner()
        self.incus = Incus(self.runner)
        self.config = request()["config"]

    def test_bootstrap_is_idempotent_and_does_not_create_host_mounts(self):
        self.assertEqual(host.bootstrap(self.incus, self.config), {
            "project": "dino", "network": "dino0", "pool": "dino"
        })
        host.bootstrap(self.incus, self.config)
        for path, resources in self.runner.resources.items():
            self.assertLessEqual(len(resources), 1, path)
        project = self.runner.resources["/1.0/projects"][0]
        self.assertEqual(project["config"]["restricted"], "true")
        self.assertEqual(project["config"]["restricted.networks.access"], "dino0")
        profile = self.runner.resources["/1.0/profiles"][0]
        self.assertEqual(profile["config"]["security.privileged"], "false")
        self.assertEqual(profile["config"]["security.nesting"], "true")
        self.assertNotIn("raw.apparmor", profile["config"])
        self.assertEqual(profile["config"]["boot.autostart"], "true")
        self.assertEqual(project["config"]["restricted.containers.nesting"], "allow")
        self.assertEqual(project["config"]["restricted.containers.lowlevel"], "block")
        self.assertEqual(project["config"]["restricted.virtual-machines.lowlevel"], "block")
        self.assertEqual(project["config"]["limits.virtual-machines"], "0")
        self.assertEqual(profile["devices"]["root"], {
            "type": "disk", "path": "/", "pool": "dino", "size": "50GiB"
        })
        self.assertNotIn("source", profile["devices"]["root"])
        self.assertEqual(self.runner.resources["/1.0/storage-pools"][0]["driver"], "btrfs")
        self.assertEqual(self.runner.resources["/1.0/networks"][0]["config"]["ipv6.address"], "none")

    def test_verified_server_bucket_default_is_declared_and_other_project_drift_fails(self):
        host.bootstrap(self.incus, self.config)
        self.assertTrue(host.preflight(self.incus, self.config)["ready"])
        project = self.runner.resources["/1.0/projects"][0]
        self.assertEqual(project["config"]["features.storage.buckets"], "true")
        args = next(args for args, _ in self.runner.calls if "POST" in args and args[-1].startswith("/1.0/projects?"))
        self.assertEqual(json.loads(args[args.index("--data") + 1])["config"]["features.storage.buckets"], "true")
        project["config"]["features.storage.buckets"] = "false"
        with self.assertRaisesRegex(DinoError, "Unsafe"):
            host.preflight(self.incus, self.config, allow_previous=True)
        project["config"]["features.storage.buckets"] = "true"
        project["config"]["features.unknown"] = "true"
        with self.assertRaisesRegex(DinoError, "Unsafe"):
            host.preflight(self.incus, self.config, allow_previous=True)

    def test_bootstrap_refuses_each_foreign_resource_without_mutating_it(self):
        for collection, name in [("projects", "dino"), ("storage-pools", "dino"), ("networks", "dino0")]:
            with self.subTest(collection=collection):
                runner = FakeRunner()
                foreign = {"name": name, "config": {}}
                runner.resources["/1.0/" + collection] = [foreign]
                with self.assertRaisesRegex(DinoError, "foreign"):
                    host.bootstrap(Incus(runner), self.config)
                self.assertEqual(foreign, {"name": name, "config": {}})
                self.assertFalse(any("--request" in args and args[args.index("--request") + 1] != "GET"
                                     for args, _ in runner.calls))

    def test_preflight_rejects_profile_host_mount_and_foreign_instance(self):
        host.bootstrap(self.incus, self.config)
        self.runner.resources["/1.0/profiles"][0]["devices"]["host"] = {
            "type": "disk", "source": "/", "path": "/host"
        }
        with self.assertRaisesRegex(DinoError, "profile"):
            host.preflight(self.incus, self.config)
        self.runner.resources["/1.0/profiles"][0]["devices"].pop("host")
        self.runner.resources["/1.0/instances"] = [{"name": "workspace", "config": {}}]
        with self.assertRaisesRegex(DinoError, "foreign instance"):
            host.preflight(self.incus, self.config)

    def test_preflight_rejects_pool_without_effective_btrfs_mount_option(self):
        from common import Result
        class WrongMount(FakeRunner):
            def run(inner, args, **kwargs):
                if args == ["findmnt", "-n", "-o", "FSTYPE,OPTIONS", "--mountpoint", "/var/lib/incus/storage-pools/dino"]:
                    return Result(0, "btrfs rw,relatime\n")
                return super().run(args, **kwargs)
        runner = WrongMount()
        host.bootstrap(Incus(runner), self.config)
        with self.assertRaisesRegex(DinoError, "Btrfs mount"):
            host.preflight(Incus(runner), self.config)
        self.assertFalse(any("delete" in args for args, _ in runner.calls))

    def test_preflight_refuses_changed_pool_or_project_without_repair(self):
        host.bootstrap(self.incus, self.config)
        self.runner.resources["/1.0/storage-pools"][0]["driver"] = "dir"
        with self.assertRaisesRegex(DinoError, "pool"):
            host.preflight(self.incus, self.config)
        self.assertFalse(any("delete" in args for args, _ in self.runner.calls))


if __name__ == "__main__":
    unittest.main()
