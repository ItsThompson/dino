import { z } from 'zod';
import { ConfigSchema, TargetNameSchema, type Config } from './schemas.js';
import { sshHostname } from './ssh-hostname.js';

const fields = ConfigSchema.shape;
export const TargetSchema = z.strictObject({
  host: fields.host,
  instance: fields.instance,
  sshAlias: fields.ssh.shape.alias,
  limits: fields.limits,
  gpu: fields.gpu,
  rex: fields.rex,
});

export const RecipeSchema = z.strictObject({
  version: fields.version,
  user: fields.user,
  image: fields.image,
  ssh: fields.ssh.omit({ alias: true }),
  pi: fields.pi,
  files: fields.files,
  credentials: fields.credentials,
  targets: z.preprocess((value, context) => {
    // Zod discards this record key before checking its name.
    if (typeof value === 'object' && value !== null && Object.hasOwn(value, '__proto__')) {
      context.addIssue({ code: 'custom', message: 'Reserved target name' });
    }
    return value;
  }, z.record(TargetNameSchema, TargetSchema).refine(targets => Object.keys(targets).length > 0, 'At least one named target is required')),
}).superRefine((recipe, context) => {
  const hosts = new Set<string>();
  const aliases = new Set<string>();
  const administrativeNames = new Set(Object.values(recipe.targets).map(target => sshHostname(target.host)));
  for (const [name, target] of Object.entries(recipe.targets)) {
    const host = target.host.toLowerCase();
    const alias = target.sshAlias.toLowerCase();
    if (hosts.has(host)) context.addIssue({ code: 'custom', path: ['targets', name, 'host'], message: 'Duplicate administrative destination' });
    if (aliases.has(alias) || administrativeNames.has(alias) || ['default', 'all', 'none'].includes(alias)) {
      context.addIssue({ code: 'custom', path: ['targets', name, 'sshAlias'], message: 'Workspace SSH alias collision or reserved name' });
    }
    hosts.add(host);
    aliases.add(alias);
    const { targets: _targets, ...shared } = recipe;
    const { sshAlias, ...deployment } = target;
    const result = ConfigSchema.safeParse({ ...shared, ...deployment, target: name, ssh: { ...shared.ssh, alias: sshAlias } });
    if (!result.success) for (const issue of result.error.issues) context.addIssue({ ...issue, path: ['targets', name, ...issue.path] });
  }
});

export type Recipe = z.infer<typeof RecipeSchema>;

export function resolveTarget(recipe: Recipe, name: string): Config {
  if (!TargetNameSchema.safeParse(name).success) throw new Error('Invalid target name');
  if (!Object.hasOwn(recipe.targets, name)) throw new Error(`Unknown target: ${name}`);
  const { targets, ...shared } = recipe;
  const { sshAlias, ...target } = targets[name]!;
  return ConfigSchema.parse({ ...shared, ...target, target: name, ssh: { ...shared.ssh, alias: sshAlias } });
}
