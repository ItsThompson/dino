export interface ProcessRequest {
  command: string;
  args: string[];
  input?: string;
  environment?: Record<string, string>;
  secrets?: string[];
  timeoutMs?: number;
}

export interface ProcessResult {
  stdout: string;
  stderr: string;
}

export type ProcessRunner = (request: ProcessRequest) => Promise<ProcessResult>;
export type InteractiveRunner = (command: string, args: string[]) => Promise<void>;
