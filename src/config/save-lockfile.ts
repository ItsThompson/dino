import { randomUUID } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { z } from 'zod';
import { atomicWrite } from '../files/atomic-write.js';
import { withStateLock } from '../files/with-state-lock.js';
import { parseJsonResponse } from '../remote/parse-json-response.js';

export async function saveLockfile(directory: string, original: string, updated: string): Promise<string> {
  z.object({ version: z.literal(7), root: z.string(), nodes: z.record(z.string(), z.record(z.string(), z.json())) })
    .refine(lock => Object.hasOwn(lock.nodes, lock.root), 'Lockfile root node is missing')
    .parse(parseJsonResponse(updated));
  return withStateLock(directory, async canonical => {
    const lockPath = join(canonical, 'workspace', 'flake.lock');
    if (await readFile(lockPath, 'utf8') !== original) throw new Error('The local lockfile changed during update; it was not replaced');
    const backup = join(canonical, '.state', `flake.lock.${randomUUID()}.backup`);
    await atomicWrite(backup, original);
    await atomicWrite(lockPath, updated);
    return backup;
  });
}
