# Dino

Dino manages disposable Incus development workspaces on named Ubuntu hosts, including a VPS or a WSL2 gaming PC. One shared recipe supplies tools, Pi configuration, dotfiles, and credential references. Each target has its own host, workspace identity, resource limits, and optional NVIDIA GPU access.

Run the CLI on your Mac or Linux machine. Select a target explicitly with `--target <name>` or the interactive picker. There is no default target. Connect through Rex or SSH.

The host stays in place. Rebuilding replaces only the selected workspace, including its code, datasets, Docker images and volumes, databases, shell history, credentials, and running sessions. Dino restores declared tools, dotfiles, Pi configuration, and credentials from your local sources. Use `dino --target vps reload` to apply changes without replacing the workspace.

## How it works

```mermaid
flowchart LR
    config["~/.dino configuration"] --> cli["Local dino CLI"]
    credentials["Existing local credentials"] --> cli
    cli -->|Explicit target and administrative SSH| host["Ubuntu VPS or WSL2 host running Incus"]
    host --> workspace["Disposable Ubuntu workspace: Nix tools, Pi, Rex, Docker"]
    client["Rex on your computer"] -->|SSH through the selected host| workspace
```

Dino separates three responsibilities:

- **The CLI repository** contains the reusable commands and provisioning logic.
- **Your configuration repository**, normally `~/.dino`, defines the workspace and references credential sources.
- **The workspace** contains disposable development state. Push work to GitHub before rebuilding it.

## Requirements

On your local machine:

