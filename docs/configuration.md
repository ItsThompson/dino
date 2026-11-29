# Configuration

Dino reads a separate configuration repository, normally `~/.dino`. Keep your personal recipe there rather than modifying the CLI for each workspace.

Use a different checkout with the global option:

```sh
dino --config "$HOME/workspace-config" status
```

This selects a configuration, not an additional workspace. Dino manages one workspace per VPS through its dedicated Incus project.

## Configuration responsibilities

| Location in your configuration repository | Purpose |
| --- | --- |
| `dino.json` | Administrative SSH destination, workspace identity, resource limits, Pi repository, and credential references |
| `workspace/flake.nix` | Nix definition of the installed toolbox |
| `workspace/flake.lock` | Locked Nix inputs used by rebuild |
| `workspace/rex.nix` | Starter derivation with pinned Rex downloads and checksums |
| `.state/` | Generated connection information and local lockfile backups; excluded from Git by the initializer |

These locations have different roles. Editing the CLI's starter templates does not update an existing configuration repository.

Canonical validation lives in [`src/config/schemas.ts`](../src/config/schemas.ts) and [`remote/validation.py`](../remote/validation.py). Unknown fields are rejected.

## Operational settings

Edit `dino.json` to set these inputs:

- `host`: an existing SSH destination for VPS administration, such as `dino`.
- `instance`: the managed container name. The starter value is `workspace`.
- `user`: the non-root workspace account. The starter value is `dev`; it receives passwordless sudo inside the container.
- `image`: currently restricted to `images:ubuntu/24.04`.
- `ssh.alias`: the generated workspace alias, initially `dino-workspace`. It must differ from `host`.
- `ssh.publicKey`: the existing Ed25519 public key to authorize in the workspace.
- `ssh.identityFile`: the existing local identity path used by SSH. Dino does not upload the private key.
- `pi.repository`: an HTTPS URL on `github.com` for your Pi configuration repository.
- `pi.branch`: the branch to clone, initially `main`.

Use absolute paths or `~/` for local file references. Relative paths resolve from the CLI's working directory, not the configuration repository.

The Pi repository must contain its configuration under `agent/`, because Dino clones the repository into the workspace's `~/.pi` directory. The clone remains writable.

## Resource limits

Set limits before the first bootstrap:

| Setting | Starter value | Meaning |
| --- | --- | --- |
| `limits.cpus` | `4` | Workspace CPU allocation |
| `limits.memoryGiB` | `6` | Workspace memory limit |
| `limits.diskGiB` | `50` | Nominal root filesystem quota |
| `limits.poolGiB` | `60` | Size of the dedicated Btrfs loop pool |

The pool must exceed the root quota by at least 10 GiB. Dino also checks:

- Host CPU count is at least `limits.cpus`.
- Host RAM exceeds the workspace limit by at least 512 MiB.
- The host root filesystem has at least 2 GiB free.
- Before pool creation, the filesystem that holds Incus storage has at least `limits.poolGiB + 2` GiB free.

**Existing resources are not automatically resized or migrated.** Dino refuses configuration drift instead of silently changing a pool, profile, or project. Restore the matching configuration or plan an explicit migration before changing these settings.

