import { mkdtemp, mkdir, readFile, realpath, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { configureConnection } from '../src/connection/configure-connection.js';
import { createWorkspaceService } from '../src/service/create-workspace-service.js';
import { loadConfig } from '../src/config/load-config.js';
import { RecipeSchema, resolveTarget } from '../src/config/recipe-schema.js';
import { readPublishedConnection } from './helpers/read-published-connection.js';

const directories: string[] = [];
afterEach(async () => { for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true }); });
const recipe = RecipeSchema.parse({ version: 2, ssh: { publicKey: '../key.pub', identityFile: '../key' }, pi: { source: '../pi' }, targets: {
  vps: { host: 'dino', sshAlias: 'dino-workspace', gpu: 'none' },
  pc: { host: 'gaming-pc-admin', instance: 'gaming-pc-workspace', sshAlias: 'gaming-pc-workspace', gpu: 'wsl-nvidia' },
} });
async function fixture() {
  const home = await mkdtemp(join(tmpdir(), 'dino-state-'));
  directories.push(home);
  const canonical = join(home, '.config/dino');
  await mkdir(join(canonical, '.state'), { recursive: true });
  const directory = join(home, '.dino');
  await symlink(canonical, directory);
  await mkdir(join(home, '.ssh'));
  const global = `Include "${directory}/.state/ssh_config"\nHost gaming-pc\n  HostName pc\nHost gaming-pc-admin\n  HostName pc\n`;
  await writeFile(join(home, '.ssh/config'), global);
  await writeFile(join(directory, 'dino.json'), JSON.stringify(recipe));
  return { home, directory, canonical: await realpath(canonical), global };
}

describe('per-target connection state', () => {
  it('registers the selected Rex endpoint only once during concurrent connects', async () => {
    const { home, directory } = await fixture();
    await configureConnection({ directory, homeDirectory: home, config: await loadConfig(directory, 'vps'), connection: { ipv4: '10.93.0.2', hostKey: 'ssh-ed25519 AAAA' } });
    const hosts: Array<{ host: { label: string; endpoints: string[] } }> = [];
    let additions = 0;
    const service = createWorkspaceService({ directory, target: 'vps', homeDirectory: home, environment: {},
      remote: async () => { throw new Error('Unexpected remote'); },
      run: async request => {
        if (request.args.join(' ') === 'hosts list --json') return { stdout: JSON.stringify({ hosts }), stderr: '' };
        if (request.args.join(' ') === 'hosts add dino-workspace ssh://dino-workspace') {
          await new Promise(resolve => setTimeout(resolve, 30));
          additions += 1;
          hosts.push({ host: { label: 'dino-workspace', endpoints: ['ssh://dino-workspace'] } });
        }
        return { stdout: '{}', stderr: '' };
      },
      interactive: async () => { throw new Error('Unexpected shell'); }, confirm: async () => false, progress: () => {} });
    await Promise.all([service.connect(), service.connect()]);
    expect(additions).toBe(1);
  });

  it('publishes independent pinned connections concurrently without replacing the existing include or aliases', async () => {
    const { home, directory, canonical, global } = await fixture();
    await Promise.all(Object.keys(recipe.targets).map(async (target, index) => configureConnection({
      directory, homeDirectory: home, config: resolveTarget(recipe, target), connection: { ipv4: `10.93.0.${index + 2}`, hostKey: `ssh-ed25519 AAAA${index}` },
    })));
    expect(await readFile(join(home, '.ssh/config'), 'utf8')).toBe(global);
    const aggregator = await readFile(join(directory, '.state/ssh_config'), 'utf8');
    expect(aggregator).toContain('targets/');
    for (const [index, target] of ['vps', 'pc'].entries()) {
      const published = await readPublishedConnection(directory, target);
      const generated = published.sshConfig;
      expect(published.generation).toContain(`/targets/${target}/generations/`);
      expect(generated).toContain(`HostName 10.93.0.${index + 2}`);
      expect(generated).toContain('StrictHostKeyChecking yes');
      expect(generated).toContain('ForwardAgent no');
      expect(generated).toContain(`IdentityFile "${join(canonical, '../key')}"`);
      expect(published.knownHosts).toBe(`${recipe.targets[target]!.sshAlias} ssh-ed25519 AAAA${index}\n`);
      expect(published.metadata).toMatchObject({ identity: { target, host: recipe.targets[target]!.host, instance: recipe.targets[target]!.instance } });
    }
  });

  it('rejects an alias collision with retained state from a target removed from the recipe', async () => {
    const { home, directory } = await fixture();
    await configureConnection({ directory, homeDirectory: home, config: resolveTarget(recipe, 'vps'), connection: { ipv4: '10.93.0.2', hostKey: 'ssh-ed25519 AAAA' } });
    const before = await readFile(join(directory, '.state/targets/vps/ssh_config'), 'utf8');
    const config = resolveTarget(recipe, 'pc');
    config.ssh.alias = 'DINO-workspace';
    await expect(configureConnection({ directory, homeDirectory: home, config, connection: { ipv4: '10.93.0.3', hostKey: 'ssh-ed25519 BBBB' } })).rejects.toThrow('already belongs to target vps');
    expect(await readFile(join(directory, '.state/targets/vps/ssh_config'), 'utf8')).toBe(before);
  });

  it.each(['host', 'instance', 'sshAlias'])('refuses stale cached state after changing %s before SSH or Rex', async field => {
    const { home, directory } = await fixture();
    await configureConnection({ directory, homeDirectory: home, config: await loadConfig(directory, 'vps'), connection: { ipv4: '10.93.0.2', hostKey: 'ssh-ed25519 AAAA' } });
    const updated = structuredClone(recipe);
    Object.assign(updated.targets.vps!, { [field]: 'changed' });
    await writeFile(join(directory, 'dino.json'), JSON.stringify(updated));
    const service = createWorkspaceService({ directory, target: 'vps', homeDirectory: home, environment: {},
      remote: async () => { throw new Error('Unexpected remote'); }, run: async () => { throw new Error('Unexpected process'); }, interactive: async () => { throw new Error('Unexpected shell'); }, confirm: async () => false, progress: () => {} });
    await expect(service.shell()).rejects.toThrow('identity changed');
    await expect(service.connect()).rejects.toThrow('identity changed');
  });
});
