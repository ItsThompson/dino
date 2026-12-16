import { spawn } from 'node:child_process';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { runProcess } from '../src/process/run-process.js';
import { runInteractive } from '../src/process/run-interactive.js';

vi.mock('node:child_process', async importOriginal => {
  const actual = await importOriginal<typeof import('node:child_process')>();
  return { ...actual, spawn: vi.fn(actual.spawn) };
});

afterEach(async () => {
  const actual = await vi.importActual<typeof import('node:child_process')>('node:child_process');
  vi.mocked(spawn).mockImplementation(actual.spawn);
});

describe('process boundary', () => {
  it('fails clearly when an external tool is missing', async () => {
    await expect(runProcess({ command: '/nonexistent/dino-test-command', args: [] })).rejects.toThrow('Could not start dino-test-command');
  });

  it('terminates a timed-out subprocess', async () => {
    await expect(runProcess({ command: process.execPath, args: ['-e', 'setInterval(() => {}, 1000)'], timeoutMs: 25 })).rejects.toThrow('timed out');
  });

  it('escalates from SIGTERM to SIGKILL when a timed-out subprocess ignores SIGTERM', async () => {
    let sawReady = false;
    await expect(runProcess({
      command: process.execPath,
      args: ['-e', "process.on('SIGTERM', () => {}); process.stderr.write('ready'); setInterval(() => {}, 1000)"],
      timeoutMs: 250,
      onStderr: chunk => {
        if (chunk.toString('utf8').includes('ready')) sawReady = true;
      },
    })).rejects.toThrow(/^node timed out$/);
    expect(sawReady).toBe(true);
  });

  it('formats signal-terminated subprocess failures', async () => {
    await expect(runProcess({
      command: process.execPath,
      args: ['-e', "process.kill(process.pid, 'SIGTERM')"],
    })).rejects.toThrow(/^node exited with signal SIGTERM$/);
  });

  it('omits trailing detail when a failing subprocess produces empty stderr', async () => {
    await expect(runProcess({
      command: process.execPath,
      args: ['-e', 'process.exit(7)'],
    })).rejects.toThrow(/^node exited with code 7$/);
  });

  it('tolerates stdin EPIPE when a subprocess exits without reading large input', async () => {
    const result = await runProcess({
      command: process.execPath,
      args: ['-e', 'process.stdin.destroy(); process.exit(0)'],
      input: 'x'.repeat(2 * 1024 * 1024),
    });
    expect(result).toEqual({ stdout: '', stderr: '' });
  });

  it('rejects on non-EPIPE stdin errors', async () => {
    const actual = await vi.importActual<typeof import('node:child_process')>('node:child_process');
    vi.mocked(spawn).mockImplementationOnce((...args) => {
      const child = actual.spawn(...args);
      process.nextTick(() => {
        child.stdin?.emit('error', Object.assign(new Error('write EIO'), { code: 'EIO' }));
      });
      return child;
    });
    await expect(runProcess({
      command: process.execPath,
      args: ['-e', 'setTimeout(() => process.exit(0), 50)'],
      input: 'payload',
    })).rejects.toThrow(/^Could not send input to node$/);
  });

  it('does not let later stdin or spawn errors overwrite an earlier timeout failure', async () => {
    const actual = await vi.importActual<typeof import('node:child_process')>('node:child_process');
    vi.mocked(spawn).mockImplementationOnce((...args) => {
      const child = actual.spawn(...args);
      const originalKill = child.kill.bind(child);
      child.kill = signal => {
        if (signal === 'SIGTERM') {
          child.stdin?.emit('error', Object.assign(new Error('write EIO'), { code: 'EIO' }));
          child.emit('error', new Error('late spawn error'));
        }
        return originalKill(signal);
      };
      return child;
    });
    await expect(runProcess({
      command: process.execPath,
      args: ['-e', 'setInterval(() => {}, 1000)'],
      timeoutMs: 25,
    })).rejects.toThrow(/^node timed out$/);
  });

  it('resolves interactive subprocesses that exit with code 0', async () => {
    await expect(runInteractive(process.execPath, ['-e', 'process.exit(0)'])).resolves.toBeUndefined();
  });

  it('propagates interactive subprocess exit failures', async () => {
    await expect(runInteractive(process.execPath, ['-e', 'process.exit(3)'])).rejects.toThrow('code 3');
  });

  it('reports signal exits from interactive subprocesses', async () => {
    await expect(runInteractive(process.execPath, ['-e', "process.kill(process.pid, 'SIGTERM')"])).rejects.toThrow(/exited with signal SIGTERM$/);
  });

  it('includes spawn error details when interactive subprocesses cannot start', async () => {
    await expect(runInteractive('/nonexistent/dino-interactive-command', [])).rejects.toThrow(/Could not start \/nonexistent\/dino-interactive-command: .*ENOENT/);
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

  it('redacts trailing-newline credentials echoed verbatim to stderr before trimming', async () => {
    await expect(runProcess({
      command: process.execPath,
      args: ['-e', "process.stderr.write('credential-value\\n'); process.exitCode = 1;"],
      secrets: ['credential-value\n'],
    })).rejects.toThrow(/^node exited with code 1: \[REDACTED\]$/);
  });

  it('redacts secrets matching substrings of [REDACTED] in a single pass', async () => {
    await expect(runProcess({
      command: process.execPath,
      args: ['-e', "process.stderr.write('secret-token ED ACT ['); process.exitCode = 1;"],
      secrets: ['secret-token', 'ED', 'ACT', '['],
    })).rejects.toThrow(/^node exited with code 1: \[REDACTED\] \[REDACTED\] \[REDACTED\] \[REDACTED\]$/);
  });
});
