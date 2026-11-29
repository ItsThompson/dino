import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { z } from 'zod';
import { loadConfig } from '../config/load-config.js';
import { collectNixFiles } from '../config/collect-nix-files.js';
import { resolveCredentials } from '../config/resolve-credentials.js';
import { saveLockfile } from '../config/save-lockfile.js';
import { configureConnection } from '../connection/configure-connection.js';
import { registerRexHost } from '../connection/register-rex-host.js';
import { atomicWrite } from '../files/atomic-write.js';
import { CancelledError } from '../errors.js';
import { connectionSchema, RemoteOperation } from '../remote/schemas.js';
import { readAuthorizedKey } from './read-authorized-key.js';
import { verifyPiAccess } from './verify-pi-access.js';
import type { ServiceDependencies } from './types.js';

export function createWorkspaceService(deps: ServiceDependencies) {
  return {
    async bootstrap(yes: boolean) {
      const config = await loadConfig(deps.directory);
      if (!yes && !await deps.confirm(`Install/configure Incus on ${config.host}? This changes host packages, storage, and networking.`)) throw new CancelledError();
      deps.progress('Preparing the Ubuntu host for Incus. The VPS is not reinstalled.');
      return deps.remote({ operation: RemoteOperation.BOOTSTRAP, config });
    },

    async rebuild(yes: boolean) {
      const config = await loadConfig(deps.directory);
      deps.progress('Checking local configuration and credential sources.');
      const [authorizedKey, nixFiles, credentials] = await Promise.all([
        readAuthorizedKey(config, deps.homeDirectory),
        collectNixFiles(deps.directory),
        resolveCredentials(config, {
          homeDirectory: deps.homeDirectory,
          environment: deps.environment,
          run: async (command, args) => (await deps.run({ command, args })).stdout,
        }),
      ]);
      await verifyPiAccess(config, credentials, deps.run);
      await deps.run({ command: 'rex', args: ['version'] });
      deps.progress('Checking Incus ownership and host resources.');
      await deps.remote({ operation: RemoteOperation.PREFLIGHT, config, authorizedKey, nixFiles });
      const warning = `Delete ${config.host}/${config.instance} and ALL its code, databases, history, and sessions? No backup is kept.`;
      deps.progress(warning);
      if (!yes && !await deps.confirm('Continue with this rebuild?')) throw new CancelledError();
      deps.progress(`Rebuilding ${config.instance}. A setup failure leaves the workspace unavailable until you retry.`);
      const connection = connectionSchema.parse(await deps.remote({
        operation: RemoteOperation.REBUILD, config, authorizedKey, nixFiles, credentials,
      }));
      await configureConnection({ directory: deps.directory, homeDirectory: deps.homeDirectory, config, connection });
      await atomicWrite(join(deps.directory, '.state', 'connection.json'), `${JSON.stringify(connection, null, 2)}\n`);
      deps.progress('Checking Rex over the workspace SSH connection.');
      await deps.run({ command: 'rex', args: ['-S', `ssh://${config.ssh.alias}`, 'ls', '--json'], timeoutMs: 30_000 });
      return { ready: true, address: `ssh://${config.ssh.alias}`, piCommit: connection.piCommit };
    },

    async update() {
      const config = await loadConfig(deps.directory);
      const nixFiles = await collectNixFiles(deps.directory);
      const original = nixFiles.find(file => file.path === 'flake.lock');
      if (!original) throw new Error('Workspace requires flake.lock');
      deps.progress('Updating the local Nix lockfile through the existing workspace. No packages are deployed.');
      const result = z.object({ lock: z.base64() }).parse(await deps.remote({ operation: RemoteOperation.UPDATE, config, nixFiles }));
      if (JSON.stringify(await collectNixFiles(deps.directory)) !== JSON.stringify(nixFiles)) {
        throw new Error('Local Nix configuration changed during update; no files were replaced');
      }
      const backup = await saveLockfile(deps.directory, Buffer.from(original.content, 'base64').toString('utf8'), Buffer.from(result.lock, 'base64').toString('utf8'));
      return { updated: true, backup, next: 'Review the new workspace/flake.lock, then run dino rebuild to deploy it.' };
    },

    async status() {
      const config = await loadConfig(deps.directory);
      return deps.remote({ operation: RemoteOperation.STATUS, config });
    },

    async repos() {
      const config = await loadConfig(deps.directory);
      return deps.remote({ operation: RemoteOperation.REPOS, config });
    },

    async doctor() {
      const config = await loadConfig(deps.directory);
      await readAuthorizedKey(config, deps.homeDirectory);
      await collectNixFiles(deps.directory);
      const credentials = await resolveCredentials(config, {
        homeDirectory: deps.homeDirectory, environment: deps.environment,
        run: async (command, args) => (await deps.run({ command, args })).stdout,
      });
      await verifyPiAccess(config, credentials, deps.run);
      await deps.run({ command: 'rex', args: ['version'] });
      const result = await deps.remote({ operation: RemoteOperation.DOCTOR, config });
      const parsed = z.object({ checks: z.array(z.object({ ok: z.boolean() })) }).parse(result);
      if (parsed.checks.some(check => !check.ok)) {
        throw new Error(`Workspace health checks failed:\n${JSON.stringify(result, null, 2)}`);
      }
      return result;
    },

    async shell() {
      const config = await loadConfig(deps.directory);
      connectionSchema.parse(JSON.parse(await readFile(join(deps.directory, '.state', 'connection.json'), 'utf8')));
      await deps.interactive('ssh', ['--', config.ssh.alias]);
      return { disconnected: true };
    },

    async connect() {
      const config = await loadConfig(deps.directory);
      connectionSchema.parse(JSON.parse(await readFile(join(deps.directory, '.state', 'connection.json'), 'utf8')));
      await registerRexHost(deps.run, config.ssh.alias);
      return { address: `ssh://${config.ssh.alias}`, message: `Select ${config.ssh.alias} in Rex. If your app does not share CLI hosts, add this SSH address in Add Remote Host.` };
    },
  };
}
