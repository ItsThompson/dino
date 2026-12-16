import { constants } from 'node:fs';
import { lstat, open, readdir, realpath } from 'node:fs/promises';
import { dirname, join, posix, relative, resolve } from 'node:path';
import { expandHome } from '../files/expand-home.js';
import { resolveCollectionContext, type CollectionContext } from './collect-sensitive-sources.js';
import {
  hasPathOverlap,
  isExcludedFile,
  MAX_FILE_BYTES,
  MAX_FILES,
  MAX_TOTAL_BYTES,
  ordinaryDestination,
} from './destination-schema.js';
import type { Config, ConfigFile } from './schemas.js';

export interface CollectConfigFilesOptions {
  destinations?: readonly string[];
  context?: CollectionContext;
}

interface DestinationFilter {
  isEmpty(): boolean;
  shouldVisit(destination: string): boolean;
  shouldIncludeFile(destination: string): boolean;
  assertDirectoryAllowed(destination: string): void;
  assertComplete(collected: ReadonlySet<string>): void;
}

const allDestinationsFilter: DestinationFilter = {
  isEmpty: () => false,
  shouldVisit: () => true,
  shouldIncludeFile: () => true,
  assertDirectoryAllowed: () => {},
  assertComplete: () => {},
};

function createSelectedDestinationsFilter(destinations: readonly string[]): DestinationFilter {
  const selected = new Set(destinations);
  const pathsToVisit = new Set<string>();
  for (const destination of selected) {
    if (!ordinaryDestination.safeParse(destination).success || isExcludedFile(destination, [])) {
      throw new Error(`Invalid or protected file destination: ${destination}`);
    }
    for (let current = destination; current !== '.'; current = posix.dirname(current)) {
      pathsToVisit.add(current);
    }
  }
  return {
    isEmpty: () => selected.size === 0,
    shouldVisit: (destination) => pathsToVisit.has(destination),
    shouldIncludeFile: (destination) => selected.has(destination),
    assertDirectoryAllowed: (destination) => {
      if (selected.has(destination)) throw new Error(`Select a file, not a directory: ${destination}`);
    },
    assertComplete: (collected) => {
      for (const path of selected) {
        if (!collected.has(path)) {
          throw new Error(`No managed local file at destination (unmapped, missing, or excluded): ${path}`);
        }
      }
    },
  };
}

export async function collectConfigFiles(
  config: Config,
  directory: string,
  homeDirectory: string,
  options?: CollectConfigFilesOptions,
): Promise<ConfigFile[]> {
  const filter = options?.destinations !== undefined
    ? createSelectedDestinationsFilter(options.destinations)
    : allDestinationsFilter;
  if (filter.isEmpty()) return [];

  const { canonicalDirectory, canonicalHome, sensitiveSources } =
    options?.context ?? await resolveCollectionContext(config, directory, homeDirectory);
  const homePath = resolve(homeDirectory);
  const files: ConfigFile[] = [];
  let totalBytes = 0;
  const references = [
    { source: config.pi.source, destination: '.pi/agent', exclude: config.pi.exclude, directoryRequired: true },
    ...config.files.map(file => ({ ...file, directoryRequired: false })),
  ];

  for (const reference of references) {
    if (!filter.shouldVisit(reference.destination)) continue;
    let source = expandHome(reference.source, canonicalHome, canonicalDirectory);
    if (source === homePath || source.startsWith(`${homePath}/`)) {
      source = resolve(canonicalHome, relative(homePath, source));
    }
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
        || isExcludedFile(relative(canonicalHome, localPath), []))) {
        return;
      }
      const destination = relativePath ? posix.join(reference.destination, relativePath) : reference.destination;
      const isPiRoot = relativePath === '' && reference.directoryRequired;
      if (!isPiRoot && !ordinaryDestination.safeParse(destination).success) {
        throw new Error(`Invalid configuration destination: ${destination}`);
      }
      const stats = await lstat(localPath);
      if (stats.isSymbolicLink()) throw new Error(`Configuration symlinks are not allowed: ${destination}`);
      if (isPiRoot && !stats.isDirectory()) {
        throw new Error('Pi source must be a local directory');
      }
      if (stats.isDirectory()) {
        filter.assertDirectoryAllowed(destination);
        const entries = await readdir(localPath);
        for (const name of entries.sort()) {
          if (!filter.shouldVisit(posix.join(destination, name))) continue;
          await visit(join(localPath, name), posix.join(relativePath, name));
        }
        return;
      }
      if (!filter.shouldIncludeFile(destination)) return;
      if (!stats.isFile()) throw new Error(`Configuration sources must be regular files: ${destination}`);
      if (isExcludedFile(posix.basename(destination), [])) {
        throw new Error(`Secret or runtime file requires an explicit credential reference: ${destination}`);
      }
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
  filter.assertComplete(collected);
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
