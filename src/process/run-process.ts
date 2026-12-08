import { spawn } from 'node:child_process';
import { basename } from 'node:path';
import { redact } from './redact.js';
import type { ProcessRequest, ProcessResult } from './types.js';

export async function runProcess(request: ProcessRequest): Promise<ProcessResult> {
  return new Promise((resolve, reject) => {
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
      killTimer ??= setTimeout(() => child.kill('SIGKILL'), 1_000);
      killTimer.unref();
    };
    const timer = setTimeout(() => stop(`${basename(request.command)} timed out`), request.timeoutMs ?? 120_000);
    timer.unref();
    for (const channel of ['stdout', 'stderr'] as const) {
      child[channel].on('data', (chunk: Buffer) => {
        if (failure) return;
        outputBytes += chunk.length;
        if (outputBytes > 8 * 1024 * 1024) {
          stop(`${basename(request.command)} exceeded the output limit`);
          return;
        }
        chunks[channel].push(chunk);
        if (channel === 'stderr' && request.onStderr) {
          try {
            request.onStderr(chunk);
          } catch {
            stop(`${basename(request.command)} stderr callback failed`);
          }
        }
      });
    }
    child.stdin.on('error', (error: NodeJS.ErrnoException) => {
      if (error.code !== 'EPIPE') failure = new Error(`Could not send input to ${basename(request.command)}`);
    });
    child.on('error', error => { failure = new Error(`Could not start ${basename(request.command)}: ${error.message}`); });
    child.on('close', (code, signal) => {
      clearTimeout(timer);
      if (killTimer) clearTimeout(killTimer);
      const stdout = Buffer.concat(chunks.stdout).toString('utf8');
      const stderr = Buffer.concat(chunks.stderr).toString('utf8');
      if (failure) return reject(failure);
      if (code !== 0) {
        const detail = redact(stderr.trim(), request.secrets ?? []);
        return reject(new Error(`${basename(request.command)} exited with ${signal ? `signal ${signal}` : `code ${code}`}${detail ? `: ${detail}` : ''}`));
      }
      resolve({ stdout, stderr });
    });
    child.stdin.end(request.input);
  });
}
