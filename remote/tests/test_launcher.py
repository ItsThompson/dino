import json
import subprocess
import sys
import tempfile

from fixtures import request
from guest_bundle import GUEST_MODULES
from launcher import MODULES
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class LauncherTests(unittest.TestCase):
    def invoke(self, modules, request):
        return subprocess.run(
            [sys.executable, "-c", (ROOT / "launcher.py").read_text()],
            input=json.dumps({"modules": modules, "request": request}),
            capture_output=True, text=True, check=False,
        )

    def test_rejects_arbitrary_module_paths(self):
        result = self.invoke({"../escape.py": "raise Exception('unsafe')"}, {})
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), {"ok": False, "error": "Invalid module bundle"})
        self.assertNotIn("unsafe", result.stdout)

    def test_bundled_modules_return_one_failure_envelope_without_secret(self):
        modules = {file.name: file.read_text() for file in ROOT.glob("*.py") if file.name != "launcher.py"}
        result = self.invoke(modules, {"operation": "unknown", "credentials": {"secret": "do-not-print"}})
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), {"ok": False, "error": "Unknown operation"})
        self.assertNotIn("do-not-print", result.stdout + result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 1)

    def test_success_envelope_uses_real_in_memory_modules_without_temporary_sources(self):
        modules = {file.name: file.read_text() for file in ROOT.glob("*.py") if file.name != "launcher.py"}
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve() / "state"
            modules["durable_jobs.py"] = modules["durable_jobs.py"].replace('Path("/var/lib/dino")', "Path(" + repr(str(directory)) + ")").replace("owner_uid=0", "owner_uid=os.getuid()")
            result = self.invoke(modules, request("rebuild-status"))
            self.assertFalse(list(Path(temporary).rglob("*.py")))
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), {"ok": True, "result": {"rebuild": None}})
        self.assertEqual(result.stderr, "")
        self.assertEqual(len(result.stdout.splitlines()), 1)

    def test_guest_sources_resolve_through_in_memory_loader(self):
        modules = {file.name: file.read_text() for file in ROOT.glob("*.py") if file.name != "launcher.py"}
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
