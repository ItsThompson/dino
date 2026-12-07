import { lstat, mkdtemp, mkdir, readFile, readdir, realpath, rename, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { migrateConfig } from '../src/config/migrate-config.js';
import { loadConfig } from '../src/config/load-config.js';
import { collectConfigFiles } from '../src/config/collect-config-files.js';
import { readPublishedConnection } from './helpers/read-published-connection.js';

vi.mock('node:fs/promises', async importOriginal => {
  const actual = await importOriginal<typeof import('node:fs/promises')>();
  return { ...actual, rename: vi.fn(actual.rename) };
});
const directories: string[] = [];
afterEach(async () => { for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true }); });
async function fixture() {
  const home = await mkdtemp(join(tmpdir(), 'dino-migration-'));
  directories.push(home);
  const canonical = join(home, '.config/dino');
  await mkdir(join(canonical, '.state'), { recursive: true });
  await mkdir(join(canonical, 'workspace'));
  await mkdir(join(home, '.config/pi'));
  await writeFile(join(home, '.config/pi/settings.json'), '{"shared":true}');
  await writeFile(join(home, '.config/.zshrc'), 'export SHARED=1');
  await writeFile(join(home, '.config/credential'), 'never-back-up-this-secret');
  await writeFile(join(canonical, 'workspace/flake.nix'), 'original-nix');
  await writeFile(join(canonical, 'workspace/flake.lock'), 'original-lock');
  await writeFile(join(canonical, '.state/old.backup'), 'historical-backup');
  const directory = join(home, '.dino');
  await symlink(canonical, directory);
  const legacy = { version: 1, host: 'dino', instance: 'workspace', user: 'dev', image: 'images:ubuntu/24.04',
    limits: { cpus: 4, memoryGiB: 6, diskGiB: 50, poolGiB: 60 },
    ssh: { alias: 'dino-workspace', publicKey: '~/.ssh/dino.pub', identityFile: '~/.ssh/dino' },
    pi: { source: '../pi', exclude: ['extensions/custom'] },
    files: [{ source: '../.zshrc', destination: '.zshrc', exclude: [] }],
    credentials: { environment: { TOKEN: { type: 'file', path: '../credential' } }, files: [] },
  };
  const connection = { ipv4: '10.93.0.2', hostKey: 'ssh-ed25519 AAAA', piCommit: 'historical-commit' };
  await writeFile(join(directory, 'dino.json'), JSON.stringify(legacy));
  await writeFile(join(directory, '.state/connection.json'), JSON.stringify(connection));
  await writeFile(join(directory, '.state/known_hosts'), 'dino-workspace ssh-ed25519 AAAA\n');
  await mkdir(join(home, '.ssh'));
  await writeFile(join(home, '.ssh/dino'), 'private-key-contents-must-not-be-read');
  await writeFile(join(directory, '.state/ssh_config'), [
    'Host dino-workspace', '  HostName 10.93.0.2', '  User dev', '  ProxyJump dino',
    `  IdentityFile "${home}/.ssh/dino"`, '  IdentitiesOnly yes',
    `  UserKnownHostsFile "${directory}/.state/known_hosts"`, '  HostKeyAlias dino-workspace',
    '  StrictHostKeyChecking yes', '  ForwardAgent no', '',
  ].join('\n'));
  const global = `Include "${directory}/.state/ssh_config"\nHost gaming-pc\n  HostName pc\nHost gaming-pc-admin\n  HostName pc\n`;
  await writeFile(join(home, '.ssh/config'), global);
  return { home, directory, canonical: await realpath(canonical), legacy, connection, global };
}

