import { mkdtemp, readdir, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { initialize } from '../src/ui/initialize.js';
import { loadConfig } from '../src/config/load-config.js';

const directories: string[] = [];
afterEach(async () => { for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true }); });

describe('local source initialization', () => {
  it('creates only the explicitly named target', async () => {
    const directory = await mkdtemp(join(tmpdir(), 'dino-init-'));
    directories.push(directory);
    await initialize(directory, { target: 'custom-pc', host: 'admin', publicKey: '~/.ssh/key.pub' }, false);
    expect((await loadConfig(directory, 'custom-pc')).target).toBe('custom-pc');
    await expect(loadConfig(directory, 'vps')).rejects.toThrow('Unknown target');
  });

  it('defaults to the local Pi directory without creating a Git repository or copying Pi config', async () => {
    const directory = await mkdtemp(join(tmpdir(), 'dino-init-'));
    directories.push(directory);
    await initialize(directory, { target: 'vps', host: 'vps', publicKey: '~/.ssh/key.pub' }, false);
    const config = await loadConfig(directory, 'vps');
    expect(config.pi).toEqual({ source: '~/.pi/agent', exclude: ['extensions/pi-fleet'] });
    expect(config.ssh.identityFile).toBe('~/.ssh/key');
    expect(await readdir(directory)).toEqual(['.gitignore', '.state', 'dino.json', 'workspace']);
  });

  it('stores a custom local Pi reference unchanged', async () => {
    const directory = await mkdtemp(join(tmpdir(), 'dino-init-'));
    directories.push(directory);
    await initialize(directory, { target: 'vps', host: 'vps', publicKey: '~/pub', identityFile: '~/key', piSource: '../agent' }, false);
    expect((await loadConfig(directory, 'vps')).pi.source).toBe('../agent');
  });
});
