import { lstat, readFile } from 'node:fs/promises';
import { join } from 'node:path';
import type { Config } from './schemas.js';
import { RecipeSchema, resolveTarget, type Recipe } from './recipe-schema.js';

export async function loadConfig(directory: string, target: string): Promise<Config> {
  if (!target) throw new Error('Select a target with --target <name>');
  return resolveTarget(await loadRecipe(directory), target);
}

export async function loadRecipe(directory: string): Promise<Recipe> {
  let text: string;
  try {
    text = await readFile(join(directory, 'dino.json'), 'utf8');
  } catch {
    throw new Error('Cannot read dino.json in the configuration directory');
  }
  let input: unknown;
  try {
    input = JSON.parse(text);
  } catch {
    throw new Error('dino.json must contain valid JSON');
  }
  if (typeof input === 'object' && input !== null && 'version' in input && input.version === 1) {
    throw new Error('Version 1 configuration requires the local dino migrate command');
  }
  const result = RecipeSchema.safeParse(input);
  if (!result.success) {
    const issues = result.error.issues.map((issue) => {
      const path = issue.path.join('.') || 'configuration';
      const message = issue.code === 'unrecognized_keys' ? 'Unknown fields are not allowed' : issue.message;
      return `${path}: ${message}`;
    });
    throw new Error(`Invalid dino.json fields: ${issues.join('; ')}`);
  }
  const backup = await lstat(join(directory, '.state/migration-v2.backup.json')).catch((error: NodeJS.ErrnoException) => {
    if (error.code === 'ENOENT') return undefined;
    throw error;
  });
  if (backup) {
    const complete = await readFile(join(directory, '.state/migration-v2.complete'), 'utf8').catch((error: NodeJS.ErrnoException) => {
      if (error.code === 'ENOENT') return undefined;
      throw error;
    });
    if (complete !== 'complete\n') throw new Error('Local migration is incomplete; run dino migrate before using a target');
  }
  return result.data;
}
