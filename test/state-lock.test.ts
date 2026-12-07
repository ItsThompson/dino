import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { withStateLock } from '../src/files/with-state-lock.js';
import { runProcess } from '../src/process/run-process.js';

const directories: string[] = [];
afterEach(async () => { for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true }); });
async function fixture() {
  const directory = await mkdtemp(join(tmpdir(), 'dino-lock-'));
  directories.push(directory);
  return directory;
}
const moduleUrl = new URL('../src/files/with-state-lock.ts', import.meta.url).href;
const script = `import { withStateLock } from ${JSON.stringify(moduleUrl)};`;

describe('shared local write lock', () => {
  it('recovers the lock after its owning process exits during a write', async () => {
    const directory = await fixture();
    const crash = `${script} import { writeFile } from 'node:fs/promises'; await withStateLock(process.argv[1], async canonical => { await writeFile(canonical + '/entered', 'locked'); process.exit(23); });`;
    await expect(runProcess({ command: process.execPath, args: ['--import', 'tsx', '--input-type=module', '-e', crash, directory] })).rejects.toThrow();
    expect(await readFile(join(directory, 'entered'), 'utf8')).toBe('locked');
    expect(await withStateLock(directory, async () => 'recovered')).toBe('recovered');
  });

  it('serializes independent processes as well as calls within one process', async () => {
    const directory = await fixture();
    const body = `${script}
      import { appendFile, writeFile, unlink } from 'node:fs/promises';
      import { join } from 'node:path';
      await withStateLock(process.argv[1], async canonical => {
        const active = join(canonical, 'active');
        await writeFile(active, process.argv[2], { flag: 'wx' });
        await appendFile(join(canonical, 'events'), process.argv[2] + '-start\\n');
        await new Promise(resolve => setTimeout(resolve, 40));
        await appendFile(join(canonical, 'events'), process.argv[2] + '-end\\n');
        await unlink(active);
      });`;
    await Promise.all(['a', 'b', 'c'].map(id => runProcess({ command: process.execPath, args: ['--import', 'tsx', '--input-type=module', '-e', body, directory, id] })));
    const events = (await readFile(join(directory, 'events'), 'utf8')).trim().split('\n');
    expect(events).toHaveLength(6);
    for (let index = 0; index < events.length; index += 2) expect(events[index + 1]).toBe(events[index]!.replace('-start', '-end'));
  });
});
