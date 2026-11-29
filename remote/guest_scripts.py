import shlex

NIX_INSTALL_URL = "https://releases.nixos.org/nix/nix-2.34.9/install"
PROFILE = '''
if [ -f "$HOME/.nix-profile/etc/profile.d/nix.sh" ]; then
  . "$HOME/.nix-profile/etc/profile.d/nix.sh"
fi
if [ -f "$HOME/.config/dino/environment" ]; then
  . "$HOME/.config/dino/environment"
fi
export PATH="$HOME/.local/bin:$HOME/.nix-profile/bin:$PATH"
'''


def install_script(repository, branch):
    return '''set -eu
. "$HOME/.profile"
export NIX_INSTALLER_NO_MODIFY_PROFILE=1
sh "$HOME/.config/dino/nix-install" --no-daemon --yes
. "$HOME/.nix-profile/etc/profile.d/nix.sh"
nix --extra-experimental-features 'nix-command flakes' profile install --no-update-lock-file --no-write-lock-file path:/opt/dino/workspace#default
mkdir -p "$HOME/.local/bin"
for binary in git gh node python3 uv pi rex; do
  test -x "$HOME/.nix-profile/bin/$binary"
  ln -sfn "$HOME/.nix-profile/bin/$binary" "$HOME/.local/bin/$binary"
done
git config --global credential.https://github.com.helper '!gh auth git-credential'
git clone --single-branch --branch ''' + shlex.quote(branch) + " " + shlex.quote(repository) + ''' "$HOME/.pi"
rex terminfo setup
rex server install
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


READINESS = '''set -eu
. "$HOME/.profile"
for binary in git gh node python3 uv pi rex; do
  command -v "$binary" >/dev/null
done
python3 -c 'import os; os.kill(os.getpid(), 0)'
rex ls --json >/dev/null
rex server status
'''
