import { createReadStream } from 'node:fs';
import { resolve } from 'node:path';
import { createInterface } from 'node:readline';
export async function plainRead({ path, first, last }: { path: string; first: number; last: number }, cwd: string, signal?: AbortSignal) {
  if (last < first) return 'read error: range end precedes start';
  const stream = createReadStream(resolve(cwd, path), { encoding: 'utf8', signal });
  try {
    const rows: string[] = [];
    let n = 0;
    for await (const line of createInterface({ input: stream, crlfDelay: Infinity })) {
      if (++n >= first) rows.push(line);
      if (n >= last) break;
    }
    return rows.length ? rows.join('\n') : 'read error: requested range is past EOF';
  } catch (error) { return `read error: ${error}`; }
  finally { stream.destroy(); }
}
