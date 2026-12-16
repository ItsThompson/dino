import { describe, expect, it } from 'vitest';
import { createProgram } from '../src/ui/create-program.js';
import { actions } from '../src/ui/actions.js';

describe('CLI entry points', () => {
  it('exposes the same actions as the wizard', () => {
    const program = createProgram({ homeDirectory: '/tmp/dino-test-home', version: '0.1.0', interactive: false });
    expect(program.commands.map(command => command.name()).sort()).toEqual(actions.map(action => action.value).sort());
  });

  it('exposes local Pi sources and explains full and selective reloads', () => {
    const program = createProgram({ homeDirectory: '/tmp/dino-test-home', version: '0.1.0', interactive: false });
    const init = program.commands.find(command => command.name() === 'init')!;
    const reload = program.commands.find(command => command.name() === 'reload')!;
    expect(init.options.map(option => option.long)).toContain('--pi-source');
    expect(init.options.map(option => option.long)).not.toContain('--pi-repository');
    expect(reload.options.map(option => option.long)).toEqual(['--force', '--file', '--toolbox']);
    const help = reload.helpInformation().replace(/\s+/g, ' ');
    expect(help).toContain('all managed files, credentials, and the pinned toolbox by default');
    expect(help).toContain('exact destination relative to the guest home (repeatable)');
    expect(help).toContain('entire pinned Nix toolbox');
  });

  it('describes duplicate rebuilds and progress inspection in command help', () => {
    const program = createProgram({ homeDirectory: '/tmp/dino-test-home', version: '0.1.0', interactive: false });
    expect(program.commands.find(command => command.name() === 'rebuild')?.description()).toContain('report an active rebuild');
    expect(program.commands.find(command => command.name() === 'status')?.description()).toContain('rebuild progress');
  });

  it('requires a target for an unattended rebuild before reading credentials or connecting', async () => {
    const program = createProgram({ homeDirectory: '/tmp/dino-test-home', version: '0.1.0', interactive: false });
    await expect(program.parseAsync(['rebuild'], { from: 'user' })).rejects.toThrow('--target');
  });

  it('does not open an interactive wizard when stdin is not a terminal', async () => {
    const program = createProgram({ homeDirectory: '/tmp/dino-test-home', version: '0.1.0', interactive: false });
    await expect(program.parseAsync([], { from: 'user' })).rejects.toThrow('wizard requires a terminal');
  });

  it('requires credential-free configuration inputs for unattended initialization', async () => {
    const program = createProgram({ homeDirectory: '/tmp/dino-test-home', version: '0.1.0', interactive: false });
    await expect(program.parseAsync(['init'], { from: 'user' })).rejects.toThrow('Provide --host and --public-key');
  });
});
