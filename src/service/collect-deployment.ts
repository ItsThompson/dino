import { realpath } from 'node:fs/promises';
import { collectConfigFiles } from '../config/collect-config-files.js';
import { collectNixFiles } from '../config/collect-nix-files.js';
import { collectSensitiveSources } from '../config/collect-sensitive-sources.js';
import { resolveCredentials } from '../config/resolve-credentials.js';
import type { Config } from '../config/schemas.js';
import type { ReloadSelection } from '../remote/schemas.js';
import type { ServiceDependencies } from './types.js';

export async function collectDeployment(config: Config, deps: ServiceDependencies, selection?: ReloadSelection) {
  if (selection) {
    if (!selection.files.length && !selection.toolbox) throw new Error('Select at least one file or the toolbox');
    const [nixFiles, configFiles] = await Promise.all([
      selection.toolbox ? collectSelectedToolbox(config, deps) : [],
      collectConfigFiles(config, deps.directory, deps.homeDirectory, selection.files),
    ]);
    return {
      selection: { files: configFiles.map(file => file.destination), toolbox: selection.toolbox },
      nixFiles, configFiles, credentials: { files: [], environment: {} },
    };
  }
  const [nixFiles, configFiles, credentials] = await Promise.all([
    collectNixFiles(deps.directory),
    collectConfigFiles(config, deps.directory, deps.homeDirectory),
    resolveCredentials(config, {
      homeDirectory: deps.homeDirectory,
      environment: deps.environment,
      run: async (command, args) => (await deps.run({ command, args })).stdout,
    }, deps.directory),
  ]);
  return { nixFiles, configFiles, credentials };
}

async function collectSelectedToolbox(config: Config, deps: ServiceDependencies) {
  const directory = await realpath(deps.directory);
  const sensitive = await collectSensitiveSources(config, directory, deps.homeDirectory);
  return collectNixFiles(directory, sensitive);
}
