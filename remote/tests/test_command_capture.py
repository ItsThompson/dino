import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fixtures import request
from common import DinoError, ProgressCaptureError, Runner
from host import host_lock


def open_fd_count():
    for candidate in ("/dev/fd", "/proc/self/fd"):
        if os.path.isdir(candidate):
            return len(os.listdir(candidate))
    return None


def wait_until_dead(pid, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.01)
    return False


class CommandCaptureTests(unittest.TestCase):
    def test_large_input_and_early_output_do_not_deadlock_or_leak_stderr(self):
        stages = []
        script = "import sys,json; sys.stderr.write('secret'*100000+'\\n'); sys.stderr.flush(); print(json.dumps({'type':'dino-progress','stage':'building-toolbox'}),file=sys.stderr,flush=True); data=sys.stdin.read(); print(json.dumps({'bytes':len(data)}))"
        result = Runner(progress=stages.append).run([sys.executable, "-c", script], input_text="x" * 500000, guest_progress=True, timeout=5)
        self.assertEqual(json.loads(result.stdout), {"bytes": 500000})
        self.assertEqual(stages, ["building-toolbox"])

    def test_only_guest_channel_accepts_exact_whitelisted_events(self):
        values = [
            "secret-raw", "{broken", {"type": "dino-progress", "stage": "complete"},
            {"type": "dino-progress", "stage": "installing-nix", "error": "secret"},
            {"type": "dino-progress", "stage": {"secret": "value"}},
            {"type": "dino-progress", "stage": "secret-stage"},
            {"type": "dino-progress", "stage": "installing-nix"},
        ]
        script = "import sys,json; values=" + repr(values) + "; [print(json.dumps(value),file=sys.stderr) for value in values]; print('{}')"
        stages = []
        runner = Runner(progress=stages.append)
        self.assertEqual(runner.run([sys.executable, "-c", script]).stdout, "{}\n")
        self.assertEqual(stages, [])
        runner.run([sys.executable, "-c", script], guest_progress=True)
        self.assertEqual(stages, ["installing-nix"])

    def test_progress_sink_failure_raises_progress_capture_error_and_cleans_up(self):
        cause = OSError("secret-persistence-error")

        def reject(stage):
            raise cause

        before_fds = open_fd_count()
        with tempfile.TemporaryDirectory() as temporary:
            pid_file = Path(temporary) / "child.pid"
            script = (
                "import os, sys, time; from pathlib import Path; "
                f"Path({str(pid_file)!r}).write_text(str(os.getpid())); "
                "print('{\"type\":\"dino-progress\",\"stage\":\"building-toolbox\"}', file=sys.stderr, flush=True); "
                "time.sleep(10)"
            )
            with self.assertRaises(ProgressCaptureError) as failure:
                Runner(progress=reject).run([sys.executable, "-c", script], guest_progress=True, timeout=15)
            self.assertEqual(str(failure.exception), "Progress capture failed")
            self.assertIs(failure.exception.__cause__, cause)
            self.assertNotIn("secret", str(failure.exception))
            self.assertTrue(pid_file.exists(), "child pid was not recorded before progress failure")
            child_pid = int(pid_file.read_text())
            try:
                self.assertTrue(wait_until_dead(child_pid))
            finally:
                try:
                    os.kill(child_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        if before_fds is not None:
            self.assertEqual(open_fd_count(), before_fds)

    def test_timeout_spawn_and_exit_failures_are_distinct_from_progress_capture_error(self):
        with self.assertRaises(DinoError) as timeout_failure:
            Runner().run([sys.executable, "-c", "import time; time.sleep(10)"], timeout=0.05)
        self.assertNotIsInstance(timeout_failure.exception, ProgressCaptureError)
        self.assertIn("Command could not complete", str(timeout_failure.exception))

        with self.assertRaises(DinoError) as spawn_failure:
            Runner().run(["/nonexistent-dino-binary-path"])
        self.assertNotIsInstance(spawn_failure.exception, ProgressCaptureError)
        self.assertIn("Command could not complete", str(spawn_failure.exception))

        with self.assertRaises(DinoError) as exit_failure:
            Runner().run([sys.executable, "-c", "import sys; sys.exit(2)"])
        self.assertNotIsInstance(exit_failure.exception, ProgressCaptureError)
        self.assertIn("Command failed", str(exit_failure.exception))

    def test_reader_start_failure_terminates_process_and_closes_pipe_fd(self):
        before_fds = open_fd_count()
        spawned = []
        real_popen = subprocess.Popen

        def record_popen(*args, **kwargs):
            process = real_popen(*args, **kwargs)
            spawned.append(process)
            return process

        with patch("command_capture.subprocess.Popen", side_effect=record_popen), patch.object(
            threading.Thread, "start", side_effect=RuntimeError("thread-start-failed")
        ):
            with self.assertRaisesRegex(RuntimeError, "thread-start-failed"):
                Runner().run([sys.executable, "-c", "import time; time.sleep(10)"], timeout=5)
        self.assertEqual(len(spawned), 1)
        self.assertIsNotNone(spawned[0].poll())
        if before_fds is not None:
            self.assertEqual(open_fd_count(), before_fds)

    def test_unguarded_timeout_terminates_child_process_group(self):
        with tempfile.TemporaryDirectory() as temporary:
            pid_file = Path(temporary) / "grandchild.pid"
            script = (
                "import os, time\n"
                "from pathlib import Path\n"
                "pid = os.fork()\n"
                "if pid == 0:\n"
                "    time.sleep(30)\n"
                "    os._exit(0)\n"
                f"Path({str(pid_file)!r}).write_text(str(pid))\n"
                "time.sleep(30)\n"
            )
            with self.assertRaises(DinoError) as failure:
                Runner().run([sys.executable, "-c", script], timeout=0.5)
            self.assertNotIsInstance(failure.exception, ProgressCaptureError)
            self.assertTrue(pid_file.exists(), "grandchild pid was not recorded before timeout")
            grandchild_pid = int(pid_file.read_text())
            try:
                self.assertTrue(wait_until_dead(grandchild_pid))
            finally:
                try:
                    os.kill(grandchild_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def test_timeout_terminates_guarded_command_and_releases_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            with host_lock(root, os.getuid()) as fd:
                with self.assertRaises(DinoError) as failure:
                    Runner(lock_fd=fd).run([sys.executable, "-c", "import time; time.sleep(10)"], timeout=0.1)
                self.assertNotIsInstance(failure.exception, ProgressCaptureError)
            with host_lock(root, os.getuid()):
                pass


if __name__ == "__main__":
    unittest.main()
