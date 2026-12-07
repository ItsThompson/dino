import { readFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';

export async function readPublishedConnection(directory: string, target: string) {
  const include = await readFile(join(directory, '.state/targets', target, 'ssh_config'), 'utf8');
  const match = /^Include "(.+)"\n$/.exec(include);
  if (!match) throw new Error('Expected one published generation include');
  const path = match[1]!.replace(/\\(["\\])/g, '$1').replaceAll('%%', '%');
  const generation = dirname(path);
  return {
    include,
    generation,
    sshConfig: await readFile(path, 'utf8'),
    knownHosts: await readFile(join(generation, 'known_hosts'), 'utf8'),
    metadata: JSON.parse(await readFile(join(generation, 'connection.json'), 'utf8')),
  };
}
