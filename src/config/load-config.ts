import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { ConfigSchema, type Config } from './schemas.js';

export async function loadConfig(directory: string): Promise<Config> {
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
  const result = ConfigSchema.safeParse(input);
  if (!result.success) {
    const issues = result.error.issues.map((issue) => {
      const path = issue.path.join('.') || 'configuration';
      const message = issue.code === 'unrecognized_keys' ? 'Unknown fields are not allowed' : issue.message;
      return `${path}: ${message}`;
    });
    throw new Error(`Invalid dino.json fields: ${issues.join('; ')}`);
  }
  return result.data;
}
