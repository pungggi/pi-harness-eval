import { createReadStream } from 'node:fs';
import { resolve } from 'node:path';
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { once } from 'node:events';

export async function hashRead({ path, first, last }: { path: string; first: number; last: number }, cwd: string, signal?: AbortSignal) {
  if (last < first) return 'read error: range end precedes start';
  try {
    const child = spawn('hashline', ['read', '--', path], { cwd, signal, stdio: ['ignore', 'pipe', 'pipe'] });
    const selected: string[] = [];
    let stderr = '', sourceLine = 0;
    child.stderr.on('data', chunk => { stderr += chunk; });
    createInterface({ input: child.stdout, crlfDelay: Infinity }).on('line', line => {
      // hashline read prints one header, followed by one anchored row per source line.
      if (sourceLine === 0 || (sourceLine >= first && sourceLine <= last)) selected.push(line);
      sourceLine++;
    });
    const [code] = await once(child, 'close');
    if (code !== 0) return `read error: ${stderr.trim() || `hashline exited ${code}`}`;
    return selected.length > 1 ? selected.join('\n') : 'read error: requested range is past EOF';
  } catch (error) { return `read error: ${error}`; }
}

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
