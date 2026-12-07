import subprocess
import unittest
from unittest.mock import patch

from fixtures import request

import controller
from common import DinoError, Incus, MARKER, OWNER, Runner
from fake_incus import FakeRunner
from host import bootstrap
from inspect_workspace import private_ipv4

MEMINFO = "MemTotal: 8388608 kB\nMemAvailable: 7340032 kB\n"


class InspectionTests(unittest.TestCase):
    def test_status_reads_usage_and_marks_stopped_workspace_unready(self):
        runner = FakeRunner()
        bootstrap(Incus(runner), request()["config"])
        runner.resources["/1.0/instances"] = [{
            "name": "workspace", "config": {MARKER: OWNER, "user.dino.ready": "true"}
        }]
        runner.state["status"] = "Stopped"
        with patch("shutil.which", return_value="/usr/bin/incus"), patch("pathlib.Path.read_text", return_value=MEMINFO):
            result = controller.dispatch(request(), runner)
        self.assertEqual(result["workspace"], {
            "name": "workspace", "status": "Stopped", "memoryBytes": 100,
            "diskBytes": 200, "ipv4": "10.1.2.3", "ready": False,
        })

    def test_doctor_and_repositories_before_bootstrap_are_honest(self):
        with patch("shutil.which", return_value=None), patch("pathlib.Path.read_text", return_value=MEMINFO):
            result = controller.dispatch(request("doctor"))
            repositories = controller.dispatch(request("repos"))
        self.assertIsNone(result["workspace"])
        self.assertEqual(result["checks"][0], {"name": "incus", "ok": False, "detail": "bootstrap required"})
        self.assertEqual(repositories, {"repositories": []})

    def test_doctor_requires_a_ready_running_workspace(self):
        for condition in ["missing", "stopped", "unready"]:
            with self.subTest(condition=condition):
                runner = FakeRunner()
                bootstrap(Incus(runner), request()["config"])
                if condition != "missing":
                    runner.resources["/1.0/instances"] = [{
                        "name": "workspace", "type": "container", "profiles": ["dino"], "devices": {},
                        "config": {MARKER: OWNER, "user.dino.ready": "false" if condition == "unready" else "true"},
                    }]
                if condition == "stopped":
                    runner.state["status"] = "Stopped"
                with patch("shutil.which", return_value="/usr/bin/incus"), patch("pathlib.Path.read_text", return_value=MEMINFO), patch("os.cpu_count", return_value=4):
                    result = controller.dispatch(request("doctor"), runner)
                self.assertTrue(any(check["name"] == "workspace" and not check["ok"] for check in result["checks"]))

    def test_status_and_doctor_select_managed_eth0_before_docker_bridge(self):
        runner = FakeRunner()
        bootstrap(Incus(runner), request()["config"])
        runner.resources["/1.0/instances"] = [{
            "name": "workspace", "type": "container", "profiles": ["dino"], "devices": {},
            "config": {MARKER: OWNER, "user.dino.ready": "true"},
        }]
        runner.state["network"] = {
            "docker0": {"addresses": [{"family": "inet", "scope": "global", "address": "172.17.0.1"}]},
            "eth0": {"addresses": [{"family": "inet", "scope": "global", "address": "10.1.2.3"}]},
        }
        for operation in ["status", "doctor"]:
            with self.subTest(operation=operation), patch("shutil.which", return_value="/usr/bin/incus"), patch("pathlib.Path.read_text", return_value=MEMINFO):
                result = controller.dispatch(request(operation), runner)
            self.assertEqual(result["workspace"]["ipv4"], "10.1.2.3")

    def test_ipv4_selection_never_falls_back_to_docker_or_loopback_interfaces(self):
        network = {
            "docker0": {"addresses": [{"family": "inet", "scope": "global", "address": "172.17.0.1"}]},
            "lo": {"addresses": [{"family": "inet", "scope": "global", "address": "10.0.0.1"}]},
        }
        self.assertIsNone(private_ipv4({"network": network}))
        network["eth0"] = {"addresses": [{"family": "inet", "scope": "global", "address": "127.0.0.1"}]}
        self.assertIsNone(private_ipv4({"network": network}))

    def test_ipv4_selection_rejects_loopback_link_local_and_public_addresses(self):
        state = {"network": {"eth0": {"addresses": [
            {"family": "inet", "scope": "global", "address": value}
            for value in ["127.0.0.1", "169.254.0.1", "8.8.8.8", "10.8.9.10"]
        ]}}}
        self.assertEqual(private_ipv4(state), "10.8.9.10")

    def test_command_failure_never_returns_secret_output_or_exception_input(self):
        completed = subprocess.CompletedProcess(["incus"], 1, stdout="secret", stderr="secret")
        with patch("subprocess.run", return_value=completed), self.assertRaises(DinoError) as raised:
            Runner().run(["incus"], input_text="secret")
        self.assertEqual(str(raised.exception), "Command failed: incus")
        timeout = subprocess.TimeoutExpired(["incus"], 1, output="secret")
        with patch("subprocess.run", side_effect=timeout), self.assertRaises(DinoError) as raised:
            Runner().run(["incus"], input_text="secret")
        self.assertNotIn("secret", str(raised.exception))

    def test_runner_does_not_forward_local_credentials(self):
        completed = subprocess.CompletedProcess(["true"], 0, stdout="", stderr="")
        with patch.dict("os.environ", {"LOCAL_SECRET": "not-forwarded"}), patch("subprocess.run", return_value=completed) as execute:
            Runner().run(["true"])
        self.assertNotIn("LOCAL_SECRET", execute.call_args.kwargs["env"])
        self.assertFalse(execute.call_args.kwargs.get("shell", False))


if __name__ == "__main__":
    unittest.main()
