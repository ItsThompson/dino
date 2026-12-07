import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { resolveCredentials } from '../src/config/resolve-credentials.js';
import { ConfigSchema, type Source } from '../src/config/schemas.js';

const directories: string[] = [];
const configWith = (environment: Record<string, Source>, files: Array<{ source: Source; destination: string }> = []) => ConfigSchema.parse({
  version: 2, target: 'vps', gpu: 'none', host: 'vps', ssh: { publicKey: '~/key.pub', identityFile: '~/key' },
  pi: { source: '~/.pi/agent' }, credentials: { environment, files },
});
const unexpectedRun = async (): Promise<string> => { throw new Error('Unexpected process'); };

afterEach(async () => {
  await Promise.all(directories.splice(0).map((directory) => rm(directory, { recursive: true, force: true })));
});

describe('credential resolution', () => {
  it('reads home-relative files and preserves arbitrary bytes in file credentials', async () => {
    const homeDirectory = await mkdtemp(join(tmpdir(), 'dino-credentials-'));
    directories.push(homeDirectory);
    const bytes = Buffer.from([0, 255, 128, 10, 32, 13]);
    await writeFile(join(homeDirectory, 'binary-secret'), bytes);
    await writeFile(join(homeDirectory, 'text-secret'), ' π-token\n');
    const config = configWith(
      { API_TOKEN: { type: 'file', path: '~/text-secret' } },
      [{ source: { type: 'file', path: '~/binary-secret' }, destination: '.pi/agent/auth.json' }],
    );
    const result = await resolveCredentials(config, { homeDirectory, environment: {}, run: unexpectedRun });
    expect(result.environment).toEqual({ API_TOKEN: ' π-token\n' });
    expect(result.files).toEqual([{ destination: '.pi/agent/auth.json', content: bytes.toString('base64') }]);
  });

  it('captures a GitHub keychain token using exact non-secret arguments', async () => {
    const run = vi.fn(async () => 'ghp_private-token\n');
    const config = configWith({ GH_TOKEN: { type: 'github', hostname: 'github.example.com' } });
    expect(await resolveCredentials(config, { homeDirectory: '/home/local', environment: {}, run })).toEqual({ environment: { GH_TOKEN: 'ghp_private-token' }, files: [] });
    expect(run).toHaveBeenCalledExactlyOnceWith('gh', ['auth', 'token', '--hostname', 'github.example.com']);
  });

  it('encodes environment-sourced file values as UTF-8 base64', async () => {
    const config = configWith({}, [{ source: { type: 'env', name: 'LOCAL_AUTH' }, destination: '.pi/agent/auth.json' }]);
    const result = await resolveCredentials(config, { homeDirectory: '/home/local', environment: { LOCAL_AUTH: 'π\n' }, run: unexpectedRun });
    expect(result).toEqual({ environment: {}, files: [{ destination: '.pi/agent/auth.json', content: Buffer.from('π\n').toString('base64') }] });
  });

  it.each([{}, { LOCAL_TOKEN: '' }])('fails clearly for missing or empty required environment credentials', async (environment) => {
    const config = configWith({ API_TOKEN: { type: 'env', name: 'LOCAL_TOKEN' } });
    await expect(resolveCredentials(config, { homeDirectory: '/home/local', environment, run: unexpectedRun })).rejects.toThrow('Required credential is empty or missing for environment.API_TOKEN');
  });

  it('does not return partial credentials or include process output in an error', async () => {
    const run = vi.fn(async () => { throw new Error('stderr contains top-secret-token'); });
    const config = configWith({ GH_TOKEN: { type: 'github', hostname: 'github.com' } });
    await expect(resolveCredentials(config, { homeDirectory: '/home/local', environment: {}, run })).rejects.toThrow('Cannot resolve required credential for environment.GH_TOKEN');
    await expect(resolveCredentials(config, { homeDirectory: '/home/local', environment: {}, run })).rejects.not.toThrow('top-secret-token');
  });

  it('fails clearly when a credential file is missing', async () => {
    const homeDirectory = await mkdtemp(join(tmpdir(), 'dino-credentials-'));
    directories.push(homeDirectory);
    const config = configWith({ API_TOKEN: { type: 'file', path: '~/absent' } });
    await expect(resolveCredentials(config, { homeDirectory, environment: {}, run: unexpectedRun })).rejects.toThrow('Cannot resolve required credential for environment.API_TOKEN');
  });

  it('rejects empty file credentials', async () => {
    const homeDirectory = await mkdtemp(join(tmpdir(), 'dino-credentials-'));
    directories.push(homeDirectory);
    await writeFile(join(homeDirectory, 'empty'), '');
    const config = configWith({}, [{ source: { type: 'file', path: '~/empty' }, destination: '.pi/agent/auth.json' }]);
    await expect(resolveCredentials(config, { homeDirectory, environment: {}, run: unexpectedRun })).rejects.toThrow('Required credential is empty or missing for file .pi/agent/auth.json');
  });

  it.each([Buffer.from([255]), Buffer.from('value\0hidden')])('rejects non-UTF-8 or null bytes in environment credentials', async (content) => {
    const homeDirectory = await mkdtemp(join(tmpdir(), 'dino-credentials-'));
    directories.push(homeDirectory);
    await writeFile(join(homeDirectory, 'invalid'), content);
    const config = configWith({ API_TOKEN: { type: 'file', path: '~/invalid' } });
    await expect(resolveCredentials(config, { homeDirectory, environment: {}, run: unexpectedRun })).rejects.toThrow('must contain valid UTF-8 without null bytes');
  });

  it('rejects empty GitHub output', async () => {
    const config = configWith({ GH_TOKEN: { type: 'github', hostname: 'github.com' } });
    await expect(resolveCredentials(config, { homeDirectory: '/home/local', environment: {}, run: async () => '\n' })).rejects.toThrow('Required credential is empty or missing');
  });
  it('resolves local environment values without changing whitespace or passing secrets to commands', async () => {
    const run = vi.fn(unexpectedRun);
    const config = configWith({ API_TOKEN: { type: 'env', name: 'LOCAL_TOKEN' } });
    const result = await resolveCredentials(config, { homeDirectory: '/home/local', environment: { LOCAL_TOKEN: ' token\nsecond line\n' }, run });
    expect(result).toEqual({ environment: { API_TOKEN: ' token\nsecond line\n' }, files: [] });
    expect(run).not.toHaveBeenCalled();
  });
});
