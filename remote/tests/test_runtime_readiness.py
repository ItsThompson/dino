import unittest
from unittest.mock import patch

from fixtures import rebuild_request
from fake_incus import FakeRunner
from common import DinoError, Incus, Result
import host
import provision
from workspace_readiness import runtime_checks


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
