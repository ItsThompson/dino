import base64
import json
import os
import pwd
import secrets
import shlex
import stat
import subprocess
import sys
from pathlib import Path


def safe_write(base, relative, content, uid, gid, mode=0o600):
    parts = relative.split("/")
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ValueError("Unsafe destination")
    fd = os.open(str(base), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    temporary = None
    try:
        for part in parts[:-1]:
            try:
                os.mkdir(part, 0o700, dir_fd=fd)
                os.chown(part, uid, gid, dir_fd=fd, follow_symlinks=False)
            except FileExistsError:
                pass
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        try:
            existing = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
            if not stat.S_ISREG(existing.st_mode):
                raise ValueError("Nonregular destination")
        except FileNotFoundError:
            pass
        temporary = ".dino-" + secrets.token_hex(16)
        output = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=fd)
        with os.fdopen(output, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), mode)
            os.fchown(stream.fileno(), uid, gid)
        os.replace(temporary, parts[-1], src_dir_fd=fd, dst_dir_fd=fd)
        temporary = None
        os.fsync(fd)
    finally:
        if temporary is not None:
            os.unlink(temporary, dir_fd=fd)
        os.close(fd)


def command(args, *, environment=None, cwd=None):
    result = subprocess.run(args, env=environment, cwd=cwd, capture_output=True, text=True, check=False)
    if result.returncode:
        raise RuntimeError("Guest command failed: " + args[0])
    return result.stdout


def user_environment(account):
    runtime = "/run/user/" + str(account.pw_uid)
    return {
        "HOME": account.pw_dir, "USER": account.pw_name, "LOGNAME": account.pw_name,
        "PATH": "/usr/local/bin:/usr/bin:/bin", "SHELL": "/bin/bash", "LANG": "C.UTF-8",
        "XDG_RUNTIME_DIR": runtime, "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + runtime + "/bus",
    }


def as_user(account, script):
    return command(
        ["/usr/sbin/runuser", "--user", account.pw_name, "--preserve-environment", "--", "bash", "-c", script],
        environment=user_environment(account), cwd=account.pw_dir,
    )


def environment_files(environment):
    exports = "".join("export " + key + "=" + shlex.quote(value) + "\n" for key, value in environment.items())
    systemd = "".join(key + '=\"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"\n' for key, value in environment.items())
    return exports, systemd


def configure_user(request):
    user = request["config"]["user"]
    try:
        account = pwd.getpwnam(user)
    except KeyError:
        command(["useradd", "--create-home", "--shell", "/bin/bash", user])
        account = pwd.getpwnam(user)
    if account.pw_uid < 1000 or account.pw_dir != "/home/" + user:
        raise ValueError("Unsafe existing user")
    home = Path(account.pw_dir)
    command(["systemctl", "disable", "--now", "ssh.socket"])
    command(["systemctl", "stop", "ssh"])
    safe_write(Path("/etc/sudoers.d"), "dino", (user + " ALL=(ALL) NOPASSWD:ALL\n").encode(), 0, 0, 0o440)
    command(["visudo", "--check", "--file", "/etc/sudoers.d/dino"])
    safe_write(home, ".ssh/authorized_keys", (request["authorizedKey"] + "\n").encode(), account.pw_uid, account.pw_gid)
    os.chmod(home / ".ssh", 0o700)
    ssh_config = "PasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin no\nPubkeyAuthentication yes\nAllowUsers " + user + "\n"
    safe_write(Path("/etc/ssh/sshd_config.d"), "00-dino.conf", ssh_config.encode(), 0, 0, 0o644)
    command(["ssh-keygen", "-A"])
    command(["mkdir", "-p", "/run/sshd"])
    command(["sshd", "-t"])
    profile = (home / ".profile").read_text() + request["profileScript"]
    safe_write(home, ".profile", profile.encode(), account.pw_uid, account.pw_gid, 0o644)
    # Ubuntu's bashrc returns early for noninteractive SSH commands.
    safe_write(home, ".bashrc", (request["profileScript"] + home.joinpath(".bashrc").read_text()).encode(), account.pw_uid, account.pw_gid, 0o644)
    environment = request.get("credentials", {}).get("environment", {})
    exports, systemd = environment_files(environment)
    safe_write(home, ".config/dino/environment", exports.encode(), account.pw_uid, account.pw_gid)
    safe_write(home, ".config/dino/systemd-environment", systemd.encode(), account.pw_uid, account.pw_gid)
    safe_write(home, ".config/nix/nix.conf", b"sandbox = false\nexperimental-features = nix-command flakes\n", account.pw_uid, account.pw_gid)
    command(["install", "-d", "-m", "0755", "-o", user, "-g", str(account.pw_gid), "/nix", "/opt/dino/workspace"])
    for item in request["nixFiles"]:
        safe_write(Path("/opt/dino/workspace"), item["path"], base64.b64decode(item["content"], validate=True), account.pw_uid, account.pw_gid, 0o644)
    command(["curl", "--fail", "--silent", "--show-error", "--location", request["installerUrl"], "--output", str(home / ".config/dino/nix-install")])
    os.chown(home / ".config/dino/nix-install", account.pw_uid, account.pw_gid)
    command(["loginctl", "enable-linger", user])
    command(["systemctl", "start", "user@" + str(account.pw_uid) + ".service"])
    return account


