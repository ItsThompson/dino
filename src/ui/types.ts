export interface ActionOptions {
  target?: string;
  yes?: boolean;
  force?: boolean;
  host?: string;
  publicKey?: string;
  identityFile?: string;
  piSource?: string;
}

export interface ProgramOptions {
  homeDirectory: string;
  version: string;
  interactive: boolean;
}
