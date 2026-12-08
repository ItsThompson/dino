import { readFile, readdir } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { ProcessRunner } from '../process/types.js';
import { redact } from '../process/redact.js';
import { envelopeSchema, RemoteOperation, type ProgressEvent, type RemoteRequest, type RemoteResult } from './schemas.js';
import { createProgressParser } from './create-progress-parser.js';
import { shellQuote } from './shell-quote.js';
import { parseJsonResponse } from './parse-json-response.js';

export function createRemoteClient(run: ProcessRunner, assetsDirectory = fileURLToPath(new URL('../../remote/', import.meta.url))) {
  return async (request: RemoteRequest, onProgress?: (event: ProgressEvent) => void): Promise<RemoteResult> => {
    const launcher = await readFile(join(assetsDirectory, 'launcher.py'), 'utf8');
    const entries = await readdir(assetsDirectory, { withFileTypes: true });
    const modules: Record<string, string> = {};
    for (const entry of entries) {
      if (entry.isFile() && entry.name.endsWith('.py') && entry.name !== 'launcher.py') {
        modules[entry.name] = await readFile(join(assetsDirectory, entry.name), 'utf8');
      }
    }
    const secrets = [
      ...Object.values(request.credentials?.environment ?? {}),
      ...(request.credentials?.files.flatMap(file => [file.content, Buffer.from(file.content, 'base64').toString('utf8')]) ?? []),
    ];
    const invocation = `python3 -c ${shellQuote(launcher)}`;
    const remoteCommand = `if [ "$(id -u)" -eq 0 ]; then exec ${invocation}; else exec sudo -n ${invocation}; fi`;
    const progress = onProgress ? createProgressParser(onProgress) : undefined;
    const result = await run({
      command: 'ssh',
      args: ['-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', '-o', 'StrictHostKeyChecking=yes', '-o', 'ForwardAgent=no', '--', request.config.host, remoteCommand],
      input: JSON.stringify({ modules, request }),
      secrets,
      timeoutMs: 30 * 60 * 1_000,
      ...(progress ? { onStderr: progress.write } : {}),
    }).catch((error: unknown) => {
      const message = redact(error instanceof Error ? error.message : 'SSH request failed', secrets);
      const guidance = request.operation === RemoteOperation.REBUILD || request.operation === RemoteOperation.REBUILD_STATUS
        ? `. The rebuild job may still run. Run dino --target ${request.config.target} status before retrying rebuild.`
        : '';
      throw new Error(`${message}${guidance}`);
    });
    progress?.finish();
    const decoded = parseJsonResponse(result.stdout);
    const parsed = envelopeSchema.safeParse(decoded);
    if (!parsed.success) throw new Error('The VPS returned an invalid dino response');
    if (!parsed.data.ok) throw new Error(redact(parsed.data.error, secrets));
    return parsed.data.result;
  };
}
