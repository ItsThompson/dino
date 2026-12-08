import { describe, expect, it } from 'vitest';
import { ProgressStage } from '../src/remote/schemas.js';
import { formatRebuildProgress } from '../src/service/format-rebuild-progress.js';

describe('rebuild progress display', () => {
  it.each(Object.values(ProgressStage))('describes %s with elapsed time instead of a completion estimate', stage => {
    const message = formatRebuildProgress({ stage, elapsedSeconds: 125, stageElapsedSeconds: 3 });
    expect(message).toMatch(/^[A-Z][A-Za-z ]+ \(2m 5s elapsed; 0m 3s in this stage\)\.$/);
    expect(message).not.toContain('undefined');
    expect(message).not.toContain('%');
  });

  it('rounds fractional elapsed values down to whole seconds', () => {
    expect(formatRebuildProgress({ stage: ProgressStage.BUILDING_TOOLBOX, elapsedSeconds: 60.9, stageElapsedSeconds: 0.2 }))
      .toBe('Building the Nix toolbox (1m 0s elapsed; 0m 0s in this stage).');
  });

  it('distinguishes remote completion from the local connection check', () => {
    expect(formatRebuildProgress({ stage: ProgressStage.COMPLETE, elapsedSeconds: 600, stageElapsedSeconds: 0 }))
      .toBe('Remote workspace rebuild completed (10m 0s elapsed; 0m 0s in this stage).');
  });
});
