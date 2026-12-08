import { access, readFile, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { createWorkspaceService } from '../src/service/create-workspace-service.js';
import { ProgressStage, RebuildStatus, RemoteOperation, type RemoteRequest } from '../src/remote/schemas.js';
import { createWorkspaceFixture } from './helpers/create-workspace-fixture.js';
import { readPublishedConnection } from './helpers/read-published-connection.js';
import { createRebuildSnapshot } from './helpers/create-rebuild-snapshot.js';

const directories: string[] = [];
afterEach(async () => { for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true }); });

describe('workspace rebuild', () => {
  it('fails doctor when the remote workspace is absent or not ready', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const service = createWorkspaceService({ target: 'vps',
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
    const service = createWorkspaceService({ target: 'vps',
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
    const service = createWorkspaceService({ target: 'vps',
      directory: fixture.directory, homeDirectory: fixture.home, environment: {},
      run: async () => ({ stdout: '', stderr: '' }), interactive: async () => {},
      remote: async request => { calls.push(request); return {}; },
      confirm: async () => false, progress: () => {},
    });
    await expect(service.bootstrap(false)).rejects.toThrow('Canceled');
    expect(calls).toEqual([]);
  });

  it('only checks rebuild status when the local Pi source is missing', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    await rm(join(fixture.home, '.pi/agent'), { recursive: true });
    const calls: RemoteRequest[] = [];
    const service = createWorkspaceService({ target: 'vps',
      directory: fixture.directory, homeDirectory: fixture.home, environment: { LOCAL_TOKEN: 'existing-token' },
      run: async () => ({ stdout: '', stderr: '' }),
      interactive: async () => {},
      remote: async request => { calls.push(request); return { rebuild: null }; },
      confirm: async () => true, progress: () => {},
    });
    await expect(service.rebuild(true)).rejects.toThrow();
    expect(calls.map(call => call.operation)).toEqual([RemoteOperation.REBUILD_STATUS]);
  });

  it('does not delete anything when the user cancels after preflight', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const calls: RemoteRequest[] = [];
    const confirmations: string[] = [];
    const service = createWorkspaceService({ target: 'vps',
      directory: fixture.directory, homeDirectory: fixture.home, environment: { LOCAL_TOKEN: 'local-existing-token' },
      run: async () => ({ stdout: '', stderr: '' }), interactive: async () => {},
      remote: async request => {
        calls.push(request);
        return request.operation === RemoteOperation.REBUILD_STATUS ? { rebuild: null } : { ready: true };
      },
      confirm: async message => { confirmations.push(message); return false; }, progress: () => {},
    });
    await expect(service.rebuild(false)).rejects.toThrow('Canceled');
    expect(confirmations).toEqual(['Continue with rebuilding target vps (dino/workspace)?']);
    expect(calls.map(call => call.operation)).toEqual([RemoteOperation.REBUILD_STATUS, RemoteOperation.PREFLIGHT]);
    expect(calls.every(call => call.credentials === undefined)).toBe(true);
    await expect(access(join(fixture.directory, '.state/targets'))).rejects.toThrow();
  });

  it('reuses credentials, preserves local changes, and reports ready only after Rex answers', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const calls: RemoteRequest[] = [];
    const processes: string[][] = [];
    const progress: string[] = [];
    const service = createWorkspaceService({ target: 'vps',
      directory: fixture.directory, homeDirectory: fixture.home, environment: { LOCAL_TOKEN: 'local-existing-token' },
      run: async request => { processes.push([request.command, ...request.args]); return { stdout: '{}', stderr: '' }; },
      interactive: async () => {},
      remote: async request => {
        calls.push(request);
        if (request.operation === RemoteOperation.REBUILD_STATUS) {
          return { rebuild: calls.some(call => call.operation === RemoteOperation.REBUILD)
            ? createRebuildSnapshot({ status: RebuildStatus.SUCCEEDED, stage: ProgressStage.COMPLETE }) : null };
        }
        if (request.operation === RemoteOperation.PREFLIGHT) return { ready: true };
        return { ipv4: '10.93.0.2', hostKey: 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEhost', runId: 'a'.repeat(32) };
      },
      confirm: async () => true, progress: message => { progress.push(message); },
    });
    await expect(service.rebuild(false)).resolves.toEqual({ ready: true, address: 'ssh://dino-workspace' });
    expect(calls.map(call => call.operation)).toEqual([RemoteOperation.REBUILD_STATUS, RemoteOperation.PREFLIGHT, RemoteOperation.REBUILD, RemoteOperation.REBUILD_STATUS]);
    expect(calls[2]?.credentials?.environment).toEqual({ GH_TOKEN: 'local-existing-token' });
    expect(calls[2]?.nixFiles?.map(file => file.path)).toContain('flake.lock');
    expect(calls[2]?.configFiles).toEqual([
      { destination: '.pi/agent/settings.json', content: Buffer.from('{"local":true}').toString('base64'), mode: 0o644 },
    ]);
    expect(calls[1]?.configFiles).toEqual(calls[2]?.configFiles);
    expect(processes).toEqual([
      ['rex', 'version'],
      ['rex', '-S', 'ssh://dino-workspace', 'ls', '--json'],
    ]);
    expect(progress.join('\n')).not.toContain('local-existing-token');
    expect(JSON.stringify((await readPublishedConnection(fixture.directory, 'vps')).metadata)).not.toContain('local-existing-token');
    expect(await readFile(join(fixture.directory, 'dino.json'), 'utf8')).not.toContain('local-existing-token');
  });

  it('stops before deletion when a local credential source is missing', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const calls: RemoteRequest[] = [];
    const service = createWorkspaceService({ target: 'vps',
      directory: fixture.directory, homeDirectory: fixture.home, environment: {},
      run: async () => ({ stdout: '', stderr: '' }), interactive: async () => {},
      remote: async request => { calls.push(request); return { rebuild: null }; },
      confirm: async () => true, progress: () => {},
    });
    await expect(service.rebuild(true)).rejects.toThrow();
    expect(calls.map(call => call.operation)).toEqual([RemoteOperation.REBUILD_STATUS]);
  });
});
