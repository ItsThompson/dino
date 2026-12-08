import json
import os
import pwd
import sys
from pathlib import Path

from guest_apply import apply
from guest_fs import safe_write
from guest_docker import configure_docker
from guest_runtime import as_user, command
from validation import validate
from rebuild_progress import guest_stage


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
    safe_write(home, ".config/nix/nix.conf", b"sandbox = false\nexperimental-features = nix-command flakes\n", account.pw_uid, account.pw_gid)
    command(["install", "-d", "-m", "0755", "-o", user, "-g", str(account.pw_gid), "/nix", "/opt/dino/workspace"])
    installer = command(["curl", "--fail", "--silent", "--show-error", "--location", request["installerUrl"]])
    safe_write(home, ".config/dino/nix-install", installer.encode(), account.pw_uid, account.pw_gid)
    command(["loginctl", "enable-linger", user])
    command(["systemctl", "start", "user@" + str(account.pw_uid) + ".service"])
    return account


def main():
    try:
        request = json.load(sys.stdin)
        validate(request, guest=True)
        if request["operation"] == "rebuild":
            account = configure_user(request)
            guest_stage("configuring-docker")
            configure_docker(request["config"])
            guest_stage("installing-nix")
            as_user(account, request["installScript"])
        else:
            account = pwd.getpwnam(request["config"]["user"])
            if account.pw_uid < 1000 or account.pw_dir != "/home/" + account.pw_name:
                raise ValueError("Unsafe existing user")
        result = apply(account, request)
        if request["operation"] == "rebuild":
            home = Path(account.pw_dir)
            (home / "code").mkdir(mode=0o755, exist_ok=True)
            os.chown(home / "code", account.pw_uid, account.pw_gid)
            guest_stage("checking-readiness")
            as_user(account, request["readinessScript"])
            command(["systemctl", "enable", "--now", "ssh"])
        print(json.dumps(result))
        return 0
    except (ValueError, RuntimeError) as error:
        print(json.dumps({"error": str(error)}))
        return 0
    except Exception:
        print(json.dumps({"error": "Guest apply failed. Inspect workspace state before retry; rollback may be incomplete."}))
        return 0


if __name__ == "__main__":
    sys.exit(main())
