import { progressEventSchema, type ProgressEvent } from './schemas.js';

const MAX_FRAME_BYTES = 4_096;
const NEWLINE_BYTE = 0x0a;

export function createProgressParser(onProgress: (event: ProgressEvent) => void) {
  let pending: Buffer = Buffer.alloc(0);
  let droppingFrame = false;

  const emit = () => {
    const frame = pending;
    pending = Buffer.alloc(0);
    let value: unknown;
    try {
      value = JSON.parse(frame.toString('utf8'));
    } catch {
      return;
    }
    const parsed = progressEventSchema.safeParse(value);
    if (!parsed.success) return;
    try {
      onProgress(parsed.data);
    } catch {
      throw new Error('Progress callback failed');
    }
  };

  return {
    write(chunk: Buffer) {
      let offset = 0;
      while (offset < chunk.length) {
        const newline = chunk.indexOf(NEWLINE_BYTE, offset);
        const end = newline < 0 ? chunk.length : newline;
        const segment = chunk.subarray(offset, end);
        if (!droppingFrame && pending.length + segment.length > MAX_FRAME_BYTES) {
          droppingFrame = true;
          pending = Buffer.alloc(0);
        }
        if (!droppingFrame) pending = Buffer.concat([pending, segment]);
        if (newline < 0) return;
        if (!droppingFrame) emit();
        droppingFrame = false;
        offset = newline + 1;
      }
    },
    finish() {
      if (!droppingFrame && pending.length > 0) emit();
    },
  };
}
