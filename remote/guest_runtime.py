import json
import subprocess
from pathlib import Path

from guest_scripts import user_path

DEFAULT_TIMEOUT = 1800


def command(args, *, cwd=None, env=None, input_text=None, timeout=DEFAULT_TIMEOUT):
    try:
        result = subprocess.run(
            args, env=env, cwd=cwd, input=input_text,
            capture_output=True, text=True, check=False, timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError("Guest command could not complete: " + args[0]) from None
    if result.returncode:
        raise RuntimeError("Guest command failed: " + args[0])
    return result.stdout


def user_environment(account):
    runtime = "/run/user/" + str(account.pw_uid)
    home = account.pw_dir
    return {
        "HOME": home, "USER": account.pw_name, "LOGNAME": account.pw_name,
        "PATH": user_path(home),
        "SHELL": "/bin/bash", "LANG": "C.UTF-8",
        "XDG_RUNTIME_DIR": runtime, "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + runtime + "/bus",
    }


def as_user(account, cmd, *, cwd=None, env=None, path=None, timeout=DEFAULT_TIMEOUT):
    environment = user_environment(account)
    if path is not None:
        environment["PATH"] = str(path) + ":" + environment["PATH"]
    if env is not None:
        environment.update(env)
    if isinstance(cmd, str):
        target_args = ["bash", "-c", cmd]
    else:
        target_args = list(cmd)
        if not target_args or not all(isinstance(arg, str) for arg in target_args):
            raise ValueError("Invalid user command arguments")
    work_dir = str(cwd) if cwd is not None else account.pw_dir
    return command(
        ["/usr/sbin/runuser", "--user", account.pw_name, "--preserve-environment", "--", *target_args],
        cwd=work_dir, env=environment, timeout=timeout,
    )


def discover_pi_package_dirs(root):
    root = Path(root)
    directories = [root, root / "agent"]
    for collection in [root / "agent/extensions", root / "agent/lib"]:
        if collection.is_dir() and not collection.is_symlink():
            directories.extend(
                sorted(directory for directory in collection.iterdir() if directory.is_dir() and not directory.is_symlink())
            )
    return directories


def install_pi_dependencies(account, root, *, path=None):
    root = Path(root)
    planned = []
    for directory in discover_pi_package_dirs(root):
        manifest = directory / "package.json"
        if manifest.is_symlink() or not manifest.is_file():
            continue
        try:
            package = json.loads(manifest.read_text())
        except ValueError:
            raise ValueError("Invalid Pi package.json: " + str(directory.relative_to(root))) from None
        if not isinstance(package, dict):
            raise ValueError("Invalid Pi package.json: " + str(directory.relative_to(root)))
        planned.append((directory, bool(package.get("dependencies") or package.get("optionalDependencies"))))
    for directory, has_production_deps in planned:
        if not has_production_deps:
            continue
        lockfile = directory / "package-lock.json"
        operation = "ci" if not lockfile.is_symlink() and lockfile.is_file() else "install"
        as_user(
            account,
            ["npm", operation, "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund"],
            cwd=directory, path=path,
        )
    return [directory for directory, _ in planned]
