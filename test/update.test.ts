import { readFile, rm, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { createWorkspaceService } from '../src/service/create-workspace-service.js';
import { saveLockfile } from '../src/config/save-lockfile.js';
import { RemoteOperation, type RemoteRequest } from '../src/remote/schemas.js';
import { createWorkspaceFixture } from './helpers/create-workspace-fixture.js';

const directories: string[] = [];
afterEach(async () => { for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true }); });

describe('explicit toolbox updates', () => {
  it('serializes concurrent shared lockfile replacements and preserves the winning update', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const path = join(fixture.directory, 'workspace/flake.lock');
    const original = await readFile(path, 'utf8');
    const updates = [`${original}\n`, `${original}\n\n`];
    const results = await Promise.allSettled(updates.map(updated => saveLockfile(fixture.directory, original, updated)));
    expect(results.filter(result => result.status === 'fulfilled')).toHaveLength(1);
    expect(results.filter(result => result.status === 'rejected')).toHaveLength(1);
    const winner = results.findIndex(result => result.status === 'fulfilled');
    expect(await readFile(path, 'utf8')).toBe(updates[winner]);
    const saved = results[winner]!;
    if (saved.status !== 'fulfilled') throw new Error('Expected one successful update');
    expect(await readFile(saved.value, 'utf8')).toBe(original);
  });

  it('updates the local lockfile with a backup, without deploying or transferring credentials', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const path = join(fixture.directory, 'workspace', 'flake.lock');
    const original = await readFile(path, 'utf8');
    const updated = `${original}\n`;
    const calls: RemoteRequest[] = [];
    const service = createWorkspaceService({ target: 'vps',
      directory: fixture.directory, homeDirectory: fixture.home, environment: {},
      run: async () => { throw new Error('No local credentials are needed'); }, interactive: async () => {},
      remote: async request => { calls.push(request); return { lock: Buffer.from(updated).toString('base64') }; },
      confirm: async () => false, progress: () => {},
    });
    const result = await service.update();
    expect(calls.map(call => call.operation)).toEqual([RemoteOperation.UPDATE]);
    expect(calls[0]?.credentials).toBeUndefined();
    expect(await readFile(path, 'utf8')).toBe(updated);
    expect(await readFile(result.backup, 'utf8')).toBe(original);
  });

  it('rejects malformed remote lockfiles before replacing anything', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const path = join(fixture.directory, 'workspace', 'flake.lock');
    const original = await readFile(path, 'utf8');
    await expect(saveLockfile(fixture.directory, original, 'invalid')).rejects.toThrow('invalid JSON');
    expect(await readFile(path, 'utf8')).toBe(original);
  });

  it('refuses a lockfile whose root node does not exist', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const path = join(fixture.directory, 'workspace', 'flake.lock');
    const original = await readFile(path, 'utf8');
    await expect(saveLockfile(fixture.directory, original, JSON.stringify({ version: 7, root: 'missing', nodes: {} }))).rejects.toThrow('root node is missing');
    expect(await readFile(path, 'utf8')).toBe(original);
  });

  it('preserves local source edits made while the remote update runs', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const path = join(fixture.directory, 'workspace', 'flake.lock');
    const original = await readFile(path, 'utf8');
    const service = createWorkspaceService({ target: 'vps',
      directory: fixture.directory, homeDirectory: fixture.home, environment: {},
      run: async () => ({ stdout: '', stderr: '' }), interactive: async () => {},
      remote: async () => {
        const source = join(fixture.directory, 'workspace', 'flake.nix');
        await writeFile(source, `${await readFile(source, 'utf8')}\n# concurrent local edit\n`);
        return { lock: Buffer.from(original).toString('base64') };
      },
      confirm: async () => true, progress: () => {},
    });
    await expect(service.update()).rejects.toThrow('configuration changed during update');
    expect(await readFile(path, 'utf8')).toBe(original);
  });
});
