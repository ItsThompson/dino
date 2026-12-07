import { lstat, readFile, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { z } from 'zod';
import { atomicWrite } from '../files/atomic-write.js';
import { withStateLock } from '../files/with-state-lock.js';
import { connectionSchema } from '../remote/schemas.js';
import { publishConnectionInclude, writeTargetConnection } from '../connection/connection-state.js';
import { RecipeSchema, resolveTarget } from './recipe-schema.js';
import { convertLegacyRecipe, MigrationBackupSchema } from './migration-schema.js';
import { validateLegacyConnection } from './validate-legacy-connection.js';

async function readOptional(path: string): Promise<string | undefined> {
  try {
    if (!(await lstat(path)).isFile()) throw new Error(`Migration requires a regular file: ${path}`);
    return await readFile(path, 'utf8');
  } catch (error) {
    if (error instanceof Error && 'code' in error && error.code === 'ENOENT') return undefined;
    throw error;
  }
}

export async function migrateConfig(directory: string, homeDirectory: string): Promise<{ migrated: boolean; backup?: string }> {
  return withStateLock(directory, async canonical => {
    const configPath = join(canonical, 'dino.json');
    const state = join(canonical, '.state');
    const backupPath = join(state, 'migration-v2.backup.json');
    const completePath = join(state, 'migration-v2.complete');
    const current = await readOptional(configPath);
    if (!current) throw new Error('Cannot read dino.json in the configuration directory');
    let currentInput: unknown;
    try { currentInput = JSON.parse(current); } catch { throw new Error('dino.json must contain valid JSON'); }
    const currentRecipe = RecipeSchema.safeParse(currentInput);
    const savedBackup = await readOptional(backupPath);
    if (currentRecipe.success && (!savedBackup || await readOptional(completePath) === 'complete\n')) return { migrated: false, ...(savedBackup ? { backup: backupPath } : {}) };

    const backup = savedBackup ? MigrationBackupSchema.parse(JSON.parse(savedBackup)) : {
      config: current,
      connection: await readOptional(join(state, 'connection.json')),
      knownHosts: await readOptional(join(state, 'known_hosts')),
      sshConfig: await readOptional(join(state, 'ssh_config')),
    };
    let recipe;
    try { recipe = convertLegacyRecipe(JSON.parse(backup.config)); } catch {
      throw new Error('Migration requires a valid version 1 configuration without unknown fields');
    }
    const serialized = `${JSON.stringify(recipe, null, 2)}\n`;
    if (current !== backup.config && current !== serialized) throw new Error('Configuration changed since migration began; restore the migration backup before retrying');
    const present = [backup.connection, backup.knownHosts, backup.sshConfig].filter(value => value !== undefined).length;
    if (present !== 0 && present !== 3) throw new Error('Incomplete legacy connection state; restore all three files before migration');
    const connection = backup.connection ? z.looseObject(connectionSchema.shape).parse(JSON.parse(backup.connection)) : undefined;
    const config = resolveTarget(recipe, 'vps');
    if (connection && backup.knownHosts?.trim() !== `${config.ssh.alias} ${connection.hostKey}`) {
      throw new Error('Legacy pinned host key differs from connection metadata; migration stopped');
    }
    if (connection) await validateLegacyConnection(backup.sshConfig!, config, connection, canonical, homeDirectory);
    if (!savedBackup) await atomicWrite(backupPath, `${JSON.stringify(backup, null, 2)}\n`);
    try {
      if (connection) {
        await writeTargetConnection({ directory: canonical, homeDirectory, config, connection, metadata: connection, knownHosts: backup.knownHosts! });
      }
      // The include becomes active only after the complete VPS connection exists.
      await publishConnectionInclude(canonical);
      await atomicWrite(configPath, serialized);
      await atomicWrite(completePath, 'complete\n');
    } catch (error) {
      await atomicWrite(configPath, backup.config);
      if (backup.sshConfig === undefined) await rm(join(state, 'ssh_config'), { force: true });
      else await atomicWrite(join(state, 'ssh_config'), backup.sshConfig);
      throw error;
    }
    return { migrated: true, backup: backupPath };
  });
}
