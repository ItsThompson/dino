const REDACTED_PLACEHOLDER = '[REDACTED]';

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function jsonEscaped(value: string): string {
  return JSON.stringify(value).slice(1, -1);
}

export function expandSecretVariants(secrets: readonly string[]): string[] {
  const variants = new Set<string>();
  for (const secret of secrets) {
    if (secret.length === 0) continue;
    variants.add(secret);
    variants.add(jsonEscaped(secret));
    const trimmed = secret.trim();
    if (trimmed.length > 0) {
      variants.add(trimmed);
      variants.add(jsonEscaped(trimmed));
    }
  }
  return [...variants];
}

export function redact(value: string, secrets: readonly string[]): string {
  if (value.length === 0) return value;
  const ordered = [...new Set(secrets)]
    .filter(secret => secret.length > 0)
    .sort((left, right) => right.length - left.length);
  if (ordered.length === 0) return value;
  const pattern = new RegExp(ordered.map(escapeRegExp).join('|'), 'g');
  return value.replace(pattern, () => REDACTED_PLACEHOLDER);
}
