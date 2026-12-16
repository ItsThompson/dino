import { matchesGlob } from 'node:path';
import { z } from 'zod';

export const MAX_FILES = 10_000;
export const MAX_FILE_BYTES = 8 * 1024 * 1024;
export const MAX_TOTAL_BYTES = 64 * 1024 * 1024;

const RESERVED_FILES = [
  '.profile', '.bashrc', '.bash_profile', '.bash_login', '.pam_environment', '.zshenv',
] as const;

const RESERVED_TREES = [
  '.ssh', '.nix-profile', '.local', '.config/dino', '.config/systemd',
] as const;

const PI_RUNTIME_NAMES = new Set(['reflections', 'workflow-state']);

const PI_AGENT_RUNTIME_NAMES = [
  'sessions', 'logs', 'trust.json', 'models-store.json', 'pi-crash.log', 'node_modules', 'cache', '.cache',
] as const;

const PI_AGENT_SECRET_NAMES = ['auth.json', 'mcp-auth.json'] as const;

const PROTECTED_RUNTIME_PATHS = [
  ...Array.from(PI_RUNTIME_NAMES, name => `.pi/${name}`),
  ...PI_AGENT_RUNTIME_NAMES.map(name => `.pi/agent/${name}`),
] as const;

const PROTECTED_HOME_PATHS = [
  ...RESERVED_FILES,
  ...RESERVED_TREES,
  ...PROTECTED_RUNTIME_PATHS,
] as const;

export const SECRET_DESTINATION_PATHS: readonly string[] = [
  '.pi/.env',
  ...PI_AGENT_SECRET_NAMES.map(name => `.pi/agent/${name}`),
];

const EXCLUDED_PATH_COMPONENTS = new Set<string>([
  '.git', '.state', 'caches', '__pycache__', '.DS_Store',
  '.ssh', '.aws', '.gnupg', '.netrc', '.npmrc', '.pypirc', '.git-credentials',
  ...PI_AGENT_RUNTIME_NAMES,
  ...PI_AGENT_SECRET_NAMES,
]);

export function hasPathOverlap(left: string, right: string): boolean {
  return left === right || left.startsWith(`${right}/`) || right.startsWith(`${left}/`);
}

export const credentialDestination = z.string().min(1).refine(
  (value) => !/[\x00-\x1f\x7f\\]/.test(value) && !value.startsWith('~')
    && value.split('/').every((part) => part !== '' && part !== '.' && part !== '..'),
  'Destination must be a relative path inside the user home directory',
).refine((value) => {
  const parts = value.split('/');
  return !parts.some(part => part === '.git' || part === 'node_modules')
    && !PROTECTED_HOME_PATHS.some(protectedPath => hasPathOverlap(value, protectedPath));
}, 'Reserved file destination');

export const ordinaryDestination = credentialDestination.refine(
  (value) => !SECRET_DESTINATION_PATHS.some(secretPath => hasPathOverlap(value, secretPath)),
  'Reserved credential destination',
);

export function isExcludedFile(relativePath: string, patterns: readonly string[]): boolean {
  const parts = relativePath.split('/');
  if (parts.slice(-2).join('/') === 'gh/hosts.yml') return true;
  if (parts.some((part, index) => part === '.pi' && PI_RUNTIME_NAMES.has(parts[index + 1] ?? ''))) return true;
  if (parts.some(part => EXCLUDED_PATH_COMPONENTS.has(part)
    || part === '.env'
    || (part.startsWith('.env.') && part !== '.env.example')
    || /\.(pem|key|p12|pfx)$/.test(part))) {
    return true;
  }
  return patterns.some(pattern => relativePath === pattern || relativePath.startsWith(`${pattern}/`) || matchesGlob(relativePath, pattern));
}
