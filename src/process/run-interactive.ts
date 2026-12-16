import { spawn } from 'node:child_process';
import type { InteractiveRunner } from './types.js';

export const runInteractive: InteractiveRunner = async (command, args) => {
  await new Promise<void>((resolve, reject) => {
    const child = spawn(command, args, { stdio: 'inherit', shell: false });
    child.on('error', error => reject(new Error(`Could not start ${command}: ${error.message}`)));
    child.on('exit', (code, signal) => {
      if (code === 0) resolve();
      else reject(new Error(`${command} exited with ${signal ? `signal ${signal}` : `code ${code}`}`));
    });
  });
};
