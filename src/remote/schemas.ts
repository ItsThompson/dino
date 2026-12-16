import { z } from 'zod';
import type { Config, ConfigFile, NixFile, ResolvedCredentials } from '../config/schemas.js';

export enum RemoteOperation {
  BOOTSTRAP = 'bootstrap',
  PREFLIGHT = 'preflight',
  REBUILD = 'rebuild',
  REBUILD_STATUS = 'rebuild-status',
  RELOAD = 'reload',
  UPDATE = 'update',
  STATUS = 'status',
  REPOS = 'repos',
  DOCTOR = 'doctor',
}

export enum ProgressStage {
  QUEUED = 'queued',
  CHECKING_HOST = 'checking-host',
  PREPARING_HOST = 'preparing-host',
  FETCHING_IMAGE = 'fetching-image',
  DELETING_WORKSPACE = 'deleting-workspace',
  CONFIGURING_POLICY = 'configuring-policy',
  CREATING_WORKSPACE = 'creating-workspace',
  STARTING_WORKSPACE = 'starting-workspace',
  WAITING_NETWORK = 'waiting-network',
  CHECKING_CONFINEMENT = 'checking-confinement',
  INSTALLING_PACKAGES = 'installing-packages',
  INSTALLING_NIX = 'installing-nix',
  BUILDING_TOOLBOX = 'building-toolbox',
  INSTALLING_PI_DEPENDENCIES = 'installing-pi-dependencies',
  APPLYING_CONFIGURATION = 'applying-configuration',
  INSTALLING_REX = 'installing-rex',
  CONFIGURING_DOCKER = 'configuring-docker',
  CHECKING_READINESS = 'checking-readiness',
  PUBLISHING_CONNECTION = 'publishing-connection',
  COMPLETE = 'complete',
  FAILED = 'failed',
  INTERRUPTED = 'interrupted',
}

export enum RebuildStatus {
  RUNNING = 'running',
  SUCCEEDED = 'succeeded',
  FAILED = 'failed',
  INTERRUPTED = 'interrupted',
}

export const progressEventSchema = z.strictObject({
  type: z.literal('dino-progress'),
  stage: z.enum(ProgressStage),
  elapsedSeconds: z.number().nonnegative(),
  stageElapsedSeconds: z.number().nonnegative(),
});
export type ProgressEvent = z.infer<typeof progressEventSchema>;

export const rebuildSnapshotSchema = z.strictObject({
  runId: z.string(),
  status: z.enum(RebuildStatus),
  target: z.string(),
  instance: z.string(),
  stage: z.enum(ProgressStage),
  startedAt: z.iso.datetime({ offset: true }),
  updatedAt: z.iso.datetime({ offset: true }),
  elapsedSeconds: z.number().nonnegative(),
  stageElapsedSeconds: z.number().nonnegative(),
  error: z.string().exactOptional(),
});
export type RebuildSnapshot = z.infer<typeof rebuildSnapshotSchema>;

export const rebuildStatusResultSchema = z.strictObject({ rebuild: rebuildSnapshotSchema.nullable() });
export const activeRebuildResultSchema = z.strictObject({
  rebuilding: z.literal(true),
  rebuild: rebuildSnapshotSchema.refine(snapshot => snapshot.status === RebuildStatus.RUNNING),
});

export interface ReloadSelection {
  files: string[];
  toolbox: boolean;
}

export interface RemoteRequest {
  operation: RemoteOperation;
  config: Config;
  authorizedKey?: string;
  nixFiles?: NixFile[];
  configFiles?: ConfigFile[];
  force?: boolean;
  selection?: ReloadSelection;
  credentials?: ResolvedCredentials;
}

export const envelopeSchema = z.discriminatedUnion('ok', [
  z.object({ ok: z.literal(true), result: z.json() }),
  z.object({ ok: z.literal(false), error: z.string() }),
]);

export const connectionSchema = z.object({
  ipv4: z.ipv4(),
  hostKey: z.string().regex(/^ssh-ed25519 [A-Za-z0-9+/=]+(?: [^\r\n]*)?$/),
});
export const rebuildConnectionSchema = connectionSchema.extend({ runId: z.string().regex(/^[a-f0-9]{32}$/) });
export type Connection = z.infer<typeof connectionSchema>;
export type RemoteResult = z.infer<ReturnType<typeof z.json>>;
