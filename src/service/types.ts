import type { ProcessRunner, InteractiveRunner } from '../process/types.js';
import type { RemoteRequest, RemoteResult } from '../remote/schemas.js';

export interface ServiceDependencies {
  directory: string;
  target: string;
  homeDirectory: string;
  environment: NodeJS.ProcessEnv;
  run: ProcessRunner;
  interactive: InteractiveRunner;
  remote: (request: RemoteRequest) => Promise<RemoteResult>;
  confirm: (message: string) => Promise<boolean>;
  progress: (message: string) => void;
}
