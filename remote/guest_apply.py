import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from common import RollbackError
from guest_dependencies import PiDependencies, is_pi_package_file
from guest_fs import SafeTree
from guest_manifest import build_generated_files, decode_guest_request, read_manifest
from guest_runtime import as_user, command
from guest_shims import ToolShims
from guest_toolbox import Toolbox
from guest_transaction import ApplyTransaction
from rebuild_progress import guest_stage

SHELL = "/usr/local/bin/dino-zsh"
FULL_APPLY_MESSAGE = (
    "Applied. Open new shells for environment changes. Run Pi /reload yourself for configuration changes. "
    "Reinstall or restart Rex manually if needed; existing sessions stay running."
)
SELECTIVE_APPLY_MESSAGE = "Applied selection. Run Pi /reload yourself if needed; existing sessions stay running."


@dataclass(frozen=True)
class ApplyPlan:
    mode: str
    reconcile_toolbox: bool
    pi_dependency_mode: str | None
    reconcile_system: bool
    install_rex: bool
    message: str


def build_apply_plan(decoded):
    if decoded.operation == "rebuild":
        return ApplyPlan(
            mode="rebuild",
            reconcile_toolbox=True,
            pi_dependency_mode="full",
            reconcile_system=True,
            install_rex=True,
            message=FULL_APPLY_MESSAGE,
        )
    if decoded.selection_files is None:
        return ApplyPlan(
            mode="full",
            reconcile_toolbox=True,
            pi_dependency_mode="full",
            reconcile_system=True,
            install_rex=False,
            message=FULL_APPLY_MESSAGE,
        )
    if decoded.selection_toolbox:
        pi_mode = "existing"
    elif any(is_pi_package_file(item.path) for item in decoded.config_files):
        pi_mode = "touched"
    else:
        pi_mode = None
    return ApplyPlan(
        mode="selective",
        reconcile_toolbox=decoded.selection_toolbox,
        pi_dependency_mode=pi_mode,
        reconcile_system=False,
        install_rex=False,
        message=SELECTIVE_APPLY_MESSAGE,
    )


def _restore_file(tree, relative, snapshot):
    if snapshot is None:
        tree.delete(relative, prune_empty_parents=False)
    else:
        tree.write(relative, *snapshot)


def configure_shell(account, *, root=Path("/"), undo=None):
    target = str(Path(account.pw_dir) / ".local/state/dino/toolbox/bin/zsh")
    uid, gid = os.getuid(), os.getgid()
    bin_tree = SafeTree(Path(root) / "usr/local/bin", uid, gid)
    try:
        existing_link = bin_tree.readlink("dino-zsh")
    except ValueError:
        raise ValueError("Foreign Dino shell executable") from None
    if existing_link is not None and existing_link != target:
        raise ValueError("Foreign Dino shell executable")
    if existing_link is None:
        bin_tree.write_symlink("dino-zsh", target)
        if undo is not None:
            undo.append(("dino-zsh", lambda: bin_tree.delete_symlink("dino-zsh")))
    etc_tree = SafeTree(Path(root) / "etc", uid, gid)
    previous_shells = etc_tree.read("shells")
    content = previous_shells[0] if previous_shells else b""
    if SHELL.encode() not in content.splitlines():
        updated = (content.rstrip(b"\n") + b"\n" if content else b"") + SHELL.encode() + b"\n"
        etc_tree.write("shells", updated, 0o644)
        if undo is not None:
            undo.append(("etc/shells", lambda: _restore_file(etc_tree, "shells", previous_shells)))
    command(["usermod", "--shell", SHELL, account.pw_name])
    previous_shell = getattr(account, "pw_shell", None)
    if undo is not None and previous_shell and previous_shell != SHELL:
        undo.append(("usermod", lambda: command(["usermod", "--shell", previous_shell, account.pw_name])))


def configure_git(*, root=Path("/"), undo=None):
    etc_tree = SafeTree(Path(root) / "etc", os.getuid(), os.getgid())
    previous_dino = etc_tree.read("gitconfig.dino")
    helper = b'[credential "https://github.com"]\n\thelper = !gh auth git-credential\n'
    if previous_dino != (helper, 0o644):
        etc_tree.write("gitconfig.dino", helper, 0o644)
        if undo is not None:
            undo.append(("etc/gitconfig.dino", lambda: _restore_file(etc_tree, "gitconfig.dino", previous_dino)))
    previous_git = etc_tree.read("gitconfig")
    content = previous_git[0] if previous_git else b""
    include = b"\n[include]\n\tpath = /etc/gitconfig.dino\n"
    if b"/etc/gitconfig.dino" not in content.splitlines() and b"path = /etc/gitconfig.dino" not in content:
        etc_tree.write("gitconfig", content + include, 0o644)
        if undo is not None:
            undo.append(("etc/gitconfig", lambda: _restore_file(etc_tree, "gitconfig", previous_git)))


