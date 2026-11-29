import { access, readFile, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { createWorkspaceService } from '../src/service/create-workspace-service.js';
import { RemoteOperation, type RemoteRequest } from '../src/remote/schemas.js';
import { createWorkspaceFixture } from './helpers/create-workspace-fixture.js';

const directories: string[] = [];
afterEach(async () => { for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true }); });

describe('workspace rebuild', () => {
  it('fails doctor when the remote workspace is absent or not ready', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const service = createWorkspaceService({
      directory: fixture.directory, homeDirectory: fixture.home, environment: { LOCAL_TOKEN: 'existing-token' },
      run: async () => ({ stdout: '', stderr: '' }), interactive: async () => {},
      remote: async () => ({ workspace: null, checks: [{ name: 'workspace', ok: false, detail: 'workspace absent' }] }),
      confirm: async () => false, progress: () => {},
    });
    await expect(service.doctor()).rejects.toThrow('Workspace health checks failed');
  });

  it('shows status without resolving development credentials', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const calls: RemoteRequest[] = [];
    const service = createWorkspaceService({
      directory: fixture.directory, homeDirectory: fixture.home, environment: {},
      run: async () => { throw new Error('credentials must not be read for status'); }, interactive: async () => {},
      remote: async request => { calls.push(request); return { workspace: null }; },
      confirm: async () => false, progress: () => {},
    });
    await expect(service.status()).resolves.toEqual({ workspace: null });
    expect(calls.map(call => call.operation)).toEqual([RemoteOperation.STATUS]);
  });

  it('does not bootstrap the host when confirmation is declined', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const calls: RemoteRequest[] = [];
    const service = createWorkspaceService({
      directory: fixture.directory, homeDirectory: fixture.home, environment: {},
      run: async () => ({ stdout: '', stderr: '' }), interactive: async () => {},
      remote: async request => { calls.push(request); return {}; },
      confirm: async () => false, progress: () => {},
    });
    await expect(service.bootstrap(false)).rejects.toThrow('Canceled');
    expect(calls).toEqual([]);
  });

  it('does not contact Incus when the supplied GitHub credential cannot access Pi configuration', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const calls: RemoteRequest[] = [];
    const service = createWorkspaceService({
      directory: fixture.directory, homeDirectory: fixture.home, environment: { LOCAL_TOKEN: 'expired-token' },
      run: async request => {
        if (request.command === 'gh') throw new Error('authentication rejected');
        return { stdout: '', stderr: '' };
      },
      interactive: async () => {},
      remote: async request => { calls.push(request); return { ready: true }; },
      confirm: async () => true, progress: () => {},
    });
    await expect(service.rebuild(true)).rejects.toThrow('Cannot access the Pi configuration repository');
    expect(calls).toEqual([]);
  });

  it('does not delete anything when the user cancels after preflight', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const calls: RemoteRequest[] = [];
    const service = createWorkspaceService({
      directory: fixture.directory, homeDirectory: fixture.home, environment: { LOCAL_TOKEN: 'local-existing-token' },
      run: async () => ({ stdout: '', stderr: '' }), interactive: async () => {},
      remote: async request => { calls.push(request); return { ready: true }; },
      confirm: async () => false, progress: () => {},
    });
    await expect(service.rebuild(false)).rejects.toThrow('Canceled');
    expect(calls.map(call => call.operation)).toEqual([RemoteOperation.PREFLIGHT]);
    expect(calls[0]?.credentials).toBeUndefined();
    await expect(access(join(fixture.directory, '.state'))).rejects.toThrow();
  });

  it('reuses credentials, preserves local changes, and reports ready only after Rex answers', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const calls: RemoteRequest[] = [];
    const processes: string[][] = [];
    const progress: string[] = [];
    const service = createWorkspaceService({
      directory: fixture.directory, homeDirectory: fixture.home, environment: { LOCAL_TOKEN: 'local-existing-token' },
      run: async request => { processes.push([request.command, ...request.args]); return { stdout: '{}', stderr: '' }; },
      interactive: async () => {},
      remote: async request => {
        calls.push(request);
        if (request.operation === RemoteOperation.PREFLIGHT) return { ready: true };
        return { ipv4: '10.93.0.2', hostKey: 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEhost', piCommit: 'a'.repeat(40) };
      },
      confirm: async () => true, progress: message => { progress.push(message); },
    });
    await expect(service.rebuild(false)).resolves.toEqual({ ready: true, address: 'ssh://dino-workspace', piCommit: 'a'.repeat(40) });
    expect(calls.map(call => call.operation)).toEqual([RemoteOperation.PREFLIGHT, RemoteOperation.REBUILD]);
    expect(calls[1]?.credentials?.environment).toEqual({ GH_TOKEN: 'local-existing-token' });
    expect(calls[1]?.nixFiles?.map(file => file.path)).toContain('flake.lock');
    expect(processes).toEqual([
      ['gh', 'api', '--hostname', 'github.com', '--silent', 'repos/example/pi-config/branches/main'],
      ['rex', 'version'],
      ['rex', '-S', 'ssh://dino-workspace', 'ls', '--json'],
    ]);
    expect(progress.join('\n')).not.toContain('local-existing-token');
    expect(await readFile(join(fixture.directory, '.state', 'connection.json'), 'utf8')).not.toContain('local-existing-token');
    expect(await readFile(join(fixture.directory, 'dino.json'), 'utf8')).not.toContain('local-existing-token');
  });

  it('stops before deletion when a local credential source is missing', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const calls: RemoteRequest[] = [];
    const service = createWorkspaceService({
      directory: fixture.directory, homeDirectory: fixture.home, environment: {},
      run: async () => ({ stdout: '', stderr: '' }), interactive: async () => {},
      remote: async request => { calls.push(request); return { ready: true }; },
      confirm: async () => true, progress: () => {},
    });
    await expect(service.rebuild(true)).rejects.toThrow();
    expect(calls).toEqual([]);
  });
});
