import { readFile, realpath, stat } from 'node:fs/promises';
import type { Config } from '../config/schemas.js';
import { expandHome } from '../files/expand-home.js';

export async function readAuthorizedKey(config: Config, homeDirectory: string, directory = process.cwd()): Promise<string> {
  const configDirectory = await realpath(directory);
  const key = (await readFile(expandHome(config.ssh.publicKey, homeDirectory, configDirectory), 'utf8')).trim();
  const match = /^ssh-ed25519 ([A-Za-z0-9+/]+={0,2})(?: [^\x00-\x1f]*)?$/.exec(key);
  if (!match?.[1]) throw new Error('ssh.publicKey must reference one Ed25519 OpenSSH public key, never a private key');
  const wire = Buffer.from(match[1], 'base64');
  const prefix = Buffer.from('0000000b7373682d6564323535313900000020', 'hex');
  if (wire.length !== 51 || !wire.subarray(0, prefix.length).equals(prefix) || wire.toString('base64') !== match[1]) {
    throw new Error('ssh.publicKey contains invalid Ed25519 key data');
  }
  const identity = await stat(expandHome(config.ssh.identityFile, homeDirectory, configDirectory));
  if (!identity.isFile()) throw new Error('ssh.identityFile must reference your existing SSH identity file');
  return key;
}
