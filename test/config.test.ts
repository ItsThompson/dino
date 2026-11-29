import { mkdir, mkdtemp, readFile, readdir, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { initializeConfig } from '../src/config/initialize-config.js';
import { loadConfig } from '../src/config/load-config.js';
import { ConfigSchema } from '../src/config/schemas.js';

const directories: string[] = [];
const options = {
  host: 'build-host',
  publicKey: '~/.ssh/id_ed25519.pub',
  identityFile: '~/.ssh/id_ed25519',
  piRepository: 'https://github.com/example/pi.git',
};

async function temporaryDirectory(): Promise<string> {
  const directory = await mkdtemp(join(tmpdir(), 'dino-config-'));
  directories.push(directory);
  return directory;
}

afterEach(async () => {
  await Promise.all(directories.splice(0).map((directory) => rm(directory, { recursive: true, force: true })));
});

describe('configuration validation', () => {
  const input = {
    version: 1,
    host: 'build-host',
    ssh: { publicKey: options.publicKey, identityFile: options.identityFile },
    pi: { repository: options.piRepository },
  };

  it.each([
    { host: '-oProxyCommand=attack' },
    { host: 'host\nProxyCommand attack' },
    { host: 'host\n' },
    { instance: 'workspace\n' },
    { user: 'dev\n' },
    { ssh: { publicKey: '~/key', identityFile: '~/key', alias: 'workspace\n' } },
    { credentials: { environment: { TOKEN: { type: 'env', name: 'TOKEN\n' } } } },
    { credentials: { environment: { 'TOKEN\n': { type: 'env', name: 'TOKEN' } } } },
    { user: 'root' },
    { user: 'dev;id' },
    { instance: '../workspace' },
    { instance: '-workspace' },
    { version: 2 },
    { packages: ['git'] },
    { limits: { poolGiB: 53 } },
    { limits: { cpus: 1.5 } },
    { limits: { memoryGiB: 0 } },
    { ssh: { publicKey: '~/key', identityFile: '~/key', alias: 'build-host' } },
    { ssh: { publicKey: '~/key', identityFile: '~/key', alias: 'dev@workspace' } },
    { ssh: { publicKey: '~/key', identityFile: '~/key', alias: 'workspace:22' } },
    { ssh: { publicKey: '~/key\nkey', identityFile: '~/key' } },
    { ssh: { publicKey: '~/key', identityFile: '~/key', unknown: true } },
    { pi: { repository: 'https://github.com/example/pi.git?token=secret' } },
    { pi: { repository: 'https://user:secret@github.com/example/pi' } },
    { pi: { repository: options.piRepository, branch: '-main' } },
    { pi: { repository: options.piRepository, branch: '../main' } },
    { credentials: { environment: { TOKEN: { type: 'env', name: 'TOKEN', value: 'secret' } } } },
    { credentials: { environment: { TOKEN: { type: 'github', hostname: '-evil' } } } },
    { credentials: { environment: { TOKEN: { type: 'file', path: '~other/secret' } } } },
    { credentials: { files: [{ source: { type: 'env', name: 'TOKEN' }, destination: '../token' }] } },
    { credentials: { files: [{ source: { type: 'env', name: 'TOKEN' }, destination: '/tmp/token' }] } },
    { credentials: { files: [{ source: { type: 'env', name: 'TOKEN' }, destination: 'a/../../token' }] } },
    { credentials: { files: [{ source: { type: 'env', name: 'TOKEN' }, destination: 'a\\..\\token' }] } },
    { credentials: { files: [{ source: { type: 'env', name: 'TOKEN' }, destination: '~/.token' }] } },
    { credentials: { files: [
      { source: { type: 'env', name: 'TOKEN' }, destination: '.token' },
      { source: { type: 'env', name: 'OTHER' }, destination: '.token' },
    ] } },
  ])('rejects unsafe or unsupported settings: %j', (override) => {
    expect(ConfigSchema.safeParse({ ...input, ...override }).success).toBe(false);
  });

  it.each(['HOME', 'PATH', 'LD_PRELOAD', 'LD_LIBRARY_PATH', 'BASH_ENV', 'ENV', 'SHELL', 'IFS', 'NODE_OPTIONS', 'PYTHONPATH', 'NIX_CONFIG', 'DYLD_INSERT_LIBRARIES', '1TOKEN', 'BAD-NAME'])('rejects reserved or invalid credential destination %s', (name) => {
    expect(ConfigSchema.safeParse({ ...input, credentials: { environment: { [name]: { type: 'env', name: 'TOKEN' } } } }).success).toBe(false);
  });

  it.each(['.profile', '.bashrc', '.bash_profile', '.bash_login', '.pam_environment', '.ssh/authorized_keys', '.nix-profile/bin/gh', '.local/bin/gh', 'repo/.git/config', '.config/dino/environment', '.config/systemd/user/token.service'])('rejects reserved credential file destination %s', (destination) => {
    expect(ConfigSchema.safeParse({ ...input, credentials: { files: [{ source: { type: 'env', name: 'TOKEN' }, destination }] } }).success).toBe(false);
  });

  it('permits an explicit Pi auth file reference', () => {
    expect(ConfigSchema.safeParse({ ...input, credentials: { files: [{ source: { type: 'file', path: '~/.pi/agent/auth.json' }, destination: '.pi/agent/auth.json' }] } }).success).toBe(true);
  });

  it('rejects an environment key that the schema library otherwise discards', () => {
    const environment: object = JSON.parse('{"__proto__":{"type":"env","name":"TOKEN"}}');
    expect(ConfigSchema.safeParse({ ...input, credentials: { environment } }).success).toBe(false);
  });

  it('does not expose accidental literal credentials in validation errors', async () => {
    const directory = await temporaryDirectory();
    await writeFile(join(directory, 'dino.json'), JSON.stringify({ ...input, credentials: { environment: { TOKEN: 'top-secret-token' } } }));
    await expect(loadConfig(directory)).rejects.toThrow('credentials.environment.TOKEN');
    await expect(loadConfig(directory)).rejects.not.toThrow('top-secret-token');
  });

  it('reports invalid field paths without returning source values', async () => {
    const directory = await temporaryDirectory();
    await writeFile(join(directory, 'dino.json'), JSON.stringify({ ...input, host: 'secret\ninvalid' }));
    await expect(loadConfig(directory)).rejects.toThrow('Invalid dino.json fields: host');
    await expect(loadConfig(directory)).rejects.not.toThrow('secret');
  });

  it('reports malformed JSON without including its contents', async () => {
    const directory = await temporaryDirectory();
    await writeFile(join(directory, 'dino.json'), '{"token":"top-secret"');
    await expect(loadConfig(directory)).rejects.toThrow('dino.json must contain valid JSON');
  });

  it('reports a missing config clearly', async () => {
    await expect(loadConfig(await temporaryDirectory())).rejects.toThrow('Cannot read dino.json');
  });
});

describe('configuration initialization', () => {
  it('allows an existing local Git directory without changing it', async () => {
    const directory = await temporaryDirectory();
    await mkdir(join(directory, '.git'));
    await writeFile(join(directory, '.git/marker'), 'keep');
    await initializeConfig(directory, options);
    expect(await readFile(join(directory, '.git/marker'), 'utf8')).toBe('keep');
    expect((await loadConfig(directory)).host).toBe(options.host);
  });

  it('refuses a symlink used as the configuration directory', async () => {
    const directory = await temporaryDirectory();
    const alias = join(directory, 'alias');
    const target = join(directory, 'target');
    await mkdir(target);
    await symlink(target, alias);
    await expect(initializeConfig(alias, options)).rejects.toThrow('must not be a symlink');
    expect(await readdir(target)).toEqual([]);
  });

  it('rejects Git metadata that points outside the configuration directory', async () => {
    const directory = await temporaryDirectory();
    const outside = await temporaryDirectory();
    await symlink(outside, join(directory, '.git'));
    await expect(initializeConfig(directory, options)).rejects.toThrow('Git metadata must be a local directory');
    expect(await readdir(outside)).toEqual([]);
  });
  it('refuses an existing file without changing any contents', async () => {
    const directory = await temporaryDirectory();
    await writeFile(join(directory, 'dino.json'), 'keep me');
    await expect(initializeConfig(directory, options)).rejects.toThrow('refusing to overwrite');
    expect(await readFile(join(directory, 'dino.json'), 'utf8')).toBe('keep me');
    expect(await readdir(directory)).toEqual(['dino.json']);
  });

  it('rejects invalid options before creating files', async () => {
    const directory = await temporaryDirectory();
    await expect(initializeConfig(directory, { ...options, host: '-host' })).rejects.toThrow();
    expect(await readdir(directory)).toEqual([]);
  });
  it('creates a usable pinned workspace with credential references, not credential values', async () => {
    const directory = await temporaryDirectory();
    await initializeConfig(directory, options);
    const config = await loadConfig(directory);
    expect(config.host).toBe('build-host');
    expect(config.instance).toBe('workspace');
    expect(config.user).toBe('dev');
    expect(config.image).toBe('images:ubuntu/24.04');
    expect(config.limits).toEqual({ cpus: 4, memoryGiB: 6, diskGiB: 50, poolGiB: 60 });
    expect(config.ssh).toEqual({ alias: 'dino-workspace', publicKey: options.publicKey, identityFile: options.identityFile });
    expect(config.pi).toEqual({ repository: options.piRepository, branch: 'main' });
    expect(config.credentials).toEqual({ environment: { GH_TOKEN: { type: 'github', hostname: 'github.com' } }, files: [] });
    expect(await readFile(join(directory, '.gitignore'), 'utf8')).toContain('.state/');
    expect(await readdir(join(directory, 'workspace'))).toEqual(['flake.lock', 'flake.nix', 'rex.nix']);
    const lock = JSON.parse(await readFile(join(directory, 'workspace/flake.lock'), 'utf8'));
    expect(lock.nodes.nixpkgs.locked.narHash).toMatch(/^sha256-/);
    expect(lock.nodes.nixpkgs.original.url).toBe('https://channels.nixos.org/nixpkgs-unstable/nixexprs.tar.zst');
    const flake = await readFile(join(directory, 'workspace/flake.nix'), 'utf8');
    expect(flake).toContain('buildEnv');
    expect(flake).toContain('pi-coding-agent');
    expect(flake).toContain('nodejs_24');
    expect(flake).not.toContain('github:');
  });
});
