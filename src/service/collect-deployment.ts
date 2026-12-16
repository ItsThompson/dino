import { collectConfigFiles } from '../config/collect-config-files.js';
import { collectNixFiles } from '../config/collect-nix-files.js';
import { resolveCollectionContext } from '../config/collect-sensitive-sources.js';
import { resolveCredentials } from '../config/resolve-credentials.js';
import type { Config, ConfigFile, NixFile, ResolvedCredentials } from '../config/schemas.js';
import type { ReloadSelection } from '../remote/schemas.js';

export interface DeploymentInputs {
  directory: string;
  homeDirectory: string;
  environment: NodeJS.ProcessEnv;
  run: (command: string, args: string[]) => Promise<string>;
}

export interface FullDeployment {
  nixFiles: NixFile[];
  configFiles: ConfigFile[];
  credentials: ResolvedCredentials;
}

export interface SelectiveReloadDeployment extends FullDeployment {
  selection: ReloadSelection;
}

export async function collectFullDeployment(config: Config, inputs: DeploymentInputs): Promise<FullDeployment> {
  const context = await resolveCollectionContext(config, inputs.directory, inputs.homeDirectory);
  const [nixFiles, configFiles, credentials] = await Promise.all([
    collectNixFiles(context.canonicalDirectory, context.sensitiveSources),
    collectConfigFiles(config, inputs.directory, inputs.homeDirectory, { context }),
    resolveCredentials(config, {
      homeDirectory: context.canonicalHome,
      environment: inputs.environment,
      run: inputs.run,
    }, context.canonicalDirectory),
  ]);
  return { nixFiles, configFiles, credentials };
}

export async function collectSelectiveReload(
  config: Config,
  inputs: Pick<DeploymentInputs, 'directory' | 'homeDirectory'>,
  selection: ReloadSelection,
): Promise<SelectiveReloadDeployment> {
  if (!selection.files.length && !selection.toolbox) {
    throw new Error('Select at least one file or the toolbox');
  }
  const context = await resolveCollectionContext(config, inputs.directory, inputs.homeDirectory);
  const [nixFiles, configFiles] = await Promise.all([
    selection.toolbox ? collectNixFiles(context.canonicalDirectory, context.sensitiveSources) : [],
    collectConfigFiles(config, inputs.directory, inputs.homeDirectory, {
      destinations: selection.files,
      context,
    }),
  ]);
  return {
    selection: { files: configFiles.map(file => file.destination), toolbox: selection.toolbox },
    nixFiles,
    configFiles,
    credentials: { files: [], environment: {} },
  };
}

export async function collectNixToolbox(
  config: Config,
  inputs: Pick<DeploymentInputs, 'directory' | 'homeDirectory'>,
): Promise<NixFile[]> {
  const context = await resolveCollectionContext(config, inputs.directory, inputs.homeDirectory);
  return collectNixFiles(context.canonicalDirectory, context.sensitiveSources);
}
