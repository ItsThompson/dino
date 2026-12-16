import { mkdir, rm, writeFile } from 'node:fs/promises';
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

async function cliFixture() {
  const fixture = await createWorkspaceFixture();
  directories.push(fixture.home);
  const bin = join(fixture.home, 'bin');
  await mkdir(bin);
  // Replace only the external SSH transport; exercise CLI, collection and serialization together.
  await writeFile(join(bin, 'ssh'), [
    '#!/usr/bin/env node',
    'let input = "";',
    'process.stdin.on("data", chunk => { input += chunk; });',
    'process.stdin.on("end", () => {',
    '  const { request } = JSON.parse(input);',
    '  const result = { operation: request.operation, force: request.force, destinations: request.configFiles.map(file => file.destination) };',
    '  if (request.selection) Object.assign(result, {selection: request.selection, nix: request.nixFiles.map(file => file.path)});',
    '  process.stdout.write(JSON.stringify({ ok: true, result }));',
    '});',
  ].join('\n'), { mode: 0o755 });
  vi.stubEnv('PATH', `${bin}:${process.env.PATH}`);
  vi.stubEnv('LOCAL_TOKEN', 'local-only-token');
  const stdout = vi.spyOn(process.stdout, 'write').mockImplementation(() => true);
  vi.spyOn(process.stderr, 'write').mockImplementation(() => true);
  return { ...fixture, stdout };
}

describe('CLI reload transport', () => {
  it('passes --force to the reload request without requiring --yes', async () => {
    const fixture = await cliFixture();
    const program = createProgram({ homeDirectory: fixture.home, version: '0.1.0', interactive: false });
    await program.parseAsync(['--config', fixture.directory, '--target', 'vps', 'reload', '--force'], { from: 'user' });
    expect(fixture.stdout).toHaveBeenCalledWith(`${JSON.stringify({ operation: 'reload', force: true, destinations: ['.pi/agent/settings.json'] }, null, 2)}\n`);
  });

  it('combines repeated file selectors with --toolbox and --force', async () => {
    const fixture = await cliFixture();
    await writeFile(join(fixture.home, '.pi/agent/theme'), 'blue');
    const program = createProgram({ homeDirectory: fixture.home, version: '0.1.0', interactive: false });
    await program.parseAsync(['--config', fixture.directory, '--target', 'vps', 'reload', '--file', '.pi/agent/theme', '--toolbox',
      '--file', '.pi/agent/settings.json', '--force'], { from: 'user' });
    const destinations = ['.pi/agent/settings.json', '.pi/agent/theme'];
    expect(fixture.stdout).toHaveBeenCalledWith(`${JSON.stringify({ operation: 'reload', force: true, destinations,
      selection: { files: destinations, toolbox: true }, nix: ['flake.lock', 'flake.nix', 'rex.nix'] }, null, 2)}\n`);
  });

  it.each([false, true])('passes the wizard choice for replacement of server edits: %s', async force => {
    const fixture = await cliFixture();
    vi.mocked(select).mockResolvedValue('reload');
    vi.mocked(confirm).mockResolvedValue(force);
    const program = createProgram({ homeDirectory: fixture.home, version: '0.1.0', interactive: true });
    await program.parseAsync(['--config', fixture.directory, '--target', 'vps'], { from: 'user' });
    expect(fixture.stdout).toHaveBeenCalledWith(`${JSON.stringify({ operation: 'reload', force, destinations: ['.pi/agent/settings.json'] }, null, 2)}\n`);
    expect(confirm).toHaveBeenCalledWith({ message: 'Back up and replace conflicting server configuration edits?', initialValue: false });
  });
});
