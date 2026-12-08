# Operations

Examples use target `vps`, administrative SSH alias `dino`, workspace alias `dino-workspace`, instance `workspace`, and guest user `dev`. Substitute your configured names where they differ. WSL and mobile examples use target `gaming-pc` and workspace alias `gaming-pc-workspace`.

Every workspace command requires an explicit target or an interactive selection. There is no remembered or implicit default target. `dino migrate` changes only local state and needs no target.

Run `dino` to open the wizard. Use `dino --help` and `dino COMMAND --help` for the current command options.

## Inspect the workspace

```sh
dino --target vps status
dino --target vps repos
```

`status` returns host and workspace metrics as JSON. Sizes use bytes. It reports the filesystem that holds Incus storage separately from the host root filesystem.

The `rebuild` field reports the latest rebuild, including its stage, elapsed time, and outcome. While a rebuild runs, status skips workspace inspection and returns `workspace: null`. If inspection fails after a recorded rebuild, status preserves the rebuild outcome and includes `inspectionError`. In that case, workspace state is unknown. Inspection also pauses while another host operation holds the host lock. A `null` workspace alone does not prove that the instance is absent. Status does not require development credentials.

`repos` reports Git repositories beneath the workspace user's `~/code` directory. It does not inventory every repository on the VPS. Keep project checkouts there if you want them listed.

For a readiness check:

```sh
dino --target vps doctor
```

Doctor checks local sources, credentials, Incus policy, host capacity, AppArmor, effective resource limits, tools, Rex, SSH, and Docker. GPU targets also require direct and Docker GPU detection. Native Rex Tailscale targets require persistent Rex service enablement and an enrolled HTTPS endpoint. Missing, stopped, or incompletely provisioned workspaces fail the check.

## Work through Rex or SSH

```sh
dino --target vps connect
```

This checks Rex over the saved SSH connection and registers the workspace as a Rex host. It does not automatically select a session in the app.

If the GUI does not share the saved CLI host, choose **Add Remote Host** in Rex and enter `ssh://dino-workspace`.

For a direct shell:

```sh
dino --target vps shell
```

The workspace user has sudo inside the container. Your administrative `ssh dino` connection still reaches the VPS itself.

**Use a Rex session for programs that must survive a client disconnect.** A shell opened through `dino --target vps shell` is an ordinary SSH session.

### Native Rex access from mobile

An SSH connection through the host's Tailscale address is not a native Rex endpoint. Mobile clients cannot use your Mac's `ProxyJump` configuration.

Set `rex: { "tailscale": true }` on the selected recipe target, then reload it:

```sh
dino --target gaming-pc reload
```

Dino installs persistent Rex startup flags and enables the user service for boot. Socket activation alone cannot receive a native Tailscale connection. Reload does not restart Rex or enroll a node.

For an existing running server, enable native access manually inside that workspace:

```sh
rex server tailscale on --hostname gaming-pc-workspace
rex server status
```

Complete the sign-in URL that Rex reports. Once HTTPS is available, retrieve the endpoint:

```sh
rex server tailscale pair --json
```

Connect Tailscale on your mobile device and add that HTTPS URL in Rex. Access remains restricted to the owner's Tailscale account; Dino does not enable anonymous or whole-tailnet access.

A rebuild deletes the node's enrollment state. SSH becomes available before enrollment, but doctor requires enrollment and HTTPS readiness afterward. Re-enroll the new node and retrieve its current endpoint. Dino does not copy auth keys or node identity between targets.

### Forward a development port

After registering the host, use Rex to forward a port from the workspace:

```sh
rex -S dino-workspace forward open 3000
```

Run this command locally. Rex prints and opens a local URL for the service on workspace port 3000. Keep the forwarding command running while you use the service. Stop it with Ctrl-C.

Use `--no-open` to print the address without opening a browser:

```sh
rex -S dino-workspace forward open --no-open 3000
```

