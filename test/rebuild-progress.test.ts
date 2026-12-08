import { access, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { createWorkspaceService } from '../src/service/create-workspace-service.js';
import { ProgressStage, RebuildStatus, RemoteOperation, type RemoteRequest } from '../src/remote/schemas.js';
import type { ServiceDependencies } from '../src/service/types.js';
import { createWorkspaceFixture } from './helpers/create-workspace-fixture.js';
import { createRebuildSnapshot } from './helpers/create-rebuild-snapshot.js';
import { readPublishedConnection } from './helpers/read-published-connection.js';

const directories: string[] = [];
afterEach(async () => { for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true }); });

async function fixture(remote: ServiceDependencies['remote']) {
  const workspace = await createWorkspaceFixture();
  directories.push(workspace.home);
  const progress: string[] = [];
  const processes: string[][] = [];
  const confirmations: string[] = [];
  const service = createWorkspaceService({
    directory: workspace.directory, homeDirectory: workspace.home, target: 'vps',
    environment: { LOCAL_TOKEN: 'test-secret' }, remote,
    run: async request => { processes.push([request.command, ...request.args]); return { stdout: '{}', stderr: '' }; },
    interactive: async () => {},
    confirm: async message => { confirmations.push(message); return true; },
    progress: message => { progress.push(message); },
  });
  return { ...workspace, service, progress, processes, confirmations };
}

