import { describe, expect, it } from 'vitest';
import { ConfigSchema } from '../src/config/schemas.js';
import { verifyPiAccess } from '../src/service/verify-pi-access.js';
import type { ProcessRequest } from '../src/process/types.js';

const config = ConfigSchema.parse({ version: 1, host: 'dino', ssh: { publicKey: '~/.ssh/key.pub', identityFile: '~/.ssh/key' }, pi: { repository: 'https://github.com/example/pi-config.git', branch: 'feature/config' } });

describe('Pi repository authentication preflight', () => {
  it('validates the provided token instead of relying on unrelated local authentication', async () => {
    const calls: ProcessRequest[] = [];
    await verifyPiAccess(config, { environment: { GH_TOKEN: 'provided-token' }, files: [] }, async request => {
      calls.push(request);
      return { stdout: '', stderr: '' };
    });
    expect(calls).toEqual([{
      command: 'gh', args: ['api', '--hostname', 'github.com', '--silent', 'repos/example/pi-config/branches/feature%2Fconfig'],
      environment: { GH_TOKEN: 'provided-token' }, secrets: ['provided-token'],
    }]);
  });

  it('fails without exposing credential contents when repository access fails', async () => {
    await expect(verifyPiAccess(config, { environment: { GH_TOKEN: 'secret-token' }, files: [] }, async () => {
      throw new Error('secret-token expired');
    })).rejects.toThrow('Cannot access the Pi configuration repository and branch');
  });

  it('requires a credential that will also exist in the workspace', async () => {
    await expect(verifyPiAccess(config, { environment: {}, files: [] }, async () => ({ stdout: '', stderr: '' }))).rejects.toThrow('Configure credentials.environment.GH_TOKEN');
  });
});
