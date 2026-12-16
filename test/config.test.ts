import { mkdir, mkdtemp, readFile, readdir, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { initializeConfig } from '../src/config/initialize-config.js';
import { loadConfig } from '../src/config/load-config.js';
import { ConfigSchema } from '../src/config/schemas.js';

const directories: string[] = [];
const options = {
  target: 'vps',
  host: 'build-host',
  publicKey: '~/.ssh/id_ed25519.pub',
  identityFile: '~/.ssh/id_ed25519',
  piSource: '~/.pi/agent',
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
    version: 2, target: 'vps', gpu: 'none',
    host: 'build-host',
    ssh: { publicKey: options.publicKey, identityFile: options.identityFile },
    pi: { source: options.piSource },
  };

  it.each([
    { host: '-oProxyCommand=attack' },
    { host: '_host' },
    { host: '.host' },
    { host: '@host' },
    { host: ':host' },
    { host: 'host\nProxyCommand attack' },
    { host: 'host\n' },
    { instance: 'workspace\n' },
    { user: 'dev\n' },
    { ssh: { publicKey: '~/key', identityFile: '~/key', alias: 'workspace\n' } },
    { credentials: { environment: { TOKEN: { type: 'env', name: 'TOKEN\n' } } } },
    { credentials: { environment: { TOKEN: { type: 'env', name: 'token' } } } },
    { credentials: { environment: { TOKEN: { type: 'env', name: '_TOKEN' } } } },
    { credentials: { environment: { 'TOKEN\n': { type: 'env', name: 'TOKEN' } } } },
    { user: 'root' },
    { user: 'dev;id' },
    { instance: '../workspace' },
    { instance: '-workspace' },
    { version: 1 },
    { packages: ['git'] },
    { limits: { poolGiB: 53 } },
    { limits: { cpus: 1.5 } },
    { limits: { memoryGiB: 0 } },
    { ssh: { publicKey: '~/key', identityFile: '~/key', alias: 'build-host' } },
    { ssh: { publicKey: '~/key', identityFile: '~/key', alias: 'dev@workspace' } },
    { ssh: { publicKey: '~/key', identityFile: '~/key', alias: 'workspace:22' } },
    { ssh: { publicKey: '~/key\nkey', identityFile: '~/key' } },
    { ssh: { publicKey: '~/key', identityFile: '~/key', unknown: true } },
    { pi: { repository: 'https://github.com/example/pi' } },
    { pi: { source: '~other/agent' } },
    { pi: { source: options.piSource, branch: 'main' } },
    { pi: { source: options.piSource, exclude: ['../outside'] } },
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

  it.each(['.profile', '.bashrc', '.bash_profile', '.bash_login', '.pam_environment', '.zshenv', '.ssh/authorized_keys', '.nix-profile/bin/gh', '.local/bin/gh', 'repo/.git/config', '.config/dino/environment', '.config/systemd/user/token.service'])('rejects reserved credential file destination %s', (destination) => {
    expect(ConfigSchema.safeParse({ ...input, credentials: { files: [{ source: { type: 'env', name: 'TOKEN' }, destination }] } }).success).toBe(false);
  });

  it.each([
    [{ source: '~/one', destination: '.config/nvim' }, { source: '~/two', destination: '.config/nvim' }],
    [{ source: '~/one', destination: '.config/nvim' }, { source: '~/two', destination: '.config/nvim/plugin' }],
    [{ source: '~/one', destination: '.pi/agent/settings.json' }],
    [{ source: '~/one', destination: '../outside' }],
    [{ source: '~/one', destination: '/outside' }],
    [{ source: '~/one', destination: '.zshenv' }],
    [{ source: '~/one', destination: '.ssh/authorized_keys' }],
    [{ source: '~/one', destination: 'repo/.git/config' }],
    [{ source: '~/one', destination: '.pi/.env' }],
    [{ source: '~/one', destination: '.pi/agent/auth.json' }],
    [{ source: '~/one', destination: '.pi/agent/mcp-auth.json' }],
  ])('rejects duplicate, overlapping, reserved, and unsafe mappings: %j', (...files) => {
    expect(ConfigSchema.safeParse({ ...input, files }).success).toBe(false);
  });

  it('rejects config.files exceeding 10000 mappings', () => {
    const files = Array.from({ length: 10_001 }, (_, index) => ({
      source: '~/source',
      destination: `.config/item-${index}`,
      exclude: [],
    }));
    expect(ConfigSchema.safeParse({ ...input, files }).success).toBe(false);
  });

  it('allows explicit ordinary .zshrc and .gitconfig mappings', () => {
    const files = [{ source: '~/zshrc', destination: '.zshrc' }, { source: '~/gitconfig', destination: '.gitconfig' }];
    expect(ConfigSchema.safeParse({ ...input, files }).success).toBe(true);
  });

  it('rejects mappings that overlap credentials or credential ancestors', () => {
    const credentials = { files: [{ source: { type: 'env', name: 'AUTH' }, destination: '.config/example/auth.json' }] };
    expect(ConfigSchema.safeParse({ ...input, files: [{ source: '~/config', destination: '.config/example' }], credentials }).success).toBe(false);
    expect(ConfigSchema.safeParse({ ...input, credentials: { files: [
      { source: { type: 'env', name: 'ONE' }, destination: '.tokens' },
      { source: { type: 'env', name: 'TWO' }, destination: '.tokens/nested' },
    ] } }).success).toBe(false);
  });

  it.each(['.pi', '.pi/agent', '.config', '.pi/reflections', '.pi/workflow-state', '.pi/agent/sessions/session.jsonl', '.pi/agent/logs/debug.log', '.pi/agent/trust.json', '.pi/agent/models-store.json', '.pi/agent/pi-crash.log', '.pi/agent/node_modules/package/index.js', '.pi/agent/cache/data', '.pi/agent/.cache/data'])('protects Pi runtime state and directory roots from all file references: %s', destination => {
    expect(ConfigSchema.safeParse({ ...input, files: [{ source: '~/source', destination }] }).success).toBe(false);
    expect(ConfigSchema.safeParse({ ...input, credentials: { files: [{ source: { type: 'env', name: 'TOKEN' }, destination }] } }).success).toBe(false);
  });

  it.each(['node_modules', 'node_modules/token', '.config/example/node_modules/token', 'nested/node_modules/deep/token'])('rejects node_modules components in ordinary and credential destinations: %s', destination => {
    expect(ConfigSchema.safeParse({ ...input, files: [{ source: '~/source', destination }] }).success).toBe(false);
    expect(ConfigSchema.safeParse({ ...input, credentials: { files: [{ source: { type: 'env', name: 'TOKEN' }, destination }] } }).success).toBe(false);
  });

  it.each(['.pi/.env', '.pi/agent/auth.json', '.pi/agent/mcp-auth.json'])('permits an explicit Pi credential file reference for %s', (destination) => {
    expect(ConfigSchema.safeParse({ ...input, credentials: { files: [{ source: { type: 'file', path: `~/${destination}` }, destination }] } }).success).toBe(true);
  });

  it('rejects an environment key that the schema library otherwise discards', () => {
    const environment: object = JSON.parse('{"__proto__":{"type":"env","name":"TOKEN"}}');
    expect(ConfigSchema.safeParse({ ...input, credentials: { environment } }).success).toBe(false);
  });

  it('does not expose accidental literal credentials in validation errors', async () => {
    const directory = await temporaryDirectory();
    await writeFile(join(directory, 'dino.json'), JSON.stringify({ version: 2, ssh: input.ssh, pi: input.pi, targets: { vps: { host: 'build-host', gpu: 'none' } }, credentials: { environment: { TOKEN: 'top-secret-token' } } }));
    await expect(loadConfig(directory, 'vps')).rejects.toThrow('credentials.environment.TOKEN');
    await expect(loadConfig(directory, 'vps')).rejects.not.toThrow('top-secret-token');
  });

  it('reports invalid field paths without returning source values', async () => {
    const directory = await temporaryDirectory();
    await writeFile(join(directory, 'dino.json'), JSON.stringify({ version: 2, ssh: input.ssh, pi: input.pi, targets: { vps: { host: 'secret\ninvalid', gpu: 'none' } } }));
    await expect(loadConfig(directory, 'vps')).rejects.toThrow('Invalid dino.json fields: targets.vps.host');
    await expect(loadConfig(directory, 'vps')).rejects.not.toThrow('secret');
  });

  it('reports malformed JSON without including its contents', async () => {
    const directory = await temporaryDirectory();
    await writeFile(join(directory, 'dino.json'), '{"token":"top-secret"');
    await expect(loadConfig(directory, 'vps')).rejects.toThrow('dino.json must contain valid JSON');
  });

  it('reports a missing config clearly', async () => {
    await expect(loadConfig(await temporaryDirectory(), 'vps')).rejects.toThrow('Cannot read dino.json');
  });
});

describe('configuration initialization', () => {
  it('allows an existing local Git directory without changing it', async () => {
    const directory = await temporaryDirectory();
    await mkdir(join(directory, '.git'));
    await writeFile(join(directory, '.git/marker'), 'keep');
    await initializeConfig(directory, options);
    expect(await readFile(join(directory, '.git/marker'), 'utf8')).toBe('keep');
    expect((await loadConfig(directory, 'vps')).host).toBe(options.host);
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
    await expect(initializeConfig(directory, { ...options, host: '-host' })).rejects.toThrow('Invalid initialization options');
    expect(await readdir(directory)).toEqual([]);
  });
  it('creates a usable pinned workspace with credential references, not credential values', async () => {
    const directory = await temporaryDirectory();
    await initializeConfig(directory, options);
    const config = await loadConfig(directory, 'vps');
    expect(config.host).toBe('build-host');
    expect(config.instance).toBe('workspace');
    expect(config.user).toBe('dev');
    expect(config.image).toBe('images:ubuntu/24.04');
    expect(config.limits).toEqual({ cpus: 4, memoryGiB: 6, diskGiB: 50, poolGiB: 60 });
    expect(config.ssh).toEqual({ alias: 'dino-workspace', publicKey: options.publicKey, identityFile: options.identityFile });
    expect(config.pi).toEqual({ source: options.piSource, exclude: ['extensions/pi-fleet'] });
    expect(config.files).toEqual([]);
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
    expect(flake).toContain('bashInteractive zsh');
    expect(flake).not.toContain('github:');
  });
});
