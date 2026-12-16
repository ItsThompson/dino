import { mkdir, rename, rm, symlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, describe, expect, it } from 'vitest';
import { collectConfigFiles } from '../src/config/collect-config-files.js';
import { collectNixFiles } from '../src/config/collect-nix-files.js';
import { loadConfig } from '../src/config/load-config.js';
import { runProcess } from '../src/process/run-process.js';
import { createWorkspaceService } from '../src/service/create-workspace-service.js';
import { createWorkspaceFixture } from './helpers/create-workspace-fixture.js';

const directories: string[] = [];
afterEach(async () => {
  for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true });
});

const validator = [
  'import json,sys',
  'sys.path.insert(0,sys.argv[1])',
  'from validation import validate',
  'from common import DinoError',
  'try:',
  '    validate(json.load(sys.stdin))',
  'except DinoError:',
  '    print("rejected")',
  'else:',
  '    print("accepted")',
].join('\n');

async function reloadRequest() {
  const fixture = await createWorkspaceFixture();
  directories.push(fixture.home);
  const config = await loadConfig(fixture.directory, 'vps');
  config.files = [
    { source: '../gitconfig', destination: '.gitconfig', exclude: [] },
    { source: '../example', destination: '.config/example', exclude: [] },
  ];
  config.credentials.files = [{
    source: { type: 'file', path: '~/local-auth.json' }, destination: '.pi/agent/auth.json',
  }];
  return {
    operation: 'reload',
    config,
    nixFiles: await collectNixFiles(fixture.directory),
    configFiles: [
      { destination: '.gitconfig', content: Buffer.from('[user]\nname = example\n').toString('base64'), mode: 0o644 },
      { destination: '.config/example/tool', content: Buffer.from([0, 255, 128, 10]).toString('base64'), mode: 0o755 },
      { destination: '.pi/agent/settings.json', content: Buffer.from('{}\n').toString('base64'), mode: 0o644 },
    ],
    credentials: {
      environment: { GH_TOKEN: 'test-only-token' },
      files: [{ destination: '.pi/agent/auth.json', content: Buffer.from('{"test":true}').toString('base64') }],
    },
    force: false,
  };
}

async function remoteVerdict(request: object): Promise<string> {
  const result = await runProcess({
    command: 'python3',
    args: ['-c', validator, fileURLToPath(new URL('../remote/', import.meta.url))],
    environment: { PYTHONDONTWRITEBYTECODE: '1' },
    input: JSON.stringify(request),
  });
  return result.stdout.trim();
}

describe('reload upload protocol', () => {
  it('validates real collected snapshots through the ~/.dino configuration alias', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const configRoot = join(fixture.home, '.config');
    await mkdir(configRoot, { recursive: true });
    await rename(fixture.directory, join(configRoot, 'dino'));
    await symlink(join(configRoot, 'dino'), fixture.directory);
    const source = join(configRoot, 'shared');
    await mkdir(source);
    await writeFile(join(source, 'config.json'), '{"shared":true}\n');
    const executable = Buffer.from([0, 255, 128, 10]);
    await writeFile(join(source, 'executable'), executable, { mode: 0o755 });
    await writeFile(join(source, '.env'), 'DO_NOT_UPLOAD=test-only-secret\n');
    const config = await loadConfig(fixture.directory, 'vps');
    config.files = [{ source: '../shared', destination: '.config/shared', exclude: [] }];
    const configFiles = await collectConfigFiles(config, fixture.directory, fixture.home);
    expect(configFiles.filter(file => file.destination.startsWith('.config/shared/'))).toEqual([
      { destination: '.config/shared/config.json', content: Buffer.from('{"shared":true}\n').toString('base64'), mode: 0o644 },
      { destination: '.config/shared/executable', content: executable.toString('base64'), mode: 0o755 },
    ]);
    expect(await remoteVerdict({
      operation: 'reload', config, configFiles,
      nixFiles: await collectNixFiles(fixture.directory),
      credentials: { environment: { GH_TOKEN: 'test-only-token' }, files: [] },
      force: false,
    })).toBe('accepted');
  });

  it.each([false, true])('accepts local configuration, binary executable files, and separate credentials with force=%s', async (force) => {
    const request = await reloadRequest();
    request.force = force;
    expect(await remoteVerdict(request)).toBe('accepted');
  });

  it.each([false, true])('accepts a selective reload from the client with toolbox=%s', async toolbox => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const service = createWorkspaceService({
      target: 'vps', directory: fixture.directory, homeDirectory: fixture.home, environment: {},
      remote: remoteVerdict, run: runProcess, interactive: async () => {}, confirm: async () => true, progress: () => {},
    });
    expect(await service.reload(false, { files: ['.pi/agent/settings.json'], toolbox })).toBe('accepted');
  });

  it('rejects a non-boolean force flag', async () => {
    expect(await remoteVerdict({ ...await reloadRequest(), force: 'true' })).toBe('rejected');
  });

  it.each(['configFiles', 'credentials'])('rejects missing %s instead of interpreting it as an empty desired state', async (field) => {
    const request = await reloadRequest();
    Reflect.deleteProperty(request, field);
    expect(await remoteVerdict(request)).toBe('rejected');
  });

  it.each([
    '.pi/agent/auth.json',
    '.pi/agent/mcp-auth.json',
    '.pi/.env',
    '.ssh/authorized_keys',
    '.zshenv',
    '.config/dino/manifest.json',
    '../outside',
  ])('rejects an ordinary upload to protected destination %s', async (destination) => {
    const request = await reloadRequest();
    request.configFiles[0]!.destination = destination;
    expect(await remoteVerdict(request)).toBe('rejected');
  });

  it('rejects an ordinary upload beneath a credential destination', async () => {
    const request = await reloadRequest();
    request.configFiles[0]!.destination = '.pi/agent/auth.json/child';
    expect(await remoteVerdict(request)).toBe('rejected');
  });

  it('rejects parent-child collisions between ordinary uploaded files', async () => {
    const request = await reloadRequest();
    request.configFiles[1]!.destination = '.gitconfig/child';
    expect(await remoteVerdict(request)).toBe('rejected');
  });

  it.each([0o600, 0o777, 0o4755])('rejects unsupported ordinary file mode %s', async (mode) => {
    const request = await reloadRequest();
    request.configFiles[0]!.mode = mode;
    expect(await remoteVerdict(request)).toBe('rejected');
  });

  it('accepts a complete Pi snapshot that exceeds the old 64-file Nix limit', async () => {
    const request = await reloadRequest();
    request.configFiles = Array.from({ length: 100 }, (_, index) => ({
      destination: `.pi/agent/prompts/example-${index}.md`,
      content: Buffer.from(`Prompt ${index}\n`).toString('base64'),
      mode: 0o644,
    }));
    expect(await remoteVerdict(request)).toBe('accepted');
  });
});
