export enum Action {
  INIT = 'init',
  MIGRATE = 'migrate',
  BOOTSTRAP = 'bootstrap',
  REBUILD = 'rebuild',
  RELOAD = 'reload',
  UPDATE = 'update',
  STATUS = 'status',
  REPOS = 'repos',
  DOCTOR = 'doctor',
  SHELL = 'shell',
  CONNECT = 'connect',
}

export const actions = [
  { value: Action.MIGRATE, label: 'Migrate local configuration', description: 'Convert version 1 recipe and connection state locally without contacting hosts' },
  { value: Action.INIT, label: 'Create configuration', description: 'Create local configuration references with a pinned Nix toolbox' },
  { value: Action.BOOTSTRAP, label: 'Prepare target host', description: 'Install and configure Incus without reinstalling the host' },
  { value: Action.RELOAD, label: 'Reload workspace', description: 'Reload all managed files, credentials, and the pinned toolbox by default without deleting the workspace' },
  { value: Action.REBUILD, label: 'Rebuild workspace', description: 'Erase and recreate the workspace, or report an active rebuild' },
  { value: Action.UPDATE, label: 'Update toolbox lockfile', description: 'Update local Nix pins through an existing workspace without deploying them' },
  { value: Action.STATUS, label: 'Show workspace status', description: 'Show rebuild progress, workspace readiness, and resource usage' },
  { value: Action.REPOS, label: 'List repositories', description: 'Find repositories under the workspace ~/code directory' },
  { value: Action.DOCTOR, label: 'Diagnose workspace', description: 'Check configuration, credentials, Incus, and workspace readiness' },
  { value: Action.SHELL, label: 'Open workspace shell', description: 'Open an SSH shell in the disposable workspace' },
  { value: Action.CONNECT, label: 'Connect Rex', description: 'Check the Rex connection and register the workspace host' },
];
