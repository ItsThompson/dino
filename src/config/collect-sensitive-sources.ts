import { realpath } from 'node:fs/promises';
import { expandHome } from '../files/expand-home.js';
import type { Config } from './schemas.js';

export interface CollectionContext {
  canonicalDirectory: string;
  canonicalHome: string;
  sensitiveSources: ReadonlySet<string>;
}

export async function collectSensitiveSources(config: Config, directory: string, homeDirectory: string): Promise<Set<string>> {
  const sources = [
    ...Object.values(config.credentials.environment),
    ...config.credentials.files.map(file => file.source),
  ];
  const paths = [config.ssh.identityFile, ...sources.flatMap(source => source.type === 'file' ? [source.path] : [])];
  const resolved = await Promise.all(paths.map(async path => {
    const expanded = expandHome(path, homeDirectory, directory);
    try {
      return await realpath(expanded);
    } catch (error) {
      if (error instanceof Error && 'code' in error && (error.code === 'ENOENT' || error.code === 'ENOTDIR')) return expanded;
      throw new Error('Cannot inspect a configured sensitive source');
    }
  }));
  return new Set(resolved);
}

export async function resolveCollectionContext(
  config: Config,
  directory: string,
  homeDirectory: string,
): Promise<CollectionContext> {
  const [canonicalDirectory, canonicalHome] = await Promise.all([
    realpath(directory),
    realpath(homeDirectory),
  ]);
  const sensitiveSources = await collectSensitiveSources(config, canonicalDirectory, canonicalHome);
  return { canonicalDirectory, canonicalHome, sensitiveSources };
}
