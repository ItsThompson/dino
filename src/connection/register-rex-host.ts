import { z } from 'zod';
import type { ProcessRunner } from '../process/types.js';
import { parseJsonResponse } from '../remote/parse-json-response.js';

export async function registerRexHost(run: ProcessRunner, alias: string): Promise<void> {
  const endpoint = `ssh://${alias}`;
  await run({ command: 'rex', args: ['-S', endpoint, 'ls', '--json'], timeoutMs: 30_000 });
  const listing = await run({ command: 'rex', args: ['hosts', 'list', '--json'] });
  const hosts = z.object({ hosts: z.array(z.object({ host: z.object({ label: z.string(), endpoints: z.array(z.string()) }) })) }).parse(parseJsonResponse(listing.stdout));
  const existing = hosts.hosts.find(entry => entry.host.label.toLowerCase() === alias.toLowerCase())?.host;
  if (existing) {
    if (!existing.endpoints.includes(endpoint)) throw new Error(`Rex host ${alias} already points somewhere else; it was not changed`);
    return;
  }
  await run({ command: 'rex', args: ['hosts', 'add', alias, endpoint] });
}
