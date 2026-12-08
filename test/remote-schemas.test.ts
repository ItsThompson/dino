import { describe, expect, it } from 'vitest';
import {
  activeRebuildResultSchema, progressEventSchema, ProgressStage, rebuildSnapshotSchema,
  rebuildConnectionSchema, rebuildStatusResultSchema, RebuildStatus, RemoteOperation,
} from '../src/remote/schemas.js';

const event = { type: 'dino-progress', stage: ProgressStage.QUEUED, elapsedSeconds: 0, stageElapsedSeconds: 0 };
const snapshot = {
  runId: 'run-1', status: RebuildStatus.RUNNING, target: 'vps', instance: 'workspace', stage: ProgressStage.QUEUED,
  startedAt: '2026-08-04T12:00:00Z', updatedAt: '2026-08-04T12:00:01+00:00', elapsedSeconds: 1, stageElapsedSeconds: 1,
};

describe('remote progress protocol', () => {
  it('defines the read-only rebuild status operation', () => {
    expect(RemoteOperation.REBUILD_STATUS).toBe('rebuild-status');
  });

  it.each(Object.values(ProgressStage))('accepts the known stage %s', stage => {
    expect(progressEventSchema.parse({ ...event, stage }).stage).toBe(stage);
    expect(rebuildSnapshotSchema.parse({ ...snapshot, stage }).stage).toBe(stage);
  });

  it.each([
    { stage: 'secret-token' }, { type: 'other' }, { elapsedSeconds: -1 }, { elapsedSeconds: Infinity },
    { elapsedSeconds: NaN }, { elapsedSeconds: '0' }, { stageElapsedSeconds: -1 }, { stageElapsedSeconds: Infinity },
    { stageElapsedSeconds: null }, { message: 'secret-token' },
  ])('rejects unsafe progress values: %j', override => {
    expect(progressEventSchema.safeParse({ ...event, ...override }).success).toBe(false);
  });

  it.each(Object.values(RebuildStatus))('accepts a snapshot with status %s', status => {
    expect(rebuildSnapshotSchema.parse({ ...snapshot, status, error: 'safe error code' })).toEqual({ ...snapshot, status, error: 'safe error code' });
  });

  it.each([
    { runId: null }, { status: 'other' }, { target: false }, { instance: 2 }, { stage: 'secret-token' },
    { startedAt: 'yesterday' }, { updatedAt: '2026-13-45T00:00:00Z' }, { elapsedSeconds: -1 },
    { elapsedSeconds: Infinity }, { stageElapsedSeconds: NaN }, { stageElapsedSeconds: '1' },
    { error: {} }, { error: undefined }, { message: 'unknown' },
  ])('rejects malformed snapshots: %j', override => {
    expect(rebuildSnapshotSchema.safeParse({ ...snapshot, ...override }).success).toBe(false);
  });

  it('accepts null or a strict snapshot for status results', () => {
    expect(rebuildStatusResultSchema.parse({ rebuild: null })).toEqual({ rebuild: null });
    expect(rebuildStatusResultSchema.parse({ rebuild: snapshot })).toEqual({ rebuild: snapshot });
    expect(rebuildStatusResultSchema.safeParse({ rebuild: snapshot, message: 'secret' }).success).toBe(false);
    expect(rebuildStatusResultSchema.safeParse({}).success).toBe(false);
  });

  it('requires a run identity on a successful rebuild connection', () => {
    const connection = { ipv4: '10.1.2.3', hostKey: 'ssh-ed25519 eHh4' };
    expect(rebuildConnectionSchema.parse({ ...connection, runId: 'a'.repeat(32) })).toEqual({ ...connection, runId: 'a'.repeat(32) });
    expect(rebuildConnectionSchema.safeParse(connection).success).toBe(false);
    for (const runId of ['', '../other', 'g'.repeat(32), null]) {
      expect(rebuildConnectionSchema.safeParse({ ...connection, runId }).success).toBe(false);
    }
  });

  it('requires a running snapshot for an active rebuild result', () => {
    expect(activeRebuildResultSchema.parse({ rebuilding: true, rebuild: snapshot })).toEqual({ rebuilding: true, rebuild: snapshot });
    for (const status of [RebuildStatus.SUCCEEDED, RebuildStatus.FAILED, RebuildStatus.INTERRUPTED]) {
      expect(activeRebuildResultSchema.safeParse({ rebuilding: true, rebuild: { ...snapshot, status } }).success).toBe(false);
    }
    expect(activeRebuildResultSchema.safeParse({ rebuilding: true, rebuild: null }).success).toBe(false);
    expect(activeRebuildResultSchema.safeParse({ rebuilding: true, rebuild: snapshot, extra: 1 }).success).toBe(false);
  });
});
