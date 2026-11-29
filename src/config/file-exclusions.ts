import { matchesGlob } from 'node:path';

const excludedNames = new Set([
  '.git', '.state', 'node_modules', '.cache', 'cache', 'caches', '__pycache__', '.DS_Store',
  '.ssh', '.aws', '.gnupg', '.netrc', '.npmrc', '.pypirc', '.git-credentials',
  'auth.json', 'mcp-auth.json', 'trust.json', 'models-store.json', 'sessions', 'logs', 'pi-crash.log',
]);

export function isExcludedFile(relativePath: string, patterns: string[]): boolean {
  const parts = relativePath.split('/');
  if (parts.slice(-2).join('/') === 'gh/hosts.yml') return true;
  if (parts.some((part, index) => part === '.pi' && ['reflections', 'workflow-state'].includes(parts[index + 1] ?? ''))) return true;
  if (parts.some(part => excludedNames.has(part) || part === '.env' || (part.startsWith('.env.') && part !== '.env.example') || /\.(pem|key|p12|pfx)$/.test(part))) return true;
  return patterns.some(pattern => relativePath === pattern || relativePath.startsWith(`${pattern}/`) || matchesGlob(relativePath, pattern));
}
