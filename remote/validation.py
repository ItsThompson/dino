import re

from resolved_config import exact_fields, validate_config

from upload_validation import (
    MAX_TOTAL_BYTES, SECRET_PATHS, decode_content, overlaps,
    require, validate_files,
)

OPERATIONS = {"bootstrap", "preflight", "rebuild", "reload", "status", "rebuild-status", "repos", "doctor", "update"}
RESERVED_ENV = {
    "HOME", "PATH", "SHELL", "USER", "LOGNAME", "ENV", "BASH_ENV", "IFS",
    "CDPATH", "SHELLOPTS", "BASHOPTS", "NODE_OPTIONS", "NIX_CONFIG",
    "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "SSH_AUTH_SOCK", "SSH_AGENT_PID",
    "GLOBIGNORE", "PROMPT_COMMAND", "ZDOTDIR", "NODE_PATH",
}


def validate_reload_selection(request, ordinary_paths, nix_paths):
    selection = request["selection"]
    exact_fields(selection, {"files", "toolbox"}, "reload selection")
    files = selection["files"]
    toolbox = selection["toolbox"]
    require(type(toolbox) is bool and isinstance(files, list), "Invalid reload selection")
    require(toolbox or files, "Reload selection is empty")
    require(len(files) == len(ordinary_paths) and all(isinstance(path, str) for path in files)
            and set(files) == ordinary_paths, "Selected files must match uploaded destinations exactly")
    require("nixFiles" in request, "Selective reload requires an explicit nixFiles list")
    require(toolbox or not nix_paths, "Nix uploads require a selected toolbox")
    require(request["credentials"] == {"files": [], "environment": {}} and "authorizedKey" not in request,
            "Selective reload does not accept credentials or SSH keys")
    declared_secrets = [item["destination"] for item in request["config"]["credentials"]["files"]]
    require(not any(overlaps(path, secret) for path in ordinary_paths for secret in declared_secrets),
            "Selected file overlaps a credential destination")


def validate(request, *, guest=False):
    require(isinstance(request, dict), "Invalid request")
    allowed = {"operation", "config", "authorizedKey", "nixFiles", "configFiles", "force", "credentials", "selection"}
    if guest:
        allowed.update({"profileScript", "installerUrl", "installScript", "readinessScript"})
    require(not set(request) - allowed, "Unknown request fields")
    operation = request.get("operation")
    require(isinstance(operation, str) and operation in OPERATIONS, "Unknown operation")
    require("selection" not in request or operation == "reload", "Only reload accepts a selection")
    if operation == "rebuild-status":
        require(set(request) == {"operation", "config"}, "Rebuild status accepts only config")
    config = request.get("config")
    validate_config(config)
    require(type(request.get("force", False)) is bool, "Invalid force flag")
    if operation in {"rebuild", "reload"}:
        require(isinstance(request.get("configFiles"), list), "Explicit configFiles list required")
        require(isinstance(request.get("credentials"), dict), "Explicit credentials object required")
    files = request.get("nixFiles", [])
    seen = validate_files(files)
    credentials = request.get("credentials", {})
    require(isinstance(credentials, dict), "Invalid credentials")
    require(not set(credentials) - {"environment", "files"}, "Unknown credential payload fields")
    secret_paths = validate_files(credentials.get("files", []), credentials=True)
    ordinary_paths = validate_files(request.get("configFiles", []), ordinary=True)
    require(not any(overlaps(path, secret) for path in ordinary_paths for secret in secret_paths | SECRET_PATHS), "Ordinary and credential paths overlap")
    uploads = files + request.get("configFiles", []) + credentials.get("files", [])
    require(sum(len(decode_content(item["content"])) for item in uploads) <= MAX_TOTAL_BYTES, "Uploaded files exceed aggregate size limit")
    environment = credentials.get("environment", {})
    require(isinstance(environment, dict), "Invalid environment")
    for key, value in environment.items():
        require(isinstance(key, str) and bool(re.fullmatch(r"[A-Z][A-Z0-9_]*", key)), "Invalid environment key")
        require(key not in RESERVED_ENV and not key.startswith(("LD_", "DYLD_", "PYTHON", "GIT_", "NIX_", "BASH_FUNC_")), "Reserved environment key")
        require(isinstance(value, str) and "\x00" not in value, "Invalid environment value")
    requires_toolbox = operation in {"rebuild", "reload", "update"}
    if "selection" in request:
        validate_reload_selection(request, ordinary_paths, seen)
        requires_toolbox = request["selection"]["toolbox"]
    if requires_toolbox:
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
