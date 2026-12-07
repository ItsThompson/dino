import type { Config } from '../config/schemas.js';
import type { Connection } from '../remote/schemas.js';

export interface ConnectionPublicationOptions {
  directory: string;
  homeDirectory: string;
  config: Config;
  connection: Connection;
  metadata?: Record<string, unknown>;
  knownHosts?: string;
  beforePublish?: () => Promise<void>;
}
