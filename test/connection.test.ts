import { mkdtemp, mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { configureConnection } from '../src/connection/configure-connection.js';
import { ConfigSchema } from '../src/config/schemas.js';

const directories: string[] = [];
afterEach(async () => { for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true }); });

describe('workspace SSH connection', () => {
  it('pins the host key from Incus and preserves the administration configuration', async () => {
    const home = await mkdtemp(join(tmpdir(), 'dino-connection-'));
    directories.push(home);
    const directory = join(home, '.dino');
    await mkdir(join(home, '.ssh'));
    const original = 'Host dino\n  HostName example.com\n  User root\n';
    await writeFile(join(home, '.ssh', 'config'), original);
    const config = ConfigSchema.parse({ host: 'dino', version: 1, ssh: { publicKey: '~/.ssh/dino.pub', identityFile: '~/.ssh/dino' }, pi: { repository: 'https://github.com/example/config.git' } });
    const connection = { ipv4: '10.93.0.2', hostKey: 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEkey', piCommit: 'a'.repeat(40) };
    await configureConnection({ directory, homeDirectory: home, config, connection });
    await configureConnection({ directory, homeDirectory: home, config, connection });
    const sshConfig = await readFile(join(home, '.ssh', 'config'), 'utf8');
    expect(sshConfig).toContain(original);
    expect(sshConfig.match(/^Include /gm)).toHaveLength(1);
    expect(await readFile(join(home, '.ssh', 'config.dino-backup'), 'utf8')).toBe(original);
    const generated = await readFile(join(directory, '.state', 'ssh_config'), 'utf8');
    expect(generated).toContain('ProxyJump dino');
    expect(generated).toContain('StrictHostKeyChecking yes');
    expect(generated).toContain('ForwardAgent no');
    expect(generated).toContain('HostName 10.93.0.2');
    expect(await readFile(join(directory, '.state', 'known_hosts'), 'utf8')).toBe(`dino-workspace ${connection.hostKey}\n`);
  });
});
