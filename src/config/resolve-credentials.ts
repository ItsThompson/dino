import { readFile, realpath } from 'node:fs/promises';
import { expandHome } from '../files/expand-home.js';
import type { Config, CredentialDependencies, ResolvedCredentials, Source } from './schemas.js';

export async function resolveCredentials(config: Config, dependencies: CredentialDependencies, directory = process.cwd()): Promise<ResolvedCredentials> {
  const configDirectory = await realpath(directory);
  const resolveSource = async (source: Source, label: string): Promise<Buffer> => {
    let content: Buffer;
    try {
      if (source.type === 'env') {
        const value = dependencies.environment[source.name];
        content = Buffer.from(value ?? '', 'utf8');
      } else if (source.type === 'file') {
        content = await readFile(expandHome(source.path, dependencies.homeDirectory, configDirectory));
      } else {
        const token = await dependencies.run('gh', ['auth', 'token', '--hostname', source.hostname]);
        content = Buffer.from(token.trim(), 'utf8');
      }
    } catch {
      // Process and filesystem errors can include credential contents or source paths.
      throw new Error(`Cannot resolve required credential for ${label}`);
    }
    if (content.length === 0) throw new Error(`Required credential is empty or missing for ${label}`);
    return content;
  };
  const environment: Record<string, string> = {};
  const files: ResolvedCredentials['files'] = [];
  for (const [name, source] of Object.entries(config.credentials.environment)) {
    const content = await resolveSource(source, `environment.${name}`);
    const value = content.toString('utf8');
    if (!Buffer.from(value, 'utf8').equals(content) || value.includes('\0')) {
      throw new Error(`Credential for environment.${name} must contain valid UTF-8 without null bytes`);
    }
    environment[name] = value;
  }
  for (const file of config.credentials.files) {
    const content = await resolveSource(file.source, `file ${file.destination}`);
    files.push({ destination: file.destination, content: content.toString('base64') });
  }
  return { environment, files };
}
