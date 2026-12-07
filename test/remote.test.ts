import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { createRemoteClient } from '../src/remote/create-remote-client.js';
import { RemoteOperation } from '../src/remote/schemas.js';
import { ConfigSchema } from '../src/config/schemas.js';
import type { ProcessRequest } from '../src/process/types.js';

const directories: string[] = [];
afterEach(async () => { for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true }); });

describe('remote transport', () => {
  it('sends credential values only through encrypted SSH stdin', async () => {
    const directory = await mkdtemp(join(tmpdir(), 'dino-remote-'));
    directories.push(directory);
    await writeFile(join(directory, 'launcher.py'), 'print("launcher")');
    await writeFile(join(directory, 'controller.py'), 'def dispatch(request): pass');
    const calls: ProcessRequest[] = [];
    const remote = createRemoteClient(async request => {
      calls.push(request);
      return { stdout: JSON.stringify({ ok: true, result: { ready: true } }), stderr: '' };
    }, directory);
    const config = ConfigSchema.parse({
      version: 2, target: 'vps', gpu: 'none', host: 'dino', instance: 'workspace', user: 'dev', image: 'images:ubuntu/24.04',
      limits: { cpus: 4, memoryGiB: 6, diskGiB: 50, poolGiB: 60 },
      ssh: { alias: 'dino-workspace', publicKey: '~/.ssh/dino.pub', identityFile: '~/.ssh/dino' },
      pi: { source: '~/.pi/agent', exclude: ['extensions/pi-fleet'] },
      files: [],
      credentials: { environment: {}, files: [] },
    });
    expect(await remote({ operation: RemoteOperation.REBUILD, config, credentials: { environment: { GH_TOKEN: 'secret-token' }, files: [] } })).toEqual({ ready: true });
    expect(calls).toHaveLength(1);
    const call = calls[0]!;
    expect(call.args).toContain('dino');
    expect(call.args).toContain('StrictHostKeyChecking=yes');
    expect(call.args).toContain('ForwardAgent=no');
    expect(call.args.join(' ')).not.toContain('secret-token');
    expect(JSON.parse(call.input!).request.credentials.environment.GH_TOKEN).toBe('secret-token');
    expect(JSON.parse(call.input!).modules).toEqual({ 'controller.py': 'def dispatch(request): pass' });
  });
});
