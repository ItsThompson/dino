import { realpath } from 'node:fs/promises';
import { join } from 'node:path';
import { expandHome } from '../files/expand-home.js';
import type { Connection } from '../remote/schemas.js';
import type { Config } from './schemas.js';

export async function validateLegacyConnection(stanza: string, config: Config, connection: Connection, directory: string, homeDirectory: string): Promise<void> {
  const mismatch = 'Legacy SSH state does not match the source configuration. Restore the recipe and connection state from the same known-good deployment, then rerun dino migrate.';
  try {
    const fields = new Map<string, string>();
    for (const line of stanza.split('\n')) {
      if (!line.trim()) continue;
      const match = /^\s*([A-Za-z]+)\s+("(?:\\["\\]|[^"\\])*"|[^\s"]+)\s*$/.exec(line);
      if (!match) throw new Error(mismatch);
      const key = match[1]!.toLowerCase();
      if (fields.has(key)) throw new Error(mismatch);
      const value = match[2]!.replace(/^"|"$/g, '').replace(/\\(["\\])/g, '$1');
      fields.set(key, value);
    }
    const expected = {
      host: config.ssh.alias,
      hostname: connection.ipv4,
      user: config.user,
      proxyjump: config.host,
      identitiesonly: 'yes',
      hostkeyalias: config.ssh.alias,
      stricthostkeychecking: 'yes',
      forwardagent: 'no',
    };
    if (fields.size !== Object.keys(expected).length + 2) throw new Error(mismatch);
    for (const [key, value] of Object.entries(expected)) if (fields.get(key) !== value) throw new Error(mismatch);
    const expectedPaths = {
      identityfile: expandHome(config.ssh.identityFile, homeDirectory, directory),
      userknownhostsfile: join(directory, '.state/known_hosts'),
    };
    for (const [key, expectedPath] of Object.entries(expectedPaths)) {
      const value = fields.get(key);
      if (!value || value.replaceAll('%%', '').includes('%')) throw new Error(mismatch);
      const source = expandHome(value.replaceAll('%%', '%'), homeDirectory, join(homeDirectory, '.ssh'));
      if (await realpath(source) !== await realpath(expectedPath)) throw new Error(mismatch);
    }
  } catch {
    throw new Error(mismatch);
  }
}
