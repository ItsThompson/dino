import { z } from 'zod';
import {
  credentialDestination,
  hasPathOverlap,
  MAX_FILES,
  ordinaryDestination,
} from './destination-schema.js';

export function sshHostname(destination: string): string {
  return destination.slice(destination.lastIndexOf('@') + 1).toLowerCase();
}

const connectionText = z.string().min(1).regex(/^[^\x00-\x1f\x7f]+$/, 'Control characters are not allowed');
const localPath = connectionText.refine((value) => !value.startsWith('~') || value === '~' || value.startsWith('~/'), 'Use ~ only for the current home directory');
const sshName = connectionText.regex(/^[A-Za-z0-9][A-Za-z0-9_.@:-]*$/, 'Invalid SSH name');
const environmentName = z.string().regex(/^[A-Z][A-Z0-9_]*$/, 'Invalid environment variable name');
const destinationName = z.string().regex(/^[A-Z][A-Z0-9_]*$/, 'Credential environment destinations must use uppercase names').refine(
  (name) => !/^(HOME|PATH|SHELL|USER|LOGNAME|IFS|ENV|BASH_ENV|BASHOPTS|SHELLOPTS|CDPATH|GLOBIGNORE|PROMPT_COMMAND|ZDOTDIR|XDG_RUNTIME_DIR|DBUS_SESSION_BUS_ADDRESS|SSH_AUTH_SOCK|SSH_AGENT_PID|NODE_OPTIONS|NODE_PATH|LD_.*|DYLD_.*|PYTHON.*|GIT_.*|NIX_.*|BASH_FUNC_.*)$/.test(name),
  'Reserved environment variable',
);
const excludePatterns = z.array(connectionText.refine(
  (value) => !value.startsWith('/') && !value.includes('\\') && value.split('/').every(part => part !== '..' && part !== '.' && part !== ''),
  'Excludes must be relative paths or glob patterns without traversal',
));

export const SourceSchema = z.discriminatedUnion('type', [
  z.strictObject({ type: z.literal('env'), name: environmentName }),
  z.strictObject({ type: z.literal('file'), path: localPath }),
  z.strictObject({ type: z.literal('github'), hostname: connectionText.regex(/^[A-Za-z0-9][A-Za-z0-9.-]*$/, 'Invalid GitHub hostname') }),
]);

export enum GpuCapability {
  NONE = 'none',
  WSL_NVIDIA = 'wsl-nvidia',
}

export const TargetNameSchema = z.string().regex(/^[a-z][a-z0-9-]{0,62}$/, 'Invalid target name')
  .refine(name => !['default', 'all', 'none', 'targets', 'constructor', 'prototype'].includes(name), 'Reserved target name');

export const RexSchema = z.strictObject({ tailscale: z.boolean() }).default({ tailscale: false });
export const RexHostnameSchema = z.string().regex(/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/, 'Rex Tailscale requires a lowercase DNS label of at most 63 characters');

export const ConfigSchema = z.strictObject({
  version: z.literal(2),
  target: TargetNameSchema,
  gpu: z.enum(GpuCapability),
  rex: RexSchema,
  host: sshName,
  instance: z.string().regex(/^[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?$/).refine(name => !['default', 'dino'].includes(name), 'Reserved instance name').default('workspace'),
  user: z.string().regex(/^[a-z_][a-z0-9_-]*$/).max(31).refine(user => !['root', 'ubuntu', 'nobody', 'daemon', 'incus', 'www-data'].includes(user), 'Reserved workspace user').default('dev'),
  image: z.literal('images:ubuntu/24.04').default('images:ubuntu/24.04'),
  limits: z.strictObject({
    cpus: z.number().int().positive().max(4096).default(4),
    memoryGiB: z.number().int().positive().max(4096).default(6),
    diskGiB: z.number().int().positive().max(4096).default(50),
    poolGiB: z.number().int().positive().max(4096).default(60),
  }).refine((limits) => limits.poolGiB >= limits.diskGiB + 10, 'Pool must exceed disk size by at least 10 GiB').prefault({}),
  ssh: z.strictObject({
    alias: z.string().regex(/^[A-Za-z][A-Za-z0-9_.-]*$/, 'Invalid workspace SSH alias').default('dino-workspace'),
    publicKey: localPath,
    identityFile: localPath,
  }),
  pi: z.strictObject({
    source: localPath,
    exclude: excludePatterns.default(['extensions/pi-fleet']),
  }),
  files: z.array(z.strictObject({
    source: localPath,
    destination: ordinaryDestination,
    exclude: excludePatterns.default([]),
  })).max(MAX_FILES).default([]),
  credentials: z.strictObject({
    environment: z.preprocess((value, context) => {
      // Zod strips this key before it validates record entries.
      if (typeof value === 'object' && value !== null && Object.hasOwn(value, '__proto__')) {
        context.addIssue({ code: 'custom', message: 'Reserved environment variable' });
      }
      return value;
    }, z.record(destinationName, SourceSchema)).default({}),
    files: z.array(z.strictObject({
      source: SourceSchema,
      destination: credentialDestination,
    })).default([]),
  }).superRefine((credentials, context) => {
    const destinations: string[] = [];
    for (const [index, file] of credentials.files.entries()) {
      if (destinations.some(destination => hasPathOverlap(destination, file.destination))) {
        context.addIssue({ code: 'custom', message: 'Duplicate or overlapping credential destination', path: ['files', index, 'destination'] });
      }
      destinations.push(file.destination);
    }
  }).prefault({}),
}).superRefine((config, context) => {
  if (config.rex.tailscale && !RexHostnameSchema.safeParse(config.ssh.alias).success) {
    context.addIssue({ code: 'custom', message: 'Rex Tailscale requires a lowercase DNS label of at most 63 characters', path: ['ssh', 'alias'] });
  }
  const destinations = ['.pi/agent'];
  for (const [index, file] of config.files.entries()) {
    if (destinations.some(destination => hasPathOverlap(destination, file.destination))) {
      context.addIssue({ code: 'custom', message: 'Duplicate or overlapping configuration destination', path: ['files', index, 'destination'] });
    }
    if (config.credentials.files.some(credential => hasPathOverlap(credential.destination, file.destination))) {
      context.addIssue({ code: 'custom', message: 'Configuration destination overlaps a credential destination', path: ['files', index, 'destination'] });
    }
    destinations.push(file.destination);
  }
}).refine((config) => config.ssh.alias.toLowerCase() !== sshHostname(config.host), {
  message: 'Workspace SSH alias must differ from the host alias',
  path: ['ssh', 'alias'],
});

export type Config = z.infer<typeof ConfigSchema>;
export type Source = z.infer<typeof SourceSchema>;
export interface InitializeOptions {
  target: string;
  host: string;
  publicKey: string;
  identityFile: string;
  piSource: string;
}
export interface CredentialDependencies {
  homeDirectory: string;
  environment: NodeJS.ProcessEnv;
  run: (command: string, args: string[]) => Promise<string>;
}
export interface ResolvedCredentials {
  environment: Record<string, string>;
  files: Array<{ destination: string; content: string }>;
}
export interface ConfigFile {
  destination: string;
  content: string;
  mode: 420 | 493;
}
export interface NixFile {
  path: string;
  content: string;
}
