import base64
import binascii
from pathlib import PurePosixPath

from common import DinoError

MAX_FILES = 10000
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024
RESERVED_FILES = {".profile", ".bashrc", ".bash_profile", ".bash_login", ".pam_environment", ".zshenv"}
RESERVED_TREES = {".ssh", ".nix-profile", ".local", ".config/dino", ".config/systemd"}
SECRET_PATHS = {".pi/.env", ".pi/agent/auth.json", ".pi/agent/mcp-auth.json"}
RUNTIME_PATHS = {
    ".pi/agent/sessions", ".pi/agent/cache", ".pi/agent/logs", ".pi/agent/node_modules",
    ".pi/agent/pi-crash.log", ".pi/agent/.cache", ".pi/agent/trust.json", ".pi/agent/models-store.json",
    ".pi/reflections", ".pi/workflow-state",
}


def require(condition, message):
    if not condition:
        raise DinoError(message)


def relative_path(value):
    require(isinstance(value, str) and bool(value), "Invalid relative path")
    require(not any(ord(char) < 32 or ord(char) == 127 for char in value), "Invalid path characters")
    require(not PurePosixPath(value).is_absolute(), "Absolute path rejected")
    require(all(part not in ("", ".", "..") for part in value.split("/")), "Path traversal rejected")
    require("\\" not in value, "Invalid path separator")
    require(".git" not in value.split("/"), "Git metadata destination rejected")
    return value


def overlaps(first, second):
    return first == second or first.startswith(second + "/") or second.startswith(first + "/")


def home_destination(value, *, credentials=False):
    path = relative_path(value)
    require("node_modules" not in path.split("/"), "Reserved dependency runtime destination")
    require(not any(overlaps(path, reserved) for reserved in RESERVED_FILES | RESERVED_TREES | RUNTIME_PATHS), "Reserved home destination")
    if not credentials:
        require(not any(overlaps(path, secret) for secret in SECRET_PATHS), "Reserved credential destination")
    return path


def decode_content(value):
    require(isinstance(value, str) and len(value) <= ((MAX_FILE_BYTES + 2) // 3) * 4, "Invalid file content size")
    try:
        content = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise DinoError("Invalid base64 content") from None
    require(len(content) <= MAX_FILE_BYTES, "File content too large")
    return content


def validate_files(files, *, credentials=False, ordinary=False):
    require(isinstance(files, list) and len(files) <= MAX_FILES, "Invalid file list")
    seen = set()
    total = 0
    key = "destination" if credentials or ordinary else "path"
    for item in files:
        require(isinstance(item, dict), "Invalid uploaded file")
        expected = {key, "content", "mode"} if ordinary else {key, "content"}
        require(set(item) == expected, "Unknown or missing uploaded file fields")
        path = relative_path(item.get(key))
        require(not any(overlaps(path, previous) for previous in seen), "Duplicate or overlapping uploaded path")
        seen.add(path)
        total += len(decode_content(item.get("content")))
        require(total <= MAX_TOTAL_BYTES, "Uploaded files exceed aggregate size limit")
        if credentials or ordinary:
            home_destination(path, credentials=credentials)
        else:
            require(PurePosixPath(path).name == "flake.lock" or path.endswith(".nix"), "Unexpected workspace file")
            require(".state" not in path.split("/"), "Reserved workspace path rejected")
        if ordinary:
            require(type(item.get("mode")) is int and item["mode"] in {0o644, 0o755}, "Invalid ordinary file mode")
    return seen


def local_source(source):
    require(isinstance(source, str) and bool(source) and "\x00" not in source, "Invalid local source")


def exclusions(value):
    require(isinstance(value, list) and all(isinstance(item, str) and "\x00" not in item for item in value), "Invalid exclusions")


def validate_mapping_metadata(config):
    pi = config.get("pi")
    require(isinstance(pi, dict), "Invalid Pi configuration")
    require("repository" not in pi and "branch" not in pi, "Pi configuration requires a local source")
    local_source(pi.get("source"))
    exclusions(pi.get("exclude", []))
    mappings = config.get("files", [])
    require(isinstance(mappings, list) and len(mappings) <= MAX_FILES, "Invalid file mappings")
    destinations = []
    for item in mappings:
        require(isinstance(item, dict), "Invalid file mapping")
        local_source(item.get("source"))
        path = home_destination(item.get("destination"))
        require(not overlaps(path, ".pi/agent"), "Pi destination is managed separately")
        require(not any(overlaps(path, prior) for prior in destinations), "Overlapping file mappings")
        destinations.append(path)
        exclusions(item.get("exclude", []))