describe('local recipe migration', () => {
  it('rejects Rex settings in legacy recipes without altering the legacy file', async () => {
    const { home, directory, legacy } = await fixture();
    const content = JSON.stringify({ ...legacy, rex: { tailscale: true } });
    await writeFile(join(directory, 'dino.json'), content);
    await expect(migrateConfig(directory, home)).rejects.toThrow();
    expect(await readFile(join(directory, 'dino.json'), 'utf8')).toBe(content);
  });
  it.each(['host', 'user', 'alias', 'identityFile', 'ipv4'])('refuses to bless stale legacy connection state after %s changes', async field => {
    const { home, directory, legacy, connection } = await fixture();
    if (field === 'host') legacy.host = 'different-admin';
    if (field === 'user') legacy.user = 'other-user';
    if (field === 'alias') {
      legacy.ssh.alias = 'different-workspace';
      await writeFile(join(directory, '.state/known_hosts'), 'different-workspace ssh-ed25519 AAAA\n');
    }
    if (field === 'identityFile') {
      legacy.ssh.identityFile = '~/.ssh/other';
      await writeFile(join(home, '.ssh/other'), 'different-key');
    }
    if (field === 'ipv4') {
      connection.ipv4 = '10.93.0.9';
      await writeFile(join(directory, '.state/connection.json'), JSON.stringify(connection));
    }
    await writeFile(join(directory, 'dino.json'), JSON.stringify(legacy));
    const before = await readFile(join(directory, '.state/ssh_config'), 'utf8');
    await expect(migrateConfig(directory, home)).rejects.toThrow(/Restore.*same known-good deployment/);
    expect(await readFile(join(directory, 'dino.json'), 'utf8')).toBe(JSON.stringify(legacy));
    expect(await readFile(join(directory, '.state/ssh_config'), 'utf8')).toBe(before);
  });

  it('preserves the legacy known_hosts bytes exactly in the published generation', async () => {
    const { home, directory } = await fixture();
    const knownHosts = 'dino-workspace ssh-ed25519 AAAA\n\n';
    await writeFile(join(directory, '.state/known_hosts'), knownHosts);
    await migrateConfig(directory, home);
    expect((await readPublishedConnection(directory, 'vps')).knownHosts).toBe(knownHosts);
  });

  it('accepts equivalent canonical and symlink paths without changing the declared identity reference', async () => {
    const { home, directory, legacy } = await fixture();
    await symlink(join(home, '.ssh/dino'), join(home, '.ssh/key-alias'));
    legacy.ssh.identityFile = '~/.ssh/key-alias';
    await writeFile(join(directory, 'dino.json'), JSON.stringify(legacy));
    await migrateConfig(directory, home);
    expect((await loadConfig(directory, 'vps')).ssh.identityFile).toBe('~/.ssh/key-alias');
    expect((await readPublishedConnection(directory, 'vps')).metadata.piCommit).toBe('historical-commit');
  });

  it.each(['ForwardAgent yes', 'StrictHostKeyChecking no', 'ProxyCommand unexpected', 'ProxyJump other', 'Host additional'])('rejects unverified legacy SSH directives: %s', async directive => {
    const { home, directory } = await fixture();
    const path = join(directory, '.state/ssh_config');
    const original = await readFile(path, 'utf8');
    await writeFile(path, `${original}  ${directive}\n`);
    await expect(migrateConfig(directory, home)).rejects.toThrow(/Restore.*same known-good deployment/);
  });

  it.each(['ssh_config', 'dino.json', 'migration-v2.complete'])('restores coherent legacy files after publication fails at %s, then recovers on retry', async name => {
    const { home, directory, canonical, legacy } = await fixture();
    const originalInclude = await readFile(join(directory, '.state/ssh_config'), 'utf8');
    const actual = await vi.importActual<typeof import('node:fs/promises')>('node:fs/promises');
    const failurePath = name === 'dino.json' ? join(canonical, name) : join(canonical, '.state', name);
    let interrupted = false;
    vi.mocked(rename).mockImplementation(async (source, destination) => {
      if (destination === failurePath && !interrupted) { interrupted = true; throw new Error('simulated interruption'); }
      return actual.rename(source, destination);
    });
    await expect(migrateConfig(directory, home)).rejects.toThrow('simulated interruption');
    expect(interrupted).toBe(true);
    expect(JSON.parse(await readFile(join(directory, 'dino.json'), 'utf8'))).toEqual(legacy);
    expect(await readFile(join(directory, '.state/ssh_config'), 'utf8')).toBe(originalInclude);
    vi.mocked(rename).mockImplementation(actual.rename);
    await migrateConfig(directory, home);
    expect((await loadConfig(directory, 'vps')).host).toBe('dino');
  });

  it('blocks runtime operations until an interrupted migration has completed', async () => {
    const { home, directory } = await fixture();
    await migrateConfig(directory, home);
    await rm(join(directory, '.state/migration-v2.complete'));
    await expect(loadConfig(directory, 'vps')).rejects.toThrow('migration is incomplete');
    await migrateConfig(directory, home);
    expect((await loadConfig(directory, 'vps')).host).toBe('dino');
  });

  it.each(['target files', 'include', 'config'])('resumes an interrupted migration after publishing %s', async phase => {
    const { home, directory, legacy } = await fixture();
    const originalInclude = await readFile(join(directory, '.state/ssh_config'), 'utf8');
    await migrateConfig(directory, home);
    await rm(join(directory, '.state/migration-v2.complete'));
    if (phase !== 'config') await writeFile(join(directory, 'dino.json'), JSON.stringify(legacy));
    if (phase === 'target files') await writeFile(join(directory, '.state/ssh_config'), originalInclude);
    expect(await migrateConfig(directory, home)).toMatchObject({ migrated: true });
    expect((await loadConfig(directory, 'gaming-pc')).gpu).toBe('wsl-nvidia');
    expect(await readFile(join(directory, '.state/migration-v2.complete'), 'utf8')).toBe('complete\n');
  });

  it('rejects unsupported formats and mismatched pinned keys before changing configuration', async () => {
    const { home, directory, legacy } = await fixture();
    await writeFile(join(directory, 'dino.json'), JSON.stringify({ ...legacy, version: 0 }));
    await expect(migrateConfig(directory, home)).rejects.toThrow('valid version 1');
    expect(JSON.parse(await readFile(join(directory, 'dino.json'), 'utf8')).version).toBe(0);
    await writeFile(join(directory, 'dino.json'), JSON.stringify(legacy));
    await writeFile(join(directory, '.state/known_hosts'), 'dino-workspace ssh-ed25519 DIFFERENT\n');
    await expect(migrateConfig(directory, home)).rejects.toThrow('pinned host key differs');
    expect(JSON.parse(await readFile(join(directory, 'dino.json'), 'utf8'))).toEqual(legacy);
  });

  it('preserves every shared value, existing VPS identity, symlink, keys, source paths, and Nix assets without reading secrets', async () => {
    const { home, directory, canonical, legacy, connection, global } = await fixture();
    await expect(loadConfig(directory, 'vps')).rejects.toThrow('dino migrate');
    const result = await migrateConfig(directory, home);
    const vps = await loadConfig(directory, 'vps');
    expect(vps).toEqual({ ...legacy, version: 2, target: 'vps', gpu: 'none', rex: { tailscale: false } });
    const gaming = await loadConfig(directory, 'gaming-pc');
    expect(gaming.rex).toEqual({ tailscale: false });
    expect(gaming).toMatchObject({ host: 'gaming-pc-admin', instance: 'gaming-pc-workspace', gpu: 'wsl-nvidia', ssh: { ...legacy.ssh, alias: 'gaming-pc-workspace' }, limits: { cpus: 16, memoryGiB: 22, diskGiB: 300, poolGiB: 350 } });
    expect(await lstat(directory).then(stat => stat.isSymbolicLink())).toBe(true);
    expect(await realpath(directory)).toBe(canonical);
    expect(await readFile(join(home, '.ssh/config'), 'utf8')).toBe(global);
    const published = await readPublishedConnection(directory, 'vps');
    expect(published.metadata).toMatchObject(connection);
    expect(published.knownHosts).toBe('dino-workspace ssh-ed25519 AAAA\n');
    expect(await readFile(join(directory, '.state/ssh_config'), 'utf8')).toContain('/targets/*/ssh_config');
    expect(await readFile(join(directory, 'workspace/flake.nix'), 'utf8')).toBe('original-nix');
    expect(await readFile(join(directory, 'workspace/flake.lock'), 'utf8')).toBe('original-lock');
    expect(await readFile(join(directory, '.state/old.backup'), 'utf8')).toBe('historical-backup');
    expect(await readdir(join(directory, '.state/targets'))).toEqual(['vps']);
    const backup = await readFile(result.backup!, 'utf8');
    expect(backup).toContain('historical-commit');
    expect(backup).not.toContain('never-back-up-this-secret');
    expect((await collectConfigFiles(vps, directory, home)).map(file => file.destination)).toEqual(['.pi/agent/settings.json', '.zshrc']);
    const before = await readFile(join(directory, 'dino.json'), 'utf8');
    expect(await migrateConfig(directory, home)).toMatchObject({ migrated: false });
    expect(await readFile(join(directory, 'dino.json'), 'utf8')).toBe(before);
  });
});
