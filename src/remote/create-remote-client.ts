import { readFile, readdir } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { ProcessRunner } from '../process/types.js';
import { redact } from '../process/redact.js';
import { envelopeSchema, type RemoteRequest } from './schemas.js';
import { shellQuote } from './shell-quote.js';
import { parseJsonResponse } from './parse-json-response.js';

export function createRemoteClient(run: ProcessRunner, assetsDirectory = fileURLToPath(new URL('../../remote/', import.meta.url))) {
  return async (request: RemoteRequest) => {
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
    const result = await run({
      command: 'ssh',
      args: ['-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', '-o', 'StrictHostKeyChecking=yes', '-o', 'ForwardAgent=no', '--', request.config.host, remoteCommand],
      input: JSON.stringify({ modules, request }),
      secrets,
      timeoutMs: 30 * 60 * 1_000,
    });
    const decoded = parseJsonResponse(result.stdout);
    const parsed = envelopeSchema.safeParse(decoded);
    if (!parsed.success) throw new Error('The VPS returned an invalid dino response');
    if (!parsed.data.ok) throw new Error(redact(parsed.data.error, secrets));
    return parsed.data.result;
  };
}
