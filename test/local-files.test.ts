import { chmod, mkdir, mkdtemp, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { collectConfigFiles } from '../src/config/collect-config-files.js';
import { ConfigSchema } from '../src/config/schemas.js';
import { runProcess } from '../src/process/run-process.js';

const directories: string[] = [];
afterEach(async () => { for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true }); });

async function fixture() {
  const home = await mkdtemp(join(tmpdir(), 'dino-local-files-'));
  directories.push(home);
  const directory = join(home, 'dino');
  await mkdir(directory);
  await mkdir(join(home, '.pi/agent'), { recursive: true });
  const config = ConfigSchema.parse({
    version: 2, target: 'vps', gpu: 'none', host: 'vps', ssh: { publicKey: '~/key.pub', identityFile: '~/key' }, pi: { source: '~/.pi/agent' },
  });
  return { home, directory, config };
}

describe('local configuration references', () => {
  it('collects current bytes without consulting Git, including ignored and untracked files', async () => {
    const { home, directory, config } = await fixture();
    await mkdir(join(directory, 'dotfiles'));
    await writeFile(join(directory, 'dotfiles/.gitignore'), 'ignored\n');
    await writeFile(join(directory, 'dotfiles/tracked'), 'committed');
    const git = async (args: string[]) => runProcess({ command: 'git', args: ['-C', join(directory, 'dotfiles'), '-c', 'core.hooksPath=/dev/null', '-c', 'commit.gpgsign=false', '-c', 'user.name=Dino Test', '-c', 'user.email=dino@example.test', ...args] });
    await git(['init', '--template=', '--initial-branch=main']);
    await git(['add', '--', '.gitignore', 'tracked']);
    await git(['commit', '-m', 'fixture']);
    await writeFile(join(directory, 'dotfiles/tracked'), 'uncommitted local change');
    await writeFile(join(directory, 'dotfiles/ignored'), 'ignored local change');
    await writeFile(join(directory, 'dotfiles/untracked'), 'untracked local change');
    await writeFile(join(home, '.pi/agent/settings.json'), '{"local":true}');
    config.files = [{ source: 'dotfiles', destination: '.config/example', exclude: [] }];
    const status = (await git(['status', '--short', '--ignored'])).stdout;
    expect(status).toContain(' M tracked');
    expect(status).toContain('?? untracked');
    expect(status).toContain('!! ignored');
    const files = await collectConfigFiles(config, directory, home);
    expect(files.map(file => file.destination)).toEqual([
      '.config/example/.gitignore', '.config/example/ignored', '.config/example/tracked', '.config/example/untracked', '.pi/agent/settings.json',
    ]);
    expect(Buffer.from(files.find(file => file.destination.endsWith('/ignored'))!.content, 'base64').toString()).toBe('ignored local change');
    expect(Buffer.from(files.find(file => file.destination.endsWith('/tracked'))!.content, 'base64').toString()).toBe('uncommitted local change');
  });

  it('resolves relative references from the real config directory behind ~/.dino', async () => {
    const { home, directory, config } = await fixture();
    const configDirectory = join(home, '.config/dino');
    await mkdir(configDirectory, { recursive: true });
    await mkdir(join(home, '.config/nvim'));
    await writeFile(join(home, '.config/nvim/init.lua'), 'return {}');
    await symlink(configDirectory, join(home, '.dino'));
    config.files = [{ source: '../nvim', destination: '.config/nvim', exclude: [] }];
    const files = await collectConfigFiles(config, join(home, '.dino'), home);
    expect(files).toEqual([{ destination: '.config/nvim/init.lua', content: Buffer.from('return {}').toString('base64'), mode: 0o644 }]);
  });

  it.each(['~', '~/.config', '~/.pi'])('rejects broad home or config roots: %s', async source => {
    const { home, directory, config } = await fixture();
    config.files = [{ source, destination: 'copied', exclude: [] }];
    await expect(collectConfigFiles(config, directory, home)).rejects.toThrow('Reference individual configuration directories');
  });

  it('rejects the filesystem root before inspecting its contents', async () => {
    const { home, directory, config } = await fixture();
    config.files = [{ source: '/', destination: '.config/example', exclude: [] }];
    await expect(collectConfigFiles(config, directory, home)).rejects.toThrow('Reference individual configuration directories');
  });

  it('rejects a source that contains the home directory', async () => {
    const { home, directory, config } = await fixture();
    const nestedHome = join(home, 'nested-home');
    await mkdir(nestedHome);
    config.pi.source = '../.pi/agent';
    config.files = [{ source: '..', destination: '.config/example', exclude: [] }];
    await expect(collectConfigFiles(config, directory, nestedHome)).rejects.toThrow('Reference individual configuration directories');
  });

  it('rejects a secret file disguised by a nonsecret destination', async () => {
    const { home, directory, config } = await fixture();
    await writeFile(join(directory, '.env'), 'secret');
    config.files = [{ source: '.env', destination: '.config/example/token', exclude: [] }];
    await expect(collectConfigFiles(config, directory, home)).rejects.toThrow('explicit credential reference');
  });

  it.each([
    '.ssh/id_ed25519', '.aws/credentials', '.config/gh/hosts.yml',
    '.pi/agent/sessions/session.jsonl', '.pi/agent/cache/state.json',
    '.pi/reflections/record.md', '.pi/workflow-state/run.json',
  ])('rejects an explicit source beneath protected ancestor %s', async source => {
    const { home, directory, config } = await fixture();
    const path = join(home, source);
    await mkdir(join(path, '..'), { recursive: true });
    await writeFile(path, 'test-only-private-data');
    config.files = [{ source: `~/${source}`, destination: '.config/example/innocent-name', exclude: [] }];
    await expect(collectConfigFiles(config, directory, home)).rejects.toThrow('explicit credential reference');
  });

  it('copies GitHub CLI settings without its token store', async () => {
    const { home, directory, config } = await fixture();
    const source = join(home, '.config/gh');
    await mkdir(source, { recursive: true });
    await writeFile(join(source, 'config.yml'), 'git_protocol: https\n');
    await writeFile(join(source, 'hosts.yml'), 'github.com:\n  oauth_token: test-only-private-data\n');
    config.files = [{ source: '~/.config/gh', destination: '.config/gh', exclude: [] }];
    const files = await collectConfigFiles(config, directory, home);
    expect(files).toEqual([
      { destination: '.config/gh/config.yml', content: Buffer.from('git_protocol: https\n').toString('base64'), mode: 0o644 },
    ]);
    expect(files.some(file => Buffer.from(file.content, 'base64').includes('test-only-private-data'))).toBe(false);
  });

  it.each(['ssh', 'credential-file', 'credential-environment'])('omits an arbitrarily named %s source from a mapped directory', async role => {
    const { home, directory, config } = await fixture();
    await mkdir(join(home, 'keys'));
    await writeFile(join(home, 'keys/workspace-identity'), 'test-only-private-data');
    await writeFile(join(home, 'keys/settings.json'), '{}');
    const path = '~/keys/workspace-identity';
    if (role === 'ssh') config.ssh.identityFile = path;
    if (role === 'credential-file') config.credentials.files = [{ source: { type: 'file', path }, destination: '.pi/agent/auth.json' }];
    if (role === 'credential-environment') config.credentials.environment.ACCESS_TOKEN = { type: 'file', path };
    config.files = [{ source: '~/keys', destination: '.config/example', exclude: [] }];
    const files = await collectConfigFiles(config, directory, home);
    expect(files.map(file => file.destination)).toEqual(['.config/example/settings.json']);
    expect(files.some(file => Buffer.from(file.content, 'base64').includes('test-only-private-data'))).toBe(false);
    config.files[0]!.source = path;
    await expect(collectConfigFiles(config, directory, home)).rejects.toThrow('explicit credential reference');
  });

  it('recognizes a declared credential source through its symlink alias', async () => {
    const { home, directory, config } = await fixture();
    await mkdir(join(home, 'app-config'));
    await writeFile(join(home, 'app-config/token'), 'test-only-private-data');
    await writeFile(join(home, 'app-config/settings.json'), '{}');
    await symlink('app-config/token', join(home, 'credential-alias'));
    config.credentials.files = [{ source: { type: 'file', path: '~/credential-alias' }, destination: '.pi/agent/auth.json' }];
    config.files = [{ source: '~/app-config', destination: '.config/example', exclude: [] }];
    expect((await collectConfigFiles(config, directory, home)).map(file => file.destination)).toEqual(['.config/example/settings.json']);
  });

  it('uses the declared Pi excludes instead of hardcoding a local extension name', async () => {
    const { home, directory, config } = await fixture();
    const extension = join(home, '.pi/agent/extensions/pi-fleet');
    await mkdir(extension, { recursive: true });
    await writeFile(join(extension, 'index.ts'), 'export default function() {}');
    config.pi.exclude = [];
    expect((await collectConfigFiles(config, directory, home)).map(file => file.destination)).toEqual([
      '.pi/agent/extensions/pi-fleet/index.ts',
    ]);
  });

  it('excludes Pi runtime state, credentials, caches and the local fleet symlink before inspection', async () => {
    const { home, directory, config } = await fixture();
    const root = join(home, '.pi/agent');
    for (const name of ['sessions', 'logs', 'cache', '.cache', 'node_modules', '.git', 'extensions']) await mkdir(join(root, name));
    for (const name of ['auth.json', 'mcp-auth.json', 'trust.json', 'models-store.json', 'pi-crash.log', '.env', '.env.private']) await writeFile(join(root, name), 'do not upload');
    await symlink('/nonexistent-local-only-fleet', join(root, 'extensions/pi-fleet'));
    await symlink(root, join(root, 'sessions/cycle'));
    await writeFile(join(root, 'settings.json'), '{}');
    await writeFile(join(root, '.env.example'), 'EXAMPLE=value');
    await writeFile(join(root, 'private.pem'), 'do not upload');
    expect((await collectConfigFiles(config, directory, home)).map(file => file.destination)).toEqual(['.pi/agent/.env.example', '.pi/agent/settings.json']);
  });

  it('applies per-reference relative excludes and glob patterns before rejecting symlinks', async () => {
    const { home, directory, config } = await fixture();
    await mkdir(join(directory, 'source'));
    await writeFile(join(directory, 'source/keep'), 'yes');
    await writeFile(join(directory, 'source/drop.tmp'), 'no');
    await symlink('/missing', join(directory, 'source/local-only'));
    config.files = [{ source: 'source', destination: '.config/example', exclude: ['*.tmp', 'local-only'] }];
    expect((await collectConfigFiles(config, directory, home)).map(file => file.destination)).toEqual(['.config/example/keep']);
  });

  it('preserves binary bytes and normalizes executable modes without leaking permission bits', async () => {
    const { home, directory, config } = await fixture();
    const bytes = Buffer.from([0, 255, 128, 13, 10]);
    await writeFile(join(directory, 'binary'), bytes);
    await writeFile(join(directory, 'executable'), '#!/bin/sh\nexit 0\n');
    await chmod(join(directory, 'executable'), 0o751);
    config.files = [
      { source: 'binary', destination: '.config/example/data', exclude: [] },
      { source: 'executable', destination: 'bin/example', exclude: [] },
    ];
    const files = await collectConfigFiles(config, directory, home);
    expect(files).toEqual([
      { destination: '.config/example/data', content: bytes.toString('base64'), mode: 0o644 },
      { destination: 'bin/example', content: Buffer.from('#!/bin/sh\nexit 0\n').toString('base64'), mode: 0o755 },
    ]);
  });

  it('rejects unexpected symlinks and directory cycles instead of following them', async () => {
    const { home, directory, config } = await fixture();
    await symlink(join(home, '.pi/agent'), join(home, '.pi/agent/cycle'));
    await expect(collectConfigFiles(config, directory, home)).rejects.toThrow('symlinks are not allowed');
  });

  it('rejects a source whose parent directory is an unexpected symlink', async () => {
    const { home, directory, config } = await fixture();
    await mkdir(join(directory, 'real'));
    await writeFile(join(directory, 'real/config'), 'local config');
    await symlink(join(directory, 'real'), join(directory, 'alias'));
    config.files = [{ source: 'alias/config', destination: '.gitconfig', exclude: [] }];
    await expect(collectConfigFiles(config, directory, home)).rejects.toThrow('symlinks are not allowed in source paths');
  });

  it('rejects a symlink or ordinary file as the Pi root', async () => {
    const { home, directory, config } = await fixture();
    await writeFile(join(directory, 'plain'), 'not a directory');
    config.pi.source = 'plain';
    await expect(collectConfigFiles(config, directory, home)).rejects.toThrow('Pi source must be a local directory');
    await symlink(join(home, '.pi/agent'), join(directory, 'alias'));
    config.pi.source = 'alias';
    await expect(collectConfigFiles(config, directory, home)).rejects.toThrow('symlinks are not allowed');
  });

  it('rejects missing sources rather than silently removing their deployed files', async () => {
    const { home, directory, config } = await fixture();
    config.files = [{ source: 'missing', destination: '.zshrc', exclude: [] }];
    await expect(collectConfigFiles(config, directory, home)).rejects.toThrow(/ENOENT/i);
  });

  it('rejects files that exceed the remote per-file limit', async () => {
    const { home, directory, config } = await fixture();
    await writeFile(join(home, '.pi/agent/large'), Buffer.alloc(8 * 1024 * 1024 + 1));
    await expect(collectConfigFiles(config, directory, home)).rejects.toThrow('exceeds 8 MiB');
  });

  it('rejects an explicit credential that collides with an ordinary Pi file', async () => {
    const { home, directory, config } = await fixture();
    await writeFile(join(home, '.pi/agent/settings.json'), '{}');
    config.credentials.files = [{ source: { type: 'env', name: 'TOKEN' }, destination: '.pi/agent/settings.json' }];
    await expect(collectConfigFiles(config, directory, home)).rejects.toThrow('overlaps a credential destination');
  });

  it('rejects unsafe filenames before normalizing them into a remote path', async () => {
    const { home, directory, config } = await fixture();
    await writeFile(join(home, '.pi/agent/bad\\name'), 'bad');
    await expect(collectConfigFiles(config, directory, home)).rejects.toThrow('Invalid configuration destination');
  });
});
