import json
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fixtures import rebuild_request
from fake_incus import FakeRunner
from common import DinoError, Incus, Result
import host
import provision
from workspace_readiness import runtime_checks, user_probe


class RuntimeReadinessTests(unittest.TestCase):
    def runner(self, fail=None):
        class RuntimeRunner(FakeRunner):
            def run(inner, args, **kwargs):
                if "exec" in args and fail and fail in args[-1]:
                    raise DinoError("simulated runtime failure")
                return super().run(args, **kwargs)
        runner = RuntimeRunner()
        host.bootstrap(Incus(runner), rebuild_request()["config"])
        return runner

    def test_native_tailscale_rebuild_publishes_ssh_before_manual_enrollment(self):
        class EnrollmentPendingRunner(FakeRunner):
            def run(inner, args, **kwargs):
                if "exec" in args:
                    script = args[-1]
                    if "sys.exit(guest.main())" in script:
                        script = json.loads(kwargs["input_text"])["readinessScript"]
                    if "tailscale pair" in script:
                        raise DinoError("Rex enrollment pending")
                return super().run(args, **kwargs)
        runner = EnrollmentPendingRunner()
        payload = rebuild_request()
        payload["config"]["rex"]["tailscale"] = True
        host.bootstrap(Incus(runner), payload["config"])

        result = provision.rebuild(Incus(runner), payload)

        self.assertEqual(result["ipv4"], "10.1.2.3")
        self.assertTrue(result["hostKey"].startswith("ssh-ed25519 "))
        self.assertTrue(any("user.dino.ready=true" in args for args, _ in runner.calls))
        uploads = [json.loads(stdin) for args, stdin in runner.calls if "exec" in args and stdin]
        self.assertEqual(len(uploads), 1)
        self.assertIn('command -v "$binary"', uploads[0]["readinessScript"])
        self.assertIn("os.kill(os.getpid(), 0)", uploads[0]["readinessScript"])
        self.assertIn("rex ls --json", uploads[0]["readinessScript"])
        self.assertIn("rex server status", uploads[0]["readinessScript"])
        probes = [args[-1] for args, _ in runner.calls if "exec" in args and "sys.exit(guest.main())" not in args[-1]]
        self.assertTrue(any("systemctl is-active --quiet ssh" in script for script in probes))
        self.assertTrue(any("docker info" in script for script in probes))
        self.assertTrue(any("cpuset.cpus.effective" in script for script in probes))
        self.assertTrue(any("rex ls --json" in script and "rex server status" in script for script in probes))
        self.assertFalse(any("tailscale pair" in script for script in probes))
        checks = runtime_checks(Incus(runner), payload["config"])
        self.assertTrue(next(check for check in checks if check["name"] == "tools-and-rex")["ok"])

    def test_native_tailscale_never_bypasses_failed_core_rex_commands(self):
        for phase in ["guest", "runtime"]:
            for command in ["rex ls --json", "rex server status"]:
                with self.subTest(phase=phase, command=command):
                    failures = []
                    class CoreRexFailureRunner(FakeRunner):
                        def run(inner, args, **kwargs):
                            if "exec" in args:
                                script = args[-1]
                                is_guest_apply = "sys.exit(guest.main())" in script
                                if is_guest_apply:
                                    script = json.loads(kwargs["input_text"])["readinessScript"]
                                if is_guest_apply == (phase == "guest") and command in script:
                                    failures.append(command)
                                    raise DinoError("Core Rex command failed")
                            return super().run(args, **kwargs)
                    runner = CoreRexFailureRunner()
                    payload = rebuild_request()
                    payload["config"]["rex"]["tailscale"] = True
                    host.bootstrap(Incus(runner), payload["config"])
                    with self.assertRaisesRegex(DinoError, "Rex"):
                        provision.rebuild(Incus(runner), payload)
                    self.assertEqual(failures, [command])
                    self.assertFalse(any("user.dino.ready=true" in args for args, _ in runner.calls))

    def test_user_probe_connects_to_the_actual_workspace_users_systemd_bus(self):
        account = SimpleNamespace(pw_dir="/home/builder", pw_uid=1234)
        script = "systemctl --user is-enabled --quiet rex.service"
        with patch("pwd.getpwnam", return_value=account) as lookup, patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as run:
            with self.assertRaises(SystemExit) as exited:
                exec(user_probe("builder", script), {})
        self.assertEqual(exited.exception.code, 0)
        lookup.assert_called_once_with("builder")
        run.assert_called_once_with(
            ["/usr/sbin/runuser", "--user", "builder", "--preserve-environment", "--", "bash", "-c", "set -eu\n" + script],
            cwd="/home/builder", env={"HOME": "/home/builder", "USER": "builder", "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8",
                                     "XDG_RUNTIME_DIR": "/run/user/1234", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1234/bus"},
            capture_output=True, check=False,
        )

    def test_docker_failure_blocks_ready_marker(self):
        runner = self.runner("docker info")
        with self.assertRaisesRegex(DinoError, "Docker") as failed:
            provision.rebuild(Incus(runner), rebuild_request())
        self.assertIn("vps/workspace is unavailable", str(failed.exception))
        self.assertIn("retry rebuild", str(failed.exception))
        self.assertFalse(any("user.dino.ready=true" in args for args, _ in runner.calls))

    def test_routine_readiness_reports_missing_diagnostic_asset_without_pulling_it(self):
        runner = self.runner("docker image inspect")
        checks = runtime_checks(Incus(runner), rebuild_request()["config"])
        docker = next(check for check in checks if check["name"] == "docker")
        self.assertFalse(docker["ok"])
        self.assertIn("diagnostic image", docker["detail"])
        self.assertFalse(any("docker pull" in " ".join(args) or "apt-get" in args or "restart" in args for args, _ in runner.calls))

    def test_effective_cgroup_mismatch_blocks_ready_marker(self):
        runner = self.runner("cpuset.cpus.effective")
        with self.assertRaisesRegex(DinoError, "cgroup"):
            provision.rebuild(Incus(runner), rebuild_request())
        self.assertFalse(any("user.dino.ready=true" in args for args, _ in runner.calls))

    def test_none_target_installs_docker_but_never_runs_gpu_commands(self):
        runner = self.runner()
        provision.rebuild(Incus(runner), rebuild_request())
        installs = [args for args, _ in runner.calls if "apt-get" in args and "install" in args]
        self.assertTrue(any("docker.io" in args and "apparmor" in args for args in installs))
        probes = [args[-1] for args, _ in runner.calls if "exec" in args and not "sys.exit(guest.main())" in args[-1]]
        self.assertTrue(any("docker info" in script for script in probes))
        self.assertFalse(any("nvidia-smi" in script or "nvidia-ctk" in script for script in probes))

    def test_outer_confinement_failure_blocks_readiness(self):
        runner = self.runner()
        runner.state["pid"] = 123
        original = runner.run
        def execute(args, **kwargs):
            if args == ["cat", "/proc/123/attr/current"]:
                return Result(0, "unconfined\n")
            return original(args, **kwargs)
        with patch.object(runner, "run", side_effect=execute), self.assertRaisesRegex(DinoError, "AppArmor"):
            provision.rebuild(Incus(runner), rebuild_request())
        self.assertFalse(any("user.dino.ready=true" in args for args, _ in runner.calls))