describe('rebuild progress and duplicate requests', () => {
  it('reports the active run before credentials, local tools, or deletion confirmation', async () => {
    const snapshot = createRebuildSnapshot();
    const requests: RemoteRequest[] = [];
    const context = await fixture(async request => {
      requests.push(request);
      return { rebuild: snapshot };
    });
    await rm(join(context.home, '.pi'), { recursive: true });
    await rm(join(context.home, '.ssh/key.pub'));

    await expect(context.service.rebuild(false)).resolves.toEqual({ rebuilding: true, rebuild: snapshot });

    expect(requests.map(request => request.operation)).toEqual([RemoteOperation.REBUILD_STATUS]);
    expect(requests[0]).not.toHaveProperty('credentials');
    expect(context.confirmations).toEqual([]);
    expect(context.processes).toEqual([]);
    expect(context.progress.join('\n')).toContain('Target vps is already rebuilding');
    expect(context.progress.join('\n')).toContain('Building the Nix toolbox');
    expect(context.progress.join('\n')).toContain('2m 0s elapsed');
    expect(context.progress.join('\n')).toContain('1m 30s in this stage');
    await expect(access(join(context.directory, '.state/targets'))).rejects.toThrow();
  });

  it.each([RemoteOperation.PREFLIGHT, RemoteOperation.REBUILD])('reports a run that wins the race at %s without publishing a connection', async operation => {
    const snapshot = createRebuildSnapshot();
    const requests: RemoteRequest[] = [];
    const context = await fixture(async request => {
      requests.push(request);
      if (request.operation === RemoteOperation.REBUILD_STATUS) return { rebuild: null };
      if (request.operation === operation) return { rebuilding: true, rebuild: snapshot };
      return { ready: true };
    });

    await expect(context.service.rebuild(true)).resolves.toEqual({ rebuilding: true, rebuild: snapshot });

    expect(requests.at(-1)?.operation).toBe(operation);
    expect(context.processes).toEqual([['rex', 'version']]);
    expect(context.progress.join('\n')).toContain('Target vps is already rebuilding');
    await expect(access(join(context.directory, '.state/targets'))).rejects.toThrow();
  });

  it('renders live events while the first rebuild has not returned its connection', async () => {
    let release: (() => void) | undefined;
    const gate = new Promise<void>(resolve => { release = resolve; });
    let entered: (() => void) | undefined;
    const rebuilding = new Promise<void>(resolve => { entered = resolve; });
    let latest: ReturnType<typeof createRebuildSnapshot> | null = null;
    const context = await fixture(async (request, onProgress) => {
      if (request.operation === RemoteOperation.REBUILD_STATUS) return { rebuild: latest };
      if (request.operation === RemoteOperation.PREFLIGHT) return { ready: true };
      onProgress?.({ type: 'dino-progress', stage: ProgressStage.BUILDING_TOOLBOX, elapsedSeconds: 120, stageElapsedSeconds: 90 });
      entered?.();
      await gate;
      latest = createRebuildSnapshot({ status: RebuildStatus.SUCCEEDED, stage: ProgressStage.COMPLETE });
      return { ipv4: '10.93.0.2', hostKey: 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEhost', runId: latest.runId };
    });
    const completion = context.service.rebuild(true);
    await rebuilding;
    try {
      expect(context.progress.join('\n')).toContain('Building the Nix toolbox');
      expect(context.processes).toEqual([['rex', 'version']]);
      await expect(access(join(context.directory, '.state/targets'))).rejects.toThrow();
    } finally {
      release?.();
      await completion;
    }
    await expect(completion).resolves.toEqual({ ready: true, address: 'ssh://dino-workspace' });
    expect(context.processes.at(-1)).toEqual(['rex', '-S', 'ssh://dino-workspace', 'ls', '--json']);
  });

  it.each([RebuildStatus.SUCCEEDED, RebuildStatus.FAILED, RebuildStatus.INTERRUPTED])('does not treat a %s record as an active rebuild', async status => {
    const requests: RemoteRequest[] = [];
    const context = await fixture(async request => {
      requests.push(request);
      return { rebuild: createRebuildSnapshot({ status }) };
    });
    await rm(join(context.home, '.pi'), { recursive: true });
    await expect(context.service.rebuild(true)).rejects.toThrow();
    expect(requests.map(request => request.operation)).toEqual([RemoteOperation.REBUILD_STATUS]);
    expect(context.progress.join('\n')).not.toContain('already rebuilding');
  });

  it('rejects an active record for another workspace instead of claiming this target is rebuilding', async () => {
    const context = await fixture(async () => ({ rebuild: createRebuildSnapshot({ instance: 'other-workspace' }) }));
    await expect(context.service.rebuild(true)).rejects.toThrow('Rebuild record does not match the selected target');
    expect(context.processes).toEqual([]);
    expect(context.confirmations).toEqual([]);
  });

  it('keeps the newer connection when an older successful follower resumes late', async () => {
    let releaseOlder: (() => void) | undefined;
    const olderResponse = new Promise<void>(resolve => { releaseOlder = resolve; });
    let notifyOlderFinished: (() => void) | undefined;
    const olderFinished = new Promise<void>(resolve => { notifyOlderFinished = resolve; });
    let latest: ReturnType<typeof createRebuildSnapshot> | null = null;
    let executions = 0;
    const context = await fixture(async request => {
      if (request.operation === RemoteOperation.REBUILD_STATUS) return { rebuild: latest };
      if (request.operation === RemoteOperation.PREFLIGHT) return { ready: true };
      executions += 1;
      const older = executions === 1;
      const runId = (older ? 'a' : 'b').repeat(32);
      latest = createRebuildSnapshot({ runId, status: RebuildStatus.SUCCEEDED, stage: ProgressStage.COMPLETE });
      if (older) {
        notifyOlderFinished?.();
        await olderResponse;
      }
      return { runId, ipv4: older ? '10.93.0.3' : '10.93.0.4', hostKey: older ? 'ssh-ed25519 AAAA' : 'ssh-ed25519 BBBB' };
    });
    const older = context.service.rebuild(true);
    await olderFinished;
    await expect(context.service.rebuild(true)).resolves.toEqual({ ready: true, address: 'ssh://dino-workspace' });
    const newerConnection = await readPublishedConnection(context.directory, 'vps');
    releaseOlder?.();
    await expect(older).rejects.toThrow('A newer rebuild replaced this result');
    expect(await readPublishedConnection(context.directory, 'vps')).toEqual(newerConnection);
    expect(newerConnection.knownHosts).toContain('BBBB');
    expect(context.processes.filter(args => args.includes('ssh://dino-workspace'))).toHaveLength(1);
  });

  it('does not publish a connection after a failed remote rebuild', async () => {
    const context = await fixture(async (request, onProgress) => {
      if (request.operation === RemoteOperation.REBUILD_STATUS) return { rebuild: null };
      if (request.operation === RemoteOperation.PREFLIGHT) return { ready: true };
      onProgress?.({ type: 'dino-progress', stage: ProgressStage.FAILED, elapsedSeconds: 120, stageElapsedSeconds: 0 });
      throw new Error('Rebuild failed during building-toolbox');
    });
    await expect(context.service.rebuild(true)).rejects.toThrow('Rebuild failed during building-toolbox');
    expect(context.progress.join('\n')).toContain('Workspace rebuild failed');
    expect(context.processes).toEqual([['rex', 'version']]);
    await expect(access(join(context.directory, '.state/targets'))).rejects.toThrow();
  });

  it('rejects a malformed duplicate response instead of treating it as success', async () => {
    const context = await fixture(async request => {
      if (request.operation === RemoteOperation.REBUILD_STATUS) return { rebuild: null };
      if (request.operation === RemoteOperation.PREFLIGHT) return { ready: true };
      return { rebuilding: true, rebuild: createRebuildSnapshot({ status: RebuildStatus.SUCCEEDED }) };
    });
    await expect(context.service.rebuild(true)).rejects.toThrow();
    expect(context.processes).toEqual([['rex', 'version']]);
    await expect(access(join(context.directory, '.state/targets'))).rejects.toThrow();
  });

  it('fails closed on malformed status rather than starting a rebuild', async () => {
    const requests: RemoteRequest[] = [];
    const context = await fixture(async request => { requests.push(request); return { rebuild: { status: 'running' } }; });
    await expect(context.service.rebuild(true)).rejects.toThrow();
    expect(requests.map(request => request.operation)).toEqual([RemoteOperation.REBUILD_STATUS]);
    expect(context.processes).toEqual([]);
  });
});
