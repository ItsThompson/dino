import type { ProcessRunner, InteractiveRunner } from '../process/types.js';
import type { ProgressEvent, RemoteRequest, RemoteResult } from '../remote/schemas.js';

export interface ServiceDependencies {
  directory: string;
  target: string;
  homeDirectory: string;
  environment: NodeJS.ProcessEnv;
  run: ProcessRunner;
  interactive: InteractiveRunner;
  remote: (request: RemoteRequest, onProgress?: (event: ProgressEvent) => void) => Promise<RemoteResult>;
  confirm: (message: string) => Promise<boolean>;
  progress: (message: string) => void;
}
