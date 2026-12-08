import { mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createProgram } from '../src/ui/create-program.js';
import { createRebuildSnapshot } from './helpers/create-rebuild-snapshot.js';
import { createWorkspaceFixture } from './helpers/create-workspace-fixture.js';

const directories: string[] = [];
afterEach(async () => {
  vi.restoreAllMocks();
  vi.unstubAllEnvs();
  for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true });
});

async function fixture(active: boolean) {
  const workspace = await createWorkspaceFixture();
  directories.push(workspace.home);
  const bin = join(workspace.home, 'bin');
  const requests = join(workspace.home, 'operations.jsonl');
  const snapshot = createRebuildSnapshot();
  await mkdir(bin);
  await writeFile(join(bin, 'ssh'), [
    '#!/usr/bin/env node',
    'const fs = require("node:fs");',
    'let input = "";',
    'process.stdin.on("data", chunk => { input += chunk; });',
    'process.stdin.on("end", () => {',
    '  const { request } = JSON.parse(input);',
    `  fs.appendFileSync(${JSON.stringify(requests)}, JSON.stringify({operation:request.operation, hasCredentials: "credentials" in request}) + "\\n");`,
    `  const snapshot = ${JSON.stringify(snapshot)};`,
    `  const completed = fs.readFileSync(${JSON.stringify(requests)}, 'utf8').includes('"operation":"rebuild"');`,
    `  let result = request.operation === 'rebuild-status' ? {rebuild:${active ? 'snapshot' : 'completed ? {...snapshot,status:"succeeded",stage:"complete"} : null'}} : {ready:true};`,
    '  if (request.operation === "rebuild") {',
    '    process.stderr.write(JSON.stringify({type:"dino-progress",stage:"building-toolbox",elapsedSeconds:120,stageElapsedSeconds:90}) + "\\n");',
    '    result = {ipv4:"10.93.0.2",hostKey:"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEhost",runId:snapshot.runId};',
    '  }',
    '  process.stdout.write(JSON.stringify({ok:true,result}));',
    '});',
  ].join('\n'), { mode: 0o755 });
  await writeFile(join(bin, 'rex'), '#!/bin/sh\nprintf "{}\\n"\n', { mode: 0o755 });
  vi.stubEnv('PATH', `${bin}:${process.env.PATH}`);
  vi.stubEnv('LOCAL_TOKEN', 'never-print-this-token');
  const stdout = vi.spyOn(process.stdout, 'write').mockImplementation(() => true);
  const stderr = vi.spyOn(process.stderr, 'write').mockImplementation(() => true);
  const program = createProgram({ homeDirectory: workspace.home, version: 'test', interactive: false });
  return { ...workspace, program, stdout, stderr, requests, snapshot };
}

describe('CLI rebuild progress', () => {
  it('reports an existing rebuild without --yes or available local deployment files', async () => {
    const context = await fixture(true);
    await rm(join(context.home, '.pi'), { recursive: true });
    await context.program.parseAsync(['--config', context.directory, '--target', 'vps', 'rebuild'], { from: 'user' });
    expect(await readFile(context.requests, 'utf8')).toBe('{"operation":"rebuild-status","hasCredentials":false}\n');
    expect(context.stderr.mock.calls.flat().join('')).toContain('Target vps is already rebuilding. Building the Nix toolbox');
    expect(context.stdout).toHaveBeenCalledWith(`${JSON.stringify({ rebuilding: true, rebuild: context.snapshot }, null, 2)}\n`);
  });

  it('still requires --yes before starting an unattended rebuild', async () => {
    const context = await fixture(false);
    await expect(context.program.parseAsync(['--config', context.directory, '--target', 'vps', 'rebuild'], { from: 'user' }))
      .rejects.toThrow('require --yes');
    expect(await readFile(context.requests, 'utf8')).toBe(
      '{"operation":"rebuild-status","hasCredentials":false}\n{"operation":"preflight","hasCredentials":false}\n',
    );
  });

  it('prints trusted live progress to stderr and keeps the final result on stdout', async () => {
    const context = await fixture(false);
    await context.program.parseAsync(['--config', context.directory, '--target', 'vps', 'rebuild', '--yes'], { from: 'user' });
    expect(context.stderr.mock.calls.flat().join('')).toContain('Building the Nix toolbox (2m 0s elapsed; 1m 30s in this stage).');
    expect(context.stderr.mock.calls.flat().join('')).not.toContain('never-print-this-token');
    expect(context.stdout).toHaveBeenCalledWith(`${JSON.stringify({ ready: true, address: 'ssh://dino-workspace' }, null, 2)}\n`);
  });
});
