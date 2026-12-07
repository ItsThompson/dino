import ast
from contextlib import ExitStack
import subprocess
import tempfile
import unittest
from pathlib import Path

from fixtures import rebuild_request
from fake_incus import FakeRunner
from common import DinoError, Incus, Result
from workspace_readiness import require_readiness, runtime_checks
from test_gpu_policy import GpuFilesystem
import host
import provision


class ExecutableGpuRunner(FakeRunner):
    def __init__(self, directory):
        super().__init__()
        self.directory = directory
        self.executed = []

    def run(self, args, **kwargs):
        if "exec" not in args or "nvidia-smi -L" not in args[-1]:
            return super().run(args, **kwargs)
        tree = ast.parse(args[-1])
        assignment = next(node for node in tree.body if isinstance(node, ast.Assign)
                          and any(isinstance(target, ast.Name) and target.id == "script" for target in node.targets))
        script = ast.literal_eval(assignment.value)
        self.executed.append(script)
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False,
                                env={"PATH": str(self.directory) + ":/usr/bin:/bin", "HOME": str(self.directory)})
        if result.returncode:
            raise DinoError("Guest executable exited " + str(result.returncode))
        return Result(0, result.stdout)


class GpuExecutionTests(unittest.TestCase):
    def test_gpu_output_never_hides_direct_or_docker_exit_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = rebuild_request()["config"]
            config["gpu"] = "wsl-nvidia"
            for failing in ["nvidia-smi", "docker", None]:
                for executable in ["nvidia-smi", "docker"]:
                    path = root / executable
                    code = 9 if executable == failing else 0
                    path.write_text("#!/bin/bash\nif [ \"${1:-}\" = image ]; then exit 0; fi\nprintf 'GPU 0: Test GPU (UUID: GPU-test)\\n'\nexit " + str(code) + "\n")
                    path.chmod(0o755)
                runner = ExecutableGpuRunner(root)
                with self.subTest(failing=failing):
                    checks = {check["name"]: check for check in runtime_checks(Incus(runner), config)}
                    self.assertEqual(checks["gpu-direct"]["ok"], failing != "nvidia-smi")
                    self.assertEqual(checks["gpu-docker"]["ok"], failing != "docker")
                    self.assertEqual(len(runner.executed), 2)
                    if failing:
                        with self.assertRaisesRegex(DinoError, "GPU detection failed"):
                            require_readiness(Incus(runner), config)
                        filesystem = GpuFilesystem(root / ("host-" + failing))
                        with ExitStack() as stack:
                            for context in filesystem.patches():
                                stack.enter_context(context)
                            payload = rebuild_request()
                            payload["config"] = config
                            host.bootstrap(Incus(runner), config)
                            with self.assertRaisesRegex(DinoError, "GPU detection failed"):
                                provision.rebuild(Incus(runner), payload)
                        self.assertFalse(any("user.dino.ready=true" in args for args, _ in runner.calls))
                    else:
                        require_readiness(Incus(runner), config)
