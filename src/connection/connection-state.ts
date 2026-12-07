import { randomUUID } from 'node:crypto';
import { lstat, readFile, readdir, realpath, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { z } from 'zod';
import type { Config } from '../config/schemas.js';
import { connectionSchema, type Connection } from '../remote/schemas.js';
import { atomicWrite } from '../files/atomic-write.js';
import { expandHome } from '../files/expand-home.js';
import { ensurePrivateDirectory, withStateLock } from '../files/with-state-lock.js';
import type { ConnectionPublicationOptions } from './types.js';

export const quoteSshPath = (path: string) => `"${path.replaceAll('\\', '\\\\').replaceAll('"', '\\"').replaceAll('%', '%%')}"`;

export function connectionIdentity(config: Config) {
  return { target: config.target, host: config.host, instance: config.instance, alias: config.ssh.alias, user: config.user, identityFile: config.ssh.identityFile };
}

const cachedSchema = z.looseObject({ ...connectionSchema.shape, identity: z.strictObject({
  target: z.string(), host: z.string(), instance: z.string(), alias: z.string(), user: z.string(), identityFile: z.string(),
}) });

function renderConnection(config: Config, connection: Connection, directory: string, homeDirectory: string, knownHostsPath: string): string {
  return [
    `Host ${config.ssh.alias}`,
    `  HostName ${connection.ipv4}`,
    `  User ${config.user}`,
    `  ProxyJump ${config.host}`,
    `  IdentityFile ${quoteSshPath(expandHome(config.ssh.identityFile, homeDirectory, directory))}`,
    '  IdentitiesOnly yes',
    `  UserKnownHostsFile ${quoteSshPath(knownHostsPath)}`,
    `  HostKeyAlias ${config.ssh.alias}`,
    '  StrictHostKeyChecking yes',
    '  ForwardAgent no',
    '',
  ].join('\n');
}

async function readRegularFile(path: string): Promise<string> {
  if (!(await lstat(path)).isFile()) throw new Error('Connection state files must be regular files, not symlinks');
  return readFile(path, 'utf8');
}

async function readPublishedState(state: string) {
  if (!(await lstat(state)).isDirectory()) throw new Error('Target state must be a local directory');
  const include = await readRegularFile(join(state, 'ssh_config')).catch((error: NodeJS.ErrnoException) => {
    if (error.code === 'ENOENT') return undefined;
    throw error;
  });
  if (include === undefined) return undefined;
  const match = /\/generations\/([a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12})\/ssh_config"\n$/.exec(include);
  if (!match) throw new Error('Unrecognized connection publication; rebuild the selected target');
  const generations = join(state, 'generations');
  const generation = join(generations, match[1]!);
  if (include !== `Include ${quoteSshPath(join(generation, 'ssh_config'))}\n`) throw new Error('Connection publication points outside its target');
  for (const directory of [generations, generation]) {
    if (!(await lstat(directory)).isDirectory()) throw new Error('Connection generations must be local directories, not symlinks');
  }
  const [metadata, sshConfig, knownHosts] = await Promise.all([
    readRegularFile(join(generation, 'connection.json')),
    readRegularFile(join(generation, 'ssh_config')),
    readRegularFile(join(generation, 'known_hosts')),
  ]);
  return { generation, cached: cachedSchema.parse(JSON.parse(metadata)), sshConfig, knownHosts };
}

// Caller holds the shared state lock, including throughout migration publication.
export async function writeTargetConnection(options: ConnectionPublicationOptions): Promise<void> {
  const { directory, homeDirectory, config, connection, metadata = {}, knownHosts = `${config.ssh.alias} ${connection.hostKey}\n` } = options;
  const targets = join(directory, '.state/targets');
  await ensurePrivateDirectory(targets);
  for (const entry of await readdir(targets, { withFileTypes: true })) {
    if (!entry.isDirectory()) throw new Error('Target state must contain only local directories');
    if (entry.name === config.target) continue;
    const published = await readPublishedState(join(targets, entry.name));
    if (published?.cached.identity.alias.toLowerCase() === config.ssh.alias.toLowerCase()) {
      throw new Error(`SSH alias ${config.ssh.alias} already belongs to target ${entry.name}`);
    }
  }
  const state = join(targets, config.target);
  const generations = join(state, 'generations');
  await ensurePrivateDirectory(state);
  await ensurePrivateDirectory(generations);
  connectionSchema.parse(connection);
  if (knownHosts.trim() !== `${config.ssh.alias} ${connection.hostKey}`) throw new Error('Pinned host key does not match connection metadata');
  const generation = join(generations, randomUUID());
  await ensurePrivateDirectory(generation);
  const publication = `Include ${quoteSshPath(join(generation, 'ssh_config'))}\n`;
  let published = false;
  try {
    await atomicWrite(join(generation, 'known_hosts'), knownHosts);
    await atomicWrite(join(generation, 'connection.json'), `${JSON.stringify({ ...metadata, ...connection, identity: connectionIdentity(config) }, null, 2)}\n`);
    await atomicWrite(join(generation, 'ssh_config'), renderConnection(config, connection, directory, await realpath(homeDirectory), join(generation, 'known_hosts')));
    await options.beforePublish?.();
    await atomicWrite(join(state, 'ssh_config'), publication);
    published = true;
  } finally {
    // Published generations remain immutable so readers of the previous include stay coherent.
    if (!published) {
      // A write can commit before its temporary-file cleanup reports an error.
      const active = await readRegularFile(join(state, 'ssh_config')).catch((error: NodeJS.ErrnoException) => {
        if (error.code === 'ENOENT') return undefined;
        throw error;
      });
      if (active !== publication) await rm(generation, { recursive: true, force: true });
    }
  }
}

export async function publishConnectionInclude(directory: string): Promise<void> {
  await atomicWrite(join(directory, '.state/ssh_config'), `Include ${quoteSshPath(join(directory, '.state/targets/*/ssh_config'))}\n`);
}

export async function readCachedConnection(directory: string, config: Config, homeDirectory: string): Promise<Connection> {
  return withStateLock(directory, async canonical => {
    const targets = join(canonical, '.state/targets');
    if (!(await lstat(targets)).isDirectory()) throw new Error('Target state must be a local directory');
    const published = await readPublishedState(join(targets, config.target));
    if (!published) throw new Error('No published connection; rebuild the selected target');
    const { cached, generation, sshConfig, knownHosts } = published;
    const identity = connectionIdentity(config);
    if (Object.entries(identity).some(([key, value]) => cached.identity[key as keyof typeof identity] !== value)) {
      throw new Error(`Target ${config.target} identity changed; rebuild the selected target before connecting`);
    }
    const expected = renderConnection(config, cached, canonical, await realpath(homeDirectory), join(generation, 'known_hosts'));
    if (sshConfig !== expected || knownHosts.trim() !== `${config.ssh.alias} ${cached.hostKey}`) throw new Error('Published connection files disagree; rebuild the selected target');
    return connectionSchema.parse(cached);
  });
}
