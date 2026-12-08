import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

from fixtures import request
from common import DinoError, Runner
from host import host_lock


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

    def test_progress_sink_failure_terminates_command_without_false_success(self):
        def reject(stage):
            raise OSError("secret-persistence-error")
        script = "import sys,time; print('{\"type\":\"dino-progress\",\"stage\":\"building-toolbox\"}',file=sys.stderr,flush=True); time.sleep(10)"
        started = time.monotonic()
        with self.assertRaises(DinoError) as failure:
            Runner(progress=reject).run([sys.executable, "-c", script], guest_progress=True, timeout=15)
        self.assertLess(time.monotonic() - started, 2)
        self.assertNotIn("secret", str(failure.exception))

    def test_timeout_terminates_guarded_command_and_releases_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            with host_lock(root, os.getuid()) as fd:
                with self.assertRaises(DinoError):
                    Runner(lock_fd=fd).run([sys.executable, "-c", "import time; time.sleep(10)"], timeout=0.1)
            with host_lock(root, os.getuid()):
                pass


if __name__ == "__main__":
    unittest.main()
