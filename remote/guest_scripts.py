NIX_INSTALL_URL = "https://releases.nixos.org/nix/nix-2.34.9/install"
REQUIRED_TOOLS = ("git", "gh", "node", "python3", "uv", "pi", "rex", "zsh")
SYSTEM_PATH = "/usr/local/bin:/usr/bin:/bin"
PROFILE_SOURCE_LINE = '. "$HOME/.config/dino/profile"\n'
PROFILE_LOADER = 'if [ -f "$HOME/.config/dino/profile" ]; then\n  . "$HOME/.config/dino/profile"\nfi\n'

PROFILE = '''
if [ -f "$HOME/.nix-profile/etc/profile.d/nix.sh" ]; then
  . "$HOME/.nix-profile/etc/profile.d/nix.sh"
fi
if [ -f "$HOME/.config/dino/environment" ]; then
  . "$HOME/.config/dino/environment"
fi
export PATH="$HOME/.local/state/dino/toolbox/bin:$HOME/.local/bin:$HOME/.nix-profile/bin:$PATH"
'''


def user_path(home):
    return (
        home + "/.local/state/dino/toolbox/bin:"
        + home + "/.local/bin:"
        + home + "/.nix-profile/bin:"
        + SYSTEM_PATH
    )


def install_script():
    return '''set -eu
. "$HOME/.profile"
export NIX_INSTALLER_NO_MODIFY_PROFILE=1
sh "$HOME/.config/dino/nix-install" --no-daemon --yes
. "$HOME/.nix-profile/etc/profile.d/nix.sh"
'''


def readiness_probe(user):
    return "user = " + repr(user) + "\nscript = " + repr(READINESS) + '''
import pwd, subprocess, sys
account = pwd.getpwnam(user)
runtime = "/run/user/" + str(account.pw_uid)
environment = {
    "HOME": account.pw_dir, "USER": user, "PATH": "/usr/bin:/bin",
    "XDG_RUNTIME_DIR": runtime, "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + runtime + "/bus",
}
result = subprocess.run(
    ["/usr/sbin/runuser", "--user", user, "--preserve-environment", "--", "bash", "-c", script],
    env=environment, cwd=account.pw_dir, capture_output=True, check=False,
)
sys.exit(result.returncode)
'''


READINESS = (
    "set -eu\n"
    + PROFILE_SOURCE_LINE
    + "for binary in " + " ".join(REQUIRED_TOOLS) + "; do\n"
    '  command -v "$binary" >/dev/null\n'
    "done\n"
    "python3 -c 'import os; os.kill(os.getpid(), 0)'\n"
    "rex ls --json >/dev/null\n"
    "rex server status\n"
)
