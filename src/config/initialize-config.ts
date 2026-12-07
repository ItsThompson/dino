import { lstat, mkdir, readFile, readdir, rmdir, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { GpuCapability, TargetNameSchema, type InitializeOptions } from './schemas.js';
import { RecipeSchema } from './recipe-schema.js';
import { withStateLock } from '../files/with-state-lock.js';

export async function initializeConfig(directory: string, options: InitializeOptions): Promise<void> {
  if (!TargetNameSchema.safeParse(options.target).success) throw new Error('Invalid initialization target');
  const result = RecipeSchema.safeParse({
    version: 2,
    targets: { [options.target]: { host: options.host, gpu: GpuCapability.NONE } },
    ssh: { publicKey: options.publicKey, identityFile: options.identityFile },
    pi: { source: options.piSource },
    credentials: { environment: { GH_TOKEN: { type: 'github', hostname: 'github.com' } }, files: [] },
  });
  if (!result.success) throw new Error('Invalid initialization options');
  const config = result.data;
  const templateRoot = new URL('../../templates/workspace/', import.meta.url);
  const assets = await Promise.all(['flake.nix', 'flake.lock', 'rex.nix'].map(async (name) => ({
    path: join('workspace', name),
    content: await readFile(new URL(name, templateRoot)),
  })));
  await mkdir(directory, { recursive: true });
  if (!(await lstat(directory)).isDirectory()) throw new Error('Configuration directory must not be a symlink');
  const entries = await readdir(directory);
  if (entries.some((entry) => entry !== '.git')) throw new Error('Configuration directory already contains files; refusing to overwrite');
  if (entries.includes('.git') && !(await lstat(join(directory, '.git'))).isDirectory()) {
    throw new Error('Git metadata must be a local directory');
  }
  await withStateLock(directory, async canonical => {
    if ((await readdir(directory)).some(entry => !['.git', '.state'].includes(entry))) {
      throw new Error('Configuration directory already contains files; refusing to overwrite');
    }
    const createdFiles: string[] = [];
    let createdWorkspace = false;
    try {
      await mkdir(join(canonical, 'workspace'));
      createdWorkspace = true;
      const files = [
        { path: 'dino.json', content: Buffer.from(`${JSON.stringify(config, null, 2)}\n`) },
        { path: '.gitignore', content: Buffer.from('.state/\n') },
        ...assets,
      ];
      for (const file of files) {
        const destination = join(canonical, file.path);
        await writeFile(destination, file.content, { flag: 'wx', mode: 0o600 });
        createdFiles.push(destination);
      }
    } catch {
      await Promise.all(createdFiles.map((path) => unlink(path)));
      if (createdWorkspace) await rmdir(join(canonical, 'workspace'));
      throw new Error('Could not initialize configuration; no existing files were overwritten');
    }
  });
}
