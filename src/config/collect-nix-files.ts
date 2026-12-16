import { constants } from 'node:fs';
import { lstat, open, readdir, realpath } from 'node:fs/promises';
import { join, posix } from 'node:path';
import type { NixFile } from './schemas.js';

export async function collectNixFiles(directory: string, sensitiveSources?: ReadonlySet<string>): Promise<NixFile[]> {
  const workspace = join(await realpath(directory), 'workspace');
  if (!(await lstat(workspace)).isDirectory()) throw new Error('Workspace must be a directory, not a symlink');
  const files: NixFile[] = [];
  const visit = async (relativeDirectory: string): Promise<void> => {
    const entries = await readdir(join(workspace, relativeDirectory), { withFileTypes: true });
    for (const entry of entries) {
      if (entry.name === '.git' || entry.name === '.state') continue;
      const relativePath = posix.join(relativeDirectory, entry.name);
      if (entry.isSymbolicLink()) throw new Error('Workspace symlinks are not allowed');
      if (entry.isDirectory()) {
        await visit(relativePath);
        continue;
      }
      if (!entry.name.endsWith('.nix') && entry.name !== 'flake.lock') continue;
      if (!entry.isFile()) throw new Error('Nix sources must be regular files');
      if (/[\x00-\x1f\x7f\\]/.test(relativePath)) throw new Error('Invalid Nix source filename');
      const source = join(workspace, relativePath);
      if (sensitiveSources?.has(source)) throw new Error('Cannot upload a sensitive source as a toolbox file');
      const handle = await open(source, constants.O_RDONLY | constants.O_NOFOLLOW);
      try {
        files.push({ path: relativePath, content: (await handle.readFile()).toString('base64') });
      } finally {
        await handle.close();
      }
    }
  };
  await visit('');
  if (!files.some((file) => file.path === 'flake.nix') || !files.some((file) => file.path === 'flake.lock')) {
    throw new Error('Workspace requires both flake.nix and flake.lock');
  }
  return files.sort((left, right) => left.path.localeCompare(right.path, 'en'));
}
