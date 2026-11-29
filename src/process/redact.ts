export function redact(value: string, secrets: string[]): string {
  const ordered = [...new Set(secrets)].filter(secret => secret.length > 0).sort((left, right) => right.length - left.length);
  return ordered.reduce((text, secret) => text.replaceAll(secret, '[REDACTED]'), value);
}
