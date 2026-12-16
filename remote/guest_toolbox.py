import os
import re
from pathlib import Path

from common import RollbackError
from guest_fs import SafeTree
from guest_manifest import normalize_decoded_files
from guest_runtime import as_user
from guest_scripts import REQUIRED_TOOLS

GENERATION_LINK_PATTERN = re.compile(r"^toolbox-\d+-link$")


class Toolbox:
    name = "toolbox"

    def __init__(self, account, stage, files, *, store_root="/nix/store"):
        self.account = account
        self.stage = Path(stage)
        self.store_root = Path(store_root).resolve()
        self.tree = SafeTree(account.pw_dir, account.pw_uid, account.pw_gid)
        self.stage_tree = SafeTree(self.stage, account.pw_uid, account.pw_gid)
        self.profile = Path(account.pw_dir) / ".local/state/dino/toolbox"
        self.previous = self.current()
        self.existing_generations = self._generation_links()
        self.switched = False
        self.store = None
        nix_root = self.stage_tree.ensure_dir("nix", mode=0o700)
        staging = SafeTree(nix_root, account.pw_uid, account.pw_gid)
        for item in normalize_decoded_files(files, path_key="path", default_mode=0o644):
            staging.write(item.path, item.content, 0o644)

    def _generation_links(self):
        try:
            with self.tree.parent(".local/state/dino/toolbox") as (fd, _):
                return {entry for entry in os.listdir(fd) if GENERATION_LINK_PATTERN.fullmatch(entry)}
        except FileNotFoundError:
            return set()

    def current(self):
        try:
            link_target = self.tree.readlink(".local/state/dino/toolbox")
        except ValueError:
            raise ValueError("Unsafe Dino toolbox profile") from None
        if link_target is None:
            return None
        try:
            target = self.profile.resolve(strict=True)
        except FileNotFoundError:
            raise ValueError("Broken Dino toolbox profile symlink") from None
        if target.parent != self.store_root:
            raise ValueError("Unsafe Dino toolbox store path")
        return target

    def prepare(self):
        home = self.stage_tree.ensure_dir("build-home", mode=0o700)
        nix = Path(self.account.pw_dir) / ".nix-profile/bin/nix"
        result = self.stage / "toolbox-result"
        args = [
            "env", "-i", "HOME=" + str(home), "USER=" + self.account.pw_name,
            "PATH=" + str(nix.parent) + ":/usr/bin:/bin", "LANG=C.UTF-8", str(nix),
            "--extra-experimental-features", "nix-command flakes", "--option", "sandbox", "false", "build",
            "--no-update-lock-file", "--no-write-lock-file", "--out-link", str(result),
            "path:" + str(self.stage / "nix") + "#default",
        ]
        as_user(self.account, args)
        try:
            store = result.resolve(strict=True)
        except FileNotFoundError:
            raise ValueError("Invalid built toolbox store path") from None
        if store.parent != self.store_root:
            raise ValueError("Invalid built toolbox store path")
        for binary in REQUIRED_TOOLS:
            if not os.access(store / "bin" / binary, os.X_OK):
                raise ValueError("Toolbox missing executable: " + binary)
        self.store = store
        return store

    def set_profile(self, store):
        self.tree.ensure_dir(".local/state/dino", mode=0o755)
        engine = Path(self.account.pw_dir) / ".nix-profile/bin/nix-env"
        as_user(self.account, [str(engine), "--profile", str(self.profile), "--set", str(store)])

    def switch(self):
        if self.store is None:
            raise RuntimeError("Toolbox requires prepare")
        if self.current() != self.previous:
            raise ValueError("Dino toolbox changed while staging reload")
        self.switched = True
        self.set_profile(self.store)

    def rollback(self):
        if not self.switched:
            return
        failures = []
        if self.previous is not None:
            try:
                self.set_profile(self.previous)
            except Exception as error:
                failures.append("profile (" + type(error).__name__ + ")")
        else:
            try:
                self.tree.delete_symlink(".local/state/dino/toolbox")
            except Exception as error:
                failures.append("profile (" + type(error).__name__ + ")")
            try:
                created_generations = sorted(self._generation_links() - self.existing_generations)
            except Exception as error:
                failures.append("generations (" + type(error).__name__ + ")")
                created_generations = []
            for generation in created_generations:
                try:
                    self.tree.delete_symlink(".local/state/dino/" + generation)
                except Exception as error:
                    failures.append(generation + " (" + type(error).__name__ + ")")
        self.switched = False
        if failures:
            raise RollbackError("toolbox rollback failed: " + ", ".join(failures))
