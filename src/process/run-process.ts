import { spawn } from 'node:child_process';
import { basename } from 'node:path';
import { redact } from './redact.js';
import type { ProcessRequest, ProcessResult } from './types.js';

const DEFAULT_PROCESS_TIMEOUT_MS = 120_000;
const SIGKILL_GRACE_MS = 1_000;
const MAX_PROCESS_OUTPUT_BYTES = 8 * 1024 * 1024;

export async function runProcess(request: ProcessRequest): Promise<ProcessResult> {
  return new Promise((resolve, reject) => {
    const commandName = basename(request.command);
    const child = spawn(request.command, request.args, {
      stdio: ['pipe', 'pipe', 'pipe'], shell: false,
      env: { ...process.env, ...request.environment },
    });
    const chunks: { stdout: Buffer[]; stderr: Buffer[] } = { stdout: [], stderr: [] };
    let outputBytes = 0;
    let failure: Error | undefined;
    let killTimer: NodeJS.Timeout | undefined;
    const stop = (message: string) => {
      failure ??= new Error(message);
      child.kill('SIGTERM');
      killTimer ??= setTimeout(() => child.kill('SIGKILL'), SIGKILL_GRACE_MS);
      killTimer.unref();
    };
    const timer = setTimeout(() => stop(`${commandName} timed out`), request.timeoutMs ?? DEFAULT_PROCESS_TIMEOUT_MS);
    timer.unref();
    for (const channel of ['stdout', 'stderr'] as const) {
      child[channel].on('data', (chunk: Buffer) => {
        if (failure) return;
        outputBytes += chunk.length;
        if (outputBytes > MAX_PROCESS_OUTPUT_BYTES) {
          stop(`${commandName} exceeded the output limit`);
          return;
        }
        chunks[channel].push(chunk);
        if (channel === 'stderr' && request.onStderr) {
          try {
            request.onStderr(chunk);
          } catch {
            stop(`${commandName} stderr callback failed`);
          }
        }
      });
    }
    child.stdin.on('error', (error: NodeJS.ErrnoException) => {
      if (error.code !== 'EPIPE') failure ??= new Error(`Could not send input to ${commandName}`);
    });
    child.on('error', error => {
      failure ??= new Error(`Could not start ${commandName}: ${error.message}`);
    });
    child.on('close', (code, signal) => {
      clearTimeout(timer);
      if (killTimer) clearTimeout(killTimer);
      const stdout = Buffer.concat(chunks.stdout).toString('utf8');
      const stderr = Buffer.concat(chunks.stderr).toString('utf8');
      if (failure) return reject(failure);
      if (code !== 0) {
        const detail = redact(stderr, request.secrets ?? []).trim();
        return reject(new Error(`${commandName} exited with ${signal ? `signal ${signal}` : `code ${code}`}${detail ? `: ${detail}` : ''}`));
      }
      resolve({ stdout, stderr });
    });
    child.stdin.end(request.input);
  });
}
