import { mkdir, rm, symlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { loadRecipe } from '../src/config/load-config.js';
import { createWorkspaceService } from '../src/service/create-workspace-service.js';
import type { RemoteRequest } from '../src/remote/schemas.js';
import { createWorkspaceFixture } from './helpers/create-workspace-fixture.js';

const homes: string[] = [];
afterEach(async () => {
  for (const home of homes.splice(0)) await rm(home, { recursive: true, force: true });
});

async function setup() {
  const { home, directory } = await createWorkspaceFixture();
  homes.push(home);
  const recipe = await loadRecipe(directory);
  recipe.files = [
    { source: '../example', destination: '.config/example', exclude: ['private-*'] },
    { source: '../missing', destination: '.zshrc', exclude: [] },
    { source: '../script', destination: 'bin/demo', exclude: [] },
  ];
  recipe.credentials = {
    environment: { GH_TOKEN: { type: 'github', hostname: 'github.com' } },
    files: [{ destination: '.pi/agent/auth.json', source: { type: 'file', path: '../example/token' } }],
  };
  await writeFile(join(directory, 'dino.json'), JSON.stringify(recipe));
  await mkdir(join(home, 'example', 'private-one'), { recursive: true });
  await writeFile(join(home, 'example', 'private-one', 'settings'), 'excluded');
  await writeFile(join(home, 'example', 'token'), 'test-only credential');
  await writeFile(join(home, 'example', 'theme'), 'blue');
  await writeFile(join(home, 'script'), Buffer.from([255, 0]), { mode: 0o755 });
  await symlink(join(home, 'example'), join(home, 'example', 'alias'));
  await symlink(join(home, 'script'), join(home, 'example', 'linked-file'));
  const run = vi.fn(async () => { throw new Error('Unexpected credential command'); });
  const remote = vi.fn(async (_request: RemoteRequest) => ({ reloaded: true }));
  const service = createWorkspaceService({
    target: 'vps', directory, homeDirectory: home, environment: {}, run, remote,
    confirm: async () => false, interactive: async () => {}, progress: () => {},
  });
  return { service, run, remote, home, directory, recipe };
}

describe('selective reload', () => {
  it('collects only the requested bytes, even with missing Nix, credentials, or unrelated sources', async () => {
    const { service, run, remote, directory } = await setup();
    await rm(join(directory, 'workspace'), { recursive: true });
    const files = ['.config/example/theme', '.pi/agent/settings.json', 'bin/demo'];
    await service.reload(true, { files: [...files, 'bin/demo'], toolbox: false });
    expect(run).not.toHaveBeenCalled();
    expect(remote).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      selection: { files, toolbox: false }, nixFiles: [], credentials: { files: [], environment: {} }, force: true,
      configFiles: [
        { destination: files[0], mode: 0o644, content: Buffer.from('blue').toString('base64') },
        { destination: files[1], mode: 0o644, content: Buffer.from('{"local":true}').toString('base64') },
        { destination: files[2], mode: 0o755, content: '/wA=' },
      ],
    }));
  });

  it('collects all pinned Nix files without opening unrelated mappings or resolving credentials', async () => {
    const { service, run, remote, directory, home } = await setup();
    await rm(join(home, '.pi'), { recursive: true });
    await mkdir(join(directory, 'workspace/modules'));
    await writeFile(join(directory, 'workspace/modules/tools.nix'), '{}');
    const selection = { files: [], toolbox: true };
    await service.reload(false, selection);
    expect(run).not.toHaveBeenCalled();
    const [request] = remote.mock.calls[0]!;
    expect(request).toMatchObject({ selection, credentials: { environment: {}, files: [] }, configFiles: [], force: false });
    expect(request.nixFiles?.map(file => file.path)).toEqual(['flake.lock', 'flake.nix', 'modules/tools.nix', 'rex.nix']);
  });

  it('rejects a toolbox file used as a credential, including through a source alias', async () => {
    const { service, run, remote, directory, recipe } = await setup();
    await symlink('workspace/rex.nix', join(directory, 'alias'));
    recipe.credentials.environment.TOKEN = { type: 'file', path: 'alias' };
    await writeFile(join(directory, 'dino.json'), JSON.stringify(recipe));
    await expect(service.reload(false, { files: [], toolbox: true })).rejects.toThrow(/sensitive|credential/i);
    expect(remote).not.toHaveBeenCalled();
    expect(run).not.toHaveBeenCalled();
  });

  it('rejects an empty reload selection before invoking SSH or resolving credentials', async () => {
    const { service, run, remote } = await setup();
    await expect(service.reload(false, { files: [], toolbox: false })).rejects.toThrow('Select at least one file or the toolbox');
    expect(remote).not.toHaveBeenCalled();
    expect(run).not.toHaveBeenCalled();
  });

  it.each<[string, string | RegExp]>([
    ['unmapped', 'No managed local file at destination (unmapped, missing, or excluded): unmapped'],
    ['.zshrc', /ENOENT/i],
    ['.config/example/missing', 'No managed local file at destination (unmapped, missing, or excluded): .config/example/missing'],
    ['.config/example', 'Select a file, not a directory: .config/example'],
    ['.pi/agent', 'Invalid or protected file destination: .pi/agent'],
    ['.config/example/private-one/settings', 'No managed local file at destination (unmapped, missing, or excluded): .config/example/private-one/settings'],
    ['.config/example/token', 'No managed local file at destination (unmapped, missing, or excluded): .config/example/token'],
    ['.pi/agent/auth.json', 'Invalid or protected file destination: .pi/agent/auth.json'],
    ['.pi/agent/logs/log', 'Invalid or protected file destination: .pi/agent/logs/log'],
    ['.config/example/alias/theme', 'Configuration symlinks are not allowed: .config/example/alias'],
    ['.config/example/linked-file', 'Configuration symlinks are not allowed: .config/example/linked-file'],
    ['.config/example/../script', 'Invalid or protected file destination: .config/example/../script'],
    ['/bin/demo', 'Invalid or protected file destination: /bin/demo'],
  ])('rejects %s before invoking SSH or resolving credentials', async (destination, expectedError) => {
    const { service, run, remote } = await setup();
    await expect(service.reload(true, { files: ['bin/demo', destination], toolbox: false })).rejects.toThrow(expectedError);
    expect(remote).not.toHaveBeenCalled();
    expect(run).not.toHaveBeenCalled();
  });
});