class SystemConfig:
    name = "system"

    def __init__(self, account, config, *, system_root, install_rex, previous_tailscale):
        self.account = account
        self.config = config
        self.system_root = Path(system_root)
        self.install_rex = install_rex
        self.previous_tailscale = previous_tailscale
        self.systemd_reload_attempted = False
        self._undo = []

    def switch(self):
        configure_git(root=self.system_root, undo=self._undo)
        if self.install_rex:
            guest_stage("installing-rex")
            as_user(self.account, ["rex", "terminfo", "setup"])
            as_user(self.account, ["rex", "server", "install"])
        self.systemd_reload_attempted = True
        as_user(self.account, ["systemctl", "--user", "daemon-reload"])
        configure_shell(self.account, root=self.system_root, undo=self._undo)
        want_tailscale = bool(self.config["rex"]["tailscale"])
        # Socket activation cannot respond to native Tailscale clients after boot.
        action = "enable" if want_tailscale else "disable"
        as_user(self.account, ["systemctl", "--user", action, "rex.service"])
        if self.previous_tailscale is not None and self.previous_tailscale != want_tailscale:
            restore_action = "enable" if self.previous_tailscale else "disable"
            self._undo.append((
                "rex.service",
                lambda: as_user(self.account, ["systemctl", "--user", restore_action, "rex.service"]),
            ))

    def rollback(self):
        failures = []
        for label, action in reversed(self._undo):
            try:
                action()
            except Exception as error:
                failures.append(label + " (" + type(error).__name__ + ")")
        self._undo = []
        if failures:
            raise RollbackError("system rollback failed: " + ", ".join(failures))


def apply(account, request, *, workspace="/opt/dino/workspace", toolbox_factory=Toolbox, system_root=Path("/")):
    decoded = decode_guest_request(request)
    plan = build_apply_plan(decoded)
    tree = SafeTree(account.pw_dir, account.pw_uid, account.pw_gid)
    with tree.lock(".config/dino/apply.lock"):
        previous_state = read_manifest(tree)
        if plan.mode == "selective":
            transaction = ApplyTransaction(
                tree.root, workspace, tree.uid, tree.gid, decoded,
                previous_state=previous_state,
            )
        else:
            legacy_env = tree.read(".config/dino/environment") if previous_state.manifest.environment_keys is None else None
            generated, secret_generated, merged_env_keys = build_generated_files(
                tree.root, decoded.config, decoded.environment, previous_state.manifest, legacy_env,
            )
            transaction = ApplyTransaction(
                tree.root, workspace, tree.uid, tree.gid, decoded,
                generated=generated, secret_generated=secret_generated,
                previous_state=previous_state, environment_keys=merged_env_keys,
            )
        transaction.precheck()
        if not plan.reconcile_toolbox and plan.pi_dependency_mode is None:
            guest_stage("applying-configuration")
            result = transaction.commit()
        else:
            result = _apply_staged(account, tree, transaction, decoded, plan, toolbox_factory, system_root)
        return {**result, "restartRequired": True, "message": plan.message}


def _apply_staged(account, tree, transaction, decoded, plan, toolbox_factory, system_root):
    config_dino = tree.ensure_dir(".config/dino", mode=0o700)
    directory = tempfile.mkdtemp(prefix="staging-", dir=config_dino)
    keep_recovery = False
    try:
        os.chmod(directory, 0o700)
        os.chown(directory, account.pw_uid, account.pw_gid)
        components = []
        toolbox_bins = None
        toolbox_path = tree.root / ".local/state/dino/toolbox"
        if plan.reconcile_toolbox:
            toolbox = toolbox_factory(account, directory, decoded.nix_files)
            guest_stage("building-toolbox")
            store = toolbox.prepare()
            shims = ToolShims(account, store, transaction.previous.toolbox_bins)
            toolbox_bins = shims.names
            toolbox_path = store
            components.extend([toolbox, shims])
        if plan.pi_dependency_mode is not None:
            dependencies = PiDependencies(account, directory, decoded.config_files, mode=plan.pi_dependency_mode)
            guest_stage("installing-pi-dependencies")
            dependencies.prepare(toolbox_path)
            components.append(dependencies)
        system_config = None
        if plan.reconcile_system:
            previous_dropin = transaction.before.get("home:.config/systemd/user/rex.service.d/dino.conf")
            previous_tailscale = (b"--tailscale" in previous_dropin[0]) if previous_dropin is not None else None
            system_config = SystemConfig(
                account, decoded.config, system_root=system_root,
                install_rex=plan.install_rex, previous_tailscale=previous_tailscale,
            )
            components.append(system_config)

        applied = False
        switched = []
        stage = "transaction"
        try:
            guest_stage("applying-configuration")
            result = transaction.commit(toolbox_bins=toolbox_bins)
            applied = True
            for component in components:
                stage = component.name
                switched.append(component)
                component.switch()
            return result
        except Exception as error:
            rollback_failures = []
            if isinstance(error, RollbackError):
                rollback_failures.append(str(error))
            rollbacks = [(component.name, component.rollback) for component in reversed(switched)]
            if applied:
                rollbacks.append(("transaction", transaction.rollback))
            if system_config is not None and system_config.systemd_reload_attempted:
                rollbacks.append(("daemon-reload", lambda: as_user(account, ["systemctl", "--user", "daemon-reload"])))
            for label, rollback in rollbacks:
                try:
                    rollback()
                except RollbackError as rb_error:
                    rollback_failures.append(str(rb_error))
                except Exception as rb_error:
                    rollback_failures.append(label + " (" + type(rb_error).__name__ + ")")
            if rollback_failures:
                keep_recovery = True
                summary = (
                    "Apply failed during " + stage + " (" + type(error).__name__ + ")"
                    " and rollback incomplete (" + "; ".join(rollback_failures) + ");"
                    " recovery directory: " + directory
                )
                raise RollbackError(summary) from error
            raise
    finally:
        if not keep_recovery:
            shutil.rmtree(directory)
