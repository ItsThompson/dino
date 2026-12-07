import contextlib
import json
import os
import sys
import tempfile
from pathlib import Path

MODULES = frozenset({
    "common.py", "controller.py", "guest.py", "guest_scripts.py", "health.py",
    "host.py", "inspect_workspace.py", "provision.py", "update_lock.py", "validation.py",
    "upload_validation.py", "reload_workspace.py", "guest_bundle.py", "guest_fs.py",
    "guest_manifest.py", "guest_transaction.py", "guest_runtime.py", "guest_dependencies.py",
    "guest_toolbox.py", "guest_shims.py", "guest_apply.py", "resolved_config.py",
    "host_policy.py", "gpu_capability.py", "runtime_assets.py", "guest_docker.py", "workspace_readiness.py",
    "host_prerequisites.py", "host_packages.py", "host_boot.py",
})


def launch():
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
        with tempfile.TemporaryDirectory(prefix="dino-") as directory:
            os.chmod(directory, 0o700)
            for name, source in modules.items():
                compile(source, name, "exec")
                fd = os.open(str(Path(directory) / name), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(fd, "w") as stream:
                    stream.write(source)
            sys.path.insert(0, directory)
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    from common import DinoError
                    from controller import dispatch
                    try:
                        return {"ok": True, "result": dispatch(bundle.get("request"))}
                    except DinoError as error:
                        return {"ok": False, "error": str(error)}
            finally:
                sys.path.remove(directory)
    except Exception:
        return {"ok": False, "error": "Remote controller failed; inspect host and workspace state"}


if __name__ == "__main__":
    print(json.dumps(launch(), separators=(",", ":")))
