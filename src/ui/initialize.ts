import { text, isCancel } from '@clack/prompts';
import { initializeConfig } from '../config/initialize-config.js';
import { CancelledError } from '../errors.js';
import type { ProcessRunner } from '../process/types.js';
import type { ActionOptions } from './types.js';

export async function initialize(directory: string, options: ActionOptions, interactive: boolean, run: ProcessRunner) {
  let { host, publicKey, identityFile, piRepository } = options;
  if ((!host || !publicKey || !piRepository) && !interactive) {
    throw new Error('Provide --host, --public-key, and --pi-repository to initialize without a terminal');
  }
  const ask = async (message: string, placeholder: string) => {
    const answer = await text({ message, placeholder, validate: value => value?.trim() ? undefined : 'A value is required' });
    if (isCancel(answer)) throw new CancelledError();
    return answer.trim();
  };
  host ??= await ask('SSH host for VPS administration', 'dino');
  publicKey ??= await ask('Existing SSH public key file', '~/.ssh/id_ed25519.pub');
  piRepository ??= await ask('Private Pi configuration repository (HTTPS)', 'https://github.com/OWNER/pi-config.git');
  identityFile ??= publicKey.replace(/\.pub$/, '');
  if (identityFile === publicKey) throw new Error('Provide --identity-file when the public key path does not end in .pub');
  await initializeConfig(directory, { host, publicKey, identityFile, piRepository });
  await run({ command: 'git', args: ['-C', directory, 'init', '--initial-branch=main'] });
  return { directory, next: 'Edit dino.json and workspace/flake.nix, then run dino bootstrap and dino rebuild.' };
}
