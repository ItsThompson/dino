import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fixtures import rebuild_request
from guest_apply import apply
from guest_scripts import REQUIRED_TOOLS
from guest_toolbox import Toolbox
from rebuild_progress import parse_guest_stage


def make_toolbox_store(store_root, name="built-toolbox", extra_tools=()):
    store = Path(store_root) / name
    (store / "bin").mkdir(parents=True, exist_ok=True)
    for binary in (*REQUIRED_TOOLS, *extra_tools):
        executable = store / "bin" / binary
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(0o755)
    return store


def make_account(home, name="dev", *, uid=None, gid=None, shell="/bin/bash"):
    return SimpleNamespace(
        pw_name=name,
        pw_dir=str(home),
        pw_uid=os.getuid() if uid is None else uid,
        pw_gid=os.getgid() if gid is None else gid,
        pw_shell=shell,
    )


def reload_payload():
    payload = rebuild_request()
    payload["operation"] = "reload"
    del payload["authorizedKey"]
    return payload


def selective_payload(files, *, toolbox=False):
    payload = reload_payload()
    payload["configFiles"] = list(files)
    payload["selection"] = {"files": [item["destination"] for item in files], "toolbox": toolbox}
    if not toolbox:
        payload["nixFiles"] = []
    return payload


@contextlib.contextmanager
def capture_guest_stages():
    buffer = io.StringIO()
    stages = []
    with contextlib.redirect_stderr(buffer):
        yield stages
    for line in buffer.getvalue().splitlines():
        stage = parse_guest_stage(line)
        if stage is not None:
            stages.append(stage)


class FakeGuestRunner:
    """Pure test double for guest subprocess calls without embedded assertions."""

    def __init__(self, *, store, home, fail_on=None, on_call=None, create_generation_link=False):
        self.store = Path(store)
        self.home = Path(home)
        self.fail_on = set(fail_on or ())
        self.on_call = on_call
        self.create_generation_link = create_generation_link
        self.calls = []
        self.rex_boot_enabled = False
        self.user_shell = "/bin/bash"
        self.nix_build_sources = []
        self._generation = 0

    def runuser_argv(self, args):
        if args and args[0] == "/usr/sbin/runuser" and "--" in args:
            return args[args.index("--") + 1:]
        return []

    def __call__(self, args, **options):
        self.calls.append((list(args), dict(options)))
        if self.on_call is not None:
            self.on_call(args, options)
        user_argv = self.runuser_argv(args)
        code = 0
        stdout = ""

        if "--out-link" in user_argv:
            nix_arg = user_argv[-1]
            if nix_arg.startswith("path:"):
                source_dir = Path(nix_arg.removeprefix("path:").removesuffix("#default"))
                files = {}
                for path in sorted(source_dir.rglob("*")):
                    if path.is_file():
                        files[path.relative_to(source_dir).as_posix()] = path.read_bytes()
                self.nix_build_sources.append(files)
            if "nix-build" in self.fail_on:
                code = 1
            else:
                out_link = Path(user_argv[user_argv.index("--out-link") + 1])
                out_link.symlink_to(self.store)
        elif "--profile" in user_argv:
            if "nix-env" in self.fail_on:
                code = 1
            else:
                profile = Path(user_argv[user_argv.index("--profile") + 1])
                target = user_argv[-1]
                if profile.is_symlink():
                    profile.unlink()
                if self.create_generation_link:
                    self._generation += 1
                    gen_link = profile.parent / ("toolbox-" + str(self._generation) + "-link")
                    if gen_link.is_symlink():
                        gen_link.unlink()
                    gen_link.symlink_to(target)
                    profile.symlink_to(gen_link.name)
                else:
                    profile.symlink_to(target)
        elif user_argv and user_argv[0] == "npm":
            if "npm" in self.fail_on:
                code = 1
            else:
                directory = Path(options["cwd"])
                modules = directory / "node_modules"
                modules.mkdir(exist_ok=True)
                (modules / "runtime.js").write_text("installed")
        elif user_argv == ["systemctl", "--user", "enable", "rex.service"]:
            if "rex-enable" in self.fail_on:
                code = 1
            else:
                self.rex_boot_enabled = True
        elif user_argv == ["systemctl", "--user", "disable", "rex.service"]:
            if "rex-disable" in self.fail_on:
                code = 1
            else:
                self.rex_boot_enabled = False
        elif user_argv == ["systemctl", "--user", "daemon-reload"]:
            if "daemon-reload" in self.fail_on:
                code = 1
        elif args and args[0] == "usermod" and "--shell" in args:
            if "usermod" in self.fail_on:
                code = 1
            else:
                self.user_shell = args[args.index("--shell") + 1]
        elif args and args[0] == "curl":
            stdout = "#!/bin/sh\nexit 0\n"

        return subprocess.CompletedProcess(args, code, stdout=stdout, stderr="suppressed-private-error")


class GuestApplyTestCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.workspace = self.root / "workspace"
        self.system = self.root / "system"
        self.store_root = self.root / "store"
        for directory in [self.home, self.workspace, self.system / "etc", self.system / "usr/local/bin", self.store_root]:
            directory.mkdir(parents=True)
        self.account = make_account(self.home)
        self.store = make_toolbox_store(self.store_root)
        self.actual_run = subprocess.run

    def _run_apply(self, payload, *, runner=None):
        runner = runner or FakeGuestRunner(store=self.store, home=self.home)
        with patch("guest_runtime.subprocess.run", side_effect=runner), capture_guest_stages() as stages:
            result = apply(
                self.account, payload, workspace=self.workspace, system_root=self.system,
                toolbox_factory=partial(Toolbox, store_root=self.store_root),
            )
        return result, runner, stages