- Node.js 22.12 or newer and npm.
- The system OpenSSH client.
- [GitHub CLI](https://cli.github.com/), authenticated if your credential mappings use its token source.
- Local Pi configuration and any files referenced by your recipe.
- [Rex](https://www.superlogical.com/rex/docs/installation), including the `rex` command on your `PATH`.
- An existing Ed25519 SSH identity and its public key.

On each target host:

- Ubuntu 24.04 or 26.04 amd64 with systemd, Python 3, and working SSH access. When installation or upgrade is required, Dino uses the fingerprint-verified Zabbly Incus LTS repository for that Ubuntu release.
- Root access, or passwordless `sudo -n` for administration.
- Cgroup v2 CPU, memory, and pids controllers, plus Btrfs, unprivileged containers, and enforced AppArmor.
- Incus 6.0.7 or newer within LTS 6.0, or 6.19 or newer. Releases 6.1 through 6.18 require a manual forward upgrade.
- Enough resources for your [configured limits](docs/configuration.md#resource-limits).
- Outbound access to Ubuntu repositories, the Incus image server, GitHub, Nix downloads and caches, and Rex downloads.

You do not need Nix or Incus installed locally. Dino prepares Incus on the selected host and installs Nix and Docker inside the workspace. WSL2 has additional [host and GPU requirements](docs/configuration.md#wsl2-and-gpu-requirements).

## Install the CLI

From your checkout of this repository:

```sh
npm ci
npm link
dino --help
```

`npm ci` builds the CLI through the package's `prepare` script. `npm link` makes `dino` available in the active Node.js installation.

## Set up a workspace

### 1. Check existing access

The examples use `dino` as the administrative SSH alias. Reuse the alias that already works for your VPS.

Confirm the VPS host key through your normal SSH setup before using batch mode. Unlock your SSH identity in your local agent if required.

```sh
ssh -o BatchMode=yes dino true
gh auth status
rex version
```

If GitHub CLI is not authenticated, run:

```sh
gh auth login --hostname github.com --git-protocol https
```

The VPS account must be root or able to run `sudo -n` without a password. SSH must permit TCP forwarding for the workspace connection.

### 2. Initialize or migrate your configuration

**Skip initialization if you already have a populated `~/.dino` repository.** Initialization refuses to overwrite existing configuration. Convert a version 1 recipe with `dino migrate`; this changes only local configuration and connection state. See [migration](docs/configuration.md#migrate-an-existing-recipe).

Run the interactive initializer:

```sh
dino init
```

Or provide the inputs directly:

```sh
dino --target vps init \
  --host dino \
  --public-key "$HOME/.ssh/id_ed25519.pub" \
  --identity-file "$HOME/.ssh/id_ed25519" \
  --pi-source "$HOME/.pi/agent"
```

This creates a configuration directory with local source references. It does not initialize Git, create a GitHub repository, or push files.

Review `~/.dino/dino.json` and `~/.dino/workspace/flake.nix`. The initializer configures GitHub authentication through your existing `gh` login. Add references for other credentials, such as [Pi authentication](docs/configuration.md#pi-authentication), before rebuilding.

Manage the recipe in Git if you want a baseline for later diffs. Neither reload nor rebuild requires a commit.

### 3. Prepare the selected host

**Bootstrap changes host packages, networking, and storage.** Review the configuration first, especially resource limits.

```sh
dino --target vps bootstrap
```

Approve the prompt to install and configure Incus. Bootstrap does not create the development workspace or reinstall the VPS.

### 4. Build the workspace

**Rebuild permanently deletes the previous workspace. There is no automatic backup or rollback.** Save and push any work that you want to keep.

```sh
dino --target vps rebuild
```

Approve the prompt. Dino checks local configuration and credential sources, verifies managed Incus resources, and provisions a fresh workspace. It prints live stages and elapsed time. Repeating `rebuild` while that target is rebuilding reports the active run instead of starting another one. See [progress and repeated commands](docs/operations.md#progress-and-repeated-commands).

A successful result includes its SSH address. Dino also verifies that Rex answers through the new SSH connection.

### 5. Connect Rex

```sh
dino --target vps connect
```

Select `dino-workspace` in Rex. If the app does not share the CLI's saved hosts, use **Add Remote Host** with `ssh://dino-workspace`.

Run `dino` without arguments to open the action wizard. See [operations](docs/operations.md) for daily use, package updates, port forwarding, and troubleshooting.

### Apply local changes

```sh
dino --target vps reload
```

Reload applies the locked toolbox, mapped dotfiles, local Pi configuration, and credentials to the existing workspace. It preserves code, history, and running sessions. It never invokes Pi's `/reload` or restarts your sessions.

Dino detects edits to managed configuration on the server. Review conflicts before using `dino --target vps reload --force` to back up and replace them. Local credentials always replace their deployed copies without ordinary backups.

See [reload behavior](docs/operations.md#reload-configuration) for deletion, conflict, and first-adoption rules.

## Configuration

The toolbox lives in `~/.dino/workspace/flake.nix`. Operational settings, local Pi sources, dotfile mappings, and credential references live in `~/.dino/dino.json`.

Rebuild and reload use your local working files, including uncommitted and untracked configuration. No GitHub Actions workflow or configuration push is required.

See [configuration](docs/configuration.md) for credential sources, version pinning, and supported settings. Use `dino --help` or `dino COMMAND --help` for command syntax.

## Safety and verification

- The workspace user has passwordless sudo inside an unprivileged container with an isolated UID map and enforced AppArmor. Dino never exposes the host's Incus or Docker socket.
- GPU targets expose only `/dev/dxg` and read-only WSL NVIDIA libraries. They do not mount host homes, Windows drives, or the host root filesystem.
- Containers share the host kernel. They are not equivalent to virtual machines for security isolation.
- Credentials supplied to the workspace are accessible to its sudo-capable programs. A rebuild cannot undo external actions or revoke leaked tokens.
- Nix pins the toolbox inputs, not the entire Ubuntu system. Pi configuration comes from your local source, not a Git branch.
- A passing local test suite does not verify live provisioning. Validate bootstrap, rebuild, reload, guest SSH, Rex, and restart recovery on each target host.

## Development

Python 3 is also required locally to run the remote controller's tests.

```sh
npm run check
```

This runs TypeScript checks, local and remote unit tests, and the build. It does not bootstrap or rebuild a real host.

After changing CLI source, run `npm run build` before using the linked `dino` command. Use `npm run dev -- --help` to run the TypeScript entry point directly.
