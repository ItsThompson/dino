import fcntl
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from fixtures import request
from common import DinoError
from durable_jobs import DurableJobs
from host import host_lock
from rebuild_progress import timestamp
from state_directory import StateDirectory

HELPER = Path(__file__).with_name("job_process.py")


class DurableJobsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.processes = []
        self.addCleanup(self.temporary.cleanup)
        self.addCleanup(self.finish_processes)

    def hold_gate(self):
        (self.root / "hold").touch()

    def release_gate(self):
        try:
            (self.root / "hold").unlink()
        except FileNotFoundError:
            pass

    def _kill_recorded_pid(self, filename):
        path = self.root / filename
        if not path.exists():
            return
        try:
            pid = int(path.read_text().strip())
        except (ValueError, OSError):
            return
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def finish_processes(self):
        self.release_gate()
        for process in self.processes:
            if process.poll() is None:
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            process.communicate()
        deadline = time.monotonic() + 5
        while (self.root / "worker.pid").exists() and time.monotonic() < deadline:
            snapshot = self.invoke("rebuild-status")["result"]["rebuild"]
            if snapshot is None or snapshot["status"] != "running":
                break
            time.sleep(0.02)
        if (self.root / "child.pid").exists() and not (self.root / "done").exists():
            self._kill_recorded_pid("child.pid")
        if (self.root / "worker.pid").exists():
            snapshot = self.invoke("rebuild-status")["result"]["rebuild"]
            if snapshot is not None and snapshot["status"] == "running":
                self._kill_recorded_pid("worker.pid")

    def start(self, operation="rebuild", behavior="success", target="vps"):
        process = subprocess.Popen([sys.executable, str(HELPER), str(self.root), operation, behavior, target], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.processes.append(process)
        return process

    def invoke(self, operation="rebuild", behavior="success", target="vps"):
        process = self.start(operation, behavior, target)
        stdout, stderr = process.communicate(timeout=5)
        self.assertEqual(process.returncode, 0, stderr)
        self.assertNotIn("secret-", stdout + stderr)
        return json.loads(stdout)

    def wait_for(self, filename):
        deadline = time.monotonic() + 5
        while not (self.root / filename).exists():
            if time.monotonic() > deadline:
                self.fail("Timed out waiting for " + filename)
            time.sleep(0.01)

    def test_duplicate_returns_running_immediately_and_executes_once(self):
        self.hold_gate()
        first = self.start()
        self.wait_for("child.pid")
        duplicate = self.invoke()
        self.assertFalse((self.root / "done").exists())
        self.assertTrue(duplicate["result"]["rebuilding"])
        self.assertEqual(duplicate["result"]["rebuild"]["status"], "running")
        self.assertEqual(self.invoke("preflight")["result"]["rebuild"]["runId"], duplicate["result"]["rebuild"]["runId"])
        self.assertFalse(self.invoke("reload")["ok"])
        status = self.invoke("status")
        self.assertTrue(status["ok"])
        self.assertIsNone(status["result"]["workspace"])
        self.assertEqual(status["result"]["rebuild"]["runId"], duplicate["result"]["rebuild"]["runId"])
        self.assertTrue(self.invoke("doctor")["ok"])
        self.assertTrue(self.invoke("repos")["ok"])
        self.assertFalse((self.root / "done").exists())
        self.release_gate()
        stdout, stderr = first.communicate(timeout=5)
        connection = json.loads(stdout)["result"]
        self.assertEqual(connection["ipv4"], "10.1.2.3")
        self.assertEqual(connection["runId"], duplicate["result"]["rebuild"]["runId"])
        self.assertEqual(set(connection), {"ipv4", "hostKey", "runId"})
        events = [json.loads(line) for line in stderr.splitlines()]
        stages = [event["stage"] for event in events]
        self.assertIn("building-toolbox", stages)
        self.assertIn("installing-nix", stages)
        self.assertIn("installing-pi-dependencies", stages)
        self.assertGreaterEqual(len(events), 3)
        self.assertTrue(all(set(event) == {"type", "stage", "elapsedSeconds", "stageElapsedSeconds"} for event in events))
        self.assertEqual((self.root / "executions").read_text(), "start\n")
        snapshot = self.invoke("rebuild-status")["result"]["rebuild"]
        self.assertEqual(snapshot["status"], "succeeded")
        self.assertEqual(snapshot["stage"], "complete")
        self.assertEqual(self.invoke("rebuild-status", target="other")["result"]["rebuild"], None)

    def test_disconnect_does_not_abort_worker(self):
        self.hold_gate()
        follower = self.start()
        self.wait_for("child.pid")
        follower.kill()
        follower.communicate(timeout=2)
        self.release_gate()
        self.wait_for("done")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            snapshot = self.invoke("rebuild-status")["result"]["rebuild"]
            if snapshot["status"] == "succeeded":
                break
            time.sleep(0.02)
        self.assertEqual(snapshot["status"], "succeeded")

    def test_worker_death_is_interrupted_but_live_subprocess_keeps_host_busy(self):
        self.hold_gate()
        follower = self.start(behavior="close-lock")
        self.wait_for("child.pid")
        os.kill(int((self.root / "worker.pid").read_text()), signal.SIGKILL)
        snapshot = self.invoke("rebuild-status")["result"]["rebuild"]
        self.assertEqual(snapshot["status"], "interrupted")
        self.assertFalse((self.root / "done").exists())
        self.assertFalse(self.invoke("reload")["ok"])
        self.assertFalse(self.invoke()["ok"])
        stdout, _ = follower.communicate(timeout=5)
        self.assertFalse(json.loads(stdout)["ok"])
        self.release_gate()
        self.wait_for("done")
        deadline = time.monotonic() + 3
        while True:
            try:
                with host_lock(self.root / "state", os.getuid()):
                    break
            except DinoError:
                if time.monotonic() >= deadline:
                    self.fail("Surviving command did not release host lock")
                time.sleep(0.01)
        (self.root / "operations.json").write_text('{"running":[{}]}')
        self.assertFalse(self.invoke()["ok"])
        self.assertEqual((self.root / "executions").read_text(), "start\n")
        (self.root / "operations.json").write_text('{}')
        self.assertTrue(self.invoke()["ok"])
        self.assertEqual((self.root / "executions").read_text(), "start\nstart\n")

    def test_failure_retains_safe_stage_diagnostic_without_credentials(self):
        result = self.invoke(behavior="failure")
        self.assertFalse(result["ok"])
        snapshot = self.invoke("rebuild-status")["result"]["rebuild"]
        self.assertEqual(snapshot["status"], "failed")
        self.assertIn("building-toolbox", snapshot["error"])
        for path in (self.root / "state").iterdir():
            self.assertNotIn(b"secret-", path.read_bytes())

    def test_legacy_lock_without_metadata_blocks_mutations_but_allows_read_only_operations(self):
        state = self.root / "state"
        state.mkdir(mode=0o700)
        with (state / "host.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertFalse(self.invoke()["ok"])
            self.assertFalse(self.invoke("preflight")["ok"])
            self.assertFalse(self.invoke("reload")["ok"])
            status = self.invoke("status")
            self.assertTrue(status["ok"])
            self.assertEqual(status["result"]["workspace"]["name"], "workspace")
            self.assertIsNone(status["result"]["rebuild"])
            self.assertEqual(self.invoke("rebuild-status"), {"ok": True, "result": {"rebuild": None}})
            self.assertTrue(self.invoke("doctor")["ok"])
            self.assertEqual(self.invoke("repos"), {"ok": True, "result": {"repositories": ["/home/dev/code/app"]}})
        self.assertFalse((self.root / "executions").exists())

    def test_slow_original_follower_keeps_its_result_after_next_rebuild(self):
        self.hold_gate()
        follower = self.start()
        self.wait_for("child.pid")
        os.kill(follower.pid, signal.SIGSTOP)
        try:
            self.release_gate()
            self.wait_for("done")
            deadline = time.monotonic() + 3
            while self.invoke("rebuild-status")["result"]["rebuild"]["status"] != "succeeded":
                if time.monotonic() >= deadline:
                    self.fail("First rebuild did not finish")
                time.sleep(0.01)
            first_snapshot = self.invoke("rebuild-status")["result"]["rebuild"]
            second = self.invoke()["result"]
        finally:
            os.kill(follower.pid, signal.SIGCONT)
        stdout, _ = follower.communicate(timeout=5)
        first = json.loads(stdout)["result"]
        self.assertEqual(first["ipv4"], "10.1.2.3")
        self.assertEqual(second["ipv4"], "10.1.2.4")
        self.assertNotEqual(first["hostKey"], second["hostKey"])
        self.assertEqual(first["runId"], first_snapshot["runId"])
        self.assertNotEqual(first["runId"], second["runId"])
        self.assertEqual(self.invoke("rebuild-status")["result"]["rebuild"]["runId"], second["runId"])
        for connection in (first, second):
            stored = json.loads((self.root / "state" / ("result-" + connection["runId"] + ".json")).read_text())
            self.assertEqual(stored["connection"], {key: connection[key] for key in ("ipv4", "hostKey")})
        self.assertEqual((self.root / "executions").read_text(), "start\nstart\n")

    def test_follow_detects_replaced_result_when_original_result_is_missing(self):
        state = self.root / "state"
        store = StateDirectory(state, os.getuid())
        self.addCleanup(store.close)
        now = timestamp()
        store.write("rebuild.json", {"snapshot": {
            "runId": "b" * 32, "status": "succeeded", "target": "vps", "instance": "workspace",
            "stage": "complete", "startedAt": now, "updatedAt": now,
            "elapsedSeconds": 1, "stageElapsedSeconds": 0,
        }, "connection": {"ipv4": "10.1.2.9", "hostKey": "ssh-ed25519 eHh4"}})
        read_fd, write_fd = os.pipe()
        os.close(write_fd)
        self.addCleanup(os.close, read_fd)
        jobs = DurableJobs(state, owner_uid=os.getuid(), poll_interval=0.01)
        with self.assertRaisesRegex(DinoError, "Rebuild result replaced"):
            jobs._follow(store, "a" * 32, 999999, read_fd)

    def test_active_or_unknown_incus_operations_block_before_execution(self):
        for value in [{"running": [{"id": "active"}]}, {"pending": [{}]}, [], {"running": "secret"}]:
            with self.subTest(value=value):
                (self.root / "operations.json").write_text(json.dumps(value))
                result = self.invoke()
                self.assertFalse(result["ok"])
                self.assertIn("pending Incus operations", result["error"])
                self.assertFalse((self.root / "executions").exists())
        (self.root / "operations.json").write_text('{"success":[{}],"failure":[{}],"cancelled":[]}')
        self.assertTrue(self.invoke()["ok"])
        self.assertEqual((self.root / "executions").read_text(), "start\n")

    def test_failed_retry_checks_daemon_operations_before_another_execution(self):
        self.assertFalse(self.invoke(behavior="failure")["ok"])
        (self.root / "operations.json").write_text('{"running":[{}]}')
        self.assertFalse(self.invoke()["ok"])
        self.assertEqual((self.root / "executions").read_text(), "start\n")
        (self.root / "operations.json").write_text('{}')
        self.assertTrue(self.invoke()["ok"])
        self.assertEqual((self.root / "executions").read_text(), "start\nstart\n")

    def test_status_without_record_is_absent(self):
        self.assertEqual(self.invoke("rebuild-status"), {"ok": True, "result": {"rebuild": None}})


if __name__ == "__main__":
    unittest.main()
