import { constants } from 'node:fs';
import { lstat, open, readdir, realpath } from 'node:fs/promises';
import { dirname, join, posix, relative, resolve } from 'node:path';
import { expandHome } from '../files/expand-home.js';
import { collectSensitiveSources } from './collect-sensitive-sources.js';
import { hasPathOverlap, relativeDestination } from './destination-schema.js';
import { isExcludedFile } from './file-exclusions.js';
import type { Config, ConfigFile } from './schemas.js';

const MAX_FILES = 10_000;
const MAX_FILE_BYTES = 8 * 1024 * 1024;
const MAX_TOTAL_BYTES = 64 * 1024 * 1024;

export async function collectConfigFiles(config: Config, directory: string, homeDirectory: string, destinations?: string[]): Promise<ConfigFile[]> {
  const selected = destinations && new Set(destinations);
  const pathsToVisit = new Set<string>();
  if (selected) {
    if (!selected.size) return [];
    for (const destination of selected) {
      if (!relativeDestination.safeParse(destination).success || isExcludedFile(destination, [])) {
        throw new Error(`Invalid or protected file destination: ${destination}`);
      }
      for (let path = destination; path !== '.'; path = posix.dirname(path)) pathsToVisit.add(path);
    }
  }
  const [configDirectory, canonicalHome] = await Promise.all([realpath(directory), realpath(homeDirectory)]);
  const sensitiveSources = await collectSensitiveSources(config, configDirectory, canonicalHome);
  const files: ConfigFile[] = [];
  let totalBytes = 0;
  const references = [
    { source: config.pi.source, destination: '.pi/agent', exclude: config.pi.exclude, directoryRequired: true },
    ...config.files.map(file => ({ ...file, directoryRequired: false })),
  ];
  for (const reference of references) {
    if (selected && !pathsToVisit.has(reference.destination)) continue;
    let source = expandHome(reference.source, canonicalHome, configDirectory);
    const homePath = resolve(homeDirectory);
    if (source === homePath || source.startsWith(`${homePath}/`)) source = resolve(canonicalHome, relative(homePath, source));
    if (source === dirname(source) || canonicalHome.startsWith(`${source}/`)
      || [canonicalHome, join(canonicalHome, '.config'), join(canonicalHome, '.pi')].includes(source)) {
      throw new Error('Reference individual configuration directories, not the filesystem root, home ancestors, entire home, ~/.config, or ~/.pi');
    }
    if (sensitiveSources.has(source) || isExcludedFile(relative(canonicalHome, source), [])) {
      throw new Error('Secret or runtime sources require an explicit credential reference');
    }
    if (await realpath(source) !== source) throw new Error('Configuration symlinks are not allowed in source paths');
    const visit = async (localPath: string, relativePath: string): Promise<void> => {
      // Exclude before lstat so the local-only Pi fleet symlink is never followed.
      if (relativePath && (sensitiveSources.has(localPath) || isExcludedFile(relativePath, reference.exclude)
        || isExcludedFile(relative(canonicalHome, localPath), []))) return;
      const destination = relativePath ? posix.join(reference.destination, relativePath) : reference.destination;
      const parsed = relativeDestination.safeParse(destination);
      if (!parsed.success) throw new Error(`Invalid configuration destination: ${destination}`);
      const stats = await lstat(localPath);
      if (stats.isSymbolicLink()) throw new Error(`Configuration symlinks are not allowed: ${destination}`);
      if (relativePath === '' && reference.directoryRequired && !stats.isDirectory()) {
        throw new Error('Pi source must be a local directory');
      }
      if (stats.isDirectory()) {
        if (selected?.has(destination)) throw new Error(`Select a file, not a directory: ${destination}`);
        const entries = await readdir(localPath);
        for (const name of entries.sort()) {
          if (selected && !pathsToVisit.has(posix.join(destination, name))) continue;
          await visit(join(localPath, name), posix.join(relativePath, name));
        }
        return;
      }
      if (selected && !selected.has(destination)) return;
      if (!stats.isFile()) throw new Error(`Configuration sources must be regular files: ${destination}`);
      if (isExcludedFile(posix.basename(destination), [])) throw new Error(`Secret or runtime file requires an explicit credential reference: ${destination}`);
      if (config.credentials.files.some(file => hasPathOverlap(destination, file.destination))) {
        throw new Error(`Configuration file overlaps a credential destination: ${destination}`);
      }
      if (files.length >= MAX_FILES) throw new Error('Configuration exceeds 10000 files');
      if (stats.size > MAX_FILE_BYTES) throw new Error(`Configuration file exceeds 8 MiB: ${destination}`);
      const handle = await open(localPath, constants.O_RDONLY | constants.O_NOFOLLOW);
      try {
        if (!(await handle.stat()).isFile()) throw new Error(`Configuration source is not a regular file: ${destination}`);
        const content = await handle.readFile();
        if (content.length > MAX_FILE_BYTES) throw new Error(`Configuration file exceeds 8 MiB: ${destination}`);
        totalBytes += content.length;
        if (totalBytes > MAX_TOTAL_BYTES) throw new Error('Configuration exceeds 64 MiB');
        files.push({ destination, content: content.toString('base64'), mode: stats.mode & 0o111 ? 0o755 : 0o644 });
      } finally {
        await handle.close();
      }
    };
    await visit(source, '');
  }
  const collected = new Set(files.map(file => file.destination));
  if (selected) {
    for (const path of selected) {
      if (!collected.has(path)) throw new Error(`No managed local file at destination (unmapped, missing, or excluded): ${path}`);
    }
  }
  if (collected.size !== files.length) throw new Error('Duplicate configuration destinations');
  for (const destination of collected) {
    let parent = posix.dirname(destination);
    while (parent !== '.') {
      if (collected.has(parent)) throw new Error('Overlapping configuration destinations');
      parent = posix.dirname(parent);
    }
  }
  return files.sort((left, right) => left.destination.localeCompare(right.destination, 'en'));
}
