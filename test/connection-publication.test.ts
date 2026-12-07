import { mkdtemp, readFile, readdir, rename, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ConfigSchema } from '../src/config/schemas.js';
import { configureConnection } from '../src/connection/configure-connection.js';
import { readCachedConnection } from '../src/connection/connection-state.js';
import { readPublishedConnection } from './helpers/read-published-connection.js';
import { runProcess } from '../src/process/run-process.js';

vi.mock('node:fs/promises', async importOriginal => {
  const actual = await importOriginal<typeof import('node:fs/promises')>();
  return { ...actual, rename: vi.fn(actual.rename) };
});
const directories: string[] = [];
afterEach(async () => {
  const actual = await vi.importActual<typeof import('node:fs/promises')>('node:fs/promises');
  vi.mocked(rename).mockImplementation(actual.rename);
  for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true });
});
const oldConnection = { ipv4: '10.93.0.2', hostKey: 'ssh-ed25519 AAAA' };
const nextConnection = { ipv4: '10.93.0.3', hostKey: 'ssh-ed25519 BBBB' };
async function fixture() {
  const home = await mkdtemp(join(tmpdir(), 'dino-publication-'));
  directories.push(home);
  const directory = join(home, '.dino');
  const oldConfig = ConfigSchema.parse({ version: 2, target: 'pc', gpu: 'none', host: 'old-admin', ssh: { publicKey: '~/key.pub', identityFile: '~/key' }, pi: { source: '~/pi' } });
  const nextConfig = { ...oldConfig, host: 'new-admin' };
  await configureConnection({ directory, homeDirectory: home, config: oldConfig, connection: oldConnection });
  return { home, directory, oldConfig, nextConfig };
}

