import shlex

from common import DinoError, GIB, PROJECT
from guest_scripts import readiness_probe
from runtime_assets import DOCKER_IMAGE, GPU_IMAGE


def user_probe(user, script):
    return "user = " + repr(user) + "\nscript = " + repr("set -eu\n" + script) + '''
import pwd, subprocess, sys
account = pwd.getpwnam(user)
runtime = "/run/user/" + str(account.pw_uid)
result = subprocess.run(
    ["/usr/sbin/runuser", "--user", user, "--preserve-environment", "--", "bash", "-c", script],
    cwd=account.pw_dir, env={"HOME": account.pw_dir, "USER": user, "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8",
                           "XDG_RUNTIME_DIR": runtime, "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + runtime + "/bus"},
    capture_output=True, check=False,
)
sys.exit(result.returncode)
'''


def require_confinement(incus, config):
    state = incus.api("/1.0/instances/" + config["instance"] + "/state")
    pid = state.get("pid")
    if type(pid) is not int or pid <= 0:
        raise DinoError("AppArmor verification requires a running workspace process")
    label = incus.runner.run(["cat", "/proc/" + str(pid) + "/attr/current"]).stdout.strip()
    prefix = "incus-" + PROJECT + "_" + config["instance"] + "_</var/lib/incus>"
    if not (label.startswith(prefix + "//&:") or label == prefix + " (enforce)") or not label.endswith(" (enforce)"):
        raise DinoError("Workspace AppArmor process label is not enforced")
    mapping = incus.runner.run(["cat", "/proc/" + str(pid) + "/uid_map"]).stdout.split()
    if len(mapping) != 3 or mapping[0] != "0" or not mapping[1].isdigit() or int(mapping[1]) == 0:
        raise DinoError("Workspace is not mapped to an unprivileged host UID")


def docker_probe(user, image):
    script = '''systemctl is-active --quiet docker
systemctl is-active --quiet ssh
info=$(docker info --format '{{json .}}')
python3 -c 'import json,sys; d=json.loads(sys.argv[1]); assert d["Driver"] == "overlayfs"; assert d["DockerRootDir"] == "/var/lib/docker"; assert d["DefaultRuntime"] == "runc"; assert any("apparmor" in s for s in d["SecurityOptions"])' "$info"
docker image inspect ''' + shlex.quote(image) + ''' >/dev/null
docker run --rm --pull=never --read-only --network bridge ''' + shlex.quote(image) + ''' timeout 20 bash -ec 'getent hosts archive.ubuntu.com >/dev/null; exec 3<>/dev/tcp/archive.ubuntu.com/443; grep "docker-default.*(enforce)" /proc/self/attr/current >/dev/null'
'''
    return user_probe(user, script)


def limits_probe(config):
    script = '''from pathlib import Path
memory = int(Path('/sys/fs/cgroup/memory.max').read_text())
cpus = Path('/sys/fs/cgroup/cpuset.cpus.effective').read_text().strip().split(',')
count = 0
for group in cpus:
    bounds = [int(value) for value in group.split('-')]
    count += bounds[-1] - bounds[0] + 1
'''
    script += "assert memory == " + str(config["limits"]["memoryGiB"] * GIB) + "\n"
    script += "assert count == " + str(config["limits"]["cpus"]) + "\n"
    return user_probe(config["user"], "python3 -c " + shlex.quote(script))


def runtime_checks(incus, config):
    name, user = config["instance"], config["user"]
    image = GPU_IMAGE if config["gpu"] == "wsl-nvidia" else DOCKER_IMAGE
    checks = [("confinement", lambda: require_confinement(incus, config), "unprivileged workspace process has enforced AppArmor"),
              ("resource-limits", lambda: incus.guest(name, limits_probe(config)), "effective cgroup CPU and memory limits match"),
              ("tools-and-rex", lambda: incus.guest(name, readiness_probe(user)), "tools, process signaling, and Rex respond"),
              ("docker", lambda: incus.guest(name, docker_probe(user, image)), "Docker API, overlayfs, confinement, SSH, and container networking work")]
    if config["gpu"] == "wsl-nvidia":
        checks.extend([
            ("gpu-direct", lambda: incus.guest(name, user_probe(user, "gpu_output=$(nvidia-smi -L)\ngrep -q '^GPU ' <<< \"$gpu_output\"")), "direct GPU detection only"),
            ("gpu-docker", lambda: incus.guest(name, user_probe(user, "docker image inspect " + GPU_IMAGE + " >/dev/null\ngpu_output=$(docker run --rm --pull=never --runtime=nvidia --gpus all " + GPU_IMAGE + " nvidia-smi -L)\ngrep -q '^GPU ' <<< \"$gpu_output\"")), "Docker GPU detection only; no CUDA computation certified"),
        ])
    results = []
    for label, check, detail in checks:
        try:
            check()
            results.append({"name": label, "ok": True, "detail": detail})
        except (DinoError, OSError):
            failures = {
                "confinement": "Workspace AppArmor enforcement or unprivileged UID mapping failed",
                "resource-limits": "Effective workspace cgroup CPU or memory limits do not match configuration",
                "tools-and-rex": "Guest tools, process signaling, or Rex unavailable",
                "docker": "Docker service, API, overlayfs, diagnostic image, confinement, or networking failed",
                "gpu-direct": "Direct NVIDIA GPU detection failed as the workspace user",
                "gpu-docker": "Docker NVIDIA GPU detection failed; check the installed diagnostic image and runtime",
            }
            results.append({"name": label, "ok": False, "detail": failures[label]})
    if config["gpu"] == "none":
        results.append({"name": "gpu", "ok": True, "detail": "not applicable: target has no GPU capability"})
    return results


def require_readiness(incus, config):
    for check in runtime_checks(incus, config):
        if not check["ok"]:
            raise DinoError(check["detail"])
