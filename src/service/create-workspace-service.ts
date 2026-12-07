import { z } from 'zod';
import { loadConfig } from '../config/load-config.js';
import { collectNixFiles } from '../config/collect-nix-files.js';
import { saveLockfile } from '../config/save-lockfile.js';
import { configureConnection } from '../connection/configure-connection.js';
import { registerRexHost } from '../connection/register-rex-host.js';
import { readCachedConnection } from '../connection/connection-state.js';
import { withStateLock } from '../files/with-state-lock.js';
import { CancelledError } from '../errors.js';
import { connectionSchema, RemoteOperation } from '../remote/schemas.js';
import { readAuthorizedKey } from './read-authorized-key.js';
import { collectDeployment } from './collect-deployment.js';
import type { ServiceDependencies } from './types.js';

export function createWorkspaceService(deps: ServiceDependencies) {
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
      deps.progress('Checking local configuration and credential sources.');
      const [authorizedKey, { nixFiles, configFiles, credentials }] = await Promise.all([
        readAuthorizedKey(config, deps.homeDirectory, deps.directory),
        collectDeployment(config, deps),
      ]);
      await deps.run({ command: 'rex', args: ['version'] });
      deps.progress('Checking Incus ownership and host resources.');
      await deps.remote({ operation: RemoteOperation.PREFLIGHT, config, authorizedKey, nixFiles, configFiles });
      const warning = `Delete target ${config.target} (${config.host}/${config.instance}) and ALL its code, datasets, checkpoints, Docker images/volumes, databases, history, and sessions? No backup is kept.`;
      deps.progress(warning);
      if (!yes && !await deps.confirm(`Continue with rebuilding target ${config.target} (${config.host}/${config.instance})?`)) throw new CancelledError();
      deps.progress(`Rebuilding ${config.instance}. A setup failure leaves the workspace unavailable until you retry.`);
      const connection = connectionSchema.parse(await deps.remote({
        operation: RemoteOperation.REBUILD, config, authorizedKey, nixFiles, configFiles, credentials,
      }));
      await configureConnection({ directory: deps.directory, homeDirectory: deps.homeDirectory, config, connection });
      deps.progress('Checking Rex over the workspace SSH connection.');
      await deps.run({ command: 'rex', args: ['-S', `ssh://${config.ssh.alias}`, 'ls', '--json'], timeoutMs: 30_000 });
      return { ready: true, address: `ssh://${config.ssh.alias}` };
    },

    async reload(force = false) {
      const config = await loadConfig(deps.directory, deps.target);
      deps.progress('Checking local toolbox, configuration, and credential sources.');
      const deployment = await collectDeployment(config, deps);
      deps.progress('Reloading the existing workspace without deleting code or restarting services.');
      return deps.remote({ operation: RemoteOperation.RELOAD, config, ...deployment, force });
    },

    async update() {
      const config = await loadConfig(deps.directory, deps.target);
      const nixFiles = await collectNixFiles(deps.directory);
      const original = nixFiles.find(file => file.path === 'flake.lock');
      if (!original) throw new Error('Workspace requires flake.lock');
      deps.progress('Updating the local Nix lockfile through the existing workspace. No packages are deployed.');
      const result = z.object({ lock: z.base64() }).parse(await deps.remote({ operation: RemoteOperation.UPDATE, config, nixFiles }));
      if (JSON.stringify(await collectNixFiles(deps.directory)) !== JSON.stringify(nixFiles)) {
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
        collectDeployment(config, deps),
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