describe('atomic connection publication', () => {
  it.each(['aggregator', 'global include'])('does not publish a first connection when the %s cannot be installed', async boundary => {
    const { home, directory, oldConfig } = await fixture();
    await rm(directory, { recursive: true });
    await rm(join(home, '.ssh/config'));
    const actual = await vi.importActual<typeof import('node:fs/promises')>('node:fs/promises');
    let interrupted = false;
    vi.mocked(rename).mockImplementation(async (source, destination) => {
      const suffix = boundary === 'aggregator' ? '/.state/ssh_config' : '/.ssh/config';
      if (!interrupted && String(destination).endsWith(suffix)) { interrupted = true; throw new Error('include installation failed'); }
      return actual.rename(source, destination);
    });
    await expect(configureConnection({ directory, homeDirectory: home, config: oldConfig, connection: oldConnection })).rejects.toThrow('include installation failed');
    expect(interrupted).toBe(true);
    await expect(readCachedConnection(directory, oldConfig, home)).rejects.toThrow();
    vi.mocked(rename).mockImplementation(actual.rename);
    await configureConnection({ directory, homeDirectory: home, config: oldConfig, connection: oldConnection });
    expect(await readCachedConnection(directory, oldConfig, home)).toEqual(oldConnection);
  });

  it.each(['known_hosts', 'connection.json', 'ssh_config', 'publication'])('keeps the previous generation coherent when %s publication fails, then retries safely', async boundary => {
    const { home, directory, oldConfig, nextConfig } = await fixture();
    const includePath = join(directory, '.state/targets/pc/ssh_config');
    const previousInclude = await readFile(includePath, 'utf8');
    const actual = await vi.importActual<typeof import('node:fs/promises')>('node:fs/promises');
    let interrupted = false;
    vi.mocked(rename).mockImplementation(async (source, destination) => {
      const path = String(destination);
      const shouldInterrupt = boundary === 'publication'
        ? path.endsWith('/targets/pc/ssh_config')
        : path.endsWith(`/${boundary}`) && !path.endsWith('/.state/ssh_config') && (boundary !== 'ssh_config' || path.includes('/generations/'));
      if (!interrupted && shouldInterrupt) { interrupted = true; throw new Error('interrupted publication'); }
      return actual.rename(source, destination);
    });
    await expect(configureConnection({ directory, homeDirectory: home, config: nextConfig, connection: nextConnection })).rejects.toThrow('interrupted publication');
    expect(interrupted).toBe(true);
    await expect(readCachedConnection(directory, nextConfig, home)).rejects.toThrow('identity changed');
    expect(await readCachedConnection(directory, oldConfig, home)).toEqual(oldConnection);
    expect(await readFile(includePath, 'utf8')).toBe(previousInclude);
    const previous = await readPublishedConnection(directory, 'pc');
    expect(previous.sshConfig).toContain('ProxyJump old-admin');
    expect(previous.sshConfig).toContain('HostName 10.93.0.2');
    expect(previous.knownHosts).toBe('dino-workspace ssh-ed25519 AAAA\n');
    expect(await readdir(join(directory, '.state/targets/pc/generations'))).toHaveLength(1);
    vi.mocked(rename).mockImplementation(actual.rename);
    await configureConnection({ directory, homeDirectory: home, config: nextConfig, connection: nextConnection });
    expect(await readCachedConnection(directory, nextConfig, home)).toEqual(nextConnection);
    const current = await readPublishedConnection(directory, 'pc');
    expect(current.generation).not.toBe(previous.generation);
    expect(current.sshConfig).toContain('ProxyJump new-admin');
    expect(current.knownHosts).toBe('dino-workspace ssh-ed25519 BBBB\n');
    expect(await readFile(join(previous.generation, 'ssh_config'), 'utf8')).toBe(previous.sshConfig);
  });

  it('retains the new generation when an error follows the atomic publication', async () => {
    const { home, directory, nextConfig } = await fixture();
    const actual = await vi.importActual<typeof import('node:fs/promises')>('node:fs/promises');
    vi.mocked(rename).mockImplementation(async (source, destination) => {
      await actual.rename(source, destination);
      if (String(destination).endsWith('/targets/pc/ssh_config')) throw new Error('error after commit');
    });
    await expect(configureConnection({ directory, homeDirectory: home, config: nextConfig, connection: nextConnection })).rejects.toThrow('error after commit');
    expect(await readCachedConnection(directory, nextConfig, home)).toEqual(nextConnection);
    expect((await readPublishedConnection(directory, 'pc')).sshConfig).toContain('ProxyJump new-admin');
  });

  it.each(['known_hosts', 'connection.json', 'ssh_config', 'aggregator', 'global include', 'publication'])('never exposes partial connection state after process exit at %s', async boundary => {
    const { home, directory, oldConfig, nextConfig } = await fixture();
    const previous = await readPublishedConnection(directory, 'pc');
    const firstConnection = boundary === 'aggregator' || boundary === 'global include';
    if (firstConnection) {
      await rm(directory, { recursive: true });
      await rm(join(home, '.ssh/config'));
    }
    const marker = join(home, 'crashed-at');
    const moduleUrl = new URL('../src/connection/configure-connection.ts', import.meta.url).href;
    const script = `
      import fs from 'node:fs/promises';
      import { syncBuiltinESMExports } from 'node:module';
      const originalRename = fs.rename;
      fs.rename = async (source, destination) => {
        await originalRename(source, destination);
        const path = String(destination);
        const boundary = ${JSON.stringify(boundary)};
        const suffixes = { publication: '/targets/pc/ssh_config', aggregator: '/.state/ssh_config', 'global include': '/.ssh/config' };
        const suffix = suffixes[boundary];
        const reached = suffix ? path.endsWith(suffix) : path.includes('/generations/') && path.endsWith('/' + boundary);
        if (reached) { await fs.writeFile(${JSON.stringify(marker)}, boundary); process.exit(23); }
      };
      syncBuiltinESMExports();
      const { configureConnection } = await import(${JSON.stringify(moduleUrl)});
      await configureConnection(JSON.parse(process.argv[1]));`;
    const options = { directory, homeDirectory: home, config: nextConfig, connection: nextConnection };
    await expect(runProcess({ command: process.execPath, args: ['--import', 'tsx', '--input-type=module', '-e', script, JSON.stringify(options)] })).rejects.toThrow();
    expect(await readFile(marker, 'utf8')).toBe(boundary);
    if (firstConnection) {
      await expect(readCachedConnection(directory, nextConfig, home)).rejects.toThrow('No published connection');
      await configureConnection(options);
      expect(await readCachedConnection(directory, nextConfig, home)).toEqual(nextConnection);
      return;
    }
    const committed = boundary === 'publication';
    expect(await readCachedConnection(directory, committed ? nextConfig : oldConfig, home)).toEqual(committed ? nextConnection : oldConnection);
    await expect(readCachedConnection(directory, committed ? oldConfig : nextConfig, home)).rejects.toThrow('identity changed');
    const current = await readPublishedConnection(directory, 'pc');
    expect(current.sshConfig).toContain(`ProxyJump ${committed ? 'new-admin' : 'old-admin'}`);
    expect(current.knownHosts).toBe(`dino-workspace ssh-ed25519 ${committed ? 'BBBB' : 'AAAA'}\n`);
    expect(await readFile(join(previous.generation, 'ssh_config'), 'utf8')).toBe(previous.sshConfig);
    await configureConnection(options);
    expect(await readCachedConnection(directory, nextConfig, home)).toEqual(nextConnection);
  });

  it.each(['metadata', 'pinned key'])('refuses a published generation whose %s disagrees with its SSH stanza', async changed => {
    const { home, directory, oldConfig, nextConfig } = await fixture();
    const published = await readPublishedConnection(directory, 'pc');
    if (changed === 'metadata') {
      published.metadata.identity.host = 'new-admin';
      await writeFile(join(published.generation, 'connection.json'), JSON.stringify(published.metadata));
    } else await writeFile(join(published.generation, 'known_hosts'), 'dino-workspace ssh-ed25519 DIFFERENT\n');
    await expect(readCachedConnection(directory, changed === 'metadata' ? nextConfig : oldConfig, home)).rejects.toThrow('Published connection files disagree');
  });

  it.each(['unknown', 'escape', 'symlink', 'include-symlink', 'metadata-symlink', 'flat-legacy', 'stale'])('rejects a %s published include before returning cached connection data', async kind => {
    const { home, directory, oldConfig, nextConfig } = await fixture();
    const previous = await readPublishedConnection(directory, 'pc');
    const includePath = join(directory, '.state/targets/pc/ssh_config');
    if (kind === 'flat-legacy') {
      await writeFile(includePath, previous.sshConfig);
      await writeFile(join(directory, '.state/targets/pc/connection.json'), JSON.stringify(previous.metadata));
    }
    if (kind === 'unknown') await writeFile(includePath, previous.include.replace(/generations\/[^/]+/, 'generations/00000000-0000-0000-0000-000000000000'));
    if (kind === 'escape') await writeFile(includePath, `Include "${home}/outside/ssh_config"\n`);
    if (kind === 'symlink') {
      await rename(previous.generation, `${previous.generation}-outside`);
      await symlink(`${previous.generation}-outside`, previous.generation);
    }
    if (kind === 'include-symlink') {
      await rename(includePath, `${includePath}-outside`);
      await symlink(`${includePath}-outside`, includePath);
    }
    if (kind === 'metadata-symlink') {
      const metadata = join(previous.generation, 'connection.json');
      await rename(metadata, `${metadata}-outside`);
      await symlink(`${metadata}-outside`, metadata);
    }
    if (kind === 'stale') {
      await configureConnection({ directory, homeDirectory: home, config: nextConfig, connection: nextConnection });
      await writeFile(includePath, previous.include);
    }
    await expect(readCachedConnection(directory, kind === 'stale' ? nextConfig : oldConfig, home)).rejects.toThrow();
  });
});
