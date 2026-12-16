import { readFile, readdir } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { ProcessRunner } from '../process/types.js';
import { expandSecretVariants, redact } from '../process/redact.js';
import { envelopeSchema, RemoteOperation, type ProgressEvent, type RemoteRequest, type RemoteResult } from './schemas.js';
import { createProgressParser } from './create-progress-parser.js';
import { parseJsonResponse } from './parse-json-response.js';

const REMOTE_REQUEST_TIMEOUT_MS = 30 * 60 * 1_000;

interface RemoteBundle {
  remoteCommand: string;
  modules: Record<string, string>;
}

function shellQuote(value: string): string {
  return `'${value.replaceAll("'", "'\\''")}'`;
}

async function loadRemoteBundle(assetsDirectory: string): Promise<RemoteBundle> {
  const [launcher, entries] = await Promise.all([
    readFile(join(assetsDirectory, 'launcher.py'), 'utf8'),
    readdir(assetsDirectory, { withFileTypes: true }),
  ]);
  const moduleNames = entries
    .flatMap(entry => (entry.isFile() && entry.name.endsWith('.py') && entry.name !== 'launcher.py' ? [entry.name] : []))
    .sort();
  const moduleEntries = await Promise.all(
    moduleNames.map(async name => [name, await readFile(join(assetsDirectory, name), 'utf8')] as const),
  );
  const invocation = `python3 -c ${shellQuote(launcher)}`;
  return {
    remoteCommand: `if [ "$(id -u)" -eq 0 ]; then exec ${invocation}; else exec sudo -n ${invocation}; fi`,
    modules: Object.fromEntries(moduleEntries),
  };
}

function collectRequestSecrets(request: RemoteRequest): string[] {
  if (!request.credentials) return [];
  const rawSecrets = [
    ...Object.values(request.credentials.environment),
    ...request.credentials.files.flatMap(file => [
      file.content,
      Buffer.from(file.content, 'base64').toString('utf8'),
    ]),
  ];
  return expandSecretVariants(rawSecrets);
}

export function createRemoteClient(
  run: ProcessRunner,
  assetsDirectory = fileURLToPath(new URL('../../remote/', import.meta.url)),
): (request: RemoteRequest, onProgress?: (event: ProgressEvent) => void) => Promise<RemoteResult> {
  let bundlePromise: Promise<RemoteBundle> | undefined;
  const getBundle = (): Promise<RemoteBundle> => {
    if (!bundlePromise) {
      const current = loadRemoteBundle(assetsDirectory).catch((error: unknown) => {
        if (bundlePromise === current) bundlePromise = undefined;
        throw error;
      });
      bundlePromise = current;
    }
    return bundlePromise;
  };

  return async (request: RemoteRequest, onProgress?: (event: ProgressEvent) => void): Promise<RemoteResult> => {
    const { remoteCommand, modules } = await getBundle();
    const secrets = collectRequestSecrets(request);
    const progress = onProgress ? createProgressParser(onProgress) : undefined;
    const result = await run({
      command: 'ssh',
      args: ['-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', '-o', 'StrictHostKeyChecking=yes', '-o', 'ForwardAgent=no', '--', request.config.host, remoteCommand],
      input: JSON.stringify({ modules, request }),
      secrets,
      timeoutMs: REMOTE_REQUEST_TIMEOUT_MS,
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
    if (!parsed.success) throw new Error('The remote host returned an invalid dino response');
    if (!parsed.data.ok) throw new Error(redact(parsed.data.error, secrets));
    return parsed.data.result;
  };
}
