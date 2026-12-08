import { mkdir, readFile, rm, symlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { createWorkspaceService } from '../src/service/create-workspace-service.js';
import { ProgressStage, RebuildStatus, RemoteOperation, type RemoteRequest } from '../src/remote/schemas.js';
import { loadRecipe } from '../src/config/load-config.js';
import { createWorkspaceFixture } from './helpers/create-workspace-fixture.js';
import { readPublishedConnection } from './helpers/read-published-connection.js';
import { createRebuildSnapshot } from './helpers/create-rebuild-snapshot.js';

const directories: string[] = [];
afterEach(async () => { for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true }); });

describe('reload existing workspaces', () => {
  it.each([false, true])('sends current local config, pinned tools and credentials without recreation or restart, force=%s', async force => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    await writeFile(join(fixture.home, '.pi/agent/settings.json'), '{"changed":true}');
    await writeFile(join(fixture.home, '.pi/agent/untracked'), 'new local input');
    const calls: RemoteRequest[] = [];
    const progress: string[] = [];
    const service = createWorkspaceService({ target: 'vps',
      directory: fixture.directory, homeDirectory: fixture.home, environment: { LOCAL_TOKEN: 'selected-local-secret' },
      run: async () => { throw new Error('Reload must not invoke Git, Rex, SSH shell commands or Pi /reload locally'); },
      interactive: async () => { throw new Error('No terminal session'); },
      remote: async request => { calls.push(request); return { reloaded: true }; },
      confirm: async () => { throw new Error('Reload is not an erase operation'); },
      progress: message => { progress.push(message); },
    });
    await expect(service.reload(force)).resolves.toEqual({ reloaded: true });
    expect(calls).toHaveLength(1);
    expect(calls[0]?.operation).toBe(RemoteOperation.RELOAD);
    expect(calls[0]?.force).toBe(force);
    expect(calls[0]?.authorizedKey).toBeUndefined();
    expect(calls[0]?.nixFiles?.map(file => file.path)).toEqual(['flake.lock', 'flake.nix', 'rex.nix']);
    expect(calls[0]?.configFiles).toEqual([
      { destination: '.pi/agent/settings.json', content: Buffer.from('{"changed":true}').toString('base64'), mode: 0o644 },
      { destination: '.pi/agent/untracked', content: Buffer.from('new local input').toString('base64'), mode: 0o644 },
    ]);
    expect(calls[0]?.credentials).toEqual({ environment: { GH_TOKEN: 'selected-local-secret' }, files: [] });
    expect(progress.join('\n')).not.toContain('selected-local-secret');
  });

  it('rejects a missing local source before any remote operation', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const config = await loadRecipe(fixture.directory);
    config.files = [{ source: '../missing', destination: '.zshrc', exclude: [] }];
    await writeFile(join(fixture.directory, 'dino.json'), JSON.stringify(config));
    const calls: RemoteRequest[] = [];
    const service = createWorkspaceService({ target: 'vps',
      directory: fixture.directory, homeDirectory: fixture.home, environment: { LOCAL_TOKEN: 'token' },
      run: async () => ({ stdout: '', stderr: '' }), interactive: async () => {},
      remote: async request => { calls.push(request); return {}; }, confirm: async () => true, progress: () => {},
    });
    await expect(service.reload()).rejects.toThrow();
    await expect(service.doctor()).rejects.toThrow();
    expect(calls).toEqual([]);
  });

  it('resolves relative credentials and SSH key references from a symlinked config directory', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const realDirectory = join(fixture.home, '.config/dino');
    await mkdir(join(fixture.home, '.config'), { recursive: true });
    await symlink(fixture.directory, realDirectory);
    const config = await loadRecipe(fixture.directory);
    config.ssh.publicKey = '../.ssh/key.pub';
    config.ssh.identityFile = '../.ssh/key';
    config.credentials.environment = { GH_TOKEN: { type: 'file', path: 'token' } };
    await writeFile(join(fixture.directory, 'token'), 'relative-local-secret');
    await writeFile(join(fixture.directory, 'dino.json'), JSON.stringify(config));
    const calls: RemoteRequest[] = [];
    const service = createWorkspaceService({ target: 'vps',
      directory: realDirectory, homeDirectory: fixture.home, environment: {},
      run: async () => ({ stdout: '', stderr: '' }), interactive: async () => {},
      remote: async request => {
        calls.push(request);
        if (request.operation === RemoteOperation.REBUILD_STATUS) {
          return { rebuild: calls.some(call => call.operation === RemoteOperation.REBUILD)
            ? createRebuildSnapshot({ status: RebuildStatus.SUCCEEDED, stage: ProgressStage.COMPLETE }) : null };
        }
        if (request.operation === RemoteOperation.PREFLIGHT) return { ready: true };
        return { ipv4: '10.93.0.2', hostKey: 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEhost', runId: 'a'.repeat(32) };
      },
      confirm: async () => true, progress: () => {},
    });
    await service.rebuild(true);
    expect(calls[2]?.credentials?.environment).toEqual({ GH_TOKEN: 'relative-local-secret' });
    expect(calls[2]?.authorizedKey).toBe((await readFile(join(fixture.home, '.ssh/key.pub'), 'utf8')).trim());
    expect((await readPublishedConnection(fixture.directory, 'vps')).sshConfig).toContain(join(fixture.home, '.ssh/key'));
  });
});
