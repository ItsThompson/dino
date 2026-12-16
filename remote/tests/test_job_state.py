import fcntl
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fixtures import request
from common import DinoError, ForeignResourceError, Incus, MARKER, OWNER, Runner
from controller import dispatch
from durable_jobs import DurableJobs, connection_result
from fake_incus import FakeRunner
from host import bootstrap, host_lock
from rebuild_progress import Reporter, timestamp
from state_directory import StateDirectory


def record(status="running", run_id=None):
    now = timestamp()
    snapshot = {"runId": run_id or ("a" * 32), "status": status, "target": "vps", "instance": "workspace",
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

    def test_read_only_operations_succeed_while_unrelated_host_lock_is_held(self):
        fake = FakeRunner()
        bootstrap(Incus(fake), request()["config"])
        fake.resources["/1.0/instances"] = [{
            "name": "workspace", "type": "container", "profiles": ["dino"], "devices": {},
            "config": {MARKER: OWNER, "user.dino.ready": "true"},
        }]
        jobs = DurableJobs(self.state, owner_uid=os.getuid(), runner_factory=lambda **_: fake)
        meminfo = "MemTotal: 8388608 kB\nMemAvailable: 7340032 kB\n"
        with host_lock(self.state, os.getuid()):
            with patch("shutil.which", return_value="/usr/bin/incus"), patch("pathlib.Path.read_text", return_value=meminfo), patch("os.cpu_count", return_value=4):
                status = jobs.execute(request("status"), dispatch)
                rebuild_status = jobs.execute(request("rebuild-status"), dispatch)
                doctor_result = jobs.execute(request("doctor"), dispatch)
                repos_result = jobs.execute(request("repos"), dispatch)
        self.assertEqual(status["workspace"]["name"], "workspace")
        self.assertTrue(status["workspace"]["ready"])
        self.assertIsNone(status["rebuild"])
        self.assertEqual(rebuild_status, {"rebuild": None})
        self.assertEqual(doctor_result["workspace"]["name"], "workspace")
        self.assertEqual(repos_result, {"repositories": []})

    def test_terminal_publication_serializes_with_status_and_preserves_terminal_record(self):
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
                self.assertIsNotNone(worker_fd)
                reporter = Reporter(store, value, 10, write_fd)
                reporter.start()
                errors = []
                published = []

                def finish_worker():
                    try:
                        connection = {"ipv4": "10.1.2.3", "hostKey": "ssh-ed25519 eHh4"} if status == "succeeded" else None
                        reporter.finish(status, connection)
                        published.append(store.read("rebuild.json"))
                    except BaseException as error:
                        errors.append(error)
                    finally:
                        os.close(worker_fd)

                thread = threading.Thread(target=finish_worker)
                thread.start()
                observed = self.status()
                thread.join(timeout=2)
                self.assertFalse(thread.is_alive())
                self.assertEqual(errors, [])
                self.assertEqual(len(published), 1)
                self.assertIn(observed["status"], ("running", status))
                final = self.status()
                self.assertEqual(final["status"], status)
                self.assertEqual(final, published[0]["snapshot"])
                self.assertEqual(store.read("rebuild.json"), published[0])
                self.assertEqual(store.read("result-" + final["runId"] + ".json"), published[0])

    def test_record_rereads_terminal_publication_before_marking_interrupted(self):
        store = StateDirectory(self.state, os.getuid())
        self.addCleanup(store.close)
        for status in ("succeeded", "failed"):
            with self.subTest(status=status):
                value = record()
                store.write("rebuild.json", value)
                worker_fd = store.lock("worker.lock")
                worker_inode = os.fstat(worker_fd).st_ino
                real_flock = fcntl.flock
                published = []

                def publish_before_probe(fd, operation):
                    if os.fstat(fd).st_ino == worker_inode and not published:
                        terminal = record(status)
                        if status == "succeeded":
                            terminal["snapshot"]["stage"] = "complete"
                            terminal["connection"] = {"ipv4": "10.1.2.3", "hostKey": "ssh-ed25519 eHh4"}
                        else:
                            terminal["snapshot"].update(stage="failed", error="Rebuild failed during building-toolbox; inspect host and workspace state before retry.")
                        store.write("result-" + terminal["snapshot"]["runId"] + ".json", terminal)
                        store.write("rebuild.json", terminal)
                        os.close(worker_fd)
                        published.append(terminal)
                    return real_flock(fd, operation)

                try:
                    with patch("fcntl.flock", side_effect=publish_before_probe):
                        snapshot = self.status()
                finally:
                    if not published:
                        os.close(worker_fd)
                self.assertEqual(len(published), 1)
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

    def test_public_status_propagates_foreign_resource_and_programming_errors(self):
        value = record("failed")
        value["snapshot"].update(stage="failed", error="Rebuild failed during building-toolbox; inspect host and workspace state before retry.")
        self.write_record(value)
        meminfo = "MemTotal: 8388608 kB\nMemAvailable: 7340032 kB\n"

        for target_kind in ("project", "instance"):
            with self.subTest(foreign=target_kind):
                fake = FakeRunner()
                if target_kind == "project":
                    fake.resources["/1.0/projects"] = [{"name": "dino", "config": {}}]
                else:
                    bootstrap(Incus(fake), request()["config"])
                    fake.resources["/1.0/instances"] = [{"name": "workspace", "config": {}}]
                jobs = DurableJobs(self.state, owner_uid=os.getuid(), runner_factory=lambda **_: fake)
                with patch("shutil.which", return_value="/usr/bin/incus"), patch("pathlib.Path.read_text", return_value=meminfo):
                    with self.assertRaisesRegex(ForeignResourceError, "Refusing foreign " + target_kind):
                        jobs.execute(request("status"), dispatch)

        def buggy_operation(payload, runner):
            raise RuntimeError("unexpected programming bug")

        with self.assertRaisesRegex(RuntimeError, "unexpected programming bug"):
            self.jobs.execute(request("status"), buggy_operation)

    def test_state_directory_and_files_reject_symlinks_hardlinks_and_wrong_owner(self):
        self.state.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(DinoError):
            self.status()
        self.state.unlink()
        self.write_record(record())
        path = self.state / "rebuild.json"
        path.unlink()
        outside = self.root / "outside"
        outside.write_text("do-not-touch")
        path.symlink_to(outside)
        with self.assertRaises(DinoError):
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
        with self.assertRaises(DinoError):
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

    def test_state_directory_normalizes_invalid_utf8_and_non_finite_json_to_dino_error(self):
        store = StateDirectory(self.state, os.getuid())
        self.addCleanup(store.close)
        (self.state / "rebuild.json").write_bytes(b"\xff\xfe\xfd")
        with self.assertRaisesRegex(DinoError, "Invalid rebuild state"):
            store.read("rebuild.json")
        (self.state / "rebuild.json").unlink()
        with self.assertRaisesRegex(DinoError, "Invalid rebuild state"):
            store.write("rebuild.json", {"bad": float("nan")})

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

    def test_connection_result_normalizes_invalid_ipv4_and_host_key_to_dino_error(self):
        invalid_values = [
            "not-a-dict",
            {"ipv4": "10.1.2.3"},
            {"ipv4": "10.1.2.3", "hostKey": "ssh-ed25519 eHh4", "extra": 1},
            {"ipv4": "not-an-ip", "hostKey": "ssh-ed25519 eHh4"},
            {"ipv4": "::1", "hostKey": "ssh-ed25519 eHh4"},
            {"ipv4": 167772161, "hostKey": "ssh-ed25519 eHh4"},
            {"ipv4": True, "hostKey": "ssh-ed25519 eHh4"},
            {"ipv4": None, "hostKey": "ssh-ed25519 eHh4"},
            {"ipv4": "10.1.2.3", "hostKey": "ssh-rsa eHh4"},
            {"ipv4": "10.1.2.3", "hostKey": "ssh-ed25519 bad\ncomment"},
            {"ipv4": "10.1.2.3", "hostKey": None},
        ]
        for value in invalid_values:
            with self.subTest(value=value), self.assertRaisesRegex(DinoError, "Invalid rebuild connection result"):
                connection_result(value)
        self.assertEqual(
            connection_result({"ipv4": "10.1.2.3", "hostKey": "ssh-ed25519 eHh4 root@workspace"}),
            {"ipv4": "10.1.2.3", "hostKey": "ssh-ed25519 eHh4"},
        )

    def test_corrupt_connection_fields_rejected_on_succeeded_and_non_succeeded_records(self):
        for bad_connection in [
            None,
            {},
            {"ipv4": "999.999.999.999", "hostKey": "ssh-ed25519 eHh4"},
            {"ipv4": 167772161, "hostKey": "ssh-ed25519 eHh4"},
            {"ipv4": "10.1.2.3", "hostKey": "ssh-rsa eHh4"},
        ]:
            with self.subTest(succeeded_connection=bad_connection):
                value = record("succeeded")
                value["snapshot"]["stage"] = "complete"
                if bad_connection is not None:
                    value["connection"] = bad_connection
                self.write_record(value)
                with self.assertRaisesRegex(DinoError, "Invalid rebuild state"):
                    self.status()

        for status, stage, error in [
            ("running", "building-toolbox", None),
            ("failed", "failed", "Rebuild failed during building-toolbox; inspect host and workspace state before retry."),
            ("interrupted", "interrupted", "Rebuild interrupted; inspect host state and retry explicitly."),
        ]:
            with self.subTest(non_succeeded_status=status):
                value = record(status)
                value["snapshot"]["stage"] = stage
                if error is not None:
                    value["snapshot"]["error"] = error
                value["connection"] = {"ipv4": "10.1.2.3", "hostKey": "ssh-ed25519 eHh4"}
                self.write_record(value)
                with self.assertRaisesRegex(DinoError, "Invalid rebuild state"):
                    self.status()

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

    def test_reporter_finish_failed_persists_terminal_state_after_transient_heartbeat_failure(self):
        store = StateDirectory(self.state, os.getuid())
        self.addCleanup(store.close)
        value = record()
        store.write("rebuild.json", value)
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, read_fd)
        self.addCleanup(os.close, write_fd)
        real_write = store.write
        failed_once = []

        def flaky_write(name, data):
            if not failed_once:
                failed_once.append(name)
                raise DinoError("transient-write-failure")
            return real_write(name, data)

        reporter = Reporter(store, value, 0.01, write_fd)
        with patch.object(store, "write", side_effect=flaky_write):
            reporter.start()
            self.assertTrue(reporter.stopped.wait(1))
        self.assertIsNotNone(reporter.failure)
        with self.assertRaises(OSError):
            reporter.finish("succeeded", {"ipv4": "10.1.2.3", "hostKey": "ssh-ed25519 eHh4"})
        reporter.finish("failed")
        persisted = store.read("rebuild.json")
        result_file = store.read("result-" + value["snapshot"]["runId"] + ".json")
        self.assertEqual(persisted["snapshot"]["status"], "failed")
        self.assertEqual(result_file, persisted)

    def test_reporter_publishes_result_before_rebuild_and_prunes_old_results(self):
        store = StateDirectory(self.state, os.getuid())
        self.addCleanup(store.close)
        base_time = time.time() - 100
        for index in range(25):
            old_id = f"{index:032x}"
            name = f"result-{old_id}.json"
            old = record("succeeded", run_id=old_id)
            old["snapshot"]["stage"] = "complete"
            old["connection"] = {"ipv4": "10.1.2.3", "hostKey": "ssh-ed25519 eHh4"}
            store.write(name, old)
            mtime = base_time + index
            os.utime(self.state / name, (mtime, mtime))

        current_id = "f" * 32
        value = record(run_id=current_id)
        store.write("rebuild.json", value)
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, read_fd)
        self.addCleanup(os.close, write_fd)
        write_order = []
        real_write = store.write

        def record_write(name, data):
            # Verify metadata.lock is held during every Reporter write.
            probe = store.lock("metadata.lock")
            self.assertIsNone(probe, "Reporter must hold metadata.lock while writing " + name)
            write_order.append(name)
            return real_write(name, data)

        reporter = Reporter(store, value, 10, write_fd)
        reporter.start()
        with patch.object(store, "write", side_effect=record_write):
            reporter.finish("succeeded", {"ipv4": "10.1.2.3", "hostKey": "ssh-ed25519 eHh4"})

        self.assertEqual(write_order, [f"result-{current_id}.json", "rebuild.json"])
        remaining = sorted(path.name for path in self.state.glob("result-*.json"))
        self.assertEqual(len(remaining), 20)
        self.assertIn(f"result-{current_id}.json", remaining)
        for index in range(6):
            self.assertNotIn(f"result-{index:032x}.json", remaining)
        for index in range(6, 25):
            self.assertIn(f"result-{index:032x}.json", remaining)
        self.assertTrue((self.state / "rebuild.json").exists())

    def test_metadata_lock_contention_retries_briefly_without_spurious_busy(self):
        store = StateDirectory(self.state, os.getuid())
        self.addCleanup(store.close)
        value = record("failed")
        value["snapshot"].update(stage="failed", error="Rebuild failed during building-toolbox; inspect host and workspace state before retry.")
        store.write("rebuild.json", value)

        holder_fd = store.lock("metadata.lock")
        self.assertIsNotNone(holder_fd)
        released = threading.Event()

        def release_soon():
            time.sleep(0.04)
            os.close(holder_fd)
            released.set()

        thread = threading.Thread(target=release_soon)
        thread.start()
        try:
            snapshot = self.status()
        finally:
            thread.join(timeout=2)
        self.assertTrue(released.is_set())
        self.assertEqual(snapshot, value["snapshot"])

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
