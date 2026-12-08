import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from common import DinoError, Result
import host_prerequisites
import host_boot
import host_packages


class HostRunner:
    def __init__(self):
        self.calls = []
        self.responses = {
            ("incus", "--version"): Result(0, "6.0.7\n"),
            ("findmnt", "-n", "-o", "FSTYPE", "--target", "/var/lib"): Result(0, "ext4\n"),
            ("aa-status", "--enabled"): Result(0),
            ("dpkg", "--print-architecture"): Result(0, "amd64\n"),
            ("incus", "--force-local", "query", "/1.0"): Result(0, '{"environment":{"server_version":"6.0.7"}}'),
        }

    def run(self, args, **kwargs):
        self.calls.append((args, kwargs))
        key = tuple(args)
        if key not in self.responses:
            raise AssertionError("Unexpected process: " + repr(args))
        result = self.responses[key]
        if args[0] == "gpg" and "--no-keyring" not in args:
            result = Result(2, result.stdout)
        if args[:2] == ["apt-get", "install"] and any(arg.startswith("incus=") for arg in args):
            self.responses[("incus", "--version")] = Result(0, "6.0.7")
        if args == ["systemctl", "daemon-reload"] and not result.code:
            for service in ("dino-securityfs.service", "apparmor.service", "incus.service"):
                self.responses[("systemctl", "show", service, "--property=NeedDaemonReload", "--value")] = Result(0, "no")
        if args[:2] == ["systemctl", "enable"] and not result.code:
            self.responses[("systemctl", "is-enabled", args[2])] = Result(0, "enabled")
        if args[:2] == ["systemctl", "start"] and not result.code:
            self.responses[("systemctl", "is-active", args[2])] = Result(0, "active")
        if args == ["systemctl", "restart", "incus.service"] and not result.code:
            self.responses[("incus", "--force-local", "query", "/1.0")] = Result(0, '{"environment":{"server_version":"6.0.7"}}')
        if result.code and kwargs.get("check", True):
            raise DinoError("Command failed: " + args[0])
        return result


class HostPrerequisitesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.paths = {
            "PID1": "proc/1/comm", "CGROUP_CONTROLLERS": "sys/fs/cgroup/cgroup.controllers",
            "FILESYSTEMS": "proc/filesystems", "APPARMOR_ENABLED": "sys/module/apparmor/parameters/enabled",
            "APPARMOR_PROFILES": "sys/kernel/security/apparmor/profiles", "KERNEL_RELEASE": "proc/sys/kernel/osrelease",
            "INCUS_DIRECTORY": "var/lib/incus",
        }
        self.patchers = [patch.object(host_prerequisites, name, self.root / relative)
                         for name, relative in self.paths.items()]
        self.patchers.extend([patch("os.geteuid", return_value=0),
                              patch.object(host_boot, "SYSTEMD_DIRECTORY", self.root / "etc/systemd/system"),
                              patch.object(host_boot, "OWNER_UID", self.root.stat().st_uid),
                              patch.object(host_packages, "OS_RELEASE", self.root / "etc/os-release"),
                              patch.object(host_packages, "SOURCE_FILE", self.root / "etc/apt/sources.list.d/zabbly-incus-lts-6.0.sources"),
                              patch.object(host_packages, "KEY_FILE", self.root / "etc/apt/keyrings/zabbly.asc"),
                              patch.object(host_packages, "SOURCES_DIRECTORY", self.root / "etc/apt/sources.list.d"),
                              patch.object(host_packages, "SOURCES_LIST", self.root / "etc/apt/sources.list")])
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.put("etc/os-release", 'ID=ubuntu\nVERSION_ID="24.04"\nVERSION_CODENAME=noble\n')
        self.put("proc/1/comm", "systemd\n")
        self.put("sys/fs/cgroup/cgroup.controllers", "cpu memory pids io\n")
        self.put("proc/filesystems", "nodev\tsysfs\n\tbtrfs\n")
        self.put("sys/module/apparmor/parameters/enabled", "Y\n")
        self.put("sys/kernel/security/apparmor/profiles", "example (enforce)\n")
        self.put("proc/sys/kernel/osrelease", "6.8.0-generic\n")
        (self.root / "var/lib").mkdir(parents=True)
        self.runner = HostRunner()
        self.runner.responses[("findmnt", "-n", "-o", "FSTYPE", "--target", str(self.root / "var/lib"))] = Result(0, "ext4\n")

    def put(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def test_rejects_kernel_or_enforcement_failures_without_mutation(self):
        cases = [("proc/1/comm", "init", "systemd"),
                 ("sys/fs/cgroup/cgroup.controllers", "cpu pids", "memory"),
                 ("sys/module/apparmor/parameters/enabled", "N", "AppArmor"),
                 ("sys/kernel/security/apparmor/profiles", "example (complain)", "enforce")]
        for name, content, message in cases:
            with self.subTest(name=name):
                previous = (self.root / name).read_text()
                self.put(name, content)
                with self.assertRaisesRegex(DinoError, message):
                    host_prerequisites.check_host(self.runner, {})
                self.put(name, previous)
        self.assertFalse(any(args[0] in {"apt-get", "systemctl"} for args, _ in self.runner.calls))

    def test_client_and_server_require_a_release_with_the_nested_apparmor_fix(self):
        versions = {"6.0.6": False, "6.0.7": True, "6.0.8": True,
                    "6.1": False, "6.18": False, "6.18.9": False,
                    "6.19": True, "6.19.1": True, "7.0": True, "7.1": True}
        for component in ["client", "server"]:
            for version, supported in versions.items():
                client = version if component == "client" else "6.0.7"
                server = version if component == "server" else "6.0.7"
                self.runner.responses[("incus", "--version")] = Result(0, client)
                self.runner.responses[("incus", "--force-local", "query", "/1.0")] = Result(0, '{"environment":{"server_version":"' + server + '"}}')
                with self.subTest(component=component, version=version):
                    if supported:
                        self.assertTrue(host_prerequisites.check_host(self.runner, {})["ready"])
                    else:
                        with self.assertRaisesRegex(DinoError, "Incus"):
                            host_prerequisites.check_host(self.runner, {})

    def test_requires_minimum_incus_and_linux_backing(self):
        for version in ["6.0", "6.0.6", "not-a-version"]:
            with self.subTest(version=version):
                self.runner.responses[("incus", "--version")] = Result(0, version)
                with self.assertRaisesRegex(DinoError, r"Incus >= 6.0.7"):
                    host_prerequisites.check_host(self.runner, {})
        self.runner.responses[("findmnt", "-n", "-o", "FSTYPE", "--target", str(self.root / "var/lib"))] = Result(0, "9p\n")
        with self.assertRaisesRegex(DinoError, "Linux filesystem"):
            host_prerequisites.check_host(self.runner, {})

    def test_boot_configuration_is_required_for_wsl_without_gpu(self):
        self.put("proc/sys/kernel/osrelease", "6.18-microsoft-standard-WSL2")
        with self.assertRaisesRegex(DinoError, "boot configuration"):
            host_prerequisites.check_host(self.runner, {"gpu": "none"})

    def test_old_incus_is_allowed_only_with_safe_supported_package_source(self):
        self.runner.responses[("incus", "--version")] = Result(0, "6.0.6")
        result = host_prerequisites.check_host(self.runner, {}, allow_package_upgrade=True)
        self.assertTrue(result["packageUpgradeRequired"])
        self.put("etc/os-release", 'ID=ubuntu\nVERSION_ID="22.04"\n')
        with self.assertRaisesRegex(DinoError, "Ubuntu 24.04"):
            host_prerequisites.check_host(self.runner, {}, allow_package_upgrade=True)
        self.assertFalse(any(args[0] == "apt-get" for args, _ in self.runner.calls))

    def test_foreign_source_blocks_preparation_before_mutation(self):
        self.put("etc/apt/sources.list.d/zabbly-incus-lts-6.0.sources", "Types: deb\nURIs: https://untrusted.example/\n")
        with self.assertRaisesRegex(DinoError, "source"):
            host_prerequisites.prepare_host(self.runner, {})
        self.assertFalse(any(args[0] in {"apt-get", "systemctl", "curl"} for args, _ in self.runner.calls))

    def test_windows_capacity_uses_actual_distribution_and_rejects_unavailable_space(self):
        self.runner.responses[("wslpath", "-w", "/")] = Result(0, "\\\\wsl.localhost\\Ubuntu-24.04\\\n")
        command = tuple(host_prerequisites.WINDOWS_SPACE_COMMAND)
        self.runner.responses[command] = Result(0, "123456789\n")
        self.assertEqual(host_prerequisites.windows_free_bytes(self.runner), 123456789)
        self.assertEqual(self.runner.calls[-1][1]["input_text"], '"Ubuntu-24.04"')
        script = host_prerequisites.WINDOWS_SPACE_COMMAND[-1]
        self.assertIn("Get-Volume -FilePath", script)
        self.assertNotIn("C:\\", script)
        self.runner.responses[command] = Result(0, "")
        with self.assertRaisesRegex(DinoError, "Windows physical"):
            host_prerequisites.windows_free_bytes(self.runner)

    def setup_package_processes(self):
        for package in host_packages.HOST_PACKAGES:
            self.runner.responses[("dpkg-query", "-W", "--showformat=${db:Status-Abbrev}", package)] = Result(0, "ii ")
        self.runner.responses[tuple(host_packages.GPG_COMMAND)] = Result(0,
            "pub:::::::::\nfpr:::::::::4EFC590696CB15B87C73A3AD82CC8797C838DCFD:\n")
        for service in ("apparmor.service", "incus.service", "dino-securityfs.service", "incus.socket", "incus-startup.service"):
            state = "indirect" if service == "incus.service" else "enabled"
            self.runner.responses[("systemctl", "is-enabled", service)] = Result(0, state)
            self.runner.responses[("systemctl", "is-active", service)] = Result(0, "active")

    def put_approved_source(self):
        self.put("etc/apt/keyrings/zabbly.asc", "approved-armored-key")
        self.put("etc/apt/sources.list.d/zabbly-incus-lts-6.0.sources",
                 "Enabled: yes\nTypes: deb\nURIs: https://pkgs.zabbly.com/incus/lts-6.0\n"
                 "Suites: noble\nComponents: main\nArchitectures: amd64\nSigned-By: " + str(host_packages.KEY_FILE) + "\n")

    def test_preparation_of_current_host_does_not_install_or_restart(self):
        self.setup_package_processes()
        self.put_approved_source()
        result = host_prerequisites.prepare_host(self.runner, {})
        self.assertTrue(result["ready"])
        self.assertFalse(any(args[0] == "apt-get" or "restart" in args or "start" in args
                             for args, _ in self.runner.calls))

    def test_supported_incus_is_preserved_when_host_packages_or_source_are_missing(self):
        for version in ["6.0.7", "6.19", "7.0"]:
            for missing_package in [False, True]:
                with self.subTest(version=version, missing_package=missing_package):
                    host_packages.SOURCE_FILE.unlink(missing_ok=True)
                    host_packages.KEY_FILE.unlink(missing_ok=True)
                    self.setup_install_processes()
                    self.runner.calls.clear()
                    self.runner.responses[("incus", "--version")] = Result(0, version)
                    self.runner.responses[("incus", "--force-local", "query", "/1.0")] = Result(0, '{"environment":{"server_version":"' + version + '"}}')
                    if missing_package:
                        self.runner.responses[("dpkg-query", "-W", "--showformat=${db:Status-Abbrev}", "apparmor")] = Result(1)

                    result = host_prerequisites.prepare_host(self.runner, {})

                    self.assertTrue(result["ready"])
                    self.assertEqual(result["incusVersion"], version)
                    commands = [args for args, _ in self.runner.calls]
                    self.assertFalse(any(any(arg.startswith(("incus=", "incus-client=")) for arg in args) for args in commands))
                    self.assertFalse(any("restart" in args for args in commands))
                    self.assertFalse(host_packages.SOURCE_FILE.exists())
                    self.assertFalse(host_packages.KEY_FILE.exists())
                    if missing_package:
                        self.assertIn(["apt-get", "install", "-y", "--no-install-recommends", "ca-certificates", "curl", "gnupg", *host_packages.HOST_PACKAGES], commands)
                    else:
                        self.assertFalse(any(args[0] == "apt-get" for args in commands))

    def test_signing_key_probe_uses_no_keyring_and_still_rejects_nonzero_exit(self):
        self.setup_package_processes()
        self.put_approved_source()
        self.assertTrue(host_prerequisites.prepare_host(self.runner, {})["ready"])
        probes = [args for args, _ in self.runner.calls if args[0] == "gpg"]
        self.assertTrue(probes)
        self.assertTrue(all("--no-keyring" in args and "--no-default-keyring" not in args for args in probes))
        self.assertTrue(all(args[args.index("--homedir") + 1] == "/proc" for args in probes))
        key = tuple(host_packages.GPG_COMMAND)
        self.runner.responses[key] = Result(2, self.runner.responses[key].stdout)
        with self.assertRaisesRegex(DinoError, "fingerprint"):
            host_prerequisites.prepare_host(self.runner, {})
        self.assertFalse(any(args[0] in {"apt-get", "curl"} for args, _ in self.runner.calls))

    def test_signing_key_mismatch_or_symlink_blocks_all_mutations(self):
        self.setup_package_processes()
        self.put_approved_source()
        self.runner.responses[tuple(host_packages.GPG_COMMAND)] = Result(0, "pub:::::::::\nfpr:::::::::BAD:\n")
        with self.assertRaisesRegex(DinoError, "fingerprint"):
            host_prerequisites.prepare_host(self.runner, {})
        host_packages.KEY_FILE.unlink()
        host_packages.KEY_FILE.symlink_to(self.root / "etc/os-release")
        with self.assertRaisesRegex(DinoError, "Unsafe"):
            host_prerequisites.prepare_host(self.runner, {})
        self.assertFalse(any(args[0] in {"apt-get", "systemctl", "curl"} for args, _ in self.runner.calls))

    def test_boot_drift_blocks_package_changes(self):
        self.put("proc/sys/kernel/osrelease", "6.18-microsoft-standard-WSL2")
        self.put("etc/systemd/system/dino-securityfs.service", "[Service]\nExecStart=/bin/true\n")
        with self.assertRaisesRegex(DinoError, "Unsafe WSL boot"):
            host_prerequisites.prepare_host(self.runner, {})
        self.assertFalse(any(args[0] in {"apt-get", "curl"} for args, _ in self.runner.calls))

    def test_atomic_install_preserves_existing_files_and_rejects_symlink(self):
        path = self.root / "etc/managed.conf"
        self.assertTrue(host_boot.atomic_install(path, "expected\n"))
        self.assertFalse(host_boot.atomic_install(path, "expected\n"))
        with self.assertRaisesRegex(DinoError, "Refusing changed"):
            host_boot.atomic_install(path, "changed\n")
        self.assertEqual(path.read_text(), "expected\n")
        self.assertEqual(list(path.parent.glob(".dino-*")), [])
        link = path.parent / "alias.conf"
        link.symlink_to(path)
        with self.assertRaisesRegex(DinoError, "Unsafe"):
            host_boot.atomic_install(link, "changed\n")
        self.assertEqual(path.read_text(), "expected\n")

    def setup_install_processes(self):
        self.setup_package_processes()
        commands = [
            ["apt-get", "update"],
            ["apt-get", "install", "-y", "--no-install-recommends", "ca-certificates", "curl", "gnupg",
             "btrfs-progs", "uidmap", "dnsmasq-base", "nftables", "kmod", "apparmor"],
            ["apt-get", "-o", "Dir::Etc::sourcelist=" + str(host_packages.SOURCE_FILE),
             "-o", "Dir::Etc::sourceparts=-", "-o", "APT::Get::List-Cleanup=0", "update"],
            ["dpkg", "--compare-versions", "6.0.7-1", "ge", "6.0.7"],
            ["apt-get", "install", "-y", "--no-install-recommends", "incus=6.0.7-1", "incus-client=6.0.7-1"],
        ]
        for command in commands:
            self.runner.responses[tuple(command)] = Result(0)
        self.runner.responses[("curl", "--fail", "--silent", "--show-error", "--proto", "=https", "https://pkgs.zabbly.com/key.asc")] = Result(0, "approved-armored-key")
        self.runner.responses[("apt-cache", "madison", "incus")] = Result(0,
            "incus | 6.0.7-1 | https://pkgs.zabbly.com/incus/lts-6.0 noble/main amd64 Packages\n")

    def setup_boot_processes(self):
        for service in ("dino-securityfs.service", "apparmor.service", "incus.service"):
            self.runner.responses[("systemctl", "show", service, "--property=NeedDaemonReload", "--value")] = Result(0, "no")
        self.runner.responses[("findmnt", "-n", "-o", "FSTYPE", "--mountpoint", "/sys/kernel/security")] = Result(0, "securityfs")
        self.runner.responses[("systemctl", "daemon-reload")] = Result(0)
        for service, dependency, dropin in [
            ("apparmor.service", "dino-securityfs.service", "securityfs.conf"),
            ("incus.service", "apparmor.service", "apparmor.conf"),
        ]:
            for relation in ("Requires", "After"):
                self.runner.responses[("systemctl", "show", service, "--property=" + relation, "--value")] = Result(0, dependency)
            self.runner.responses[("systemctl", "show", service, "--property=DropInPaths", "--value")] = Result(0,
                str(host_boot.SYSTEMD_DIRECTORY / (service + ".d") / dropin))
        self.runner.responses[("systemctl", "show", "dino-securityfs.service", "--property=FragmentPath", "--value")] = Result(0,
            str(host_boot.SYSTEMD_DIRECTORY / "dino-securityfs.service"))
        self.runner.responses[("systemctl", "show", "dino-securityfs.service", "--property=DropInPaths", "--value")] = Result(0)
        self.runner.responses[("systemctl", "show", "incus.service", "--property=ExecStartPre", "--value")] = Result(0,
            "{ path=/usr/sbin/aa-status ; argv[]=/usr/sbin/aa-status --enabled ; ignore_errors=no ; }")

    def test_installs_pinned_incus_from_approved_scoped_repository(self):
        self.setup_install_processes()
        self.runner.responses[("incus", "--version")] = Result(0, "6.0.0")
        result = host_prerequisites.prepare_host(self.runner, {})
        self.assertEqual(result["incusVersion"], "6.0.7")
        source = host_packages.SOURCE_FILE.read_text()
        self.assertIn("Signed-By: " + str(host_packages.KEY_FILE), source)
        self.assertIn("https://pkgs.zabbly.com/incus/lts-6.0", source)
        self.assertEqual(host_packages.KEY_FILE.read_text(), "approved-armored-key")
        self.assertFalse(any("trusted=yes" in arg for args, _ in self.runner.calls for arg in args))
        self.assertIn(["apt-get", "-o", "Dir::Etc::sourcelist=" + str(host_packages.SOURCE_FILE),
                       "-o", "Dir::Etc::sourceparts=-", "-o", "APT::Get::List-Cleanup=0", "update"],
                      [args for args, _ in self.runner.calls])

    def test_resolute_preflight_allows_upgrade_without_mutation(self):
        self.put("etc/os-release", 'ID=ubuntu\nVERSION_ID="26.04"\nVERSION_CODENAME=resolute\n')
        self.runner.responses[("incus", "--version")] = Result(0, "6.0.5")
        self.runner.responses[("incus", "--force-local", "query", "/1.0")] = Result(0, '{"environment":{"server_version":"6.0.5"}}')

        result = host_prerequisites.check_host(self.runner, {}, allow_package_upgrade=True)

        self.assertTrue(result["packageUpgradeRequired"])
        self.assertFalse(any(args[0] in {"apt-get", "curl", "systemctl"} for args, _ in self.runner.calls))
        self.assertFalse(host_packages.SOURCE_FILE.exists())

    def test_resolute_installs_matching_lts_package_and_is_idempotent(self):
        self.put("etc/os-release", 'ID=ubuntu\nVERSION_ID="26.04"\nVERSION_CODENAME=resolute\n')
        self.setup_install_processes()
        self.runner.responses[("incus", "--version")] = Result(0, "6.0.5")
        self.runner.responses[("incus", "--force-local", "query", "/1.0")] = Result(0, '{"environment":{"server_version":"6.0.5"}}')
        version = "1:6.0.7-ubuntu26.04-202611302339"
        self.runner.responses[("apt-cache", "madison", "incus")] = Result(0,
            "incus | 6.0.8-1 | https://pkgs.zabbly.com/incus/lts-6.0 noble/main amd64 Packages\n"
            "incus | " + version + " | https://pkgs.zabbly.com/incus/lts-6.0 resolute/main amd64 Packages\n")
        install = ["apt-get", "install", "-y", "--no-install-recommends", "incus=" + version, "incus-client=" + version]
        self.runner.responses[tuple(install)] = Result(0)
        self.runner.responses[("systemctl", "restart", "incus.service")] = Result(0)

        result = host_prerequisites.prepare_host(self.runner, {})

        self.assertEqual(result["incusVersion"], "6.0.7")
        self.assertIn("Suites: resolute\n", host_packages.SOURCE_FILE.read_text())
        self.assertNotIn("noble", host_packages.SOURCE_FILE.read_text())
        commands = [args for args, _ in self.runner.calls]
        self.assertIn(install, commands)
        self.assertGreater(commands.index(["systemctl", "restart", "incus.service"]), commands.index(install))
        self.runner.calls.clear()
        self.assertTrue(host_prerequisites.prepare_host(self.runner, {})["ready"])
        self.assertFalse(any(args[0] == "apt-get" or "restart" in args for args, _ in self.runner.calls))

    def test_package_candidates_from_other_ubuntu_release_are_rejected(self):
        self.setup_install_processes()
        self.runner.responses[("incus", "--version")] = Result(0, "6.0.5")
        self.runner.responses[("apt-cache", "madison", "incus")] = Result(0,
            "incus | 6.0.7-1 | https://pkgs.zabbly.com/incus/lts-6.0 resolute/main amd64 Packages\n")
        with self.assertRaisesRegex(DinoError, "no Incus >= 6.0.7"):
            host_prerequisites.prepare_host(self.runner, {})
        self.assertFalse(any(any(arg.startswith("incus=") for arg in args) for args, _ in self.runner.calls))

    def test_resolute_rejects_existing_noble_source_before_mutation(self):
        self.put("etc/os-release", 'ID=ubuntu\nVERSION_ID="26.04"\nVERSION_CODENAME=resolute\n')
        self.put_approved_source()
        with self.assertRaisesRegex(DinoError, "Refusing changed or foreign Incus apt source"):
            host_prerequisites.prepare_host(self.runner, {})
        self.assertFalse(any(args[0] in {"apt-get", "curl", "systemctl"} for args, _ in self.runner.calls))
        self.assertIn("Suites: noble\n", host_packages.SOURCE_FILE.read_text())

    def test_unsupported_or_mismatched_ubuntu_release_fails_before_mutation(self):
        releases = [("ubuntu", "22.04", "jammy"), ("ubuntu", "26.04", "noble"),
                    ("ubuntu", "24.04", "resolute"), ("debian", "26.04", "resolute")]
        for distro, version, suite in releases:
            with self.subTest(distro=distro, version=version, suite=suite):
                self.put("etc/os-release", "ID=" + distro + "\nVERSION_ID=" + version + "\nVERSION_CODENAME=" + suite + "\n")
                with self.assertRaisesRegex(DinoError, "supports only Ubuntu"):
                    host_prerequisites.prepare_host(self.runner, {})
        self.assertFalse(any(args[0] in {"apt-get", "curl", "systemctl"} for args, _ in self.runner.calls))

    def test_wsl_installs_boot_guards_before_package_install_and_is_idempotent(self):
        self.setup_install_processes()
        self.runner.responses[("incus", "--version")] = Result(0, "6.0.0")
        self.setup_boot_processes()
        self.put("proc/sys/kernel/osrelease", "6.18-microsoft-standard-WSL2")
        result = host_prerequisites.prepare_host(self.runner, {})
        self.assertTrue(result["wsl"])
        commands = [args for args, _ in self.runner.calls]
        reload_position = commands.index(["systemctl", "daemon-reload"])
        install_position = next(index for index, args in enumerate(commands) if args[0] == "apt-get")
        self.assertLess(reload_position, install_position)
        unit = (host_boot.SYSTEMD_DIRECTORY / "dino-securityfs.service").read_text()
        self.assertIn("ConditionPathIsMountPoint=!/sys/kernel/security", unit)
        self.assertIn("ExecStart=/usr/bin/mount -t securityfs -o nosuid,nodev,noexec securityfs /sys/kernel/security", unit)
        self.assertIn("DefaultDependencies=no", unit)
        self.runner.calls.clear()
        host_prerequisites.prepare_host(self.runner, {})
        self.assertFalse(any(args[0] == "apt-get" or args[:2] in [["systemctl", "daemon-reload"], ["systemctl", "start"], ["systemctl", "restart"]]
                             for args, _ in self.runner.calls))

    def test_foreign_effective_dropin_is_rejected_before_mutation(self):
        self.setup_install_processes()
        self.setup_boot_processes()
        self.put("proc/sys/kernel/osrelease", "6.18-microsoft-standard-WSL2")
        self.runner.responses[("systemctl", "show", "incus.service", "--property=DropInPaths", "--value")] = Result(0, "/run/systemd/system/incus.service.d/override.conf")
        with self.assertRaisesRegex(DinoError, "drop-in"):
            host_prerequisites.prepare_host(self.runner, {})
        self.assertFalse(host_packages.SOURCE_FILE.exists())
        self.assertFalse(any(args[0] == "apt-get" or args[:2] == ["systemctl", "daemon-reload"]
                             for args, _ in self.runner.calls))

    def test_indirect_incus_requires_enabled_socket_and_startup_without_enabling_daemon(self):
        self.setup_install_processes()
        self.setup_boot_processes()
        self.put("proc/sys/kernel/osrelease", "6.18-microsoft-standard-WSL2")
        self.assertTrue(host_prerequisites.prepare_host(self.runner, {})["ready"])
        self.assertNotIn(("systemctl", "enable", "incus.service"), [tuple(args) for args, _ in self.runner.calls])
        for unit in ("incus.socket", "incus-startup.service"):
            self.runner.responses[("systemctl", "is-enabled", unit)] = Result(1, "disabled")
            with self.subTest(unit=unit), self.assertRaisesRegex(DinoError, unit):
                host_prerequisites.check_host(self.runner, {})
            self.runner.responses[("systemctl", "is-enabled", unit)] = Result(0, "enabled")

    def test_masked_but_active_incus_daemon_fails_without_unmasking_or_reconciling(self):
        self.setup_install_processes()
        self.setup_boot_processes()
        self.put("proc/sys/kernel/osrelease", "6.18-microsoft-standard-WSL2")
        host_prerequisites.prepare_host(self.runner, {})
        self.runner.calls.clear()
        for state in ["masked", "masked-runtime", "disabled", "static", "not-found"]:
            self.runner.responses[("systemctl", "is-enabled", "incus.service")] = Result(1, state)
            with self.subTest(state=state):
                with self.assertRaisesRegex(DinoError, "Incus daemon unit"):
                    host_prerequisites.check_host(self.runner, {})
                with self.assertRaisesRegex(DinoError, "Incus daemon unit"):
                    host_prerequisites.prepare_host(self.runner, {})
        self.assertFalse(any(args[0] == "apt-get" or any(action in args for action in ["enable", "unmask", "restart", "start"])
                             for args, _ in self.runner.calls))
        for state in ["enabled", "indirect"]:
            self.runner.responses[("systemctl", "is-enabled", "incus.service")] = Result(0, state)
            self.assertTrue(host_prerequisites.check_host(self.runner, {})["ready"])

    def test_preparation_enables_incus_activation_units_without_enabling_or_restarting_daemon(self):
        self.setup_install_processes()
        self.setup_boot_processes()
        self.put("proc/sys/kernel/osrelease", "6.18-microsoft-standard-WSL2")
        for unit in ("incus.socket", "incus-startup.service"):
            self.runner.responses[("systemctl", "is-enabled", unit)] = Result(1, "disabled")
            self.runner.responses[("systemctl", "enable", unit)] = Result(0)
        self.runner.responses[("systemctl", "is-active", "incus.socket")] = Result(3, "inactive")
        self.runner.responses[("systemctl", "start", "incus.socket")] = Result(0)
        self.assertTrue(host_prerequisites.prepare_host(self.runner, {})["ready"])
        commands = [args for args, _ in self.runner.calls]
        self.assertIn(["systemctl", "enable", "incus.socket"], commands)
        self.assertIn(["systemctl", "enable", "incus-startup.service"], commands)
        self.assertIn(["systemctl", "start", "incus.socket"], commands)
        self.assertNotIn(["systemctl", "enable", "incus.service"], commands)
        self.assertFalse(any("restart" in args for args in commands))

    def test_active_securityfs_mount_does_not_require_active_oneshot(self):
        self.setup_install_processes()
        self.setup_boot_processes()
        self.put("proc/sys/kernel/osrelease", "6.18-microsoft-standard-WSL2")
        self.runner.responses[("systemctl", "is-active", "dino-securityfs.service")] = Result(3, "inactive")
        result = host_prerequisites.prepare_host(self.runner, {})
        self.assertTrue(result["ready"])
        self.assertNotIn((["systemctl", "start", "dino-securityfs.service"], {}), self.runner.calls)

    def test_atomic_install_failure_leaves_no_partial_file(self):
        path = self.root / "etc/managed.conf"
        with patch("os.link", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(DinoError, "safely install"):
                host_boot.atomic_install(path, "complete\n")
        self.assertFalse(path.exists())
        self.assertEqual(list(path.parent.glob(".dino-*")), [])

    def test_old_server_is_rejected_even_when_client_is_supported(self):
        self.runner.responses[("incus", "--force-local", "query", "/1.0")] = Result(0, '{"environment":{"server_version":"6.0"}}')
        with self.assertRaisesRegex(DinoError, "Incus >= 6.0.7"):
            host_prerequisites.check_host(self.runner, {})

    def test_package_epoch_cannot_satisfy_the_upstream_minimum(self):
        self.setup_install_processes()
        self.runner.responses[("incus", "--version")] = Result(0, "6.0.0")
        self.runner.responses[("apt-cache", "madison", "incus")] = Result(0,
            "incus | 1:6.0.0-1 | https://pkgs.zabbly.com/incus/lts-6.0 noble/main amd64 Packages\n")
        with self.assertRaisesRegex(DinoError, "no Incus >= 6.0.7"):
            host_prerequisites.prepare_host(self.runner, {})
        self.assertFalse(any(any(arg.startswith("incus=") for arg in args) for args, _ in self.runner.calls))

    def test_feature_release_cannot_be_restarted_into_lts_even_with_supported_client(self):
        self.setup_install_processes()
        self.put_approved_source()
        for client, server in [("6.0.7", "6.18"), ("6.0.6", "6.18"), ("6.18", "6.0.7")]:
            self.runner.responses[("incus", "--version")] = Result(0, client)
            self.runner.responses[("incus", "--force-local", "query", "/1.0")] = Result(0, '{"environment":{"server_version":"' + server + '"}}')
            with self.subTest(client=client, server=server):
                with self.assertRaisesRegex(DinoError, "manual supported forward upgrade"):
                    host_prerequisites.check_host(self.runner, {}, allow_package_upgrade=True)
                with self.assertRaisesRegex(DinoError, "manual supported forward upgrade"):
                    host_prerequisites.prepare_host(self.runner, {})
        self.assertFalse(any(args[0] in {"apt-get", "curl"} or any(action in args for action in ["enable", "unmask", "restart", "start"])
                             for args, _ in self.runner.calls))

    def test_preparation_restarts_only_an_old_server_after_package_upgrade(self):
        self.setup_install_processes()
        self.put_approved_source()
        self.runner.responses[("incus", "--force-local", "query", "/1.0")] = Result(0, '{"environment":{"server_version":"6.0"}}')
        self.runner.responses[("systemctl", "restart", "incus.service")] = Result(0)
        result = host_prerequisites.prepare_host(self.runner, {})
        self.assertEqual(result["incusVersion"], "6.0.7")
        commands = [args for args, _ in self.runner.calls]
        install = next(index for index, args in enumerate(commands) if "incus=6.0.7-1" in args)
        self.assertGreater(commands.index(["systemctl", "restart", "incus.service"]), install)
        self.assertEqual(commands.count(["systemctl", "restart", "incus.service"]), 1)

    def test_preparation_propagates_failed_server_restart(self):
        self.setup_install_processes()
        self.put_approved_source()
        self.runner.responses[("incus", "--force-local", "query", "/1.0")] = Result(0, '{"environment":{"server_version":"6.0"}}')
        self.runner.responses[("systemctl", "restart", "incus.service")] = Result(1)
        with self.assertRaisesRegex(DinoError, "systemctl"):
            host_prerequisites.prepare_host(self.runner, {})

    def test_shadowed_securityfs_unit_blocks_all_changes(self):
        self.setup_install_processes()
        self.setup_boot_processes()
        self.put("proc/sys/kernel/osrelease", "6.18-microsoft-standard-WSL2")
        self.runner.responses[("systemctl", "show", "dino-securityfs.service", "--property=FragmentPath", "--value")] = Result(0,
            "/run/systemd/system/dino-securityfs.service")
        with self.assertRaisesRegex(DinoError, "securityfs service"):
            host_prerequisites.prepare_host(self.runner, {})
        self.assertFalse(host_packages.SOURCE_FILE.exists())
        self.assertFalse((host_boot.SYSTEMD_DIRECTORY / "dino-securityfs.service").exists())
        self.assertFalse(any(args[0] == "apt-get" for args, _ in self.runner.calls))

    def test_stale_boot_configuration_requires_preparation_not_readonly_repair(self):
        self.setup_install_processes()
        self.setup_boot_processes()
        self.put("proc/sys/kernel/osrelease", "6.18-microsoft-standard-WSL2")
        host_prerequisites.prepare_host(self.runner, {})
        self.runner.calls.clear()
        self.runner.responses[("systemctl", "show", "incus.service", "--property=NeedDaemonReload", "--value")] = Result(0, "yes")
        with self.assertRaisesRegex(DinoError, "reload"):
            host_prerequisites.check_host(self.runner, {})
        self.assertFalse(any(args == ["systemctl", "daemon-reload"] for args, _ in self.runner.calls))
        host_prerequisites.prepare_host(self.runner, {})
        self.assertIn((["systemctl", "daemon-reload"], {}), self.runner.calls)
        self.assertFalse(any("restart" in args for args, _ in self.runner.calls))

    def test_unsupported_source_architecture_fails_before_mutation(self):
        self.runner.responses[("dpkg", "--print-architecture")] = Result(0, "arm64\n")
        with self.assertRaisesRegex(DinoError, "amd64"):
            host_prerequisites.prepare_host(self.runner, {})
        self.assertFalse(any(args[0] in {"apt-get", "curl", "systemctl"} for args, _ in self.runner.calls))

    def test_supported_host_passes_without_mutation(self):
        result = host_prerequisites.check_host(self.runner, {})
        self.assertTrue(result["ready"])
        self.assertFalse(result["wsl"])
        self.assertEqual(result["incusVersion"], "6.0.7")
        self.assertEqual({args[0] for args, _ in self.runner.calls}, {"findmnt", "aa-status", "incus"})


if __name__ == "__main__":
    unittest.main()
