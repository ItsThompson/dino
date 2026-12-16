import { Command } from 'commander';
import { confirm, intro, isCancel, select } from '@clack/prompts';
import { join, resolve } from 'node:path';
import { runProcess } from '../process/run-process.js';
import { runInteractive } from '../process/run-interactive.js';
import { createRemoteClient } from '../remote/create-remote-client.js';
import type { RemoteResult } from '../remote/schemas.js';
import { createWorkspaceService } from '../service/create-workspace-service.js';
import { CancelledError } from '../errors.js';
import { loadRecipe } from '../config/load-config.js';
import { migrateConfig } from '../config/migrate-config.js';
import { resolveTarget } from '../config/recipe-schema.js';
import { Action, actions } from './actions.js';
import { initialize } from './initialize.js';
import type { ActionOptions, ProgramOptions } from './types.js';

export function createProgram(options: ProgramOptions): Command {
  const program = new Command('dino')
    .description('Manage disposable Incus workspaces on explicit targets over SSH')
    .version(options.version)
    .option('--config <directory>', 'configuration directory', join(options.homeDirectory, '.dino'))
    .option('--target <name>', 'named deployment target; never selected implicitly');

  const execute = async (action: Action, actionOptions: ActionOptions) => {
    const globalOptions = program.opts<{ config: string; target?: string }>();
    const directory = resolve(globalOptions.config);
    if (action === Action.MIGRATE) {
      const result = await migrateConfig(directory, options.homeDirectory);
      process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
      return;
    }
    if (action === Action.INIT) {
      const result = await initialize(directory, { ...actionOptions, ...(globalOptions.target ? { target: globalOptions.target } : {}) }, options.interactive);
      process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
      return;
    }
    let target = globalOptions.target;
    if (!target && !options.interactive) throw new Error('Select a target with --target <name>');
    const recipe = await loadRecipe(directory);
    if (!target) {
      const answer = await select({ message: 'Select a target', options: Object.entries(recipe.targets).map(([value, config]) => ({ value, label: `${value}: ${config.host}/${config.instance}` })) });
      if (isCancel(answer)) throw new CancelledError();
      target = answer;
    }
    resolveTarget(recipe, target);
    if (!options.interactive && !actionOptions.yes && action === Action.BOOTSTRAP) {
      throw new Error('Destructive or host-changing actions require --yes without an interactive terminal');
    }
    const service = createWorkspaceService({
      directory, target, homeDirectory: options.homeDirectory, environment: process.env,
      run: runProcess, interactive: runInteractive, remote: createRemoteClient(runProcess),
      confirm: async message => {
        if (!options.interactive) throw new Error('Destructive or host-changing actions require --yes without an interactive terminal');
        const answer = await confirm({ message, initialValue: false });
        if (isCancel(answer)) throw new CancelledError();
        return answer;
      },
      progress: message => process.stderr.write(`${message}\n`),
    });
    let result: RemoteResult;
    if (action === Action.BOOTSTRAP) result = await service.bootstrap(actionOptions.yes ?? false);
    else if (action === Action.REBUILD) result = await service.rebuild(actionOptions.yes ?? false);
    else if (action === Action.RELOAD) {
      const files = actionOptions.file ?? [];
      const toolbox = actionOptions.toolbox ?? false;
      const selection = files.length > 0 || toolbox ? { files, toolbox } : undefined;
      result = await service.reload(actionOptions.force ?? false, selection);
    } else result = await service[action]();
    process.stdout.write(`${JSON.stringify(result, null, 2)}\n`);
  };

  for (const definition of actions) {
    const command = program.command(definition.value).description(definition.description);
    if (definition.value === Action.BOOTSTRAP || definition.value === Action.REBUILD) command.option('--yes', 'confirm the host change or irreversible deletion');
    if (definition.value === Action.RELOAD) {
      command.option('--force', 'back up and replace conflicting server configuration edits')
        .option('--file <destination>', 'reload one managed file by its exact destination relative to the guest home (repeatable)',
          (value: string, previous: string[] = []) => [...previous, value])
        .option('--toolbox', 'reload the entire pinned Nix toolbox');
    }
    if (definition.value === Action.INIT) {
      command.option('--host <destination>', 'existing SSH destination for host administration')
        .option('--public-key <file>', 'existing Ed25519 public key to authorize in the workspace')
        .option('--identity-file <file>', 'existing private key path, never uploaded')
        .option('--pi-source <directory>', 'local Pi agent configuration directory', '~/.pi/agent');
    }
    command.action(async (actionOptions: ActionOptions) => execute(definition.value, actionOptions));
  }

  program.action(async () => {
    if (!options.interactive) throw new Error('The wizard requires a terminal. Run dino --help or choose a subcommand.');
    intro('dino: disposable development workspace');
    const action = await select({ message: 'What would you like to do?', options: actions });
    if (isCancel(action)) throw new CancelledError();
    if (action === Action.RELOAD) {
      const force = await confirm({ message: 'Back up and replace conflicting server configuration edits?', initialValue: false });
      if (isCancel(force)) throw new CancelledError();
      await execute(action, { force });
      return;
    }
    await execute(action, {});
  });
  return program;
}
