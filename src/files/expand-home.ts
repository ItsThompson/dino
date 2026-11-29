import { join, resolve } from 'node:path';

export function expandHome(path: string, homeDirectory: string, baseDirectory = process.cwd()): string {
  if (path === '~') return homeDirectory;
  if (path.startsWith('~/')) return join(homeDirectory, path.slice(2));
  return resolve(baseDirectory, path);
}
