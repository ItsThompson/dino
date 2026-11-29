#!/usr/bin/env node
import { readFile } from 'node:fs/promises';
import { homedir } from 'node:os';
import { z } from 'zod';
import { createProgram } from './ui/create-program.js';
import { CancelledError } from './errors.js';

try {
  const metadata = z.object({ version: z.string() }).parse(JSON.parse(await readFile(new URL('../package.json', import.meta.url), 'utf8')));
  const program = createProgram({ homeDirectory: homedir(), version: metadata.version, interactive: Boolean(process.stdin.isTTY && process.stdout.isTTY) });
  await program.parseAsync();
} catch (error) {
  if (error instanceof CancelledError) {
    process.stderr.write('Canceled.\n');
  } else {
    process.stderr.write(`dino: ${error instanceof Error ? error.message : 'Unexpected failure'}\n`);
    process.exitCode = 1;
  }
}
