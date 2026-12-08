import { describe, expect, it } from 'vitest';
import { createProgressParser } from '../src/remote/create-progress-parser.js';
import { ProgressStage, type ProgressEvent } from '../src/remote/schemas.js';

const event: ProgressEvent = {
  type: 'dino-progress', stage: ProgressStage.BUILDING_TOOLBOX, elapsedSeconds: 12.5, stageElapsedSeconds: 2,
};

describe('remote progress framing', () => {
  it('decodes fragmented frames, several frames per chunk, and a trailing frame', () => {
    const events: ProgressEvent[] = [];
    const parser = createProgressParser(value => events.push(value));
    const frame = JSON.stringify(event);
    parser.write(Buffer.from(frame.slice(0, 15)));
    expect(events).toEqual([]);
    parser.write(Buffer.from(`${frame.slice(15)}\n${frame}\n${frame}`));
    expect(events).toEqual([event, event]);
    parser.finish();
    expect(events).toEqual([event, event, event]);
  });

  it('drops secrets, split UTF-8, fake events, and raw tool output without exposing any text', () => {
    const events: ProgressEvent[] = [];
    const parser = createProgressParser(value => events.push(value));
    const untrusted = [
      'secret-token',
      'Downloading package 42%',
      JSON.stringify({ ...event, stage: 'secret-token' }),
      JSON.stringify({ ...event, message: '秘密 secret-token' }),
      JSON.stringify({ ...event, elapsedSeconds: 'secret-token' }),
      JSON.stringify({ ...event, type: 'unexpected' }),
      JSON.stringify({ ...event, elapsedSeconds: -1 }),
      JSON.stringify({ ...event, stageElapsedSeconds: null }),
      '{"type":"dino-progress","stage":"queued","elapsedSeconds":1e999,"stageElapsedSeconds":0}',
      JSON.stringify({ ok: true, result: { secret: 'secret-token' } }),
      'null', '[]', 'invalid JSON', '',
    ].join('\n');
    // Byte-at-a-time input splits both secrets and multibyte UTF-8 characters.
    for (const byte of Buffer.from(`${untrusted}\n${JSON.stringify(event)}\r\n`)) {
      parser.write(Buffer.from([byte]));
    }
    parser.finish();
    expect(events).toEqual([event]);
  });

  it('discards an oversized frame until its newline and resumes at the next frame', () => {
    const events: ProgressEvent[] = [];
    const parser = createProgressParser(value => events.push(value));
    parser.write(Buffer.from(' '.repeat(4_097)));
    parser.write(Buffer.from(JSON.stringify(event)));
    parser.write(Buffer.from(`\n${JSON.stringify(event)}\n`));
    parser.write(Buffer.from(` ${JSON.stringify(event)}${' '.repeat(5_000)}`));
    parser.finish();
    expect(events).toEqual([event]);
  });

  it('reports callback failures without disclosing callback error details', () => {
    const parser = createProgressParser(() => { throw new Error('secret-token'); });
    parser.write(Buffer.from(JSON.stringify(event)));
    expect(() => parser.finish()).toThrow(/^Progress callback failed$/);
  });
});
