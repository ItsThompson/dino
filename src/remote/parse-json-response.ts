import { z } from 'zod';

export function parseJsonResponse(
  text: string,
  errorMessage = 'The remote host returned an invalid JSON response',
): z.infer<ReturnType<typeof z.json>> {
  try {
    return z.json().parse(JSON.parse(text));
  } catch {
    throw new Error(errorMessage);
  }
}
