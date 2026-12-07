import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { loadConfig } from '../src/config/load-config.js';
import { createProgram } from '../src/ui/create-program.js';
import type { RemoteRequest } from '../src/remote/schemas.js';
import { createWorkspaceService } from '../src/service/create-workspace-service.js';

const directories: string[] = [];
afterEach(async () => { for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true }); });

const recipe = () => ({
  version: 2,
  user: 'dev',
  ssh: { publicKey: '../keys/key.pub', identityFile: '../keys/key' },
  pi: { source: '../pi', exclude: ['extensions/local'] },
  files: [{ source: '../shell', destination: '.zshrc' }],
  credentials: { environment: { TOKEN: { type: 'file', path: '../token' } } },
  targets: {
    vps: { host: 'dino', instance: 'workspace', sshAlias: 'dino-workspace', gpu: 'none' },
    'gaming-pc': { host: 'gaming-pc-admin', instance: 'gaming-pc-workspace', sshAlias: 'gaming-pc-workspace', gpu: 'wsl-nvidia', limits: { cpus: 16, memoryGiB: 22, diskGiB: 300, poolGiB: 350 } },
  },
});
async function fixture(input = recipe()) {
  const directory = await mkdtemp(join(tmpdir(), 'dino-targets-'));
  directories.push(directory);
  await writeFile(join(directory, 'dino.json'), JSON.stringify(input));
  return directory;
}

describe('explicit target selection', () => {
  it.each(['status', 'repos', 'doctor', 'reload', 'update', 'shell', 'connect', 'bootstrap', 'rebuild'])('rejects missing target for %s before connecting, even with approval', async action => {
    const program = createProgram({ homeDirectory: '/nonexistent', interactive: false, version: 'test' });
    const args = ['bootstrap', 'rebuild'].includes(action) ? [action, '--yes'] : [action];
    await expect(program.parseAsync(args, { from: 'user' })).rejects.toThrow('--target');
  });

  it('sends only the selected resolved configuration to the remote boundary', async () => {
    const directory = await fixture();
    const requests = vi.fn(async (_request: RemoteRequest) => ({ ready: true }));
    const service = createWorkspaceService({ directory, target: 'gaming-pc', homeDirectory: directory, environment: {}, remote: requests,
      run: async () => { throw new Error('Unexpected process'); }, interactive: async () => { throw new Error('Unexpected shell'); }, confirm: async () => false, progress: () => {} });
    await service.status();
    const config = requests.mock.calls[0]?.[0]?.config;
    expect(config).toMatchObject({ version: 2, target: 'gaming-pc', host: 'gaming-pc-admin', instance: 'gaming-pc-workspace', gpu: 'wsl-nvidia', limits: { cpus: 16, memoryGiB: 22, diskGiB: 300, poolGiB: 350 } });
    expect(config).not.toHaveProperty('targets');
    expect(config?.ssh).toEqual({ alias: 'gaming-pc-workspace', publicKey: '../keys/key.pub', identityFile: '../keys/key' });
    expect(await readFile(join(directory, 'dino.json'), 'utf8')).toBe(JSON.stringify(recipe()));
  });

  it('keeps shared references identical across targets and rejects unknown targets', async () => {
    const directory = await fixture();
    const vps = await loadConfig(directory, 'vps');
    const gaming = await loadConfig(directory, 'gaming-pc');
    expect(vps.gpu).toBe('none');
    expect(vps.host).toBe('dino');
    expect(gaming.pi).toEqual(vps.pi);
    expect(gaming.files).toEqual(vps.files);
    expect(gaming.credentials).toEqual(vps.credentials);
    await expect(loadConfig(directory, 'other')).rejects.toThrow('Unknown target');
  });
});
