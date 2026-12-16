import { mkdir, mkdtemp, realpath, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { collectSensitiveSources } from '../src/config/collect-sensitive-sources.js';
import { loadRecipe } from '../src/config/load-config.js';
import { ConfigSchema } from '../src/config/schemas.js';
import { RemoteOperation, type RemoteRequest } from '../src/remote/schemas.js';
import { createWorkspaceService } from '../src/service/create-workspace-service.js';
import { createWorkspaceFixture } from './helpers/create-workspace-fixture.js';

const directories: string[] = [];
afterEach(async () => {
  for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true });
});

async function fixture() {
  const home = await realpath(await mkdtemp(join(tmpdir(), 'dino-sensitive-sources-')));
  directories.push(home);
  const directory = join(home, 'config');
  await mkdir(directory);
  const config = ConfigSchema.parse({
    version: 2, target: 'vps', gpu: 'none', host: 'vps',
    ssh: { publicKey: '~/identity.pub', identityFile: '~/identity' },
    pi: { source: '~/.pi/agent' },
  });
  return { home, directory, config };
}

type SensitiveSourceVariant = 'credential-env-file' | 'credential-file-alias' | 'ssh-identity';

async function setupSensitiveWorkspaceService(variant: SensitiveSourceVariant) {
  const { home, directory } = await createWorkspaceFixture();
  directories.push(home);
  const recipe = await loadRecipe(directory);
  if (variant === 'credential-env-file') {
    await writeFile(join(directory, 'workspace/secret.nix'), 'test-only-secret\n');
    recipe.credentials.environment.SECRET_TOKEN = { type: 'file', path: 'workspace/secret.nix' };
  } else if (variant === 'credential-file-alias') {
    await symlink('workspace/rex.nix', join(directory, 'secret-alias'));
    recipe.credentials.files = [{ source: { type: 'file', path: 'secret-alias' }, destination: '.pi/agent/auth.json' }];
  } else {
    recipe.ssh.identityFile = 'workspace/flake.lock';
  }
  await writeFile(join(directory, 'dino.json'), JSON.stringify(recipe));
  const remote = vi.fn(async (request: RemoteRequest) => (
    request.operation === RemoteOperation.REBUILD_STATUS ? { rebuild: null } : {}
  ));
  const run = vi.fn(async () => ({ stdout: '', stderr: '' }));
  const service = createWorkspaceService({
    target: 'vps',
    directory,
    homeDirectory: home,
    environment: { LOCAL_TOKEN: 'test-only-token' },
    run,
    interactive: async () => {},
    remote,
    confirm: async () => true,
    progress: () => {},
  });
  return { service, remote, run };
}

describe('configured sensitive sources', () => {
  it('deduplicates SSH identities and file-backed credentials independently of their names', async () => {
    const { home, directory, config } = await fixture();
    await writeFile(join(home, 'identity'), 'test-only-key');
    await writeFile(join(home, 'token'), 'test-only-token');
    config.credentials.environment.TOKEN = { type: 'file', path: '../token' };
    config.credentials.files = [{ source: { type: 'file', path: '~/identity' }, destination: '.pi/agent/auth.json' }];
    expect(await collectSensitiveSources(config, directory, home)).toEqual(new Set([join(home, 'identity'), join(home, 'token')]));
  });

  it('resolves symlink aliases to their sensitive target without reading their contents', async () => {
    const { home, directory, config } = await fixture();
    await writeFile(join(home, 'token'), 'test-only-token');
    await symlink('token', join(home, 'alias'));
    config.credentials.files = [{ source: { type: 'file', path: '~/alias' }, destination: '.pi/agent/auth.json' }];
    expect(await collectSensitiveSources(config, directory, home)).toEqual(new Set([join(home, 'identity'), join(home, 'token')]));
  });

  it('records missing references without requiring an SSH private key to exist during collection', async () => {
    const { home, directory, config } = await fixture();
    expect(await collectSensitiveSources(config, directory, home)).toEqual(new Set([join(home, 'identity')]));
  });

  it('fails safely when a sensitive source cannot be resolved', async () => {
    const { home, directory, config } = await fixture();
    await symlink('loop', join(home, 'loop'));
    config.ssh.identityFile = '~/loop';
    await expect(collectSensitiveSources(config, directory, home)).rejects.toThrow('Cannot inspect a configured sensitive source');
  });
});

describe('sensitive-source invariant across all deployment paths', () => {
  const variants: SensitiveSourceVariant[] = ['credential-env-file', 'credential-file-alias', 'ssh-identity'];

  it.each(variants)('rejects %s inside workspace/ during full reload', async (variant) => {
    const { service, remote } = await setupSensitiveWorkspaceService(variant);
    await expect(service.reload()).rejects.toThrow('Cannot upload a sensitive source as a toolbox file');
    expect(remote).not.toHaveBeenCalled();
  });

  it.each(variants)('rejects %s inside workspace/ during selective --toolbox reload', async (variant) => {
    const { service, remote, run } = await setupSensitiveWorkspaceService(variant);
    await expect(service.reload(false, { files: [], toolbox: true })).rejects.toThrow('Cannot upload a sensitive source as a toolbox file');
    expect(remote).not.toHaveBeenCalled();
    expect(run).not.toHaveBeenCalled();
  });

  it.each(variants)('rejects %s inside workspace/ during rebuild before preflight', async (variant) => {
    const { service, remote } = await setupSensitiveWorkspaceService(variant);
    await expect(service.rebuild(true)).rejects.toThrow('Cannot upload a sensitive source as a toolbox file');
    expect(remote.mock.calls.map(([request]) => request.operation)).toEqual([RemoteOperation.REBUILD_STATUS]);
  });

  it.each(variants)('rejects %s inside workspace/ during doctor', async (variant) => {
    const { service, remote } = await setupSensitiveWorkspaceService(variant);
    await expect(service.doctor()).rejects.toThrow('Cannot upload a sensitive source as a toolbox file');
    expect(remote).not.toHaveBeenCalled();
  });

  it.each(variants)('rejects %s inside workspace/ during update', async (variant) => {
    const { service, remote, run } = await setupSensitiveWorkspaceService(variant);
    await expect(service.update()).rejects.toThrow('Cannot upload a sensitive source as a toolbox file');
    expect(remote).not.toHaveBeenCalled();
    expect(run).not.toHaveBeenCalled();
  });
});
