import { mkdtemp, readFile, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { atomicWrite } from '../src/files/atomic-write.js';
import { expandHome } from '../src/files/expand-home.js';
import { expandSecretVariants, redact } from '../src/process/redact.js';

const directories: string[] = [];
afterEach(async () => { for (const directory of directories.splice(0)) await rm(directory, { recursive: true, force: true }); });

describe('boundary utilities', () => {
  it('redacts overlapping secrets without revealing suffixes', () => {
    expect(redact('abc abcdef abc', ['abc', 'abcdef', ''])).toBe('[REDACTED] [REDACTED] [REDACTED]');
  });

  it('redacts regex metacharacters and [REDACTED] substrings in a single pass', () => {
    expect(redact('a.b (x)+ [ED] ACT secret', ['secret', 'a.b', '(x)+', 'ED', 'ACT', '[']))
      .toBe('[REDACTED] [REDACTED] [REDACTED][REDACTED]] [REDACTED] [REDACTED]');
    expect(redact('axb', ['a.b'])).toBe('axb');
  });

  it('expands raw, non-empty trimmed, and JSON-escaped secret variants', () => {
    expect(expandSecretVariants(['', '   ', 'token', 'line "1"\n'])).toEqual([
      '   ',
      'token',
      'line "1"\n',
      'line \\"1\\"\\n',
      'line "1"',
      'line \\"1\\"',
    ]);
  });

  it('expands only the current user home', () => {
    expect(expandHome('~/credential', '/home/dev')).toBe('/home/dev/credential');
    expect(expandHome('/tmp/file', '/home/dev')).toBe('/tmp/file');
    expect(expandHome('~', '/home/dev')).toBe('/home/dev');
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
