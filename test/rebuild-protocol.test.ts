import { realpath, rm } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { afterEach, describe, expect, it } from 'vitest';
import { z } from 'zod';
import { loadConfig } from '../src/config/load-config.js';
import { runProcess } from '../src/process/run-process.js';
import { ProgressStage, rebuildConnectionSchema, RemoteOperation, type ProgressEvent } from '../src/remote/schemas.js';
import { createRemoteClient } from '../src/remote/create-remote-client.js';
import { createWorkspaceFixture } from './helpers/create-workspace-fixture.js';

const directories: string[] = [];
const remoteDirectory = fileURLToPath(new URL('../remote', import.meta.url));
afterEach(async () => { for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true }); });

describe('rebuild protocol across Python and TypeScript', () => {
  it('uses the same complete progress catalog on both sides of SSH', async () => {
    const result = await runProcess({
      command: 'python3',
      args: ['-B', '-c', [
        'import json,sys',
        'sys.path.insert(0,sys.argv[1])',
        'from rebuild_progress import STAGES,GUEST_STAGES',
        'print(json.dumps({"stages":sorted(STAGES),"guestStages":sorted(GUEST_STAGES)}))',
      ].join('\n'), remoteDirectory],
    });
    const catalog = z.object({ stages: z.array(z.string()), guestStages: z.array(z.string()) }).parse(JSON.parse(result.stdout));
    expect(catalog.stages).toEqual(Object.values(ProgressStage).sort());
    expect(catalog.guestStages.length).toBeGreaterThan(0);
    expect(catalog.guestStages.every(stage => catalog.stages.includes(stage))).toBe(true);
  });

  it('decodes progress and a generation-tagged result from a real Python worker', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const config = await loadConfig(fixture.directory, 'vps');
    const events: ProgressEvent[] = [];
    const root = await realpath(fixture.home);
    const remote = createRemoteClient(async transport => runProcess({
      command: 'python3',
      args: ['-B', fileURLToPath(new URL('../remote/tests/job_process.py', import.meta.url)), root, 'rebuild', 'success'],
      ...(transport.onStderr ? { onStderr: transport.onStderr } : {}),
      timeoutMs: 10_000,
    }));
    const result = rebuildConnectionSchema.parse(await remote({ operation: RemoteOperation.REBUILD, config }, event => events.push(event)));
    expect(result.ipv4).toBe('10.1.2.3');
    expect(result.runId).toMatch(/^[a-f0-9]{32}$/);
    expect(events.map(event => event.stage)).toContain(ProgressStage.BUILDING_TOOLBOX);
    expect(events.at(-1)?.stage).toBe(ProgressStage.COMPLETE);
  });

  it('accepts a credential-free status request from the real configuration boundary', async () => {
    const fixture = await createWorkspaceFixture();
    directories.push(fixture.home);
    const config = await loadConfig(fixture.directory, 'vps');
    const result = await runProcess({
      command: 'python3',
      args: ['-B', '-c', [
        'import json,sys',
        'sys.path.insert(0,sys.argv[1])',
        'from validation import validate',
        'request=validate(json.load(sys.stdin))',
        'print(request["operation"])',
      ].join('\n'), remoteDirectory],
      input: JSON.stringify({ operation: RemoteOperation.REBUILD_STATUS, config }),
    });
    expect(result.stdout.trim()).toBe('rebuild-status');
  });
});
