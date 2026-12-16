import { z } from 'zod';
import { loadConfig } from '../config/load-config.js';
import { saveLockfile } from '../config/save-lockfile.js';
import { configureConnection } from '../connection/configure-connection.js';
import { registerRexHost } from '../connection/register-rex-host.js';
import { readCachedConnection } from '../connection/connection-state.js';
import { withStateLock } from '../files/with-state-lock.js';
import { CancelledError } from '../errors.js';
import { activeRebuildResultSchema, connectionSchema, rebuildConnectionSchema, rebuildStatusResultSchema, RebuildStatus, RemoteOperation, type RebuildSnapshot, type ReloadSelection } from '../remote/schemas.js';
import { formatRebuildProgress } from './format-rebuild-progress.js';
import { readAuthorizedKey } from './read-authorized-key.js';
import { collectFullDeployment, collectNixToolbox, collectSelectiveReload } from './collect-deployment.js';
import type { ServiceDependencies } from './types.js';

export function createWorkspaceService(deps: ServiceDependencies) {
  const localInputs = { directory: deps.directory, homeDirectory: deps.homeDirectory };
  const deploymentInputs = {
    ...localInputs,
    environment: deps.environment,
    run: async (command: string, args: string[]) => (await deps.run({ command, args })).stdout,
  };
  return {
    async bootstrap(yes: boolean) {
      const config = await loadConfig(deps.directory, deps.target);
      const warning = `Install/configure Incus for target ${config.target} (${config.host}/${config.instance})? This changes host packages, storage, and networking.`;
      deps.progress(warning);
      if (!yes && !await deps.confirm(warning)) throw new CancelledError();
      deps.progress('Preparing the Ubuntu host for Incus. The host is not reinstalled.');
      return deps.remote({ operation: RemoteOperation.BOOTSTRAP, config });
    },

    async rebuild(yes: boolean) {
      const config = await loadConfig(deps.directory, deps.target);
      const reportActiveRebuild = (snapshot: RebuildSnapshot) => {
        if (snapshot.target !== config.target || snapshot.instance !== config.instance) {
          throw new Error('Rebuild record does not match the selected target');
        }
        deps.progress(`Target ${config.target} is already rebuilding. ${formatRebuildProgress(snapshot)}`);
        return { rebuilding: true as const, rebuild: snapshot };
      };
      const { rebuild } = rebuildStatusResultSchema.parse(await deps.remote({ operation: RemoteOperation.REBUILD_STATUS, config }));
      if (rebuild?.status === RebuildStatus.RUNNING) return reportActiveRebuild(rebuild);
      deps.progress('Checking local configuration and credential sources.');
      const [authorizedKey, { nixFiles, configFiles, credentials }] = await Promise.all([
        readAuthorizedKey(config, deps.homeDirectory, deps.directory),
        collectFullDeployment(config, deploymentInputs),
      ]);
      await deps.run({ command: 'rex', args: ['version'] });
      deps.progress('Checking Incus ownership and host resources.');
      const preflight = z.union([activeRebuildResultSchema, z.strictObject({ ready: z.literal(true) })]).parse(
        await deps.remote({ operation: RemoteOperation.PREFLIGHT, config, authorizedKey, nixFiles, configFiles }),
      );
      if ('rebuilding' in preflight) return reportActiveRebuild(preflight.rebuild);
      const warning = `Delete target ${config.target} (${config.host}/${config.instance}) and ALL its code, datasets, checkpoints, Docker images/volumes, databases, history, and sessions? No backup is kept.`;
      deps.progress(warning);
      if (!yes && !await deps.confirm(`Continue with rebuilding target ${config.target} (${config.host}/${config.instance})?`)) throw new CancelledError();
      deps.progress(`Rebuilding ${config.instance}. Use dino --target ${config.target} status to check progress if this connection closes.`);
      const result = z.union([activeRebuildResultSchema, rebuildConnectionSchema]).parse(await deps.remote({
        operation: RemoteOperation.REBUILD, config, authorizedKey, nixFiles, configFiles, credentials,
      }, event => deps.progress(formatRebuildProgress(event))));
      if ('rebuilding' in result) return reportActiveRebuild(result.rebuild);
      const connection = connectionSchema.parse(result);
      await configureConnection({
        directory: deps.directory, homeDirectory: deps.homeDirectory, config, connection,
        validateBeforePublish: async () => {
          const current = rebuildStatusResultSchema.parse(await deps.remote({ operation: RemoteOperation.REBUILD_STATUS, config })).rebuild;
          if (current?.runId !== result.runId || current.status !== RebuildStatus.SUCCEEDED
            || current.target !== config.target || current.instance !== config.instance) {
            throw new Error(`A newer rebuild replaced this result or the run is no longer successful. Run dino --target ${config.target} status; the saved SSH connection is unchanged.`);
          }
        },
      });
      deps.progress('Checking Rex over the workspace SSH connection.');
      await deps.run({ command: 'rex', args: ['-S', `ssh://${config.ssh.alias}`, 'ls', '--json'], timeoutMs: 30_000 });
      return { ready: true, address: `ssh://${config.ssh.alias}` };
    },

    async reload(force = false, selection?: ReloadSelection) {
      const config = await loadConfig(deps.directory, deps.target);
      deps.progress(selection ? 'Collecting selected reload inputs.' : 'Checking local toolbox, configuration, and credential sources.');
      const deployment = selection
        ? await collectSelectiveReload(config, localInputs, selection)
        : await collectFullDeployment(config, deploymentInputs);
      deps.progress('Reloading the existing workspace without deleting code or restarting services.');
      return deps.remote({ operation: RemoteOperation.RELOAD, config, ...deployment, force });
    },

    async update() {
      const config = await loadConfig(deps.directory, deps.target);
      const nixFiles = await collectNixToolbox(config, localInputs);
      const original = nixFiles.find(file => file.path === 'flake.lock');
      if (!original) throw new Error('Workspace requires flake.lock');
      deps.progress('Updating the local Nix lockfile through the existing workspace. No packages are deployed.');
      const result = z.object({ lock: z.base64() }).parse(await deps.remote({ operation: RemoteOperation.UPDATE, config, nixFiles }));
      if (JSON.stringify(await collectNixToolbox(config, localInputs)) !== JSON.stringify(nixFiles)) {
        throw new Error('Local Nix configuration changed during update; no files were replaced');
      }
      const backup = await saveLockfile(deps.directory, Buffer.from(original.content, 'base64').toString('utf8'), Buffer.from(result.lock, 'base64').toString('utf8'));
      return { updated: true, backup, next: `Review the shared workspace/flake.lock, then run dino --target ${config.target} reload to deploy it. Other targets are unchanged.` };
    },

    async status() {
      const config = await loadConfig(deps.directory, deps.target);
      return deps.remote({ operation: RemoteOperation.STATUS, config });
    },

    async repos() {
      const config = await loadConfig(deps.directory, deps.target);
      return deps.remote({ operation: RemoteOperation.REPOS, config });
    },

    async doctor() {
      const config = await loadConfig(deps.directory, deps.target);
      await Promise.all([
        readAuthorizedKey(config, deps.homeDirectory, deps.directory),
        collectFullDeployment(config, deploymentInputs),
      ]);
      await deps.run({ command: 'rex', args: ['version'] });
      const result = await deps.remote({ operation: RemoteOperation.DOCTOR, config });
      const parsed = z.object({ checks: z.array(z.object({ ok: z.boolean() })) }).parse(result);
      if (parsed.checks.some(check => !check.ok)) {
        throw new Error(`Workspace health checks failed:\n${JSON.stringify(result, null, 2)}`);
      }
      return result;
    },

    async shell() {
      const config = await loadConfig(deps.directory, deps.target);
      await readCachedConnection(deps.directory, config, deps.homeDirectory);
      await deps.interactive('ssh', ['--', config.ssh.alias]);
      return { disconnected: true };
    },

    async connect() {
      const config = await loadConfig(deps.directory, deps.target);
      await readCachedConnection(deps.directory, config, deps.homeDirectory);
      await withStateLock(deps.directory, () => registerRexHost(deps.run, config.ssh.alias));
      return { address: `ssh://${config.ssh.alias}`, message: `Select ${config.ssh.alias} in Rex. If your app does not share CLI hosts, add this SSH address in Add Remote Host.` };
    },
  };
}
