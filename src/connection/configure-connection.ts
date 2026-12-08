import { constants } from 'node:fs';
import { copyFile, lstat, mkdir, readFile, realpath } from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { ConfigSchema, type Config } from '../config/schemas.js';
import type { Connection } from '../remote/schemas.js';
import { expandHome } from '../files/expand-home.js';
import { atomicWrite } from '../files/atomic-write.js';
import { ensurePrivateDirectory, withStateLock } from '../files/with-state-lock.js';
import { publishConnectionInclude, quoteSshPath, writeTargetConnection } from './connection-state.js';

export async function configureConnection(options: {
  directory: string;
  homeDirectory: string;
  config: Config;
  connection: Connection;
  validateBeforePublish?: () => Promise<void>;
}): Promise<void> {
  ConfigSchema.parse(options.config);
  await mkdir(options.directory, { recursive: true });
  await withStateLock(options.directory, async directory => {
    const sshDirectory = join(options.homeDirectory, '.ssh');
    if ([directory, sshDirectory].some(path => /[\x00-\x1f\x7f]/.test(path))) throw new Error('SSH state paths must not contain control characters');
    await ensurePrivateDirectory(sshDirectory);
    const generatedPath = join(directory, '.state/ssh_config');
    const globalPath = join(sshDirectory, 'config');
    const existing = await readFile(globalPath, 'utf8').catch((error: NodeJS.ErrnoException) => {
      if (error.code === 'ENOENT') return '';
      throw error;
    });
    const include = `Include ${quoteSshPath(generatedPath)}`;
    const includePaths = existing.split('\n').flatMap(line => /^\s*Include\s+/i.test(line)
      ? (line.replace(/^\s*Include\s+/i, '').match(/"(?:\\.|[^"\\])*"|[^\s]+/g) ?? []) : []);
    const resolvedIncludes = await Promise.all(includePaths.map(async path => {
      const unquoted = path.replace(/^"|"$/g, '').replace(/\\(["\\])/g, '$1').replaceAll('%%', '%');
      const expanded = expandHome(unquoted, options.homeDirectory, sshDirectory);
      const parent = await realpath(dirname(expanded)).catch(() => dirname(expanded));
      return resolve(parent, expanded.slice(dirname(expanded).length + 1));
    }));
    const alreadyIncluded = resolvedIncludes.includes(generatedPath);
    const aliases = existing.split('\n').flatMap(line => /^\s*Host\s+/i.test(line) ? line.trim().split(/\s+/).slice(1) : []);
    if (aliases.some(alias => alias.toLowerCase() === options.config.ssh.alias.toLowerCase())) throw new Error(`SSH alias already exists: ${options.config.ssh.alias}`);
    if (!alreadyIncluded) {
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
    await writeTargetConnection({
      directory, homeDirectory: options.homeDirectory, config: options.config, connection: options.connection,
      beforePublish: async () => {
        await options.validateBeforePublish?.();
        await publishConnectionInclude(directory);
        if (!alreadyIncluded) await atomicWrite(globalPath, `${include}\n${existing}`);
      },
    });
  });
}
