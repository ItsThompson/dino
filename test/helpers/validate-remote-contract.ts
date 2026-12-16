import { fileURLToPath } from 'node:url';
import { runProcess } from '../../src/process/run-process.js';

export type RemoteValidationVerdict =
  | { accepted: true }
  | { accepted: false; reason: string };

const remoteRoot = fileURLToPath(new URL('../../remote/', import.meta.url));

const batchValidateScript = [
  'import json, sys',
  'sys.path.insert(0, sys.argv[1])',
  'from validation import validate',
  'from common import DinoError',
  'results = []',
  'for request in json.load(sys.stdin):',
  '    try:',
  '        validate(request)',
  '    except DinoError as error:',
  '        results.append({"accepted": False, "reason": str(error)})',
  '    else:',
  '        results.append({"accepted": True})',
  'print(json.dumps(results))',
].join('\n');

export async function validateRemoteBatch(requests: readonly object[]): Promise<RemoteValidationVerdict[]> {
  const result = await runProcess({
    command: 'python3',
    args: ['-c', batchValidateScript, remoteRoot],
    environment: { PYTHONDONTWRITEBYTECODE: '1' },
    input: JSON.stringify(requests),
  });
  return JSON.parse(result.stdout) as RemoteValidationVerdict[];
}

export async function validateRemoteRequest(request: object): Promise<RemoteValidationVerdict> {
  const [verdict] = await validateRemoteBatch([request]);
  if (!verdict) throw new Error('Remote validator returned no verdict');
  return verdict;
}
