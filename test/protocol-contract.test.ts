import { readFile, rm, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, describe, expect, it } from 'vitest';
import { ConfigSchema } from '../src/config/schemas.js';
import { loadConfig } from '../src/config/load-config.js';
import { collectNixFiles } from '../src/config/collect-nix-files.js';
import { collectConfigFiles } from '../src/config/collect-config-files.js';
import { runProcess } from '../src/process/run-process.js';
import { readAuthorizedKey } from '../src/service/read-authorized-key.js';
import { createWorkspaceFixture } from './helpers/create-workspace-fixture.js';

const directories: string[] = [];
afterEach(async () => { for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true }); });
const validateScript = [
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

describe('local and remote configuration contract', () => {
  it.each([
    { override: {}, accepted: true },
    { override: { rex: { tailscale: true } }, accepted: true },
    { override: { rex: { tailscale: false } }, accepted: true },
    { override: { rex: {} }, accepted: false },
    { override: { rex: null }, accepted: false },
    { override: { rex: { tailscale: 'true' } }, accepted: false },
    { override: { rex: { tailscale: 1 } }, accepted: false },
    { override: { rex: { tailscale: null } }, accepted: false },
    { override: { rex: { tailscale: true, hostname: 'other' } }, accepted: false },
    { override: { rex: { tailscale: false, flags: [] } }, accepted: false },
    ...['Workspace', 'work_space', 'work.space', 'workspace-', 'w'.repeat(64), 'w', 'workspace-123', 'w'.repeat(63)].flatMap(alias => [
      { override: { rex: { tailscale: true }, ssh: { alias, publicKey: '~/key.pub', identityFile: '~/key' } }, accepted: ['w', 'workspace-123', 'w'.repeat(63)].includes(alias) },
      { override: { rex: { tailscale: false }, ssh: { alias, publicKey: '~/key.pub', identityFile: '~/key' } }, accepted: true },
    ]),
    { override: { gpu: 'wsl-nvidia', target: 'gaming-pc' }, accepted: true },
    { override: { gpu: 'nvidia' }, accepted: false },
    { override: { target: '../escape' }, accepted: false },
    { override: { target: 'Vps' }, accepted: false },
    { override: { target: 'all' }, accepted: false },
    { override: { devices: { gpu: '/dev/dxg' } }, accepted: false },
    { override: { targets: {} }, accepted: false },
    { override: { version: 1 }, accepted: false },
    { override: { host: 'root@dino-workspace' }, accepted: false },
    { override: { host: 'root@DINO-WORKSPACE' }, accepted: false },
    { override: { instance: 'project-two', user: 'builder' }, accepted: true },
    { override: { image: 'images:ubuntu/22.04' }, accepted: false },
    { override: { instance: 'dino' }, accepted: false },
    { override: { instance: 'default' }, accepted: false },
    { override: { instance: 'workspace-' }, accepted: false },
    { override: { user: 'ubuntu' }, accepted: false },
    { override: { user: 'b'.repeat(32) }, accepted: false },
    { override: { limits: { cpus: 4, memoryGiB: 6, diskGiB: 50, poolGiB: 54 } }, accepted: false },
    { override: { limits: { cpus: 4097, memoryGiB: 6, diskGiB: 50, poolGiB: 60 } }, accepted: false },
    { override: { credentials: { environment: { api_token: { type: 'env', name: 'TOKEN' } }, files: [] } }, accepted: false },
    { override: { credentials: { environment: { GIT_CONFIG_GLOBAL: { type: 'env', name: 'TOKEN' } }, files: [] } }, accepted: false },
    { override: { credentials: { environment: { SSH_AGENT_PID: { type: 'env', name: 'TOKEN' } }, files: [] } }, accepted: false },
    { override: { credentials: { environment: { NODE_PATH: { type: 'env', name: 'TOKEN' } }, files: [] } }, accepted: false },
    { override: { credentials: { environment: { BASH_FUNC_EVIL: { type: 'env', name: 'TOKEN' } }, files: [] } }, accepted: false },
  ])('agrees on complete requests: %j', async ({ override, accepted }) => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const config = { ...await loadConfig(fixture.directory, 'vps'), ...override };
    expect(ConfigSchema.safeParse(config).success).toBe(accepted);
    const environment = Object.fromEntries(Object.keys(config.credentials.environment).map(name => [name, 'test-value']));
    const result = await runProcess({
      command: 'python3', args: ['-c', validateScript, fileURLToPath(new URL('../remote/', import.meta.url))],
      environment: { PYTHONDONTWRITEBYTECODE: '1' },
      input: JSON.stringify({
        operation: 'rebuild', config, credentials: { environment, files: [] },
        authorizedKey: (await readFile(join(fixture.home, '.ssh', 'key.pub'), 'utf8')).trim(),
        nixFiles: await collectNixFiles(fixture.directory),
        configFiles: await collectConfigFiles(await loadConfig(fixture.directory, 'vps'), fixture.directory, fixture.home),
      }),
    });
    expect(result.stdout.trim()).toBe(accepted ? 'accepted' : 'rejected');
  });

  it('rejects malformed public key data locally before any SSH request', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    await writeFile(join(fixture.home, '.ssh', 'key.pub'), 'ssh-ed25519 YQ==');
    await expect(readAuthorizedKey(await loadConfig(fixture.directory, 'vps'), fixture.home)).rejects.toThrow('invalid Ed25519 key data');
  });
});
