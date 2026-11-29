import { constants } from 'node:fs';
import { copyFile, lstat, mkdir, readFile, realpath } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import type { Config } from '../config/schemas.js';
import type { Connection } from '../remote/schemas.js';
import { expandHome } from '../files/expand-home.js';
import { atomicWrite } from '../files/atomic-write.js';

export async function configureConnection(options: {
  directory: string;
  homeDirectory: string;
  config: Config;
  connection: Connection;
}): Promise<void> {
  const state = resolve(options.directory, '.state');
  const sshDirectory = join(options.homeDirectory, '.ssh');
  if ([state, sshDirectory].some(path => /[\x00-\x1f\x7f]/.test(path))) throw new Error('SSH state paths must not contain control characters');
  for (const directory of [state, sshDirectory]) {
    await mkdir(directory, { recursive: true, mode: 0o700 });
    if ((await lstat(directory)).isSymbolicLink()) throw new Error(`Refusing a symlink for SSH state: ${directory}`);
  }
  const configDirectory = await realpath(options.directory);
  const quotePath = (path: string) => `"${path.replaceAll('\\', '\\\\').replaceAll('"', '\\"').replaceAll('%', '%%')}"`;
  const generatedPath = join(state, 'ssh_config');
  const knownHostsPath = join(state, 'known_hosts');
  const globalPath = join(sshDirectory, 'config');
  const existing = await readFile(globalPath, 'utf8').catch((error: NodeJS.ErrnoException) => {
    if (error.code === 'ENOENT') return '';
    throw error;
  });
  const include = `Include ${quotePath(generatedPath)}`;
  const alreadyIncluded = existing.split('\n').includes(include);
  if (!alreadyIncluded) {
    const declaredAliases = existing.split('\n').flatMap(line => /^\s*Host\s+/i.test(line) ? line.trim().split(/\s+/).slice(1) : []);
    if (declaredAliases.includes(options.config.ssh.alias)) throw new Error(`SSH alias already exists: ${options.config.ssh.alias}`);
    const current = await lstat(globalPath).catch((error: NodeJS.ErrnoException) => {
      if (error.code === 'ENOENT') return undefined;
      throw error;
    });
    if (current && !current.isFile()) throw new Error(`Add ${include} to your SSH configuration manually; dino does not replace symlinks`);
    if (current) {
      await copyFile(globalPath, `${globalPath}.dino-backup`, constants.COPYFILE_EXCL).catch((error: NodeJS.ErrnoException) => {
        if (error.code !== 'EEXIST') throw error;
      });
    }
  }
  await atomicWrite(knownHostsPath, `${options.config.ssh.alias} ${options.connection.hostKey}\n`);
  await atomicWrite(generatedPath, [
    `Host ${options.config.ssh.alias}`,
    `  HostName ${options.connection.ipv4}`,
    `  User ${options.config.user}`,
    `  ProxyJump ${options.config.host}`,
    `  IdentityFile ${quotePath(expandHome(options.config.ssh.identityFile, options.homeDirectory, configDirectory))}`,
    '  IdentitiesOnly yes',
    `  UserKnownHostsFile ${quotePath(knownHostsPath)}`,
    `  HostKeyAlias ${options.config.ssh.alias}`,
    '  StrictHostKeyChecking yes',
    '  ForwardAgent no',
    '',
  ].join('\n'));
  if (!alreadyIncluded) await atomicWrite(globalPath, `${include}\n${existing}`);
}
