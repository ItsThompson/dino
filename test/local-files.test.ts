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
    version: 1, host: 'vps', ssh: { publicKey: '~/key.pub', identityFile: '~/key' }, pi: { source: '~/.pi/agent' },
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

  it('rejects a secret file disguised by a nonsecret destination', async () => {
    const { home, directory, config } = await fixture();
    await writeFile(join(directory, '.env'), 'secret');
    config.files = [{ source: '.env', destination: '.config/example/token', exclude: [] }];
    await expect(collectConfigFiles(config, directory, home)).rejects.toThrow('explicit credential reference');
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
    await expect(collectConfigFiles(config, directory, home)).rejects.toThrow();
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
