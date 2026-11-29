# Dino

Dino manages one disposable development workspace inside an Incus container on an Ubuntu VPS. Run the CLI on your Mac or Linux machine. Connect to the workspace through Rex or SSH.

The VPS stays in place. Rebuilding replaces only the managed workspace, including its code, databases, shell history, credentials, and running sessions. Dino restores declared tools, dotfiles, Pi configuration, and credentials from your local sources. Use `dino reload` to apply changes without replacing the workspace.

## How it works

```mermaid
flowchart LR
    config["~/.dino configuration"] --> cli["Local dino CLI"]
    credentials["Existing local credentials"] --> cli
    cli -->|Administrative SSH| host["Ubuntu VPS running Incus"]
    host --> workspace["Disposable Ubuntu workspace: Nix tools, Pi, Rex"]
    client["Rex on your computer"] -->|SSH through the VPS| workspace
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

On the VPS:

- Ubuntu with systemd, Python 3, and working SSH access. Its configured apt repositories must provide Incus; Dino does not add a package repository.
- Root access, or passwordless `sudo -n` for administration.
- Cgroup v2 CPU and memory controllers, plus kernel support for Btrfs and unprivileged containers.
- Enough resources for your [configured limits](docs/configuration.md#resource-limits).
- Outbound access to Ubuntu repositories, the Incus image server, GitHub, Nix downloads and caches, and Rex downloads.

You do not need Nix or Incus installed locally. Dino installs Incus on the VPS and Nix inside the workspace.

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

### 2. Initialize your configuration

**Skip this step if you already have a populated `~/.dino` repository.** Initialization refuses to overwrite existing configuration.

Run the interactive initializer:

```sh
dino init
```

Or provide the inputs directly:

```sh
dino init \
  --host dino \
  --public-key "$HOME/.ssh/id_ed25519.pub" \
  --identity-file "$HOME/.ssh/id_ed25519" \
  --pi-source "$HOME/.pi/agent"
```

This creates a configuration directory with local source references. It does not initialize Git, create a GitHub repository, or push files.

Review `~/.dino/dino.json` and `~/.dino/workspace/flake.nix`. The initializer configures GitHub authentication through your existing `gh` login. Add references for other credentials, such as [Pi authentication](docs/configuration.md#pi-authentication), before rebuilding.

Manage the recipe in Git if you want a baseline for later diffs. Neither reload nor rebuild requires a commit.

### 3. Prepare the VPS

**Bootstrap changes host packages, networking, and storage.** Review the configuration first, especially resource limits.

```sh
dino bootstrap
```

Approve the prompt to install and configure Incus. Bootstrap does not create the development workspace or reinstall the VPS.

### 4. Build the workspace

**Rebuild permanently deletes the previous workspace. There is no automatic backup or rollback.** Save and push any work that you want to keep.

```sh
dino rebuild
```

Approve the prompt. Dino checks local configuration and credential sources, verifies managed Incus resources, and provisions a fresh workspace.

A successful result includes its SSH address. Dino also verifies that Rex answers through the new SSH connection.

### 5. Connect Rex

```sh
dino connect
```

Select `dino-workspace` in Rex. If the app does not share the CLI's saved hosts, use **Add Remote Host** with `ssh://dino-workspace`.

Run `dino` without arguments to open the action wizard. See [operations](docs/operations.md) for daily use, package updates, port forwarding, and troubleshooting.

### Apply local changes

```sh
dino reload
```

Reload applies the locked toolbox, mapped dotfiles, local Pi configuration, and credentials to the existing workspace. It preserves code, history, and running sessions. It never invokes Pi's `/reload` or restarts your sessions.

Dino detects edits to managed configuration on the server. Review conflicts before using `dino reload --force` to back up and replace them. Local credentials always replace their deployed copies without ordinary backups.

See [reload behavior](docs/operations.md#reload-configuration) for deletion, conflict, and first-adoption rules.

## Configuration

The toolbox lives in `~/.dino/workspace/flake.nix`. Operational settings, local Pi sources, dotfile mappings, and credential references live in `~/.dino/dino.json`.

Rebuild and reload use your local working files, including uncommitted and untracked configuration. No GitHub Actions workflow or configuration push is required.

See [configuration](docs/configuration.md) for credential sources, version pinning, and supported settings. Use `dino --help` or `dino COMMAND --help` for command syntax.

## Safety and verification

- The workspace user has passwordless sudo inside an unprivileged container. It has no Dino-provided host mount or Incus management socket.
- Containers share the host kernel. They are not equivalent to virtual machines for security isolation.
- Credentials supplied to the workspace are accessible to its sudo-capable programs. A rebuild cannot undo external actions or revoke leaked tokens.
- Nix pins the toolbox inputs, not the entire Ubuntu system. Pi configuration comes from your local source, not a Git branch.
- A passing local test suite does not verify live provisioning. Validate the first bootstrap, rebuild, reload, guest SSH connection, and Rex session on your target VPS.

## Development

Python 3 is also required locally to run the remote controller's tests.

```sh
npm run check
```

This runs TypeScript checks, local and remote unit tests, and the build. It does not bootstrap or rebuild a real VPS.

After changing CLI source, run `npm run build` before using the linked `dino` command. Use `npm run dev -- --help` to run the TypeScript entry point directly.
