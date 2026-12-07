import { text, isCancel } from '@clack/prompts';
import { initializeConfig } from '../config/initialize-config.js';
import { CancelledError } from '../errors.js';
import type { ActionOptions } from './types.js';

export async function initialize(directory: string, options: ActionOptions, interactive: boolean) {
  let { target, host, publicKey, identityFile } = options;
  const piSource = options.piSource ?? '~/.pi/agent';
  if ((!target || !host || !publicKey) && !interactive) {
    throw new Error('Provide --host and --public-key and --target to initialize without a terminal');
  }
  const ask = async (message: string, placeholder: string) => {
    const answer = await text({ message, placeholder, validate: value => value?.trim() ? undefined : 'A value is required' });
    if (isCancel(answer)) throw new CancelledError();
    return answer.trim();
  };
  target ??= await ask('Target name', 'vps');
  host ??= await ask('SSH host for administration', 'dino');
  publicKey ??= await ask('Existing SSH public key file', '~/.ssh/id_ed25519.pub');
  identityFile ??= publicKey.replace(/\.pub$/, '');
  if (identityFile === publicKey) throw new Error('Provide --identity-file when the public key path does not end in .pub');
  await initializeConfig(directory, { target, host, publicKey, identityFile, piSource });
  return { directory, next: `Edit dino.json and workspace/flake.nix, then run dino --target ${target} bootstrap and dino --target ${target} rebuild.` };
}
