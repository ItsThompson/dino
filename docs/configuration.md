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
| `dino.json` | Administrative SSH destination, workspace identity, resource limits, local configuration sources, and credential references |
| `workspace/flake.nix` | Nix definition of the installed toolbox |
| `workspace/flake.lock` | Locked Nix inputs used by rebuild and reload |
| `workspace/rex.nix` | Starter derivation with pinned Rex downloads and checksums |
| `.state/` | Generated connection information and local lockfile backups; excluded from Git by the initializer |

These locations have different roles. Editing the CLI's starter templates does not update an existing configuration repository.

For an existing recipe, replace `pi.repository` and `pi.branch` with `pi.source`. Set it to your local Pi agent directory, normally `~/.pi/agent`. Dino rejects the removed repository fields rather than choosing between two sources.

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
- `pi.source`: the local directory whose contents Dino deploys beneath the workspace's `~/.pi/agent`.
- `pi.exclude`: additional relative paths or patterns to omit, such as `extensions/pi-fleet`.
- `files`: explicit mappings from local files or directories to destinations beneath the workspace user's home directory.

Configuration sources accept absolute paths, `~/`, and relative paths. Relative configuration sources resolve from the configuration directory, not the CLI's working directory.

Pi configuration comes from current local files. Dino does not check Git status, require a commit, fetch a branch, or clone a repository. It excludes credentials, sessions, caches, dependency directories, and runtime state from ordinary configuration uploads. Supply secrets through explicit credential mappings.

## Shared dotfiles

Use references to your existing files instead of maintaining Dino-specific copies. For example, a recipe stored beneath `~/.config` can map a shared Neovim directory:

```json
{
  "source": "../nvim",
  "destination": ".config/nvim"
}
```

Add mappings to the `files` array. Each mapping accepts a source, a home-relative destination, and optional `exclude` patterns. A directory mapping includes its selected files recursively. Missing sources, unsafe paths, symlinks, and overlapping destinations fail before deployment.

Dino uploads snapshots of these references during rebuild or reload. They are not live mounts. Changes on the server do not synchronize back to your Mac.

Keep shared configuration portable. Guard Mac-only commands and install required Linux tools through the toolbox. Dino supplies the workspace's Zsh startup environment; map your `.zshrc`, not Dino-owned startup files.

Neovim plugins, language servers, and parsers remain managed by your Neovim configuration. Their installation occurs on startup, not during reload. Mac binaries and caches are not copied. Tool availability depends on support for the guest's Linux architecture.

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

Keep the required executables available: `git`, `gh`, `node`, `python3`, `uv`, `pi`, `rex`, and `zsh`. Provisioning checks them before reporting success.

The flake must expose a default package for the target Linux system. The starter flake already does this. See the [starter template](../templates/workspace/flake.nix) for the canonical definition rather than copying it into another format.

Dino transfers only `.nix` files and files named `flake.lock` beneath `workspace/`. It rejects symlinks and excludes `.git` and `.state` directories. Other assets, including shell scripts and plain configuration files, are not transferred by this mechanism.

**Do not put credential values in Nix sources or build outputs.** Supply them through the credential mappings below.

Tool changes take effect on the next reload or rebuild. Reload applies the pinned toolbox in place without recreating the container. It does not automatically restart existing programs to use new executables.

## Credential sources

Dino references existing local credentials instead of maintaining another local secret store. Rebuild and reload read the selected sources and copy the required values into the workspace over SSH.

Both environment variables and credential files use the same source types:

| Source | Fields | Behavior |
| --- | --- | --- |
| `github` | `hostname` | Retrieves a token through your authenticated GitHub CLI |
| `env` | `name` | Reads an exported variable from the local process environment |
| `file` | `path` | Reads an existing local file |

File sources use the entire file contents. Dino does not parse dotenv files or select individual JSON fields.

Missing or empty required sources fail before deployment. File destinations are relative to the workspace user's home directory. Credential files use mode `0600`.

Source references are suitable for your configuration repository. Actual values, private SSH keys, and credential files should stay outside Git. Relative local file references resolve from the canonical configuration directory, including when `~/.dino` is a symlink.

### GitHub authentication

The initializer adds a `GH_TOKEN` destination backed by your `gh` login on `github.com`. It retrieves the current token at deployment time; it does not save another token on your Mac.

Pi configuration no longer requires GitHub access because its source is local. Your declared GitHub credential still supports Git operations inside the workspace.

If you prefer an already-exported token, replace the GitHub source with an environment source. This fragment illustrates the entry inside `credentials.environment`:

```json
{
  "GH_TOKEN": { "type": "env", "name": "MY_EXISTING_GITHUB_TOKEN" }
}
```

Export `MY_EXISTING_GITHUB_TOKEN` through your existing authentication workflow before running Dino. Source names may differ from destination names.

### Pi authentication

**Copying Pi configuration does not copy your local Pi login.** The initializer does not assume that you have a Pi authentication file.

To reuse an existing login, add an entry to `credentials.files`:

```json
{
  "source": { "type": "file", "path": "~/.pi/agent/auth.json" },
  "destination": ".pi/agent/auth.json"
}
```

Dino applies this file as a credential, separately from ordinary configuration. It does not synchronize later changes or refreshed credentials back to your Mac.

Add separate file mappings for `~/.pi/agent/mcp-auth.json` and `~/.pi/.env` if your setup requires them. Their workspace destinations are `.pi/agent/mcp-auth.json` and `.pi/.env`.

Local credentials are authoritative on every reload. Dino replaces server-side credential changes without the ordinary configuration conflict rule. It does not retain credential contents in ordinary backups. Removing a previously managed credential mapping also removes its deployed file or environment entry.

Existing processes retain their environment. Start a new process when an environment credential changes. Reload never restarts sessions or invokes Pi's `/reload`.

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

- **Nix packages:** `workspace/flake.lock` pins the input revisions. Neither rebuild nor reload updates the lockfile.
- **Rex:** the starter `workspace/rex.nix` pins its binary URLs and checksums separately. Updating the flake lock does not change those pins.
- **Pi configuration:** rebuild and reload deploy the current local source, including uncommitted and untracked configuration.
- **Ubuntu:** the image alias and packages installed through apt can change independently of the Nix lock.

Use `dino update` to refresh Nix inputs through an existing ready workspace. Review the resulting local lockfile before reloading. See [the update procedure](operations.md#update-packages).

Commit your recipe and lockfile in the configuration repository when you want to save them. Rebuild and reload read local working files, so committing or pushing is not a prerequisite.
