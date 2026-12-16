import contextlib
import io
import json
import os
import pwd
import sys
from pathlib import Path

from common import DinoError
from guest_apply import apply
from guest_docker import configure_docker
from guest_fs import SafeTree
from guest_manifest import decode_guest_request
from guest_runtime import as_user, command
from guest_scripts import NIX_INSTALL_URL, PROFILE_LOADER, READINESS, install_script
from guest_toolbox import Toolbox
from rebuild_progress import guest_stage


def validate_workspace_account(account, expected_user, *, system_root=Path("/")):
    expected_home = str(Path(system_root) / "home" / expected_user)
    if account.pw_name != expected_user or account.pw_uid < 1000 or account.pw_dir != expected_home:
        raise ValueError("Unsafe existing user")
    return account


def _ensure_profile_loader(home_tree, filename, *, prepend=False):
    existing = home_tree.read(filename)
    content = existing[0] if existing is not None else b""
    loader = PROFILE_LOADER.encode()
    if loader in content:
        return
    if prepend:
        updated = loader + content
    else:
        separator = b"\n" if content and not content.endswith(b"\n") else b""
        updated = content + separator + loader
    home_tree.write(filename, updated, 0o644)


def configure_user(decoded, *, system_root=Path("/"), workspace="/opt/dino/workspace", account_lookup=pwd.getpwnam):
    root = Path(system_root)
    sys_uid, sys_gid = os.getuid(), os.getgid()
    user = decoded.config["user"]
    try:
        account = account_lookup(user)
    except KeyError:
        command(["useradd", "--create-home", "--shell", "/bin/bash", user])
        try:
            account = account_lookup(user)
        except KeyError:
            raise ValueError("Workspace user not found after creation: " + user) from None
    validate_workspace_account(account, user, system_root=root)
    home_tree = SafeTree(account.pw_dir, account.pw_uid, account.pw_gid)
    command(["systemctl", "disable", "--now", "ssh.socket"])
    command(["systemctl", "stop", "ssh"])
    SafeTree(root / "etc/sudoers.d", sys_uid, sys_gid).write("dino", (user + " ALL=(ALL) NOPASSWD:ALL\n").encode(), 0o440)
    command(["visudo", "--check", "--file", str(root / "etc/sudoers.d/dino")])
    home_tree.ensure_dir(".ssh", mode=0o700)
    home_tree.write(".ssh/authorized_keys", (decoded.authorized_key + "\n").encode(), 0o600)
    ssh_config = (
        "PasswordAuthentication no\n"
        "KbdInteractiveAuthentication no\n"
        "PermitRootLogin no\n"
        "PubkeyAuthentication yes\n"
        "AllowUsers " + user + "\n"
    )
    SafeTree(root / "etc/ssh/sshd_config.d", sys_uid, sys_gid).write("00-dino.conf", ssh_config.encode(), 0o644)
    command(["ssh-keygen", "-A"])
    SafeTree(root / "run", sys_uid, sys_gid).ensure_dir("sshd", mode=0o755)
    command(["sshd", "-t"])
    _ensure_profile_loader(home_tree, ".profile", prepend=False)
    # Ubuntu's bashrc returns early for noninteractive SSH commands.
    _ensure_profile_loader(home_tree, ".bashrc", prepend=True)
    home_tree.write(".config/nix/nix.conf", b"sandbox = false\nexperimental-features = nix-command flakes\n", 0o600)
    command(["install", "-d", "-m", "0755", "-o", user, "-g", str(account.pw_gid), "/nix", str(workspace)])
    installer = command(["curl", "--fail", "--silent", "--show-error", "--location", "--proto", "=https", NIX_INSTALL_URL])
    home_tree.write(".config/dino/nix-install", installer.encode(), 0o600)
    command(["loginctl", "enable-linger", user])
    command(["systemctl", "start", "user@" + str(account.pw_uid) + ".service"])
    return account


def run_guest(
    request, *, system_root=Path("/"), workspace="/opt/dino/workspace",
    account_lookup=pwd.getpwnam, toolbox_factory=Toolbox,
):
    decoded = decode_guest_request(request)
    if decoded.operation == "rebuild":
        account = configure_user(
            decoded, system_root=system_root, workspace=workspace, account_lookup=account_lookup,
        )
        guest_stage("configuring-docker")
        configure_docker(decoded.config, system_root=system_root)
        guest_stage("installing-nix")
        as_user(account, install_script())
    else:
        user = decoded.config["user"]
        try:
            account = account_lookup(user)
        except KeyError:
            raise ValueError("Workspace user does not exist: " + user) from None
        validate_workspace_account(account, user, system_root=system_root)
    result = apply(account, decoded, workspace=workspace, toolbox_factory=toolbox_factory, system_root=system_root)
    if decoded.operation == "rebuild":
        SafeTree(account.pw_dir, account.pw_uid, account.pw_gid).ensure_dir("code", mode=0o755)
        guest_stage("checking-readiness")
        as_user(account, READINESS)
        command(["systemctl", "enable", "--now", "ssh"])
    return result


def main():
    try:
        try:
            request = json.load(sys.stdin)
        except ValueError:
            raise ValueError("Invalid request JSON") from None
        with contextlib.redirect_stdout(io.StringIO()):
            result = run_guest(request)
        print(json.dumps(result))
        return 0
    except (DinoError, ValueError, RuntimeError) as error:
        print(json.dumps({"error": str(error)}))
        return 0
    except Exception:
        print(json.dumps({"error": "Guest apply failed. Inspect workspace state before retry; rollback may be incomplete."}))
        return 0


if __name__ == "__main__":
    sys.exit(main())
