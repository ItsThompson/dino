import { mkdir, mkdtemp, realpath, rm, symlink, writeFile } from 'node:fs/promises';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { collectNixFiles } from '../src/config/collect-nix-files.js';
import { MAX_FILE_BYTES } from '../src/config/destination-schema.js';

const directories: string[] = [];
const noSensitiveSources: ReadonlySet<string> = new Set();

async function workspaceDirectory(): Promise<string> {
  const directory = await mkdtemp(join(tmpdir(), 'dino-nix-'));
  directories.push(directory);
  await mkdir(join(directory, 'workspace'));
  await writeFile(join(directory, 'workspace/flake.nix'), '{ outputs = _: {}; }\n');
  await writeFile(join(directory, 'workspace/flake.lock'), '{"version":7}\n');
  return directory;
}

afterEach(async () => {
  await Promise.all(directories.splice(0).map((directory) => rm(directory, { recursive: true, force: true })));
});

describe('Nix source collection', () => {
  it.each(['flake.nix', 'flake.lock'])('requires the root %s file', async (name) => {
    const directory = await workspaceDirectory();
    await rm(join(directory, 'workspace', name));
    await expect(collectNixFiles(directory, noSensitiveSources)).rejects.toThrow('requires both flake.nix and flake.lock');
  });

  it.each(['secret.nix', 'auth.json', 'module-directory'])('rejects symlinks rather than following %s', async (name) => {
    const directory = await workspaceDirectory();
    await writeFile(join(directory, 'secret'), 'do not upload');
    await symlink(join(directory, 'secret'), join(directory, 'workspace', name));
    await expect(collectNixFiles(directory, noSensitiveSources)).rejects.toThrow('symlinks are not allowed');
  });

  it('rejects a symlink used as the workspace root', async () => {
    const directory = await workspaceDirectory();
    await rm(join(directory, 'workspace'), { recursive: true });
    await mkdir(join(directory, 'outside'));
    await symlink(join(directory, 'outside'), join(directory, 'workspace'));
    await expect(collectNixFiles(directory, noSensitiveSources)).rejects.toThrow('not a symlink');
  });

  it('rejects control characters in a source filename', async () => {
    const directory = await workspaceDirectory();
    await writeFile(join(directory, 'workspace/bad\nname.nix'), 'bad');
    await expect(collectNixFiles(directory, noSensitiveSources)).rejects.toThrow('Invalid Nix source filename');
  });

  it('rejects a workspace Nix file listed in sensitiveSources', async () => {
    const directory = await workspaceDirectory();
    const secretPath = join(directory, 'workspace/secret.nix');
    await writeFile(secretPath, '# secret\n');
    const sensitiveSources = new Set([await realpath(secretPath)]);
    await expect(collectNixFiles(directory, sensitiveSources)).rejects.toThrow('Cannot upload a sensitive source as a toolbox file');
  });

  it('rejects a Nix file that exceeds the 8 MiB per-file limit', async () => {
    const directory = await workspaceDirectory();
    await writeFile(join(directory, 'workspace/oversized.nix'), Buffer.alloc(MAX_FILE_BYTES + 1));
    await expect(collectNixFiles(directory, noSensitiveSources)).rejects.toThrow('Nix file exceeds 8 MiB: oversized.nix');
  });

  it('rejects Nix files whose aggregate size exceeds 64 MiB', async () => {
    const directory = await workspaceDirectory();
    const chunk = Buffer.alloc(MAX_FILE_BYTES);
    await Promise.all(Array.from({ length: 8 }, (_, index) =>
      writeFile(join(directory, `workspace/part-${index}.nix`), chunk),
    ));
    await expect(collectNixFiles(directory, noSensitiveSources)).rejects.toThrow('Workspace Nix files exceed 64 MiB');
  });

  it('rejects non-regular files with a .nix extension', async () => {
    const directory = await workspaceDirectory();
    const socketPath = join(directory, 'workspace/socket.nix');
    const server = createServer();
    await new Promise<void>((resolve, reject) => {
      server.once('error', reject);
      server.listen(socketPath, () => resolve());
    });
    try {
      await expect(collectNixFiles(directory, noSensitiveSources)).rejects.toThrow('Nix sources must be regular files');
    } finally {
      await new Promise<void>(resolve => server.close(() => resolve()));
    }
  });

  it('uploads only Nix sources and the lock with relative paths and base64 contents', async () => {
    const directory = await workspaceDirectory();
    await mkdir(join(directory, 'workspace/modules'));
    await mkdir(join(directory, 'workspace/.git'));
    await writeFile(join(directory, 'workspace/modules/tools.nix'), '# tools\n');
    await writeFile(join(directory, 'workspace/.git/private.nix'), 'git metadata');
    await writeFile(join(directory, 'workspace/auth.json'), 'top-secret');
    await writeFile(join(directory, 'workspace/.env'), 'SECRET=private');
    expect(await collectNixFiles(directory, noSensitiveSources)).toEqual([
      { path: 'flake.lock', content: Buffer.from('{"version":7}\n').toString('base64') },
      { path: 'flake.nix', content: Buffer.from('{ outputs = _: {}; }\n').toString('base64') },
      { path: 'modules/tools.nix', content: Buffer.from('# tools\n').toString('base64') },
    ]);
  });
});
