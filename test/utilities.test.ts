import { mkdtemp, readFile, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { atomicWrite } from '../src/files/atomic-write.js';
import { expandHome } from '../src/files/expand-home.js';
import { redact } from '../src/process/redact.js';
import { runProcess } from '../src/process/run-process.js';
import { shellQuote } from '../src/remote/shell-quote.js';
import { parseJsonResponse } from '../src/remote/parse-json-response.js';

const directories: string[] = [];
afterEach(async () => { for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true }); });

describe('boundary utilities', () => {
  it('quotes arbitrary strings as one literal shell argument', async () => {
    const text = 'quotes\' " $HOME $(false) `false`\nnext line';
    expect((await runProcess({ command: 'sh', args: ['-c', `printf '%s' ${shellQuote(text)}`] })).stdout).toBe(text);
  });

  it('redacts overlapping secrets without revealing suffixes', () => {
    expect(redact('abc abcdef abc', ['abc', 'abcdef', ''])).toBe('[REDACTED] [REDACTED] [REDACTED]');
  });

  it('expands only the current user home', () => {
    expect(expandHome('~/credential', '/home/dev')).toBe('/home/dev/credential');
    expect(expandHome('/tmp/file', '/home/dev')).toBe('/tmp/file');
    expect(expandHome('~', '/home/dev')).toBe('/home/dev');
  });

  it('does not expose malformed protocol output in parse errors', () => {
    expect(() => parseJsonResponse('not-json-secret')).toThrow('The VPS returned an invalid JSON response');
  });

  it('updates regular files atomically and refuses to replace symlinks', async () => {
    const directory = await mkdtemp(join(tmpdir(), 'dino-atomic-'));
    directories.push(directory);
    const target = join(directory, 'target');
    const link = join(directory, 'link');
    await writeFile(target, 'original');
    await symlink(target, link);
    await expect(atomicWrite(link, 'bad')).rejects.toThrow('non-regular file');
    expect(await readFile(target, 'utf8')).toBe('original');
    await atomicWrite(target, 'updated');
    expect(await readFile(target, 'utf8')).toBe('updated');
  });
});
