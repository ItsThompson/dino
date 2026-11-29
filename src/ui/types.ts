export interface ActionOptions {
  yes?: boolean;
  host?: string;
  publicKey?: string;
  identityFile?: string;
  piRepository?: string;
}

export interface ProgramOptions {
  homeDirectory: string;
  version: string;
  interactive: boolean;
}
