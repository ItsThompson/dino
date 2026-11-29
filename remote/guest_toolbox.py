import os
import shlex
import stat
from pathlib import Path

from guest_fs import SafeTree
from guest_runtime import as_user
from upload_validation import decode_content

REQUIRED_TOOLS = ("git", "gh", "node", "python3", "uv", "pi", "rex", "zsh")


class Toolbox:
    def __init__(self, account, stage, files, *, store_root="/nix/store"):
        self.account = account
        self.stage = Path(stage)
        self.store_root = Path(store_root).resolve()
        self.tree = SafeTree(account.pw_dir, account.pw_uid, account.pw_gid)
        self.profile = Path(account.pw_dir) / ".local/state/dino/toolbox"
        self.previous = self.current()
        self.switched = False
        self.store = None
        nix_root = self.stage / "nix"
        nix_root.mkdir(mode=0o700)
        os.chown(nix_root, account.pw_uid, account.pw_gid)
        staging = SafeTree(nix_root, account.pw_uid, account.pw_gid)
        for item in files:
            staging.write(item["path"], decode_content(item["content"]), 0o644)

    def current(self):
        try:
            with self.tree.parent(".local/state/dino/toolbox") as (fd, name):
                try:
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    return None
                if not stat.S_ISLNK(info.st_mode):
                    raise ValueError("Unsafe Dino toolbox profile")
                target = self.profile.resolve(strict=True)
                if target.parent != self.store_root:
                    raise ValueError("Unsafe Dino toolbox store path")
                return target
        except FileNotFoundError:
            return None

    def prepare(self):
        home = self.stage / "build-home"
        home.mkdir(mode=0o700)
        os.chown(home, self.account.pw_uid, self.account.pw_gid)
        nix = Path(self.account.pw_dir) / ".nix-profile/bin/nix"
        result = self.stage / "toolbox-result"
        args = [
            "env", "-i", "HOME=" + str(home), "USER=" + self.account.pw_name,
            "PATH=" + str(nix.parent) + ":/usr/bin:/bin", "LANG=C.UTF-8", str(nix),
            "--extra-experimental-features", "nix-command flakes", "--option", "sandbox", "false", "build",
            "--no-update-lock-file", "--no-write-lock-file", "--out-link", str(result),
            "path:" + str(self.stage / "nix") + "#default",
        ]
        as_user(self.account, "set -eu; " + shlex.join(args))
        store = result.resolve(strict=True)
        if store.parent != self.store_root:
            raise ValueError("Invalid built toolbox store path")
        for binary in REQUIRED_TOOLS:
            if not os.access(store / "bin" / binary, os.X_OK):
                raise ValueError("Toolbox missing executable: " + binary)
        self.store = store
        return store

    def set_profile(self, store):
        with self.tree.parent(".local/state/dino/toolbox", create=True):
            pass
        engine = Path(self.account.pw_dir) / ".nix-profile/bin/nix-env"
        as_user(self.account, shlex.join([str(engine), "--profile", str(self.profile), "--set", str(store)]))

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
        if self.previous is not None:
            self.set_profile(self.previous)
        else:
            with self.tree.parent(".local/state/dino/toolbox") as (fd, name):
                try:
                    if not stat.S_ISLNK(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                        raise ValueError("Unsafe Dino toolbox profile")
                    os.unlink(name, dir_fd=fd)
                except FileNotFoundError:
                    pass
        self.switched = False
