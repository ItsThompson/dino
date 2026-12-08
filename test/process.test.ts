import { describe, expect, it } from 'vitest';
import { runProcess } from '../src/process/run-process.js';
import { runInteractive } from '../src/process/run-interactive.js';

describe('process boundary', () => {
  it('fails clearly when an external tool is missing', async () => {
    await expect(runProcess({ command: '/nonexistent/dino-test-command', args: [] })).rejects.toThrow('Could not start dino-test-command');
  });

  it('terminates a timed-out subprocess', async () => {
    await expect(runProcess({ command: process.execPath, args: ['-e', 'setInterval(() => {}, 1000)'], timeoutMs: 25 })).rejects.toThrow('timed out');
  });

  it('propagates interactive subprocess exit failures', async () => {
    await expect(runInteractive(process.execPath, ['-e', 'process.exit(3)'])).rejects.toThrow('code 3');
  });

  it('passes data through stdin without expanding shell syntax', async () => {
    const input = '$(touch /tmp/dino-must-not-exist)\nsecret value';
    const result = await runProcess({ command: process.execPath, args: ['-e', 'process.stdin.pipe(process.stdout)'], input });
    expect(result.stdout).toBe(input);
  });

  it('terminates and rejects when a stderr callback throws without leaking its error', async () => {
    await expect(runProcess({
      command: process.execPath,
      args: ['-e', "process.on('SIGTERM', () => {}); process.stderr.write('ready'); setInterval(() => {}, 1000)"],
      timeoutMs: 3_000,
      onStderr: () => { throw new Error('private callback details'); },
    })).rejects.toThrow(/^node stderr callback failed$/);
  });

  it('keeps the combined output limit when stderr is streamed', async () => {
    await expect(runProcess({
      command: process.execPath,
      args: ['-e', "process.stdout.write('x'.repeat(5 * 1024 * 1024)); process.stderr.write('x'.repeat(5 * 1024 * 1024))"],
      onStderr: () => {},
    })).rejects.toThrow('exceeded the output limit');
  });

  it('redacts complete credentials split between stderr chunks', async () => {
    await expect(runProcess({
      command: process.execPath,
      args: ['-e', "process.stderr.write('credential-'); setTimeout(() => { process.stderr.write('value'); process.exitCode = 1; }, 30)"],
      secrets: ['credential-value'],
      onStderr: () => {},
    })).rejects.toThrow(/^node exited with code 1: \[REDACTED\]$/);
  });

  it('redacts credentials from failing subprocess output', async () => {
    await expect(runProcess({
      command: process.execPath,
      args: ['-e', "process.stdin.on('data', value => { process.stderr.write(value); process.exitCode = 1; })"],
      input: 'credential-value',
      secrets: ['credential-value'],
    })).rejects.toThrow('node exited with code 1: [REDACTED]');
  });
});
