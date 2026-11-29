import { randomUUID } from 'node:crypto';
import { mkdir, lstat, readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { z } from 'zod';
import { atomicWrite } from '../files/atomic-write.js';
import { parseJsonResponse } from '../remote/parse-json-response.js';

export async function saveLockfile(directory: string, original: string, updated: string): Promise<string> {
  z.object({ version: z.literal(7), root: z.string(), nodes: z.record(z.string(), z.record(z.string(), z.json())) })
    .refine(lock => Object.hasOwn(lock.nodes, lock.root), 'Lockfile root node is missing')
    .parse(parseJsonResponse(updated));
  const lockPath = join(directory, 'workspace', 'flake.lock');
  if (await readFile(lockPath, 'utf8') !== original) throw new Error('The local lockfile changed during update; it was not replaced');
  const state = join(directory, '.state');
  await mkdir(state, { recursive: true, mode: 0o700 });
  if (!(await lstat(state)).isDirectory()) throw new Error('Configuration state must be a directory, not a symlink');
  const backup = join(state, `flake.lock.${randomUUID()}.backup`);
  await atomicWrite(backup, original);
  await atomicWrite(lockPath, updated);
  return backup;
}
