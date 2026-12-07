# Configuration

Dino reads a separate configuration repository, normally `~/.dino`. Keep your personal recipe there rather than modifying the CLI for each workspace.

Use a different checkout with the global option:

```sh
dino --config "$HOME/workspace-config" --target vps status
```

`--config` selects the shared recipe. `--target` selects one entry in its target registry. Dino manages one workspace per host through its dedicated Incus project. Interactive commands offer a target picker; unattended commands require `--target`, even with `--yes`.

## Configuration responsibilities

| Location in your configuration repository | Purpose |
| --- | --- |
| `dino.json` | Shared configuration sources and credentials, plus named targets with deployment settings |
| `workspace/flake.nix` | Nix definition of the installed toolbox |
| `workspace/flake.lock` | Locked Nix inputs used by rebuild and reload |
| `workspace/rex.nix` | Starter derivation with pinned Rex downloads and checksums |
| `.state/` | Generated connection information and local lockfile backups; excluded from Git by the initializer |

These locations have different roles. Editing the CLI's starter templates does not update an existing configuration repository.

For an existing recipe, replace `pi.repository` and `pi.branch` with `pi.source`. Set it to your local Pi agent directory, normally `~/.pi/agent`. Dino rejects the removed repository fields rather than choosing between two sources.

Canonical recipe validation lives in [`src/config/recipe-schema.ts`](../src/config/recipe-schema.ts). Shared field rules live in [`src/config/schemas.ts`](../src/config/schemas.ts); the remote boundary uses [`remote/resolved_config.py`](../remote/resolved_config.py). Unknown fields are rejected.

## Migrate an existing recipe

Run `dino migrate` once for a version 1 recipe. Migration preserves shared values, the VPS identity, SSH host keys, and connection metadata. It makes no remote requests and does not rebuild or upgrade either host. Repeating a completed migration does nothing.

Migration creates a `vps` target from the existing deployment and a `gaming-pc` target with starter settings. Review the new target before use. Both targets default to native Rex Tailscale disabled.

Migration saves recovery data under `.state/`. Keep it until the version 2 recipe and migrated SSH configuration are verified. After a successful migration, the migration backup and completion marker can be removed together. Keep the active target connection files and SSH includes.

## Operational settings

Version 2 recipes declare `version: 2` and a nonempty `targets` object. Keep these shared fields at the recipe root:

- `user`: the non-root workspace account. The starter value is `dev`; it receives passwordless sudo inside the container.
- `image`: currently restricted to `images:ubuntu/24.04`.
- `ssh.publicKey`: the existing Ed25519 public key to authorize in the workspace.
- `ssh.identityFile`: the existing local identity path used by SSH. Dino does not upload the private key.
- `pi.source`: the local directory whose contents Dino deploys beneath the workspace's `~/.pi/agent`.
- `pi.exclude`: additional relative paths or patterns to omit, such as `extensions/pi-fleet`.
- `files`: explicit mappings from local files or directories to destinations beneath the workspace user's home directory.
- `credentials`: shared environment and file mappings from existing local credential sources.

Each entry in `targets` declares:

- `host`: an existing administrative SSH destination, such as `dino` or `gaming-pc-admin`.
- `instance`: the managed container name, initially `workspace`.
- `sshAlias`: the generated workspace alias, initially `dino-workspace`. It must be unique across targets and distinct from every administrative hostname.
- `limits`: that target's CPU, memory, root quota, and pool size.
- `gpu`: `none` or `wsl-nvidia`.
- `rex`: optionally `{ "tailscale": true }` for native mobile access. Omission defaults to disabled. Enabled targets require a lowercase DNS-safe `sshAlias` of at most 63 characters.

Targets cannot override shared sources or credentials. Use distinct administrative destinations and workspace aliases for separate hosts. The selected target is resolved before any transport request; changing a target identity invalidates its cached connection.

To add another host, add an entry under `targets` rather than rerunning `init`. For example, this object can be the value of `targets["gaming-pc"]`:

```json
{
  "host": "gaming-pc-admin",
  "instance": "gaming-pc-workspace",
  "sshAlias": "gaming-pc-workspace",
  "gpu": "wsl-nvidia",
  "limits": { "cpus": 16, "memoryGiB": 22, "diskGiB": 300, "poolGiB": 350 }
}
```

Adjust the limits to the host before bootstrap. Native Rex access remains disabled unless you explicitly add `rex: { "tailscale": true }`.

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

Set `targets.<name>.limits` before the first bootstrap. The values below apply to that target:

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

## WSL2 and GPU requirements

Use an Ubuntu 24.04 amd64 WSL2 distribution with systemd enabled and Linux filesystem backing for Incus. Keep Incus storage off Windows-mounted filesystems. Allocate enough WSL memory and CPU for the target's limits and host overhead.

The kernel must enable AppArmor and load enforcing profiles. Dino refuses disabled enforcement; it does not change Windows boot settings or weaken confinement. Explicit host preparation installs persistent securityfs and AppArmor dependencies before Incus startup. Doctor checks those dependencies without repairing them.

For `gpu: "wsl-nvidia"`, install a compatible Windows NVIDIA driver that exposes `/dev/dxg` and WSL driver libraries. Dino exposes only that device and the required read-only library directories. Ambiguous or changed driver paths require manual review. Targets with `gpu: "none"` receive no GPU devices or NVIDIA toolkit.

Dino checks both Linux free space and the Windows volume that backs the WSL disk. A sparse Btrfs pool does not reserve that Windows capacity.

See [Docker and GPU checks](operations.md#docker-and-gpu-checks) and [native Rex access](operations.md#native-rex-access-from-mobile).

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

Use `dino --target vps update` to refresh the shared Nix inputs through that target's existing ready workspace. Review the resulting local lockfile before reloading. Other running targets stay unchanged until you explicitly reload or rebuild them. See [the update procedure](operations.md#update-packages).

Commit your recipe and lockfile in the configuration repository when you want to save them. Rebuild and reload read local working files, so committing or pushing is not a prerequisite.
