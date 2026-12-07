import { z } from 'zod';
import { ConfigSchema, GpuCapability } from './schemas.js';
import { RecipeSchema, type Recipe } from './recipe-schema.js';

const { target: _target, gpu: _gpu, rex: _rex, ...legacyFields } = ConfigSchema.shape;
const LegacySchema = z.strictObject({ ...legacyFields, version: z.literal(1) });

export const MigrationBackupSchema = z.strictObject({
  config: z.string(),
  connection: z.string().optional(),
  knownHosts: z.string().optional(),
  sshConfig: z.string().optional(),
});

export function convertLegacyRecipe(input: unknown): Recipe {
  const legacy = LegacySchema.parse(input);
  const resolved = ConfigSchema.parse({ ...legacy, version: 2, target: 'vps', gpu: GpuCapability.NONE });
  const { target: _name, host, instance, limits, gpu, rex, ssh, ...shared } = resolved;
  return RecipeSchema.parse({
    ...shared,
    ssh: { publicKey: ssh.publicKey, identityFile: ssh.identityFile },
    targets: {
      vps: { host, instance, limits, sshAlias: ssh.alias, gpu, rex },
      'gaming-pc': { host: 'gaming-pc-admin', instance: 'gaming-pc-workspace', sshAlias: 'gaming-pc-workspace',
        limits: { cpus: 16, memoryGiB: 22, diskGiB: 300, poolGiB: 350 }, gpu: GpuCapability.WSL_NVIDIA },
    },
  });
}
