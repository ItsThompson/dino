import { z } from 'zod';

export const relativeDestination = z.string().min(1).refine(
  (value) => !/[\x00-\x1f\x7f\\]/.test(value) && !value.startsWith('~')
    && value.split('/').every((part) => part !== '' && part !== '.' && part !== '..'),
  'Destination must be a relative path inside the user home directory',
).refine((value) => {
  const parts = value.split('/');
  const reservedFiles = ['.profile', '.bashrc', '.bash_profile', '.bash_login', '.pam_environment', '.zshenv'];
  const runtimePaths = [
    '.pi/reflections', '.pi/workflow-state',
    ...['sessions', 'logs', 'trust.json', 'models-store.json', 'pi-crash.log', 'node_modules', 'cache', '.cache'].map(name => `.pi/agent/${name}`),
  ];
  return !['.pi', '.config'].includes(value)
    && !runtimePaths.some(prefix => value === prefix || value.startsWith(`${prefix}/`))
    && !reservedFiles.includes(parts[0] ?? '') && !parts.some(part => part === '.git' || part === 'node_modules')
    && !['.ssh', '.nix-profile', '.local'].includes(parts[0] ?? '')
    && !['.config/dino', '.config/systemd'].some((prefix) => value === prefix || value.startsWith(`${prefix}/`));
}, 'Reserved file destination');

export function hasPathOverlap(left: string, right: string): boolean {
  return left === right || left.startsWith(`${right}/`) || right.startsWith(`${left}/`);
}
