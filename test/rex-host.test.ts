import { describe, expect, it } from 'vitest';
import { registerRexHost } from '../src/connection/register-rex-host.js';
import type { ProcessRequest } from '../src/process/types.js';

describe('Rex host registration', () => {
  it('registers a reachable workspace and leaves other hosts untouched', async () => {
    const calls: ProcessRequest[] = [];
    await registerRexHost(async request => {
      calls.push(request);
      if (request.args.join(' ') === 'hosts list --json') return { stdout: JSON.stringify({ hosts: [] }), stderr: '' };
      return { stdout: '{}', stderr: '' };
    }, 'dino-workspace');
    expect(calls.map(call => [call.command, ...call.args])).toEqual([
      ['rex', '-S', 'ssh://dino-workspace', 'ls', '--json'],
      ['rex', 'hosts', 'list', '--json'],
      ['rex', 'hosts', 'add', 'dino-workspace', 'ssh://dino-workspace'],
    ]);
  });

  it('recognizes the nested saved-host response without adding a duplicate', async () => {
    const calls: ProcessRequest[] = [];
    await registerRexHost(async request => {
      calls.push(request);
      return { stdout: JSON.stringify({ hosts: [{ host: { label: 'dino-workspace', endpoints: ['ssh://dino-workspace'] }, from: 'home', held: false }] }), stderr: '' };
    }, 'dino-workspace');
    expect(calls.map(call => call.args)).toEqual([
      ['-S', 'ssh://dino-workspace', 'ls', '--json'],
      ['hosts', 'list', '--json'],
    ]);
  });

  it('refuses to overwrite a host that already has a different endpoint', async () => {
    const calls: ProcessRequest[] = [];
    await expect(registerRexHost(async request => {
      calls.push(request);
      return { stdout: JSON.stringify({ hosts: [{ host: { label: 'dino-workspace', endpoints: ['ssh://other'] } }] }), stderr: '' };
    }, 'dino-workspace')).rejects.toThrow('already points somewhere else');
    expect(calls).toHaveLength(2);
  });
});
