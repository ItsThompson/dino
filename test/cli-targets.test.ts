import { access, mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { confirm, select } from '@clack/prompts';
import { createProgram } from '../src/ui/create-program.js';
import { createWorkspaceFixture } from './helpers/create-workspace-fixture.js';

vi.mock('@clack/prompts', () => ({ confirm: vi.fn(), select: vi.fn(), intro: vi.fn(), isCancel: (value: unknown) => typeof value === 'symbol' }));
const directories: string[] = [];
afterEach(async () => {
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
  for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true });
});
async function fixture() {
  const workspace = await createWorkspaceFixture();
  directories.push(workspace.home);
  const bin = join(workspace.home, 'bin');
  const contacted = join(workspace.home, 'contacted.json');
  await mkdir(bin);
  await writeFile(join(bin, 'ssh'), [
    '#!/usr/bin/env node',
    'const fs = require("node:fs");',
    'let input = "";',
    'process.stdin.on("data", chunk => { input += chunk; });',
    'process.stdin.on("end", () => {',
    '  const { request } = JSON.parse(input);',
    `  fs.writeFileSync(${JSON.stringify(contacted)}, JSON.stringify(request));`,
    '  process.stdout.write(JSON.stringify({ok:true,result:{ready:true}}));',
    '});',
  ].join('\n'), { mode: 0o755 });
  vi.stubEnv('PATH', `${bin}:${process.env.PATH}`);
  vi.spyOn(process.stdout, 'write').mockImplementation(() => true);
  vi.spyOn(process.stderr, 'write').mockImplementation(() => true);
  return { ...workspace, contacted };
}

describe('CLI target behavior', () => {
  it.each(['missing', 'other', '../escape', 'Vps'])('rejects %s selection before the SSH boundary', async target => {
    const { home, directory, contacted } = await fixture();
    const program = createProgram({ homeDirectory: home, version: 'test', interactive: false });
    const args = ['--config', directory, ...(target === 'missing' ? [] : ['--target', target]), 'status'];
    await expect(program.parseAsync(args, { from: 'user' })).rejects.toThrow(/target/i);
    await expect(access(contacted)).rejects.toThrow();
  });

  it('cancels the target picker without reading credentials or contacting SSH', async () => {
    const { home, directory, contacted } = await fixture();
    await rm(join(home, '.pi'), { recursive: true });
    vi.mocked(select).mockResolvedValue(Symbol('cancel'));
    const program = createProgram({ homeDirectory: home, version: 'test', interactive: true });
    await expect(program.parseAsync(['--config', directory, 'rebuild', '--yes'], { from: 'user' })).rejects.toThrow('Canceled');
    expect(select).toHaveBeenCalledWith({ message: 'Select a target', options: [{ value: 'vps', label: 'vps: dino/workspace' }] });
    await expect(access(contacted)).rejects.toThrow();
  });

  it('requires the picker even with one target and --yes, then sends the selected configuration', async () => {
    const { home, directory, contacted } = await fixture();
    vi.mocked(select).mockResolvedValue('vps');
    const program = createProgram({ homeDirectory: home, version: 'test', interactive: true });
    await program.parseAsync(['--config', directory, 'bootstrap', '--yes'], { from: 'user' });
    expect(select).toHaveBeenCalledWith({ message: 'Select a target', options: [{ value: 'vps', label: 'vps: dino/workspace' }] });
    expect(confirm).not.toHaveBeenCalled();
    const request = JSON.parse(await readFile(contacted, 'utf8'));
    expect(request.config).toMatchObject({ version: 2, target: 'vps', host: 'dino', gpu: 'none' });
    expect(request.config).not.toHaveProperty('targets');
  });

  it('runs migration locally without a target, SSH, or changes to the global SSH file', async () => {
    const { home, directory, contacted } = await fixture();
    const legacy = { version: 1, host: 'dino', ssh: { publicKey: '~/.ssh/key.pub', identityFile: '~/.ssh/key' }, pi: { source: '~/.pi/agent' } };
    await writeFile(join(directory, 'dino.json'), JSON.stringify(legacy));
    const sshConfig = 'Host gaming-pc\n  HostName existing\n';
    await writeFile(join(home, '.ssh/config'), sshConfig);
    const program = createProgram({ homeDirectory: home, version: 'test', interactive: false });
    await program.parseAsync(['--config', directory, 'migrate'], { from: 'user' });
    expect(JSON.parse(await readFile(join(directory, 'dino.json'), 'utf8')).targets['gaming-pc'].host).toBe('gaming-pc-admin');
    expect(await readFile(join(home, '.ssh/config'), 'utf8')).toBe(sshConfig);
    await expect(access(contacted)).rejects.toThrow();
  });
});
