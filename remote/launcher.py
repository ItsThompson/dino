import contextlib
import importlib.abc
import importlib.util
import io
import json
import sys

MODULES = frozenset({
    "common.py", "controller.py", "guest.py", "guest_scripts.py", "health.py",
    "host.py", "inspect_workspace.py", "provision.py", "update_lock.py", "validation.py",
    "upload_validation.py", "reload_workspace.py", "guest_bundle.py", "guest_fs.py",
    "guest_manifest.py", "guest_transaction.py", "guest_runtime.py", "guest_dependencies.py",
    "guest_toolbox.py", "guest_shims.py", "guest_apply.py", "resolved_config.py",
    "host_policy.py", "gpu_capability.py", "runtime_assets.py", "guest_docker.py", "workspace_readiness.py",
    "host_prerequisites.py", "host_packages.py", "host_boot.py", "command_capture.py",
    "rebuild_progress.py", "state_directory.py", "durable_jobs.py",
})


class ModuleBundle(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def __init__(self, modules):
        self.sources = {name[:-3]: source for name, source in modules.items()}
        self.code = {name: compile(source, name + ".py", "exec") for name, source in self.sources.items()}

    def find_spec(self, fullname, path=None, target=None):
        if fullname in self.sources:
            return importlib.util.spec_from_loader(fullname, self)

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        module.__file__ = module.__name__ + ".py"
        exec(self.code[module.__name__], module.__dict__)

    def get_source(self, fullname):
        return self.sources[fullname]


def launch(*, jobs_factory=None):
    try:
        bundle = json.load(sys.stdin)
    except (ValueError, OSError):
        return {"ok": False, "error": "Invalid request JSON"}
    if not isinstance(bundle, dict) or not isinstance(bundle.get("modules"), dict):
        return {"ok": False, "error": "Invalid module bundle"}
    modules = bundle["modules"]
    if set(modules) != MODULES or any(not isinstance(value, str) for value in modules.values()):
        return {"ok": False, "error": "Invalid module bundle"}
    try:
        loader = ModuleBundle(modules)
        sys.meta_path.insert(0, loader)
        try:
            # Accidental library prints are not progress and can contain secrets.
            with contextlib.redirect_stdout(io.StringIO()):
                from common import DinoError
                from controller import dispatch
                from durable_jobs import DurableJobs
                jobs = (jobs_factory or DurableJobs)()
                try:
                    return {"ok": True, "result": jobs.execute(bundle.get("request"), dispatch)}
                except DinoError as error:
                    return {"ok": False, "error": str(error)}
        finally:
            sys.meta_path.remove(loader)
    except Exception:
        return {"ok": False, "error": "Remote controller failed; inspect host and workspace state"}


if __name__ == "__main__":
    print(json.dumps(launch(), separators=(",", ":")))
