import { readFile, rm, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { collectConfigFiles } from '../src/config/collect-config-files.js';
import { collectNixFiles } from '../src/config/collect-nix-files.js';
import { loadConfig } from '../src/config/load-config.js';
import { ConfigSchema, type Config, type ConfigFile, type NixFile } from '../src/config/schemas.js';
import { readAuthorizedKey } from '../src/service/read-authorized-key.js';
import { createWorkspaceFixture } from './helpers/create-workspace-fixture.js';
import { validateRemoteBatch, type RemoteValidationVerdict } from './helpers/validate-remote-contract.js';

type ContractCase =
  | { override: Record<string, unknown>; accepted: true }
  | { override: Record<string, unknown>; accepted: false; reason: string };

const contractCases: ContractCase[] = [
  { override: {}, accepted: true },
  { override: { rex: { tailscale: true } }, accepted: true },
  { override: { rex: { tailscale: false } }, accepted: true },
  { override: { rex: {} }, accepted: false, reason: 'Unknown or missing Rex fields' },
  { override: { rex: null }, accepted: false, reason: 'Unknown or missing Rex fields' },
  { override: { rex: { tailscale: 'true' } }, accepted: false, reason: 'Invalid Rex Tailscale flag' },
  { override: { rex: { tailscale: 1 } }, accepted: false, reason: 'Invalid Rex Tailscale flag' },
  { override: { rex: { tailscale: null } }, accepted: false, reason: 'Invalid Rex Tailscale flag' },
  { override: { rex: { tailscale: true, hostname: 'other' } }, accepted: false, reason: 'Unknown or missing Rex fields' },
  { override: { rex: { tailscale: false, flags: [] } }, accepted: false, reason: 'Unknown or missing Rex fields' },
  ...['Workspace', 'work_space', 'work.space', 'workspace-', 'w'.repeat(64), 'w', 'workspace-123', 'w'.repeat(63)].flatMap((alias): ContractCase[] => {
    const validDnsLabel = ['w', 'workspace-123', 'w'.repeat(63)].includes(alias);
    return [
      validDnsLabel
        ? { override: { rex: { tailscale: true }, ssh: { alias, publicKey: '~/key.pub', identityFile: '~/key' } }, accepted: true }
        : {
          override: { rex: { tailscale: true }, ssh: { alias, publicKey: '~/key.pub', identityFile: '~/key' } },
          accepted: false,
          reason: 'Rex Tailscale requires a lowercase DNS label of at most 63 characters',
        },
      { override: { rex: { tailscale: false }, ssh: { alias, publicKey: '~/key.pub', identityFile: '~/key' } }, accepted: true },
    ];
  }),
  { override: { gpu: 'wsl-nvidia', target: 'gaming-pc' }, accepted: true },
  { override: { gpu: 'nvidia' }, accepted: false, reason: 'Invalid GPU capability' },
  { override: { target: '../escape' }, accepted: false, reason: 'Invalid target' },
  { override: { target: 'Vps' }, accepted: false, reason: 'Invalid target' },
  { override: { target: 'all' }, accepted: false, reason: 'Reserved target name' },
  { override: { devices: { gpu: '/dev/dxg' } }, accepted: false, reason: 'Unknown config fields' },
  { override: { targets: {} }, accepted: false, reason: 'Unknown config fields' },
  { override: { version: 1 }, accepted: false, reason: 'Invalid config version' },
  { override: { host: 'root@dino-workspace' }, accepted: false, reason: 'Workspace SSH alias collides with administrative host' },
  { override: { host: 'root@DINO-WORKSPACE' }, accepted: false, reason: 'Workspace SSH alias collides with administrative host' },
  { override: { host: '_host' }, accepted: false, reason: 'Invalid host' },
  { override: { host: '.host' }, accepted: false, reason: 'Invalid host' },
  { override: { host: '@host' }, accepted: false, reason: 'Invalid host' },
  { override: { host: ':host' }, accepted: false, reason: 'Invalid host' },
  { override: { instance: 'project-two', user: 'builder' }, accepted: true },
  { override: { image: 'images:ubuntu/22.04' }, accepted: false, reason: 'Unexpected image' },
  { override: { instance: 'dino' }, accepted: false, reason: 'Reserved instance name' },
  { override: { instance: 'default' }, accepted: false, reason: 'Reserved instance name' },
  { override: { instance: 'workspace-' }, accepted: false, reason: 'Invalid instance name' },
  { override: { user: 'ubuntu' }, accepted: false, reason: 'Reserved workspace user' },
  { override: { user: 'b'.repeat(32) }, accepted: false, reason: 'Invalid workspace user' },
  { override: { limits: { cpus: 4, memoryGiB: 6, diskGiB: 50, poolGiB: 54 } }, accepted: false, reason: 'Pool requires 10 GiB of headroom' },
  { override: { limits: { cpus: 4097, memoryGiB: 6, diskGiB: 50, poolGiB: 60 } }, accepted: false, reason: 'Invalid resource limit' },
  { override: { credentials: { environment: { api_token: { type: 'env', name: 'TOKEN' } }, files: [] } }, accepted: false, reason: 'Invalid credential environment destination' },
  { override: { credentials: { environment: { TOKEN: { type: 'env', name: 'token' } }, files: [] } }, accepted: false, reason: 'Invalid credential environment source' },
  { override: { credentials: { environment: { TOKEN: { type: 'env', name: '_TOKEN' } }, files: [] } }, accepted: false, reason: 'Invalid credential environment source' },
  { override: { credentials: { environment: { GIT_CONFIG_GLOBAL: { type: 'env', name: 'TOKEN' } }, files: [] } }, accepted: false, reason: 'Reserved environment key' },
  { override: { credentials: { environment: { SSH_AGENT_PID: { type: 'env', name: 'TOKEN' } }, files: [] } }, accepted: false, reason: 'Reserved environment key' },
  { override: { credentials: { environment: { NODE_PATH: { type: 'env', name: 'TOKEN' } }, files: [] } }, accepted: false, reason: 'Reserved environment key' },
  { override: { credentials: { environment: { BASH_FUNC_EVIL: { type: 'env', name: 'TOKEN' } }, files: [] } }, accepted: false, reason: 'Reserved environment key' },
  { override: { files: [{ source: '~/secret', destination: '.pi/.env', exclude: [] }] }, accepted: false, reason: 'Reserved credential destination' },
  { override: { files: [{ source: '~/secret', destination: '.pi/agent/auth.json', exclude: [] }] }, accepted: false, reason: 'Reserved credential destination' },
  {
    override: { credentials: { environment: {}, files: [{ source: { type: 'file', path: '~/.pi/.env' }, destination: '.pi/.env' }] } },
    accepted: true,
  },
  {
    override: {
      files: Array.from({ length: 10_001 }, (_, index) => ({
        source: '~/src',
        destination: `.config/item-${index}`,
        exclude: [],
      })),
    },
    accepted: false,
    reason: 'Invalid file mappings',
  },
];

describe('local and remote configuration contract', () => {
  let home: string;
  let directory: string;
  let baseConfig: Config;
  let authorizedKey: string;
  let nixFiles: NixFile[];
  let configFiles: ConfigFile[];
  let verdicts: RemoteValidationVerdict[];

  beforeAll(async () => {
    const fixture = await createWorkspaceFixture();
    home = fixture.home;
    directory = fixture.directory;
    baseConfig = await loadConfig(directory, 'vps');
    authorizedKey = (await readFile(join(home, '.ssh', 'key.pub'), 'utf8')).trim();
    nixFiles = await collectNixFiles(directory, new Set());
    configFiles = await collectConfigFiles(baseConfig, directory, home);

    const requests = contractCases.map(({ override }) => {
      const config = { ...baseConfig, ...override } as Config;
      const environment = Object.fromEntries(Object.keys(config.credentials.environment).map(name => [name, 'test-value']));
      const credentialFiles = config.credentials.files.map(file => ({
        destination: file.destination,
        content: Buffer.from('test-secret\n').toString('base64'),
      }));
      return {
        operation: 'rebuild',
        config,
        credentials: { environment, files: credentialFiles },
        authorizedKey,
        nixFiles,
        configFiles,
      };
    });
    verdicts = await validateRemoteBatch(requests);
  });

  afterAll(async () => {
    if (home) await rm(home, { recursive: true, force: true });
  });

  it.each(contractCases.map((entry, index) => ({ entry, index })))(
    'agrees on complete requests #$index: $entry.override',
    ({ entry, index }) => {
      const config = { ...baseConfig, ...entry.override };
      expect(ConfigSchema.safeParse(config).success).toBe(entry.accepted);
      expect(verdicts[index]).toEqual(
        entry.accepted ? { accepted: true } : { accepted: false, reason: entry.reason },
      );
    },
  );

  it('rejects malformed public key data locally before any SSH request', async () => {
    const fixture = await createWorkspaceFixture();
    try {
      await writeFile(join(fixture.home, '.ssh', 'key.pub'), 'ssh-ed25519 YQ==');
      await expect(readAuthorizedKey(await loadConfig(fixture.directory, 'vps'), fixture.home, fixture.directory)).rejects.toThrow('invalid Ed25519 key data');
    } finally {
      await rm(fixture.home, { recursive: true, force: true });
    }
  });
});
