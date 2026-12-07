import json
import re
import shlex
import subprocess
from pathlib import Path


def command(args, *, environment=None, cwd=None):
    result = subprocess.run(args, env=environment, cwd=cwd, capture_output=True, text=True, check=False, timeout=1800)
    if result.returncode:
        raise RuntimeError("Guest command failed: " + args[0])
    return result.stdout


def user_environment(account):
    runtime = "/run/user/" + str(account.pw_uid)
    home = account.pw_dir
    return {
        "HOME": home, "USER": account.pw_name, "LOGNAME": account.pw_name,
        "PATH": home + "/.local/state/dino/toolbox/bin:" + home + "/.local/bin:" + home + "/.nix-profile/bin:/usr/local/bin:/usr/bin:/bin",
        "SHELL": "/bin/bash", "LANG": "C.UTF-8",
        "XDG_RUNTIME_DIR": runtime, "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + runtime + "/bus",
    }


def as_user(account, script, *, path=None):
    environment = user_environment(account)
    if path is not None:
        environment["PATH"] = str(path) + ":" + environment["PATH"]
    return command(
        ["/usr/sbin/runuser", "--user", account.pw_name, "--preserve-environment", "--", "bash", "-c", script],
        environment=environment, cwd=account.pw_dir,
    )


def environment_files(environment):
    exports = "".join("export " + key + "=" + shlex.quote(value) + "\n" for key, value in environment.items())
    systemd = "".join(key + '=\"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"\n' for key, value in environment.items())
    return exports, systemd


def managed_environment_keys(content):
    tokens = shlex.split(content)
    keys = set()
    for index in range(0, len(tokens), 2):
        if index + 1 >= len(tokens) or tokens[index] not in {"export", "unset"}:
            raise ValueError("Invalid managed environment file")
        key = tokens[index + 1].split("=", 1)[0]
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
            raise ValueError("Invalid managed environment key")
        keys.add(key)
    return keys


def install_pi_dependencies(account, *, root=None, path=None):
    root = Path(root) if root is not None else Path(account.pw_dir) / ".pi"
    directories = [root, root / "agent"]
    for collection in [root / "agent/extensions", root / "agent/lib"]:
        if collection.is_dir():
            directories.extend(sorted(directory for directory in collection.iterdir() if directory.is_dir() and not directory.is_symlink()))
    managed = []
    for directory in directories:
        manifest = directory / "package.json"
        if not manifest.is_file():
            continue
        package = json.loads(manifest.read_text())
        managed.append(directory)
        if not package.get("dependencies") and not package.get("optionalDependencies"):
            continue
        operation = "ci" if (directory / "package-lock.json").is_file() else "install"
        script = "set -eu; cd " + shlex.quote(str(directory))
        script += "; npm " + operation + " --omit=dev --ignore-scripts --no-audit --no-fund"
        as_user(account, script, path=path)
    return managed
