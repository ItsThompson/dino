import { ProgressStage, RebuildStatus, type RebuildSnapshot } from '../../src/remote/schemas.js';

export function createRebuildSnapshot(overrides: Partial<RebuildSnapshot> = {}): RebuildSnapshot {
  return {
    runId: 'a'.repeat(32),
    status: RebuildStatus.RUNNING,
    target: 'vps',
    instance: 'workspace',
    stage: ProgressStage.BUILDING_TOOLBOX,
    startedAt: '2026-12-08T16:00:00Z',
    updatedAt: '2026-12-08T16:02:00Z',
    elapsedSeconds: 120,
    stageElapsedSeconds: 90,
    ...overrides,
  };
}
