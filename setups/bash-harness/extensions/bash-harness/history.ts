import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { appendFileSync, mkdirSync, readFileSync } from 'node:fs';
import { basename, join } from 'node:path';
import { tmpdir } from 'node:os';
import type { Job, Piece } from './bash.ts';

type Command = Exclude<Piece, string>;
const title = (p: Command) => (p.source ?? '').replace(/\n[\s\S]*/, ' ...').slice(0, 240);
const status = (p: Command) => `exit=${p.exit} elapsed=${p.elapsed}s lines=${p.lines}${p.timeout ? ' timeout' : p.limited ? ' output-limit' : ''}`;

export function jobSummary(jobs: Map<string, Job>, notifications = false) {
  const rows = [];
  for (const [log, job] of jobs) {
    const id = `[${basename(log)}]`;
    if (notifications && (!job.notify || !job.result)) continue;
    if (job.result) {
      job.notify = false;
      rows.push(`${id} completed ${status(job.result)} ${notifications ? `#!read ${id}` : title(job.result)}`);
    } else {
      const output = readFileSync(log, 'utf8');
      const lines = output.split('\n').length - Number(!output || output.endsWith('\n'));
      const elapsed = ((Date.now() - job.start) / 1000).toFixed(1);
      rows.push(`${id} running pid=${job.pid} elapsed=${elapsed}s lines=${lines} ${title(job.command)}`);
    }
  }
  return rows.join('\n');
}

const digits = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz';

export class Blocks {
  private ids = new Set<string>();
  readonly dir: string;
  constructor(dir: string) {
    this.dir = dir;
    mkdirSync(join(dir, 'output'));
    appendFileSync(this.indexPath, '');
    mkdirSync(join(dir, 'scratch'));
  }
  static async create() { return new Blocks(await mkdtemp(join(tmpdir(), 'bash-blocks-'))); }
  private sequence = 0;
  nextId() {
    let n = ++this.sequence, id = '';
    while (n) { id = digits[n % 62] + id; n = Math.floor(n / 62); }
    id = id.padStart(3, '0');
    return id;
  }
  async save(lines: string[]) {
    const id = this.nextId();
    this.ids.add(id);
    await writeFile(join(this.dir, id), lines.join('\n') + '\n', { mode: 0o700 });
    return id;
  }
  private get indexPath() { return join(this.dir, 'output', 'index.jsonl'); }

  record(pieces: Piece[]) {
    const rows = pieces.flatMap(p => typeof p === 'string' || p.deadline ? [] : [JSON.stringify({
      id: basename(p.log), cwd: p.cwd, source: title(p), exit: p.exit, elapsed: p.elapsed,
      lines: p.lines, size: p.size, timeout: p.timeout, limited: p.limited
    })]);
    if (rows.length) appendFileSync(this.indexPath, rows.join('\n') + '\n');
  }

  history(pattern = '') {
    const rows = readFileSync(this.indexPath, 'utf8').split('\n').filter(Boolean)
      .map(line => JSON.parse(line))
      .filter(p => p.source.includes(pattern));
    return rows.slice(-40).map(p => `[${p.id}] ${status(p)} ${p.source}`).join('\n') || '(no matches)';
  }
  resolve(path: string) {
    const output = /^\[([0-9A-Za-z]{3,})\]$/.exec(path);
    if (output) return join(this.dir, 'output', output[1]);
    return this.ids.has(path) ? join(this.dir, path) : path;
  }
  close() { return rm(this.dir, { recursive: true, force: true }); }
}
