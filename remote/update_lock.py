import base64
import json

from common import DinoError
from host import preflight
from upload_validation import decode_content

GUEST_UPDATE = '''import base64, json, os, subprocess, sys, tempfile
from pathlib import Path

def update():
    request = json.load(sys.stdin)
    home = Path(os.environ["HOME"])
    nix = home / ".nix-profile/bin/nix"
    if not nix.is_file() or not os.access(nix, os.X_OK):
        return {"error": "Package update requires installed Nix"}
    try:
        with tempfile.TemporaryDirectory(prefix="dino-lock-update-") as directory:
            root = Path(directory)
            for item in request["files"]:
                path = root / item["path"]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(base64.b64decode(item["content"], validate=True))
            (root / ".cache").mkdir(exist_ok=True)
            (root / ".tmp").mkdir(exist_ok=True)
            environment = {
                "HOME": str(home), "PATH": str(nix.parent) + ":/usr/bin:/bin",
                "LANG": "C.UTF-8", "XDG_CACHE_HOME": str(root / ".cache"),
                "TMPDIR": str(root / ".tmp"),
            }
            result = subprocess.run(
                [str(nix), "--extra-experimental-features", "nix-command flakes", "flake", "update"],
                cwd=root, env=environment, capture_output=True, check=False, timeout=900,
            )
            if result.returncode:
                return {"error": "Nix flake update failed"}
            lock = (root / "flake.lock").read_bytes()
            json.loads(lock)
            return {"lock": base64.b64encode(lock).decode()}
    except Exception:
        return {"error": "Nix flake update failed"}

print(json.dumps(update()))
'''


def guest_update_script():
    return "script = " + repr(GUEST_UPDATE) + '''
import json, pwd, subprocess, sys
request = json.load(sys.stdin)
try:
    account = pwd.getpwnam(request["user"])
    if account.pw_uid < 1000 or account.pw_dir != "/home/" + request["user"]:
        raise ValueError("Unsafe configured user")
    environment = {
        "HOME": account.pw_dir, "USER": account.pw_name, "LANG": "C.UTF-8",
        "PATH": "/usr/bin:/bin",
    }
    result = subprocess.run(
        ["/usr/sbin/runuser", "--user", account.pw_name, "--preserve-environment", "--", "python3", "-c", script],
        input=json.dumps({"files": request["files"]}), text=True,
        env=environment, cwd=account.pw_dir, capture_output=True, check=False,
    )
    if result.returncode:
        print(json.dumps({"error": "Nix flake update failed"}))
    else:
        response = json.loads(result.stdout)
        print(json.dumps(response))
except Exception:
    print(json.dumps({"error": "Package update requires configured workspace user and Nix"}))
'''


def update(incus, request):
    config = request["config"]
    name = config["instance"]
    try:
        preflight(incus, config)
        instance = incus.instance(name)
        state = incus.api("/1.0/instances/" + name + "/state") if instance else {}
    except DinoError:
        raise DinoError("Package update requires a ready running workspace with valid managed resources") from None
    if not instance or state.get("status") != "Running" or instance["config"].get("user.dino.ready") != "true":
        raise DinoError("Package update requires a ready running workspace")
    response = incus.guest(name, guest_update_script(), {"user": config["user"], "files": request["nixFiles"]})
    try:
        result = json.loads(response.stdout)
        if "error" in result:
            allowed = {
                "Package update requires installed Nix", "Nix flake update failed",
                "Package update requires configured workspace user and Nix",
            }
            error = result["error"] if result["error"] in allowed else "Nix flake update failed"
            raise DinoError(error)
        lock = result["lock"]
        json.loads(decode_content(lock))
        return {"lock": lock}
    except (KeyError, TypeError, ValueError):
        raise DinoError("Invalid lock update response") from None
