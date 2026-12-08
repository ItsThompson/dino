import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { createRemoteClient } from '../src/remote/create-remote-client.js';
import { ProgressStage, RemoteOperation, type ProgressEvent } from '../src/remote/schemas.js';
import { ConfigSchema } from '../src/config/schemas.js';
import type { ProcessRequest } from '../src/process/types.js';
import { runProcess } from '../src/process/run-process.js';

const directories: string[] = [];
afterEach(async () => { for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true }); });

const config = ConfigSchema.parse({
  version: 2, target: 'vps', gpu: 'none', host: 'dino', instance: 'workspace', user: 'dev', image: 'images:ubuntu/24.04',
  limits: { cpus: 4, memoryGiB: 6, diskGiB: 50, poolGiB: 60 },
  ssh: { alias: 'dino-workspace', publicKey: '~/.ssh/dino.pub', identityFile: '~/.ssh/dino' },
  pi: { source: '~/.pi/agent', exclude: ['extensions/pi-fleet'] },
  files: [], credentials: { environment: {}, files: [] },
});

const progress: ProgressEvent = { type: 'dino-progress', stage: ProgressStage.FETCHING_IMAGE, elapsedSeconds: 2, stageElapsedSeconds: 1 };

async function createAssets() {
  const directory = await mkdtemp(join(tmpdir(), 'dino-remote-'));
  directories.push(directory);
  await writeFile(join(directory, 'launcher.py'), 'print("launcher")');
  return directory;
}

describe('remote transport', () => {
  it('delivers progress while a real subprocess still waits for completion', async () => {
    const directory = await createAssets();
    const acknowledged = join(directory, 'acknowledged');
    const script = `
      const fs = require('node:fs');
      process.stderr.write(${JSON.stringify(JSON.stringify(progress) + '\n')});
      const timer = setInterval(() => {
        if (!fs.existsSync(${JSON.stringify(acknowledged)})) return;
        clearInterval(timer);
        process.stdout.write(JSON.stringify({ ok: true, result: { ready: true } }));
      }, 10);
    `;
    const events: ProgressEvent[] = [];
    const remote = createRemoteClient(request => runProcess({
      ...request, command: process.execPath, args: ['-e', script], timeoutMs: 1_000,
    }), directory);

    const result = await remote({ operation: RemoteOperation.REBUILD, config }, event => {
      events.push(event);
      writeFileSync(acknowledged, 'received');
    });

    expect(events).toEqual([progress]);
    expect(result).toEqual({ ready: true });
  });

  it('rejects safely if the caller throws while a real subprocess emits progress', async () => {
    const directory = await createAssets();
    const script = `process.stderr.write(${JSON.stringify(JSON.stringify(progress) + '\n')}); setInterval(() => {}, 1000)`;
    const remote = createRemoteClient(request => runProcess({
      ...request, command: process.execPath, args: ['-e', script], timeoutMs: 1_000,
    }), directory);
    await expect(remote({ operation: RemoteOperation.REBUILD, config }, () => {
      throw new Error('private callback details');
    })).rejects.toThrow(/^node stderr callback failed\. The rebuild job may still run\. Run dino --target vps status before retrying rebuild\.$/);
  });

  it('keeps callbacks and incomplete frames separate between invocations', async () => {
    const directory = await createAssets();
    const remote = createRemoteClient(async request => {
      request.onStderr?.(Buffer.from(JSON.stringify(progress)));
      return { stdout: JSON.stringify({ ok: true, result: null }), stderr: '' };
    }, directory);
    const first: ProgressEvent[] = [];
    const second: ProgressEvent[] = [];
    await remote({ operation: RemoteOperation.STATUS, config }, event => first.push(event));
    await remote({ operation: RemoteOperation.STATUS, config });
    await remote({ operation: RemoteOperation.STATUS, config }, event => second.push(event));
    expect(first).toEqual([progress]);
    expect(second).toEqual([progress]);
  });

  it('keeps untrusted stderr separate from the final JSON envelope', async () => {
    const directory = await createAssets();
    const events: ProgressEvent[] = [];
    const remote = createRemoteClient(async request => {
      const stderr = `secret-token\n${JSON.stringify({ ...progress, message: 'secret-token' })}\n${JSON.stringify(progress)}`;
      for (const byte of Buffer.from(stderr)) request.onStderr?.(Buffer.from([byte]));
      return { stdout: JSON.stringify({ ok: true, result: { ready: true } }), stderr };
    }, directory);
    expect(await remote({ operation: RemoteOperation.REBUILD, config }, event => events.push(event))).toEqual({ ready: true });
    expect(events).toEqual([progress]);
  });

  it.each(['not JSON', JSON.stringify({ type: 'dino-progress', stage: 'queued' }), JSON.stringify({ ok: true })])(
    'rejects unexpected stdout without exposing its content: %s', async stdout => {
      const directory = await createAssets();
      const remote = createRemoteClient(async request => {
        request.onStderr?.(Buffer.from(`${JSON.stringify(progress)}\n`));
        return { stdout, stderr: '' };
      }, directory);
      await expect(remote({ operation: RemoteOperation.REBUILD, config }, () => {})).rejects.toThrow(/invalid (JSON|dino) response/);
    },
  );

  it.each(['ssh timed out', 'ssh exited with code 255: connection lost secret-token'])(
    'explains how to resume after rebuild transport failure: %s', async message => {
      const directory = await createAssets();
      const remote = createRemoteClient(async () => { throw new Error(message); }, directory);
      const result = remote({
        operation: RemoteOperation.REBUILD, config,
        credentials: { environment: { GH_TOKEN: 'secret-token' }, files: [] },
      });
      await expect(result).rejects.toThrow('The rebuild job may still run. Run dino --target vps status before retrying rebuild.');
      await expect(result).rejects.not.toThrow('secret-token');
    },
  );

  it('preserves full-secret redaction in a failed remote envelope', async () => {
    const directory = await createAssets();
    const remote = createRemoteClient(async () => ({
      stdout: JSON.stringify({ ok: false, error: 'failed secret-token' }), stderr: '',
    }), directory);
    await expect(remote({
      operation: RemoteOperation.REBUILD, config,
      credentials: { environment: { GH_TOKEN: 'secret-token' }, files: [] },
    })).rejects.toThrow(/^failed \[REDACTED\]$/);
  });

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
