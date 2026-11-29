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

  it('redacts credentials from failing subprocess output', async () => {
    await expect(runProcess({
      command: process.execPath,
      args: ['-e', "process.stdin.on('data', value => { process.stderr.write(value); process.exitCode = 1; })"],
      input: 'credential-value',
      secrets: ['credential-value'],
    })).rejects.toThrow('node exited with code 1: [REDACTED]');
  });
});
