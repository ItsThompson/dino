import { z } from 'zod';

export function parseJsonResponse(text: string): z.infer<ReturnType<typeof z.json>> {
  try {
    return z.json().parse(JSON.parse(text));
  } catch {
    throw new Error('The VPS returned an invalid JSON response');
  }
}
