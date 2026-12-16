import { mkdir, rename, rm, symlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { afterAll, afterEach, beforeAll, describe, expect, it } from 'vitest';
import { collectConfigFiles } from '../src/config/collect-config-files.js';
import { collectNixFiles } from '../src/config/collect-nix-files.js';
import { loadConfig } from '../src/config/load-config.js';
import type { Config, NixFile } from '../src/config/schemas.js';
import { runProcess } from '../src/process/run-process.js';
import { createWorkspaceService } from '../src/service/create-workspace-service.js';
import { createWorkspaceFixture } from './helpers/create-workspace-fixture.js';
import {
  validateRemoteBatch,
  validateRemoteRequest,
  type RemoteValidationVerdict,
} from './helpers/validate-remote-contract.js';

const directories: string[] = [];
afterEach(async () => {
  for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true });
});

interface ReloadPayload {
  operation: 'reload';
  config: Config;
  nixFiles: NixFile[];
  configFiles: Array<{ destination: string; content: string; mode: number }>;
  credentials: {
    environment: Record<string, string>;
    files: Array<{ destination: string; content: string }>;
  };
  force: unknown;
}

describe('reload upload protocol', () => {
  let baseHome: string;
  let baseConfig: Config;
  let baseNixFiles: NixFile[];

  function makeReloadRequest(): ReloadPayload {
    return {
      operation: 'reload',
      config: structuredClone(baseConfig),
      nixFiles: structuredClone(baseNixFiles),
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

  beforeAll(async () => {
    const fixture = await createWorkspaceFixture();
    baseHome = fixture.home;
    baseConfig = await loadConfig(fixture.directory, 'vps');
    baseConfig.files = [
      { source: '../gitconfig', destination: '.gitconfig', exclude: [] },
      { source: '../example', destination: '.config/example', exclude: [] },
    ];
    baseConfig.credentials.files = [{
      source: { type: 'file', path: '~/local-auth.json' }, destination: '.pi/agent/auth.json',
    }];
    baseNixFiles = await collectNixFiles(fixture.directory, new Set());
  });

  afterAll(async () => {
    if (baseHome) await rm(baseHome, { recursive: true, force: true });
  });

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
    expect(await validateRemoteRequest({
      operation: 'reload', config, configFiles,
      nixFiles: await collectNixFiles(fixture.directory, new Set()),
      credentials: { environment: { GH_TOKEN: 'test-only-token' }, files: [] },
      force: false,
    })).toEqual({ accepted: true });
  });

  it.each([false, true])('accepts a selective reload from the client with toolbox=%s', async toolbox => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const service = createWorkspaceService({
      target: 'vps', directory: fixture.directory, homeDirectory: fixture.home, environment: {},
      remote: validateRemoteRequest, run: runProcess, interactive: async () => {}, confirm: async () => true, progress: () => {},
    });
    expect(await service.reload(false, { files: ['.pi/agent/settings.json'], toolbox })).toEqual({ accepted: true });
  });

  describe('batched remote reload validation contract', () => {
    interface ReloadCase {
      name: string;
      build: () => object;
      expected: RemoteValidationVerdict;
    }

    let cases: ReloadCase[];
    let verdicts: RemoteValidationVerdict[];

    beforeAll(async () => {
      cases = [
        {
          name: 'accepts local configuration, binary executable files, and separate credentials with force=false',
          build: () => ({ ...makeReloadRequest(), force: false }),
          expected: { accepted: true },
        },
        {
          name: 'accepts local configuration, binary executable files, and separate credentials with force=true',
          build: () => ({ ...makeReloadRequest(), force: true }),
          expected: { accepted: true },
        },
        {
          name: 'rejects a non-boolean force flag',
          build: () => ({ ...makeReloadRequest(), force: 'true' }),
          expected: { accepted: false, reason: 'Invalid force flag' },
        },
        {
          name: 'rejects missing configFiles instead of interpreting it as empty',
          build: () => {
            const request = makeReloadRequest();
            Reflect.deleteProperty(request, 'configFiles');
            return request;
          },
          expected: { accepted: false, reason: 'Explicit configFiles list required' },
        },
        {
          name: 'rejects missing credentials instead of interpreting it as empty',
          build: () => {
            const request = makeReloadRequest();
            Reflect.deleteProperty(request, 'credentials');
            return request;
          },
          expected: { accepted: false, reason: 'Explicit credentials object required' },
        },
        ...[
          ['.pi/agent/auth.json', 'Reserved credential destination'],
          ['.pi/agent/mcp-auth.json', 'Reserved credential destination'],
          ['.pi/.env', 'Reserved credential destination'],
          ['.ssh/authorized_keys', 'Reserved home destination'],
          ['.zshenv', 'Reserved home destination'],
          ['.config/dino/manifest.json', 'Reserved home destination'],
          ['../outside', 'Path traversal rejected'],
          ['.pi/agent/auth.json/child', 'Reserved credential destination'],
        ].map(([destination, reason]): ReloadCase => ({
          name: `rejects an ordinary upload to protected destination ${destination}`,
          build: () => {
            const request = makeReloadRequest();
            request.configFiles[0]!.destination = destination!;
            return request;
          },
          expected: { accepted: false, reason: reason! },
        })),
        {
          name: 'rejects parent-child collisions between ordinary uploaded files',
          build: () => {
            const request = makeReloadRequest();
            request.configFiles[1]!.destination = '.gitconfig/child';
            return request;
          },
          expected: { accepted: false, reason: 'Duplicate or overlapping uploaded path' },
        },
        ...[0o600, 0o777, 0o4755].map((mode): ReloadCase => ({
          name: `rejects unsupported ordinary file mode ${mode}`,
          build: () => {
            const request = makeReloadRequest();
            request.configFiles[0]!.mode = mode;
            return request;
          },
          expected: { accepted: false, reason: 'Invalid ordinary file mode' },
        })),
        {
          name: 'accepts a complete Pi snapshot that exceeds the old 64-file Nix limit',
          build: () => {
            const request = makeReloadRequest();
            request.configFiles = Array.from({ length: 100 }, (_, index) => ({
              destination: `.pi/agent/prompts/example-${index}.md`,
              content: Buffer.from(`Prompt ${index}\n`).toString('base64'),
              mode: 0o644,
            }));
            return request;
          },
          expected: { accepted: true },
        },
      ];
      verdicts = await validateRemoteBatch(cases.map(entry => entry.build()));
    });

    it('matches expected remote acceptance and rejection reasons across all reload cases', () => {
      for (const [index, entry] of cases.entries()) {
        expect(verdicts[index], entry.name).toEqual(entry.expected);
      }
    });
  });
});
