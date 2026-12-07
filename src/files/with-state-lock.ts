import { randomUUID } from 'node:crypto';
import { lstat, mkdir, mkdtemp, readdir, realpath, rename, rm, rmdir, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { setTimeout } from 'node:timers/promises';

export async function ensurePrivateDirectory(directory: string): Promise<void> {
  await mkdir(directory, { recursive: true, mode: 0o700 });
  if (!(await lstat(directory)).isDirectory()) throw new Error(`State must be a directory, not a symlink: ${directory}`);
}

async function releaseLock(lock: string, owner: string): Promise<void> {
  await unlink(join(lock, owner)).catch((error: NodeJS.ErrnoException) => {
    if (error.code !== 'ENOENT') throw error;
  });
  // A contender can atomically replace the empty directory before this removal.
  await rmdir(lock).catch((error: NodeJS.ErrnoException) => {
    if (!['ENOENT', 'ENOTEMPTY', 'EEXIST'].includes(error.code ?? '')) throw error;
  });
}

async function recoverDeadOwner(lock: string): Promise<void> {
  const entries = await readdir(lock).catch((error: NodeJS.ErrnoException) => {
    if (error.code === 'ENOENT') return [];
    throw error;
  });
  if (entries.length === 0) return;
  const owner = entries[0]!;
  const match = /^owner-([1-9][0-9]*)-[a-f0-9-]{36}$/.exec(owner);
  if (entries.length !== 1 || !match || Number(match[1]) > 2 ** 31 - 1) throw new Error(`Invalid local write lock: ${lock}`);
  try { process.kill(Number(match[1]), 0); } catch (error) {
    if (error instanceof Error && 'code' in error && error.code === 'ESRCH') await releaseLock(lock, owner);
    else if (!(error instanceof Error && 'code' in error && error.code === 'EPERM')) throw error;
  }
}

export async function withStateLock<T>(directory: string, operation: (canonicalDirectory: string) => Promise<T>): Promise<T> {
  const canonical = await realpath(directory);
  const state = join(canonical, '.state');
  await ensurePrivateDirectory(state);
  const lock = join(state, 'write.lock');
  const staged = await mkdtemp(join(state, '.write-lock-'));
  const owner = `owner-${process.pid}-${randomUUID()}`;
  let acquired = false;
  try {
    await writeFile(join(staged, owner), '', { flag: 'wx', mode: 0o600 });
    const deadline = Date.now() + 30_000;
    while (!acquired) {
      try {
        // Publish the owner and lock together so a crashed process never leaves an ownerless lock.
        await rename(staged, lock);
        acquired = true;
      } catch (error) {
        if (!(error instanceof Error) || !('code' in error) || !['EEXIST', 'ENOTEMPTY'].includes(String(error.code))) throw error;
        await recoverDeadOwner(lock);
        if (Date.now() >= deadline) throw new Error(`Timed out waiting for local write lock: ${lock}`);
        await setTimeout(20);
      }
    }
    return await operation(canonical);
  } finally {
    if (acquired) await releaseLock(lock, owner);
    await rm(staged, { recursive: true, force: true });
  }
}
