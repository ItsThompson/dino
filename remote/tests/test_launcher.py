import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fixtures import request
from guest_bundle import GUEST_MODULES
import launcher
from launcher import MODULES

ROOT = Path(__file__).resolve().parents[1]


def all_modules():
    return {file.name: file.read_text() for file in ROOT.glob("*.py") if file.name != "launcher.py"}


class LauncherTests(unittest.TestCase):
    def invoke(self, modules, payload):
        return subprocess.run(
            [sys.executable, "-I", "-c", (ROOT / "launcher.py").read_text()],
            input=json.dumps({"modules": modules, "request": payload}),
            capture_output=True, text=True, check=False,
        )

    def invoke_raw(self, raw_input):
        return subprocess.run(
            [sys.executable, "-I", "-c", (ROOT / "launcher.py").read_text()],
            input=raw_input,
            capture_output=True, text=True, check=False,
        )

    def test_rejects_arbitrary_module_paths(self):
        result = self.invoke({"../escape.py": "raise Exception('unsafe')"}, {})
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), {"ok": False, "error": "Invalid module bundle"})
        self.assertNotIn("unsafe", result.stdout)

    def test_rejects_invalid_json_and_malformed_or_incomplete_bundles(self):
        invalid_json = self.invoke_raw("{not-json-secret")
        self.assertEqual(invalid_json.returncode, 0)
        self.assertEqual(json.loads(invalid_json.stdout), {"ok": False, "error": "Invalid request JSON"})
        self.assertNotIn("secret", invalid_json.stdout + invalid_json.stderr)

        complete = all_modules()
        missing = dict(complete)
        missing.pop("common.py")
        extra = {**complete, "extra.py": "x = 1"}
        non_string = {**complete, "common.py": 123}
        malformed_inputs = [
            json.dumps([]),
            json.dumps("not-an-object"),
            json.dumps({"request": request("rebuild-status")}),
            json.dumps({"modules": "not-a-dict", "request": request("rebuild-status")}),
            json.dumps({"modules": missing, "request": request("rebuild-status")}),
            json.dumps({"modules": extra, "request": request("rebuild-status")}),
            json.dumps({"modules": non_string, "request": request("rebuild-status")}),
        ]
        for raw in malformed_inputs:
            with self.subTest(raw=raw[:80]):
                result = self.invoke_raw(raw)
                self.assertEqual(result.returncode, 0)
                self.assertEqual(json.loads(result.stdout), {"ok": False, "error": "Invalid module bundle"})

    def test_bundled_modules_return_one_failure_envelope_without_secret(self):
        result = self.invoke(all_modules(), {"operation": "unknown", "credentials": {"secret": "do-not-print"}})
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), {"ok": False, "error": "Unknown operation"})
        self.assertNotIn("do-not-print", result.stdout + result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 1)

    def test_success_envelope_uses_real_in_memory_modules_without_temporary_sources(self):
        modules = all_modules()
        harness = (
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "namespace = {}\n"
            "exec(Path(sys.argv[1]).read_text(), namespace)\n"
            "directory = Path(sys.argv[2])\n"
            "def factory():\n"
            "    from durable_jobs import DurableJobs\n"
            "    return DurableJobs(directory, owner_uid=os.getuid())\n"
            "print(json.dumps(namespace['launch'](jobs_factory=factory), separators=(',', ':')))\n"
        )
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve() / "state"
            result = subprocess.run(
                [sys.executable, "-I", "-c", harness, str(ROOT / "launcher.py"), str(directory)],
                input=json.dumps({"modules": modules, "request": request("rebuild-status")}),
                capture_output=True, text=True, check=False,
            )
            self.assertFalse(list(Path(temporary).rglob("*.py")))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"ok": True, "result": {"rebuild": None}})
        self.assertEqual(result.stderr, "")
        self.assertEqual(len(result.stdout.splitlines()), 1)

    def test_launch_suppresses_stdout_secrets_from_jobs(self):
        class NoisyJobs:
            def execute(self, req, operation):
                print("secret-token-leaked-to-stdout")
                return {"clean": True}

        captured_stdout = io.StringIO()
        payload = json.dumps({"modules": all_modules(), "request": request("rebuild-status")})
        with patch("sys.stdin", io.StringIO(payload)), contextlib.redirect_stdout(captured_stdout):
            envelope = launcher.launch(jobs_factory=NoisyJobs)
        self.assertEqual(envelope, {"ok": True, "result": {"clean": True}})
        self.assertEqual(captured_stdout.getvalue(), "")

    def test_launch_sanitizes_unexpected_exceptions(self):
        class CrashingJobs:
            def execute(self, req, operation):
                raise RuntimeError("secret-internal-failure")

        payload = json.dumps({"modules": all_modules(), "request": request("rebuild-status")})
        with patch("sys.stdin", io.StringIO(payload)):
            envelope = launcher.launch(jobs_factory=CrashingJobs)
        self.assertEqual(envelope, {"ok": False, "error": "Remote controller failed; inspect host and workspace state"})
        self.assertNotIn("secret-internal-failure", json.dumps(envelope))

    def test_guest_sources_resolve_through_in_memory_loader(self):
        modules = all_modules()
        script = "import json,sys; sys.path.insert(0," + repr(str(ROOT)) + "); from launcher import ModuleBundle; bundle=ModuleBundle(json.load(sys.stdin)); sys.meta_path.insert(0,bundle); from guest_bundle import guest_source; source=guest_source(); compile(source,'guest-bundle','exec'); print(len(source.encode()))"
        result = subprocess.run([sys.executable, "-c", script], input=json.dumps(modules), capture_output=True, text=True, check=True)
        self.assertLess(int(result.stdout), 128 * 1024)

    def test_registry_matches_all_host_modules_and_guest_modules(self):
        files = {file.name for file in ROOT.glob("*.py") if file.name != "launcher.py"}
        self.assertEqual(MODULES, files)
        self.assertEqual(len(GUEST_MODULES), len(set(GUEST_MODULES)))
        self.assertTrue({name + ".py" for name in GUEST_MODULES} <= MODULES)


if __name__ == "__main__":
    unittest.main()
