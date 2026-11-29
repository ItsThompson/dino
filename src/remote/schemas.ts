import { z } from 'zod';
import type { Config, NixFile, ResolvedCredentials } from '../config/schemas.js';

export enum RemoteOperation {
  BOOTSTRAP = 'bootstrap',
  PREFLIGHT = 'preflight',
  REBUILD = 'rebuild',
  UPDATE = 'update',
  STATUS = 'status',
  REPOS = 'repos',
  DOCTOR = 'doctor',
}

export interface RemoteRequest {
  operation: RemoteOperation;
  config: Config;
  authorizedKey?: string;
  nixFiles?: NixFile[];
  credentials?: ResolvedCredentials;
}

export const envelopeSchema = z.discriminatedUnion('ok', [
  z.object({ ok: z.literal(true), result: z.json() }),
  z.object({ ok: z.literal(false), error: z.string() }),
]);

export const connectionSchema = z.object({
  ipv4: z.ipv4(),
  hostKey: z.string().regex(/^ssh-ed25519 [A-Za-z0-9+/=]+(?: [^\r\n]*)?$/),
  piCommit: z.string().regex(/^[a-f0-9]{40}$/),
});
export type Connection = z.infer<typeof connectionSchema>;
export type RemoteResult = z.infer<ReturnType<typeof z.json>>;