Btrfs subvolumes can bypass the nominal root quota. The loop pool provides the outer size bound, but its sparse file does not reserve all physical space in advance. Keep host storage under observation. See the [Incus quota notes](https://linuxcontainers.org/incus/docs/main/reference/storage_btrfs/#quotas).

## Customize the toolbox

Edit the `tools` list in `workspace/flake.nix`. For example, add the Nixpkgs attribute `sqlite` to include the `sqlite3` command.

Keep the required executables available: `git`, `gh`, `node`, `python3`, `uv`, `pi`, and `rex`. Provisioning checks them before reporting success.

The flake must expose a default package for the target Linux system. The starter flake already does this. See the [starter template](../templates/workspace/flake.nix) for the canonical definition rather than copying it into another format.

Dino transfers only `.nix` files and files named `flake.lock` beneath `workspace/`. It rejects symlinks and excludes `.git` and `.state` directories. Other assets, including shell scripts and plain configuration files, are not transferred by this mechanism.

**Do not put credential values in Nix sources or build outputs.** Supply them through the credential mappings below.

Tool changes take effect on the next rebuild. They do not modify the current workspace in place.

## Credential sources

Dino references existing local credentials instead of maintaining another local secret store. Rebuild reads the selected sources and copies the required values into the disposable workspace over SSH.

Both environment variables and credential files use the same source types:

| Source | Fields | Behavior |
| --- | --- | --- |
| `github` | `hostname` | Retrieves a token through your authenticated GitHub CLI |
| `env` | `name` | Reads an exported variable from the local process environment |
| `file` | `path` | Reads an existing local file |

File sources use the entire file contents. Dino does not parse dotenv files or select individual JSON fields.

Missing or empty required sources fail before deletion. File destinations are relative to the workspace user's home directory. Credential files use mode `0600`.

Source references are suitable for your configuration repository. Actual values, private SSH keys, and credential files should stay outside Git.

### GitHub authentication

The initializer adds a `GH_TOKEN` destination backed by your `gh` login on `github.com`. It retrieves the current token at rebuild time; it does not save another token on your Mac.

Rebuild requires `GH_TOKEN` or `GITHUB_TOKEN` in the supplied workspace environment. Dino checks that this token can read the configured Pi repository branch before deleting anything.

If you prefer an already-exported token, replace the GitHub source with an environment source. This fragment illustrates the entry inside `credentials.environment`:

```json
{
  "GH_TOKEN": { "type": "env", "name": "MY_EXISTING_GITHUB_TOKEN" }
}
```

Export `MY_EXISTING_GITHUB_TOKEN` through your existing authentication workflow before running Dino. Source names may differ from destination names.

### Pi authentication

**Cloning Pi configuration does not copy your local Pi login.** The initializer does not assume that you have a Pi authentication file.

To reuse an existing login, add an entry to `credentials.files`:

```json
{
  "source": { "type": "file", "path": "~/.pi/agent/auth.json" },
  "destination": ".pi/agent/auth.json"
}
```

Dino writes this file after cloning the Pi repository. It does not synchronize later changes or refreshed credentials back to your Mac.

If your provider uses an exported API key, add an environment mapping instead. For example, this entry belongs inside `credentials.environment`:

```json
{
  "ANTHROPIC_API_KEY": { "type": "env", "name": "ANTHROPIC_API_KEY" }
}
```

Dino does not interpret Pi policies or provider-specific authentication formats. Your Pi configuration controls agent behavior.

### Credential restrictions

Environment destinations must use uppercase names. Dino rejects variables that override shell startup, executable paths, SSH agents, or Git/Nix/Python runtime configuration.

File destinations cannot escape the user's home directory or replace protected locations such as `.ssh`, shell startup files, or Dino's service configuration. The validators linked above define the complete restrictions.

The workspace user has sudo. File permissions protect credentials from ordinary accounts, not from sudo-capable programs in that workspace.

## Version and update behavior

- **Nix packages:** `workspace/flake.lock` pins the input revisions. Rebuild does not update the lockfile.
- **Rex:** the starter `workspace/rex.nix` pins its binary URLs and checksums separately. Updating the flake lock does not change those pins.
- **Pi configuration:** each rebuild clones the current head of `pi.branch`. The result reports the commit used.
- **Ubuntu:** the image alias and packages installed through apt can change independently of the Nix lock.

Use `dino update` to refresh Nix inputs through an existing ready workspace. Review the resulting local lockfile before rebuilding. See [the update procedure](operations.md#update-packages).

Commit your recipe and lockfile in the configuration repository when you want to save them. Rebuild reads local working files, so committing or pushing is not a prerequisite.