def install_pi_dependencies(account):
    root = Path(account.pw_dir) / ".pi"
    extensions = root / "agent/extensions"
    directories = [root, root / "agent"]
    if extensions.is_dir():
        directories.extend(sorted(path for path in extensions.iterdir() if path.is_dir()))
    for directory in directories:
        manifest = directory / "package.json"
        if not manifest.is_file():
            continue
        package = json.loads(manifest.read_text())
        if not package.get("dependencies") and not package.get("optionalDependencies"):
            continue
        operation = "ci" if (directory / "package-lock.json").is_file() else "install"
        script = 'set -eu; . "$HOME/.profile"; cd ' + shlex.quote(str(directory))
        script += "; npm " + operation + " --omit=dev --ignore-scripts --no-audit --no-fund"
        as_user(account, script)


def finish(account, request):
    home = Path(account.pw_dir)
    for item in request.get("credentials", {}).get("files", []):
        safe_write(home, item["destination"], base64.b64decode(item["content"], validate=True), account.pw_uid, account.pw_gid)
    install_pi_dependencies(account)
    (home / "code").mkdir(mode=0o755, exist_ok=True)
    os.chown(home / "code", account.pw_uid, account.pw_gid)
    units = as_user(account, ". \"$HOME/.profile\"; systemctl --user list-unit-files --type=service --no-legend --no-pager")
    rex_units = [line.split()[0] for line in units.splitlines() if line.split() and line.split()[0] == "rex.service"]
    if len(rex_units) != 1:
        raise RuntimeError("Cannot identify Rex user service")
    unit = rex_units[0]
    if "/" in unit or not unit.endswith(".service"):
        raise RuntimeError("Invalid Rex user service")
    path = str(home / ".local/bin") + ":" + str(home / ".nix-profile/bin") + ":/usr/local/bin:/usr/bin:/bin"
    dropin = "[Service]\nEnvironmentFile=%h/.config/dino/systemd-environment\nEnvironment=\"PATH=" + path + "\"\n"
    safe_write(home, ".config/systemd/user/" + unit + ".d/dino.conf", dropin.encode(), account.pw_uid, account.pw_gid)
    as_user(account, "set -eu; systemctl --user daemon-reload; systemctl --user restart " + shlex.quote(unit))
    as_user(account, request["readinessScript"])
    command(["systemctl", "enable", "--now", "ssh"])


def main():
    try:
        request = json.load(sys.stdin)
        account = configure_user(request)
        as_user(account, request["installScript"])
        finish(account, request)
    except Exception:
        print("Guest provisioning failed; inspect guest service state", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
