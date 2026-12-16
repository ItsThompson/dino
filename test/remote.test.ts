import { mkdir, mkdtemp, rm, unlink, writeFile } from 'node:fs/promises';
import { writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { createRemoteClient } from '../src/remote/create-remote-client.js';
import { parseJsonResponse } from '../src/remote/parse-json-response.js';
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

  it.each([
    { stdout: 'not JSON', expected: /^The remote host returned an invalid JSON response$/ },
    { stdout: JSON.stringify({ type: 'dino-progress', stage: 'queued' }), expected: /^The remote host returned an invalid dino response$/ },
    { stdout: JSON.stringify({ ok: true }), expected: /^The remote host returned an invalid dino response$/ },
  ])(
    'rejects unexpected stdout with target-neutral wording: $stdout', async ({ stdout, expected }) => {
      const directory = await createAssets();
      const remote = createRemoteClient(async request => {
        request.onStderr?.(Buffer.from(`${JSON.stringify(progress)}\n`));
        return { stdout, stderr: '' };
      }, directory);
      await expect(remote({ operation: RemoteOperation.REBUILD, config }, () => {})).rejects.toThrow(expected);
    },
  );

  it('supports a custom error message when parsing invalid JSON responses', () => {
    expect(() => parseJsonResponse('not-json-secret', 'Custom host JSON error')).toThrow(/^Custom host JSON error$/);
  });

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

  it('includes rebuild resume guidance for REBUILD_STATUS and omits it for STATUS', async () => {
    const directory = await createAssets();
    const remote = createRemoteClient(async () => { throw new Error('ssh exited with code 255: secret-token'); }, directory);
    const credentials = { environment: { GH_TOKEN: 'secret-token' }, files: [] };

    await expect(remote({ operation: RemoteOperation.REBUILD_STATUS, config, credentials }))
      .rejects.toThrow(/^ssh exited with code 255: \[REDACTED\]\. The rebuild job may still run\. Run dino --target vps status before retrying rebuild\.$/);
    await expect(remote({ operation: RemoteOperation.STATUS, config, credentials }))
      .rejects.toThrow(/^ssh exited with code 255: \[REDACTED\]$/);
  });

  it('falls back to a safe message when transport rejects with a non-Error value', async () => {
    const directory = await createAssets();
    const remote = createRemoteClient(async () => { throw 'raw-non-error-secret'; }, directory);

    await expect(remote({ operation: RemoteOperation.STATUS, config })).rejects.toThrow(/^SSH request failed$/);
    await expect(remote({ operation: RemoteOperation.REBUILD, config }))
      .rejects.toThrow(/^SSH request failed\. The rebuild job may still run\. Run dino --target vps status before retrying rebuild\.$/);
  });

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

  it('redacts file credentials in base64, raw UTF-8, trimmed, and JSON-escaped forms across SSH and envelope failures', async () => {
    const directory = await createAssets();
    const rawContent = 'file-"quoted"-secret\n';
    const trimmedContent = 'file-"quoted"-secret';
    const base64Content = Buffer.from(rawContent, 'utf8').toString('base64');
    const jsonEscapedRaw = JSON.stringify(rawContent).slice(1, -1);
    const jsonEscapedTrimmed = JSON.stringify(trimmedContent).slice(1, -1);
    const credentials = {
      environment: {},
      files: [{ destination: '~/.config/token', content: base64Content, mode: 0o600 }],
    };
    const leaked = `b64=${base64Content} raw=${rawContent} trimmed=${trimmedContent} jsonRaw=${jsonEscapedRaw} jsonTrimmed=${jsonEscapedTrimmed}`;

    const sshErrorRemote = createRemoteClient(async () => { throw new Error(leaked); }, directory);
    await expect(sshErrorRemote({ operation: RemoteOperation.STATUS, config, credentials }))
      .rejects.toThrow(/^b64=\[REDACTED\] raw=\[REDACTED\] trimmed=\[REDACTED\] jsonRaw=\[REDACTED\] jsonTrimmed=\[REDACTED\]$/);

    const envelopeErrorRemote = createRemoteClient(async () => ({
      stdout: JSON.stringify({ ok: false, error: leaked }),
      stderr: '',
    }), directory);
    await expect(envelopeErrorRemote({ operation: RemoteOperation.STATUS, config, credentials }))
      .rejects.toThrow(/^b64=\[REDACTED\] raw=\[REDACTED\] trimmed=\[REDACTED\] jsonRaw=\[REDACTED\] jsonTrimmed=\[REDACTED\]$/);

    const subprocessRemote = createRemoteClient(request => runProcess({
      ...request,
      command: process.execPath,
      args: ['-e', `process.stderr.write(${JSON.stringify(rawContent)}); process.exit(1);`],
    }), directory);
    await expect(subprocessRemote({ operation: RemoteOperation.STATUS, config, credentials }))
      .rejects.toThrow(/^node exited with code 1: \[REDACTED\]$/);
  });

  it('caches the Python asset bundle across invocations and skips non-Python files and subdirectories', async () => {
    const directory = await mkdtemp(join(tmpdir(), 'dino-remote-'));
    directories.push(directory);
    const launcherSource = "print('it\\'s $HOME $(false)')";
    await writeFile(join(directory, 'launcher.py'), launcherSource);
    await writeFile(join(directory, 'controller.py'), 'def dispatch(request): pass');
    await writeFile(join(directory, 'notes.txt'), 'ignore me');
    await mkdir(join(directory, 'nested.py'));
    await writeFile(join(directory, 'nested.py', 'ignored.py'), 'print("nested")');

    const calls: ProcessRequest[] = [];
    const remote = createRemoteClient(async request => {
      calls.push(request);
      return { stdout: JSON.stringify({ ok: true, result: { ready: true } }), stderr: '' };
    }, directory);

    await remote({ operation: RemoteOperation.STATUS, config });
    await unlink(join(directory, 'launcher.py'));
    await unlink(join(directory, 'controller.py'));
    await remote({ operation: RemoteOperation.STATUS, config });
    await remote({ operation: RemoteOperation.STATUS, config });

    expect(calls).toHaveLength(3);
    for (const call of calls) {
      expect(JSON.parse(call.input!).modules).toEqual({ 'controller.py': 'def dispatch(request): pass' });
      expect(call.args.at(-1)).toContain("python3 -c 'print('\\''it\\'\\''s $HOME $(false)'\\'')'");
    }
  });

  it('clears the cached bundle load promise after a transient read failure so later calls succeed', async () => {
    const directory = await mkdtemp(join(tmpdir(), 'dino-remote-'));
    directories.push(directory);
    const remote = createRemoteClient(async () => ({
      stdout: JSON.stringify({ ok: true, result: { recovered: true } }),
      stderr: '',
    }), directory);

    await expect(remote({ operation: RemoteOperation.STATUS, config })).rejects.toThrow(/ENOENT/);
    await writeFile(join(directory, 'launcher.py'), 'print("launcher")');
    await writeFile(join(directory, 'controller.py'), 'def dispatch(request): pass');

    expect(await remote({ operation: RemoteOperation.STATUS, config })).toEqual({ recovered: true });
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
