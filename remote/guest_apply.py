import os
import shutil
import tempfile
from pathlib import Path

from common import RollbackError
from guest_dependencies import PiDependencies
from guest_fs import SafeTree
from guest_manifest import MANIFEST, parse_manifest
from guest_runtime import as_user, command, environment_files, managed_environment_keys
from guest_shims import ToolShims
from guest_toolbox import Toolbox
from guest_transaction import ApplyTransaction
from guest_scripts import PROFILE
from validation import RESERVED_ENV, validate
from rebuild_progress import guest_stage

SHELL = "/usr/local/bin/dino-zsh"


def configure_shell(account, *, root=Path("/")):
    target = str(Path(account.pw_dir) / ".local/state/dino/toolbox/bin/zsh")
    tree = SafeTree(root / "usr/local/bin", os.getuid(), os.getgid())
    with tree.parent("dino-zsh") as (fd, name):
        try:
            if os.readlink(name, dir_fd=fd) != target:
                raise ValueError("Foreign Dino shell executable")
        except FileNotFoundError:
            temporary = ".dino-zsh-" + str(os.getpid())
            try:
                os.symlink(target, temporary, dir_fd=fd)
                os.replace(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
            finally:
                try:
                    os.unlink(temporary, dir_fd=fd)
                except FileNotFoundError:
                    pass
    etc = SafeTree(root / "etc", os.getuid(), os.getgid())
    shells = etc.read("shells")
    content = shells[0] if shells else b""
    if SHELL.encode() not in content.splitlines():
        etc.write("shells", content.rstrip(b"\n") + b"\n" + SHELL.encode() + b"\n", 0o644)
    command(["usermod", "--shell", SHELL, account.pw_name])


def configure_git(*, root=Path("/")):
    tree = SafeTree(root / "etc", os.getuid(), os.getgid())
    helper = b"[credential \"https://github.com\"]\n\thelper = !gh auth git-credential\n"
    tree.write("gitconfig.dino", helper, 0o644)
    previous = tree.read("gitconfig")
    content = previous[0] if previous else b""
    include = b"\n[include]\n\tpath = /etc/gitconfig.dino\n"
    if b"/etc/gitconfig.dino" not in content.splitlines() and b"path = /etc/gitconfig.dino" not in content:
        tree.write("gitconfig", content + include, 0o644)


def apply(account, request, *, workspace="/opt/dino/workspace", toolbox_factory=Toolbox, system_root=Path("/")):
    validate(request, guest=True)
    tree = SafeTree(account.pw_dir, account.pw_uid, account.pw_gid)
    with tree.lock(".config/dino/apply.lock"):
        selection = request.get("selection")
        if selection is not None:
            transaction = ApplyTransaction(tree.root, workspace, tree.uid, tree.gid, request)
            message = "Applied selection. Run Pi /reload yourself if needed; existing sessions stay running."
        else:
            transaction = full_transaction(tree, workspace, request)
            message = "Applied. Open new shells for environment changes. Run Pi /reload yourself for configuration changes. Reinstall or restart Rex manually if needed; existing sessions stay running."
        transaction.precheck()
        if selection is None or selection["toolbox"]:
            result = apply_toolbox(account, tree, transaction, request, toolbox_factory, system_root)
        else:
            guest_stage("applying-configuration")
            result = transaction.commit()
        return {**result, "restartRequired": True, "message": message}


def full_transaction(tree, workspace, request):
    home = tree.root
    previous = parse_manifest(tree.read(MANIFEST))
    # File-only adoption leaves legacy environment keys for the first full apply.
    if "environmentKeys" not in previous:
        legacy = tree.read(".config/dino/environment")
        if legacy is not None:
            try:
                previous["environmentKeys"] = sorted(managed_environment_keys(legacy[0].decode()))
            except ValueError:
                raise ValueError("Invalid legacy Dino environment file") from None
    environment = request["credentials"].get("environment", {})
    removed = set(previous.get("environmentKeys", [])) - set(environment)
    if any(key in RESERVED_ENV or key.startswith(("LD_", "DYLD_", "PYTHON", "GIT_", "NIX_", "BASH_FUNC_")) for key in removed):
        raise ValueError("Invalid managed environment key")
    exports, systemd = environment_files(environment)
    exports = "".join("unset " + key + "\n" for key in sorted(removed)) + exports
    path = str(home / ".local/state/dino/toolbox/bin") + ":" + str(home / ".local/bin") + ":" + str(home / ".nix-profile/bin") + ":/usr/local/bin:/usr/bin:/bin"
    dropin = "[Service]\nEnvironmentFile=%h/.config/dino/systemd-environment\nEnvironment=\"PATH=" + path + "\"\n"
    if request["config"]["rex"]["tailscale"]:
        dropin += "ExecStart=\nExecStart=%h/.local/state/dino/toolbox/bin/rex server run --log-format text --tailscale --tailscale-hostname " + request["config"]["ssh"]["alias"] + "\n"
    generated = {
        ".zshenv": (b'. "$HOME/.config/dino/profile"\n', 0o644),
        ".config/dino/profile": (PROFILE.encode(), 0o644),
        ".config/systemd/user/rex.service.d/dino.conf": (dropin.encode(), 0o644),
    }
    transaction = ApplyTransaction(home, workspace, tree.uid, tree.gid, request, generated=generated, secret_generated={
        ".config/dino/environment": exports.encode(), ".config/dino/systemd-environment": systemd.encode(),
    })
    transaction.previous["environmentKeys"] = previous.get("environmentKeys", [])
    return transaction


def apply_toolbox(account, tree, transaction, request, toolbox_factory, system_root):
    with tree.parent(".config/dino/staging", create=True):
        pass
    directory = tempfile.mkdtemp(prefix="staging-", dir=tree.root / ".config/dino")
    keep_recovery = False
    try:
        os.chmod(directory, 0o700)
        os.chown(directory, account.pw_uid, account.pw_gid)
        toolbox = toolbox_factory(account, directory, request["nixFiles"])
        dependencies = None if transaction.selective else PiDependencies(account, directory, request["configFiles"])
        guest_stage("building-toolbox")
        store = toolbox.prepare()
        shims = ToolShims(account, store, transaction.toolbox_bins)
        transaction.toolbox_bins = shims.names
        components = [toolbox, shims]
        if dependencies is not None:
            guest_stage("installing-pi-dependencies")
            dependencies.prepare(store)
            components.append(dependencies)
        applied = False
        systemd_reload_attempted = False
        try:
            guest_stage("applying-configuration")
            result = transaction.commit()
            applied = True
            for component in components:
                component.switch()
            if transaction.selective:
                return result
            configure_git(root=system_root)
            if request["operation"] == "rebuild":
                guest_stage("installing-rex")
                as_user(account, "set -eu; rex terminfo setup; rex server install")
            systemd_reload_attempted = True
            as_user(account, "systemctl --user daemon-reload")
            configure_shell(account, root=system_root)
            if request["config"]["rex"]["tailscale"]:
                # Socket activation cannot respond to native Tailscale clients after boot.
                as_user(account, "systemctl --user enable rex.service")
        except Exception as error:
            incomplete = isinstance(error, RollbackError)
            rollbacks = [component.rollback for component in reversed(components)]
            for rollback in rollbacks + ([transaction.rollback] if applied else []):
                try:
                    rollback()
                except Exception:
                    incomplete = True
            if systemd_reload_attempted:
                try:
                    as_user(account, "systemctl --user daemon-reload")
                except Exception:
                    incomplete = True
            if incomplete:
                keep_recovery = True
                raise RollbackError("Apply failed and rollback incomplete; recovery directory: " + directory) from None
            raise
    finally:
        if not keep_recovery:
            shutil.rmtree(directory)
    return result
