import type { Config, ResolvedCredentials } from '../config/schemas.js';
import type { ProcessRunner } from '../process/types.js';

export async function verifyPiAccess(config: Config, credentials: ResolvedCredentials, run: ProcessRunner): Promise<void> {
  const token = credentials.environment.GH_TOKEN ?? credentials.environment.GITHUB_TOKEN;
  if (!token) throw new Error('Configure credentials.environment.GH_TOKEN or GITHUB_TOKEN so the workspace can clone Pi configuration');
  const repository = new URL(config.pi.repository).pathname.slice(1).replace(/\.git$/, '');
  try {
    await run({
      command: 'gh', args: ['api', '--hostname', 'github.com', '--silent', `repos/${repository}/branches/${encodeURIComponent(config.pi.branch)}`],
      environment: { GH_TOKEN: token }, secrets: [token],
    });
  } catch {
    throw new Error(`Cannot access the Pi configuration repository and branch with the supplied GitHub credential: ${config.pi.repository} (${config.pi.branch})`);
  }
}
