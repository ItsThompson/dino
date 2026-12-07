import { describe, expect, it } from 'vitest';
import { ConfigSchema } from '../src/config/schemas.js';
import { RecipeSchema, resolveTarget } from '../src/config/recipe-schema.js';

const target = { host: 'admin', instance: 'workspace', sshAlias: 'workspace-ssh', gpu: 'none' };
const recipe = { version: 2, ssh: { publicKey: '~/key.pub', identityFile: '~/key' }, pi: { source: '~/pi' }, targets: { vps: target } };

describe('target registry validation', () => {
  it('defaults Rex Tailscale off and resolves only the selected target setting', () => {
    const parsed = RecipeSchema.parse({ ...recipe, targets: {
      vps: target,
      pc: { ...target, host: 'pc-admin', sshAlias: 'pc-workspace', rex: { tailscale: true } },
    } });
    expect(resolveTarget(parsed, 'vps').rex).toEqual({ tailscale: false });
    expect(resolveTarget(parsed, 'pc').rex).toEqual({ tailscale: true });
    expect(parsed.targets.vps!.rex).toEqual({ tailscale: false });
  });
  it.each([{}, { tailscale: 'true' }, { tailscale: 1 }, { tailscale: null }, { tailscale: true, hostname: 'other' }, { tailscale: true, flags: [] }])('rejects malformed Rex settings: %j', rex => {
    expect(RecipeSchema.safeParse({ ...recipe, targets: { vps: { ...target, rex } } }).success).toBe(false);
  });
  it.each(['Workspace', 'work_space', 'work.space', 'workspace-', 'w'.repeat(64)])('requires a DNS-safe lowercase alias only with Tailscale enabled: %s', sshAlias => {
    expect(RecipeSchema.safeParse({ ...recipe, targets: { vps: { ...target, sshAlias } } }).success).toBe(true);
    expect(RecipeSchema.safeParse({ ...recipe, targets: { vps: { ...target, sshAlias, rex: { tailscale: true } } } }).success).toBe(false);
  });
  it.each(['w', 'workspace-123', 'w'.repeat(63)])('accepts Tailscale hostname boundary %s', sshAlias => {
    expect(RecipeSchema.safeParse({ ...recipe, targets: { vps: { ...target, sshAlias, rex: { tailscale: true } } } }).success).toBe(true);
  });
  it('rejects duplicate native hostnames through the existing SSH alias constraint', () => {
    const native = { ...target, rex: { tailscale: true } };
    expect(RecipeSchema.safeParse({ ...recipe, targets: { vps: native, pc: { ...native, host: 'pc-admin' } } }).success).toBe(false);
  });
  it.each(['root@workspace-ssh', 'root@WORKSPACE-SSH'])('rejects recursive administrative destination %s in resolved configurations and recipes', host => {
    const config = { ...recipe, target: 'vps', host, gpu: 'none', ssh: { ...recipe.ssh, alias: 'workspace-ssh' } };
    const { targets: _targets, ...resolved } = config;
    expect(ConfigSchema.safeParse(resolved).success).toBe(false);
    expect(RecipeSchema.safeParse({ ...recipe, targets: { vps: { ...target, host } } }).success).toBe(false);
  });
  it.each(['root@workspace-ssh', 'root@WORKSPACE-SSH'])('rejects an administrative hostname that matches another workspace alias: %s', host => {
    expect(RecipeSchema.safeParse({ ...recipe, targets: { vps: target, pc: { ...target, host, sshAlias: 'other' } } }).success).toBe(false);
    expect(RecipeSchema.safeParse({ ...recipe, targets: { vps: { ...target, host: 'root@OTHER' }, pc: { ...target, host: 'admin-two', sshAlias: 'other' } } }).success).toBe(false);
  });
  it.each(['root@admin', 'root@100.127.213.14', 'root@2001:db8::1', 'admin'])('preserves supported non-colliding administrative destination %s', host => {
    const parsed = RecipeSchema.parse({ ...recipe, targets: { vps: { ...target, host } } });
    expect(parsed.targets.vps!.host).toBe(host);
  });
  it.each(['../escape', '-option', 'Vps', 'all', 'default', 'none', 'constructor', 'prototype', 'a\n', 'a'.repeat(64)])('rejects unsafe or reserved target %s', name => {
    expect(RecipeSchema.safeParse({ ...recipe, targets: { [name]: target } }).success).toBe(false);
  });
  it.each([
    { ...target, host: 'ADMIN', sshAlias: 'other' },
    { ...target, host: 'other', sshAlias: 'WORKSPACE-SSH' },
    { ...target, host: 'workspace-ssh', sshAlias: 'other' },
    { ...target, host: 'other', sshAlias: 'ADMIN' },
    { ...target, host: 'other', sshAlias: 'all' },
  ])('rejects collisions across targets: %j', second => {
    expect(RecipeSchema.safeParse({ ...recipe, targets: { vps: target, pc: second } }).success).toBe(false);
  });
  it.each([
    { ...target, gpu: 'nvidia' }, { ...target, devices: {} }, { ...target, limits: { poolGiB: 55 } },
  ])('rejects undeclared capabilities and invalid limits: %j', invalid => {
    expect(RecipeSchema.safeParse({ ...recipe, targets: { vps: invalid } }).success).toBe(false);
  });
  it('rejects a prototype key even when another valid target remains', () => {
    const targets = JSON.parse('{"__proto__":{"host":"evil"},"vps":{"host":"admin","sshAlias":"workspace-ssh","gpu":"none"}}');
    expect(RecipeSchema.safeParse({ ...recipe, targets }).success).toBe(false);
  });
});
