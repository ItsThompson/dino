import { mkdir, mkdtemp, realpath, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { collectSensitiveSources } from '../src/config/collect-sensitive-sources.js';
import { ConfigSchema } from '../src/config/schemas.js';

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
