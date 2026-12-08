export interface ProcessRequest {
  command: string;
  args: string[];
  input?: string;
  environment?: Record<string, string>;
  secrets?: string[];
  timeoutMs?: number;
  // Raw bytes are internal transport data, never display output.
  onStderr?: (chunk: Buffer) => void;
}

export interface ProcessResult {
  stdout: string;
  stderr: string;
}

export type ProcessRunner = (request: ProcessRequest) => Promise<ProcessResult>;
export type InteractiveRunner = (command: string, args: string[]) => Promise<void>;