This forwards a web service to your local browser. It does not display a graphical browser or desktop running in the container. See [Rex port forwarding](https://www.superlogical.com/rex/docs/automate/cli) for other targets and forwarding options.

## Rebuild the workspace

**Rebuild destroys all state inside the selected workspace, including uncommitted code, datasets, checkpoints, Docker images and volumes, databases, credentials, history, and running sessions.** Dino keeps no automatic backup or rollback.

1. Save and push work that you want to retain.
2. Review the recipe in your local configuration repository.
3. Confirm that required local credential sources remain available.
4. Run the rebuild.

```sh
dino --target vps rebuild
```

Dino first checks whether the target is already rebuilding. If it is idle, Dino validates local inputs before asking for deletion approval. It verifies host capacity and managed resources again under the host lock before making changes.

The replacement installs the toolbox and Docker, copies local Pi configuration and mapped dotfiles, supplies credentials, and starts Rex. Dino retrieves the new SSH host key through Incus and checks the resulting Rex connection. Before publishing that key locally, it verifies that the result still belongs to the latest successful rebuild. A delayed client cannot overwrite a newer rebuild's saved connection.

Rebuilding reads uncommitted local configuration. It does not pull your configuration repository or trigger GitHub Actions.

A recognized older Dino policy requires an explicit rebuild for Docker support. Reload, status, doctor, and local migration do not upgrade it. Arbitrary policy drift remains an error.

### Progress and repeated commands

The first invocation follows the rebuild and prints stage changes to stderr. Updates include total elapsed time and time in the current stage. Periodic updates show that the worker remains active; they do not prove that a package download or external command has advanced. Dino does not estimate completion percentages or print raw tool output that could contain credentials. The final JSON result stays on stdout.

While that run remains active, another `dino --target vps rebuild` reports **Target vps is already rebuilding**, its stage, and elapsed time, then exits. It does not queue another rebuild, upload new credentials, or ask for deletion approval. This status check also works without `--yes` in an unattended terminal. The host lock prevents concurrent invocations from both starting a rebuild.

The remote worker continues if the CLI closes or SSH disconnects. Use `dino --target vps status` to inspect the latest run without starting anything. A failed or interrupted run remains visible. An explicit retry must pass the safety checks; unresolved Incus operations block another rebuild.

**After a run finishes, a new approved `rebuild` starts another destructive rebuild.** Repeated requests are deduplicated only while a rebuild is active. Bootstrap, reload, and update fail promptly when another lifecycle operation holds the host lock. If an older controller holds that lock without a progress record, Dino reports the host as busy.

### What persists

| State | Rebuild behavior |
| --- | --- |
| Code, project dependencies, databases, and shell history in the guest | Deleted |
| Guest credentials and runtime changes | Deleted; declared credentials are supplied again from local sources |
| Local configuration repository and original local credentials | Retained |
| Host operating system and Dino's Incus project, pool, network, and profile | Retained; a recognized older policy upgrades only during an explicit rebuild |
| Other targets and their running workspaces | Unchanged |
| Cached base images on the host | May be reused; these are not backups of your configured workspace |

Pi configuration comes from your current local source each time. Nix package inputs remain locked unless you explicitly update them.

## Docker and GPU checks

Docker runs inside the unprivileged Incus workspace. Its images and volumes live on the disposable guest root filesystem. The default runtime remains `runc`; the workspace does not receive a host Docker socket.

On a WSL NVIDIA target, check detection directly:

```sh
ssh gaming-pc-workspace nvidia-smi -L
dino --target gaming-pc doctor
```

For your own compatible CUDA image, set `CUDA_IMAGE` inside the workspace and use the explicit NVIDIA runtime:

```sh
docker run --rm --runtime=nvidia --gpus all "$CUDA_IMAGE" nvidia-smi -L
```

Doctor uses pinned diagnostic images installed during rebuild. It checks GPU detection, not CUDA computation, training correctness, or performance. Do not disable AppArmor, cgroups, or container isolation to bypass a failed check.

If native Rex is enabled, test its HTTPS endpoint first after a WSL restart. Do this before SSH or doctor so that a local Rex request cannot hide a boot startup failure. Then check SSH and doctor.

## Reload configuration

```sh
dino --target vps reload
```

Reload applies your current local toolbox, mapped dotfiles, Pi configuration, and declared credentials to the existing workspace. It does not recreate the container or delete project code, databases, history, or running sessions. It does not require clean Git status, a commit, or a push.

Dino reads and validates local inputs before deployment. The workspace must already be running and ready. Reload does not bootstrap a host, resize managed infrastructure, or create the first workspace.

### Conflicts and deletion

Dino records checksums for ordinary managed files after deployment. Reload compares each server file against its recorded checksum before replacing or deleting it. Server-side edits cause a conflict instead of an overwrite.

On the first reload of an older workspace, Dino also protects existing files that differ from your local source. Permission changes count as conflicts even when contents match. For example, a legacy `0664` file conflicts with the normalized `0644` source mode. It cannot reconstruct a deployment baseline that was never recorded. Files outside the selected inputs remain unknown and are not deleted by inference. Review unwanted files from an old checkout separately.

**Review reported conflicts before forcing replacement.** Force backs up conflicting ordinary configuration before applying local contents:

```sh
dino --target vps reload --force
```

If a previously managed file disappears from the selected local inputs, reload removes its deployed copy. It leaves unrelated files and session directories untouched. The same conflict protection applies to deletions. Pi dependency directories are staged and replaced separately from ordinary files.

Credential files follow a separate rule: local sources are authoritative. Reload replaces their deployed contents without ordinary backups or conflict prompts. Running clients can refresh those files afterward; the next reload again applies the local sources. Removing a declared credential removes its previously managed destination. Credential values stay out of command arguments and ordinary diagnostics.

### Running programs

Reload preserves sessions and never invokes Pi's `/reload`. Use Pi's `/reload` yourself when you want an existing session to load changed configuration.

Existing programs retain their process environment and loaded code. Open a new shell before starting programs that need updated environment credentials. Restart programs when they need new executable versions. Reload does not restart Rex automatically; service changes can require a deliberate later reinstall or restart.

Neovim installs missing plugins, language servers, and parsers according to its startup configuration. Reload does not wait for those downloads.

The toolbox uses a dedicated Nix profile and preserves unrelated profile entries. An older workspace can still expose removed legacy tools through its original default profile. Reload does not delete that legacy entry automatically. A foreign executable in `~/.local/bin` also blocks a conflicting toolbox shim instead of being overwritten, even with `--force`.

A failed reload is an error, not a successful deployment. Review its reported state before retrying. File updates and package activation span multiple operations; do not assume that every external dependency or running process rolls back together. If rollback fails, Dino retains a private recovery directory and reports its path. Inspect that directory before removing it.

### Verify the applied configuration

Run the health check after reload:

```sh
dino --target vps doctor
```

Open a new SSH connection to check the login shell, Git identity, and tool paths:

```sh
ssh dino-workspace 'getent passwd "$USER" | cut -d: -f7; git var GIT_AUTHOR_IDENT; command -v nvim zsh delta'
```

The shell path is `/usr/local/bin/dino-zsh`. Git uses the identity from your mapped `.gitconfig`. Toolbox commands resolve through the dedicated profile. These checks do not restart existing Rex or Pi sessions.

Run reload again without changing local sources to check repeatability:

```sh
dino --target vps reload
```

An unchanged deployment reports `changedFiles: 0` and `backup: null`. First-launch Neovim downloads still occur when you start Neovim; health checks do not install its plugins or Mason tools.

## Update packages

`dino --target vps update` requires an existing ready, running workspace with Nix installed. It cannot prepare the first workspace.

Commit your initial configuration before relying on Git to review changes. Without a Git baseline, compare the updated lockfile against the backup path that Dino reports.

```sh
dino --target vps update
git -C "$HOME/.dino" diff -- workspace/flake.lock
```

Dino stages your Nix files in a temporary guest directory and updates the lock there. It saves the new lockfile locally and creates a backup under `~/.dino/.state/`.

The running toolbox on every target is unchanged. The lockfile is shared: later reloads or rebuilds of other targets use its new pins. Dino refuses to replace local configuration that changed while the update ran.

Apply the reviewed lockfile without replacing the workspace:

```sh
dino --target vps reload
```

Changing the package selection in `workspace/flake.nix` does not necessarily require a lock update. Change the list, then reload using the existing pinned package set.

Rex's separately pinned download in `workspace/rex.nix` needs its own intentional URL/checksum change. `dino --target vps update` updates flake inputs, not that derivation's embedded version.

## Run without prompts

The wizard requires a terminal. Bootstrap and rebuild require explicit approval when run without one.

**`--yes` authorizes host changes or irreversible deletion without a prompt.** Use it only after checking the target configuration.

```sh
dino --target vps bootstrap --yes
```

For a later unattended rebuild:

```sh
dino --target vps rebuild --yes
```

Do not put credential values in command-line arguments. Use the configured sources instead.

## Troubleshooting

### Start with read-only checks

```sh
ssh -o BatchMode=yes dino true
dino --target vps status
dino --target vps doctor
```

Doctor needs the configured local sources and credentials. If those fail first, use `status` to inspect the VPS independently.

### SSH authentication or forwarding fails

Check that your administrative alias works without a password prompt. Confirm that the configured Ed25519 identity is available to your local SSH client.

The workspace connection uses `ProxyJump` through the VPS. Check the VPS SSH policy if TCP forwarding is disabled.

After a successful rebuild, Dino keeps each target's generated SSH configuration, identity metadata, and pinned host key under `~/.dino/.state/targets/`. A per-target include selects one complete, immutable connection generation. It adds an `Include` to `~/.ssh/config` and backs up an existing regular configuration as `~/.ssh/config.dino-backup` if that backup does not already exist.

Dino refuses conflicting aliases and symlinks where it needs to replace SSH configuration. Follow the error's manual `Include` instruction for a symlinked configuration. Keep the administrative alias distinct from the workspace alias.

If local connection setup failed, a later successful rebuild saves the generated connection state. That retry still deletes the current workspace, so preserve any work first.

Do not disable host-key verification to suppress a connection error. Check the administrative connection, generated state, and the actual workspace first.

### A credential source is missing

Check that referenced files exist and that referenced environment variables are exported in the process that starts Dino. Use absolute paths or `~/` references.

For a `github` source, check `gh auth status`.

A Pi configuration transfer does not restore authentication by itself. Add a credential file or provider environment mapping as described in [configuration](configuration.md#pi-authentication).

Never paste credential contents into logs or bug reports.

### Neovim reports Treesitter or plugin errors

Check the editor version in the workspace:

```sh
ssh dino-workspace nvim --version
```

Shared plugin configuration can require an older editor API than the current unstable Nix package provides. In particular, the frozen [`nvim-treesitter` master branch](https://github.com/nvim-treesitter/nvim-treesitter/tree/master) supports Neovim 0.10 and 0.11, not 0.12.

Pin a compatible editor package in your recipe and lockfile. Reload the recipe, then reopen Neovim. Existing editor processes retain their original version.

Validate with the full Neovim configuration loaded. Open a Markdown file with fenced code and exercise rendering and the outline. A successful `nvim --version` or a test with `-u NONE` does not verify plugins.

`tree-sitter CLI not found` means that a grammar needs generation but the toolbox lacks the generator. Include Node.js, a C compiler, and the CLI in the recipe. The frozen master branch requires CLI 0.25.x or earlier; use 0.25.x from the pinned editor package set.

Test fresh grammar generation and compilation, then load the result in Neovim. Cached parsers can hide missing build tools.

An editor can also have an LSP lifecycle bug within a compatible release. The Oil buffer-deletion race reports a nil `buf_state`, followed by an invalid buffer during delayed client initialization. [Neovim's upstream fix](https://github.com/neovim/neovim/pull/36519) allows detach to finish when initialization has not created change-tracking state. Backport that fix in the pinned package rather than disabling Oil cleanup or LSP support. Test Oil navigation with a deliberately delayed LSP client, not only a fully initialized one.

Save your buffers and reopen Neovim after a core runtime update. Reloading configuration cannot replace Lua modules already loaded by the editor process.

### Bootstrap or preflight refuses existing resources

Dino refuses foreign resources, unexpected devices, and configuration drift. This includes a resource whose name matches Dino's names but lacks its ownership marker.

Do not remove markers or weaken restrictions to force a rebuild. Check the matching configuration and inspect the resources through the administrative connection. Changing `limits` after bootstrap does not automatically resize them.

### Provisioning fails after deletion

The old workspace is already gone. There is no rollback. A partial container may remain for inspection, and a later rebuild replaces it.

Fix the configuration, access, or capacity problem before retrying. If there is work worth keeping in the partial container, copy or push it first.

If guest SSH or Rex never became ready, inspect the container through Incus instead. Open the administrative VPS shell:

```sh
ssh dino
```

Run the following there as root. Prefix the Incus commands with `sudo -n` if your administrative account is not root:

```sh
incus --force-local --project dino list
incus --force-local --project dino info workspace
incus --force-local --project dino exec workspace -- /bin/bash
```

The final command opens a root shell inside the guest, not the VPS. For guest SSH diagnostics, run:

```sh
systemctl status ssh --no-pager
```

If the guest user exists, switch to it before inspecting the Rex user service:

```sh
su - dev
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
systemctl --user status rex.service rex.socket --no-pager
journalctl --user -u rex.service -n 100 --no-pager
```

Some subprocess failures intentionally omit raw output to avoid exposing credentials. Avoid sharing environment files or unreviewed diagnostic output.

## Verify a first deployment

Local tests do not run a real infrastructure deployment. On each selected host, verify:

1. Bootstrap creates only the intended managed resources.
2. Rebuild completes and reports `ready: true` after the Rex connection check.
3. `dino --target vps doctor` passes.
4. `dino --target vps shell` reaches the guest account with sudo available inside the container.
5. A Rex session stays available after disconnecting and reconnecting the client.
6. A forwarded development port reaches the intended guest service.
7. Reload applies changed configuration and credentials without ending an existing session.
8. A server-side configuration edit causes a conflict; `--force` backs up and replaces it.
9. Removing a managed local file removes only its deployed copy.

## Scope and security limits

Dino manages one unprivileged Ubuntu container per host with nested Docker, an isolated UID map, and enforced AppArmor. It does not reinstall the host, provide a graphical desktop, or manage virtual machines. GPU access adds only the validated WSL device and read-only libraries.

The container shares the host kernel. Its sudo-capable processes can read supplied credentials and perform any external actions those credentials permit. Pi policy and credential scope remain your responsibility.

The Btrfs root quota is not an adversarially strict storage boundary. The dedicated loop pool limits its outer size, but sparse allocation does not reserve physical capacity. See [resource limits](configuration.md#resource-limits).

Rebuilding is a local state reset. It cannot reverse a GitHub push, restore an externally deleted resource, or revoke a leaked token.
