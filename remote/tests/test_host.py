import unittest
from unittest.mock import Mock, call, patch

from fixtures import request

import host
from common import DinoError, Incus, Runner
from fake_incus import FakeRunner


class HostTests(unittest.TestCase):
    def setUp(self):
        self.runner = FakeRunner()
        self.incus = Incus(self.runner)
        self.config = request()["config"]

    def test_installs_all_host_command_dependencies_before_starting_incus(self):
        runner = Mock(spec=Runner)
        with patch("pathlib.Path.read_text", return_value="ID=ubuntu\n"):
            host.install_host(runner)
        self.assertEqual(runner.run.call_args_list, [
            call(["apt-get", "update"]),
            call(["apt-get", "install", "-y", "--no-install-recommends", "incus", "btrfs-progs", "uidmap", "dnsmasq-base", "nftables", "kmod"]),
            call(["modprobe", "btrfs"]),
            call(["systemctl", "enable", "--now", "incus"]),
        ])

    def test_refuses_non_ubuntu_host_without_package_changes(self):
        runner = Mock(spec=Runner)
        with patch("pathlib.Path.read_text", return_value="ID=debian\n"), self.assertRaisesRegex(DinoError, "Ubuntu"):
            host.install_host(runner)
        runner.run.assert_not_called()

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
        self.assertEqual(profile["config"]["security.nesting"], "false")
        self.assertEqual(profile["config"]["raw.apparmor"],
                         "signal peer=@{profile_name}//&unconfined,\n"
                         "ptrace (trace,tracedby,read,readby) peer=@{profile_name}//&unconfined,")
        self.assertEqual(project["config"]["restricted.containers.lowlevel"], "allow")
        self.assertEqual(project["config"]["restricted.virtual-machines.lowlevel"], "allow")
        self.assertEqual(project["config"]["limits.virtual-machines"], "0")
        self.assertEqual(profile["devices"]["root"], {
            "type": "disk", "path": "/", "pool": "dino", "size": "50GiB"
        })
        self.assertNotIn("source", profile["devices"]["root"])
        self.assertEqual(self.runner.resources["/1.0/storage-pools"][0]["driver"], "btrfs")
        self.assertEqual(self.runner.resources["/1.0/networks"][0]["config"]["ipv6.address"], "none")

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

    def test_preflight_refuses_changed_pool_or_project_without_repair(self):
        host.bootstrap(self.incus, self.config)
        self.runner.resources["/1.0/storage-pools"][0]["driver"] = "dir"
        with self.assertRaisesRegex(DinoError, "pool"):
            host.preflight(self.incus, self.config)
        self.assertFalse(any("delete" in args for args, _ in self.runner.calls))


if __name__ == "__main__":
    unittest.main()
