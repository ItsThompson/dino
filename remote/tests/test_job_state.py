import fcntl
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fixtures import request
from common import DinoError, Runner
from controller import dispatch
from durable_jobs import DurableJobs
from host import host_lock
from rebuild_progress import Reporter, timestamp
from state_directory import StateDirectory


def record(status="running"):
    now = timestamp()
    snapshot = {"runId": "a" * 32, "status": status, "target": "vps", "instance": "workspace",
                "stage": "building-toolbox", "startedAt": now, "updatedAt": now,
                "elapsedSeconds": 15, "stageElapsedSeconds": 5}
    return {"snapshot": snapshot}


class JobStateTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.state = self.root / "state"
        self.jobs = DurableJobs(self.state, owner_uid=os.getuid())

    def status(self):
        def unused(request, runner):
            self.fail("Status must not execute a host operation")
        return self.jobs.execute(request("rebuild-status"), unused)["rebuild"]

    def write_record(self, value):
        store = StateDirectory(self.state, os.getuid())
        try:
            store.write("rebuild.json", value)
        finally:
            store.close()

    def test_stale_running_record_becomes_interrupted_even_under_unrelated_host_lock(self):
        self.write_record(record())
        with host_lock(self.state, os.getuid()):
            first = self.status()
        self.assertEqual(first["status"], "interrupted")
        self.assertEqual(first["elapsedSeconds"], 15)
        self.assertEqual(self.status(), first)
        self.assertEqual(json.loads((self.state / "rebuild.json").read_text())["snapshot"], first)

    def test_completed_failed_record_does_not_become_running_under_host_lock(self):
        value = record("failed")
        value["snapshot"].update(stage="failed", error="Rebuild failed during building-toolbox; inspect host and workspace state before retry.")
        self.write_record(value)
        with host_lock(self.state, os.getuid()):
            self.assertEqual(self.status(), value["snapshot"])

    def test_terminal_publication_between_read_and_lock_probe_is_preserved(self):
        store = StateDirectory(self.state, os.getuid())
        self.addCleanup(store.close)
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, read_fd)
        self.addCleanup(os.close, write_fd)
        for status in ("succeeded", "failed"):
            with self.subTest(status=status):
                value = record()
                store.write("rebuild.json", value)
                worker_fd = store.lock("worker.lock")
                worker_inode = os.fstat(worker_fd).st_ino
                reporter = Reporter(store, value, 10, write_fd)
                reporter.start()
                real_flock = fcntl.flock
                published = []
                def publish_before_probe(fd, operation):
                    if os.fstat(fd).st_ino == worker_inode and not published:
                        connection = {"ipv4": "10.1.2.3", "hostKey": "ssh-ed25519 eHh4"} if status == "succeeded" else None
                        reporter.finish(status, connection)
                        os.close(worker_fd)
                        published.append(store.read("rebuild.json"))
                    return real_flock(fd, operation)
                with patch("fcntl.flock", side_effect=publish_before_probe):
                    snapshot = self.status()
                self.assertEqual(len(published), 1)
                self.assertEqual(snapshot["status"], status)
                self.assertEqual(snapshot, published[0]["snapshot"])
                self.assertEqual(store.read("rebuild.json"), published[0])
                self.assertEqual(store.read("result-" + snapshot["runId"] + ".json"), published[0])

    def test_public_status_preserves_terminal_snapshot_when_incus_inspection_fails(self):
        inspected = []
        class UnavailableIncus(Runner):
            def run(self, args, **options):
                if args[0] == "incus":
                    inspected.append(args)
                    raise DinoError("secret-inspection-error")
                return super().run(args, **options)
        jobs = DurableJobs(self.state, owner_uid=os.getuid(), runner_factory=UnavailableIncus)
        for status, error in [("failed", "Rebuild failed during building-toolbox; inspect host and workspace state before retry."),
                              ("interrupted", "Rebuild interrupted; inspect host state and retry explicitly.")]:
            with self.subTest(status=status):
                value = record(status)
                value["snapshot"].update(stage=status, error=error)
                self.write_record(value)
                with patch("shutil.which", return_value="/usr/bin/incus"), patch("pathlib.Path.read_text", return_value="MemTotal: 8388608 kB\nMemAvailable: 7340032 kB\n"):
                    result = jobs.execute(request("status"), dispatch)
                self.assertEqual(result, {"workspace": None, "rebuild": value["snapshot"],
                                          "inspectionError": "Workspace inspection unavailable; inspect Incus on the host."})
                self.assertNotIn("secret", json.dumps(result))
        (self.state / "rebuild.json").unlink()
        with patch("shutil.which", return_value="/usr/bin/incus"), patch("pathlib.Path.read_text", return_value="MemTotal: 8388608 kB\nMemAvailable: 7340032 kB\n"), self.assertRaisesRegex(DinoError, "secret-inspection-error"):
            jobs.execute(request("status"), dispatch)
        self.assertEqual(len(inspected), 3)

    def test_state_directory_and_files_reject_symlinks_hardlinks_and_wrong_owner(self):
        self.state.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises((DinoError, OSError)):
            self.status()
        self.state.unlink()
        self.write_record(record())
        path = self.state / "rebuild.json"
        path.unlink()
        outside = self.root / "outside"
        outside.write_text("do-not-touch")
        path.symlink_to(outside)
        with self.assertRaises((DinoError, OSError)):
            self.status()
        self.assertEqual(outside.read_text(), "do-not-touch")
        path.unlink()
        os.link(outside, path)
        with self.assertRaises(DinoError):
            self.status()
        self.assertEqual(outside.read_text(), "do-not-touch")
        with self.assertRaises(DinoError):
            StateDirectory(self.state, os.getuid() + 1)

    def test_lock_file_symlink_hardlink_and_insecure_permissions_are_rejected(self):
        self.state.mkdir(mode=0o700)
        outside = self.root / "outside"
        outside.write_text("do-not-touch")
        path = self.state / "host.lock"
        path.symlink_to(outside)
        with self.assertRaises((DinoError, OSError)):
            with host_lock(self.state, os.getuid()):
                self.fail("Unsafe lock acquired")
        path.unlink()
        os.link(outside, path)
        with self.assertRaises(DinoError):
            with host_lock(self.state, os.getuid()):
                self.fail("Hardlinked lock acquired")
        path.unlink()
        self.state.chmod(0o777)
        with self.assertRaises(DinoError):
            self.status()
        self.assertEqual(outside.read_text(), "do-not-touch")

    def test_invalid_records_fail_closed_without_echoing_data(self):
        for value in [{"snapshot": {"error": "secret"}}, {**record(), "request": "secret"}, {"snapshot": {**record()["snapshot"], "error": "secret"}}]:
            self.write_record(value)
            with self.assertRaises(DinoError) as failure:
                self.status()
            self.assertNotIn("secret", str(failure.exception))
        (self.state / "rebuild.json").write_text("secret-invalid-json")
        with self.assertRaises(DinoError) as failure:
            self.status()
        self.assertNotIn("secret", str(failure.exception))

    def test_heartbeat_persistence_failure_cannot_publish_success(self):
        store = StateDirectory(self.state, os.getuid())
        self.addCleanup(store.close)
        value = record()
        store.write("rebuild.json", value)
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, read_fd)
        self.addCleanup(os.close, write_fd)
        reporter = Reporter(store, value, 0.01, write_fd)
        outside = self.root / "outside"
        outside.write_text("unchanged")
        (self.state / "rebuild.json").unlink()
        (self.state / "rebuild.json").symlink_to(outside)
        reporter.start()
        self.assertTrue(reporter.stopped.wait(1))
        with self.assertRaises(OSError):
            reporter.finish("succeeded", {"ipv4": "10.1.2.3", "hostKey": "ssh-ed25519 eHh4"})
        self.assertEqual(outside.read_text(), "unchanged")

    def test_closed_follower_pipe_does_not_prevent_persisted_completion(self):
        store = StateDirectory(self.state, os.getuid())
        self.addCleanup(store.close)
        value = record()
        store.write("rebuild.json", value)
        read_fd, write_fd = os.pipe()
        os.close(read_fd)
        self.addCleanup(os.close, write_fd)
        reporter = Reporter(store, value, 10, write_fd)
        reporter.start()
        reporter.stage("installing-nix")
        reporter.finish("failed")
        self.assertEqual(store.read("rebuild.json")["snapshot"]["status"], "failed")

    def test_status_only_accepts_config(self):
        payload = request("rebuild-status")
        payload["credentials"] = {"environment": {"TOKEN": "secret"}}
        with self.assertRaises(DinoError):
            self.jobs.execute(payload, lambda payload, runner: None)
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
