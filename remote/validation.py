import base64
import binascii
import re
from pathlib import PurePosixPath

from common import DinoError

OPERATIONS = {"bootstrap", "preflight", "rebuild", "status", "repos", "doctor", "update"}
RESERVED_ENV = {
    "HOME", "PATH", "SHELL", "USER", "LOGNAME", "ENV", "BASH_ENV", "IFS",
    "CDPATH", "SHELLOPTS", "BASHOPTS", "NODE_OPTIONS", "NIX_CONFIG",
    "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "SSH_AUTH_SOCK", "SSH_AGENT_PID",
    "GLOBIGNORE", "PROMPT_COMMAND", "ZDOTDIR", "NODE_PATH",
}
RESERVED_FILES = {".profile", ".bashrc", ".bash_profile", ".bash_login", ".pam_environment"}


def require(condition, message):
    if not condition:
        raise DinoError(message)


def relative_path(value):
    require(isinstance(value, str) and bool(value), "Invalid relative path")
    require(not any(ord(char) < 32 or ord(char) == 127 for char in value), "Invalid path characters")
    parts = value.split("/")
    require(not PurePosixPath(value).is_absolute(), "Absolute path rejected")
    require(all(part not in ("", ".", "..") for part in parts), "Path traversal rejected")
    require("\\" not in value, "Invalid path separator")
    return value


def decode_content(value):
    require(isinstance(value, str) and len(value) <= 16 * 1024 * 1024, "Invalid file content")
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise DinoError("Invalid base64 content") from None


def validate_files(files, *, credentials=False):
    require(isinstance(files, list) and len(files) <= 64, "Invalid file list")
    seen = set()
    key = "destination" if credentials else "path"
    for item in files:
        require(isinstance(item, dict), "Invalid uploaded file")
        path = relative_path(item.get(key))
        require(path not in seen, "Duplicate uploaded path")
        seen.add(path)
        decode_content(item.get("content"))
        if not credentials:
            require(PurePosixPath(path).name == "flake.lock" or path.endswith(".nix"), "Unexpected workspace file")
            require(not any(part in {".git", ".state"} for part in path.split("/")), "Reserved workspace path rejected")
            continue
        parts = path.split("/")
        require(path not in RESERVED_FILES, "Reserved credential destination")
        require(parts[0] not in {".ssh", ".nix-profile", ".local"}, "Reserved credential destination")
        require(".git" not in parts, "Git metadata destination rejected")
        require(path not in {".config/dino", ".config/systemd"} and not path.startswith((".config/dino/", ".config/systemd/")), "Reserved credential destination")
    return seen


def validate(request):
    require(isinstance(request, dict), "Invalid request")
    operation = request.get("operation")
    require(isinstance(operation, str) and operation in OPERATIONS, "Unknown operation")
    config = request.get("config")
    require(isinstance(config, dict) and type(config.get("version")) is int and config["version"] == 1, "Invalid config version")
    name = config.get("instance")
    require(isinstance(name, str) and bool(re.fullmatch(r"[a-z][a-z0-9-]{0,61}[a-z0-9]|[a-z]", name)), "Invalid instance name")
    require(name not in {"default", "dino"}, "Reserved instance name")
    user = config.get("user")
    require(isinstance(user, str) and bool(re.fullmatch(r"[a-z_][a-z0-9_-]{0,30}", user)), "Invalid workspace user")
    require(user not in {"root", "ubuntu", "nobody", "daemon", "incus", "www-data"}, "Reserved workspace user")
    require(config.get("image") == "images:ubuntu/24.04", "Unexpected image")
    limits = config.get("limits")
    require(isinstance(limits, dict), "Invalid limits")
    for key in ("cpus", "memoryGiB", "diskGiB", "poolGiB"):
        require(type(limits.get(key)) is int and 0 < limits[key] <= 4096, "Invalid resource limit")
    require(limits["poolGiB"] >= limits["diskGiB"] + 10, "Pool requires 10 GiB of headroom")
    pi = config.get("pi", {})
    require(isinstance(pi, dict), "Invalid Pi configuration")
    repository = pi.get("repository")
    require(isinstance(repository, str) and bool(re.fullmatch(
        r"https://github\.com/[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*(?:\.git)?", repository
    )), "Pi repository must be an HTTPS GitHub URL")
    branch = pi.get("branch")
    require(isinstance(branch, str) and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,100}", branch)), "Invalid Pi branch")
    require(".." not in branch and all(part and not part.startswith(".") and not part.endswith((".", ".lock")) for part in branch.split("/")), "Invalid Pi branch")
    files = request.get("nixFiles", [])
    seen = validate_files(files)
    credentials = request.get("credentials", {})
    require(isinstance(credentials, dict), "Invalid credentials")
    validate_files(credentials.get("files", []), credentials=True)
    environment = credentials.get("environment", {})
    require(isinstance(environment, dict), "Invalid environment")
    for key, value in environment.items():
        require(isinstance(key, str) and bool(re.fullmatch(r"[A-Z][A-Z0-9_]*", key)), "Invalid environment key")
        require(key not in RESERVED_ENV and not key.startswith(("LD_", "DYLD_", "PYTHON", "GIT_", "NIX_", "BASH_FUNC_")), "Reserved environment key")
        require(isinstance(value, str) and "\x00" not in value, "Invalid environment value")
    if operation in {"rebuild", "update"}:
        require({"flake.nix", "flake.lock"}.issubset(seen), "Pinned workspace files required")
    if operation == "update":
        require("credentials" not in request and "authorizedKey" not in request, "Package update does not accept credentials or SSH keys")
    if operation == "rebuild":
        key = request.get("authorizedKey", "")
        require(isinstance(key, str) and "\n" not in key and "\r" not in key, "Invalid authorized key")
        require(bool(re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]+={0,2}(?: [^\x00-\x1f]*)?", key)), "Ed25519 public key required")
        wire = decode_content(key.split()[1])
        require(len(wire) == 51 and wire[:19] == b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20", "Invalid Ed25519 key data")
    return request
