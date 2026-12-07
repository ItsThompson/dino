import { mkdtemp, mkdir, readFile, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { initializeConfig } from '../../src/config/initialize-config.js';
import { RecipeSchema } from '../../src/config/recipe-schema.js';

export async function createWorkspaceFixture() {
  const home = await mkdtemp(join(tmpdir(), 'dino-service-'));
  const directory = join(home, '.dino');
  await mkdir(join(home, '.ssh'));
  const wire = Buffer.concat([Buffer.from('0000000b7373682d6564323535313900000020', 'hex'), Buffer.alloc(32)]);
  await writeFile(join(home, '.ssh', 'key.pub'), `ssh-ed25519 ${wire.toString('base64')} example`);
  await writeFile(join(home, '.ssh', 'key'), 'not-read-or-copied');
  await mkdir(join(home, '.pi/agent'), { recursive: true });
  await writeFile(join(home, '.pi/agent/settings.json'), '{"local":true}');
  await initializeConfig(directory, {
    target: 'vps', host: 'dino', publicKey: '~/.ssh/key.pub', identityFile: '~/.ssh/key', piSource: '~/.pi/agent',
  });
  const config = RecipeSchema.parse(JSON.parse(await readFile(join(directory, 'dino.json'), 'utf8')));
  config.credentials.environment = { GH_TOKEN: { type: 'env', name: 'LOCAL_TOKEN' } };
  await writeFile(join(directory, 'dino.json'), JSON.stringify(config));
  return { home, directory };
}
