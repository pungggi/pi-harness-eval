import { parse as parseShell, walk, RedirOperator } from 'sh-syntax';
import { randomUUID } from 'node:crypto';
import { readFile, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { join } from 'node:path';
import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';
import type { Blocks } from './history.ts';

type Boundary = { pid: number; previousStatus: number; cwd: string; start: number; log: string; size: number; lines: number };
export type Piece = string | { deadline?: number; cwd: string; source: string; pin: boolean; exit: number; elapsed: string; timeout?: number; size: number; lines: number; limited?: boolean; log: string };

export type Job = {
  pid?: number; done: Promise<Piece[]>; cancel?: () => void;
  command: Exclude<Piece, string>; start: number; result?: Exclude<Piece, string>; notify: boolean;
};
export async function run(lines: string[], exec: ExtensionAPI['exec'], cwd: string, saved: Blocks, signal?: AbortSignal, seconds = 60, progress?: (pieces: Piece[]) => void, jobs?: Map<string, Job>): Promise<Piece[]> {
  const dir = await mkdtemp(join(tmpdir(), 'bash-harness-'));
  const script = join(dir, 'block');
  const marker = randomUUID();
  let detached = false;
  try {
    const source = lines.join('\n') + '\n';
    const bytes = Buffer.from(source);
    let spans: { start: number; end: number }[];
    let background: number | undefined;
    try {
      const { stmts } = await parseShell(source);
      const last = stmts.at(-1);
      if (jobs && last?.background) background = last.semicolon.offset;
      spans = stmts.map(stmt => {
        let end = stmt.end;
        // Pipeline and empty-heredoc statement ends can precede the delimiter.
        walk(stmt, n => {
          if (n.type === 'Redirect' && (n.op === RedirOperator.Hdoc || n.op === RedirOperator.DashHdoc)) {
            end = Math.max(end, bytes.indexOf(10, n.closePos.offset));
          }
        });
        return { start: stmt.start, end };
      });
      if (spans.some((s, i) => i && s.start < spans[i - 1].end)) throw Error('overlapping shell statements');
    } catch {
      // Bash remains the authority for syntax outside the parser's dialect.
      background = undefined;
      spans = [{ start: 0, end: bytes.length - 1 }];
    }
    // A same-line semicolon list reports its final status (e.g. false; pwd).
    spans = spans.reduce<typeof spans>((out, span) => {
      const prev = out.at(-1);
      if (prev && bytes[prev.end - 1] === 59 && !bytes.subarray(prev.end, span.start).includes(10)) prev.end = span.end;
      else out.push(span);
      return out;
    }, []);
    const commands = spans.map(({ start, end }) => bytes.toString('utf8', start, end));
    // Reserve a log for a possible Bash diagnostic even if there are no statements.
    const ids = Array.from({ length: commands.length || 1 }, () => saved.nextId());
    const pins = spans.map(({ end }) => /^[ \t]+#!read[ \t]*$/.test(bytes.toString("utf8", end, bytes.indexOf(10, end))));
    // Keep the shell in the foreground of its supervisor, not of the tool call.
    if (background !== undefined) bytes[background] = 32;
    const mark = `_bh_${marker.replaceAll('-', '')}`;
    let instrumented = `exec 2>&1\n${mark}() { builtin printf '%s\\0' "$1:$PWD" >&"$_BH_CONTROL"; local _bh_reply; builtin read -r -N1 -u "$_BH_ACK" _bh_reply || exit 1; return "$1"; }\n`;
    let pos = 0;
    for (const [i, { start }] of spans.entries()) {
      instrumented += bytes.toString('utf8', pos, start) + `${mark} "$?" ${i}; `;
      pos = start;
    }
    await writeFile(script, instrumented + bytes.toString('utf8', pos));
    const tools = fileURLToPath(new URL('./bin', import.meta.url));
    const supervisor = fileURLToPath(new URL('./capture.py', import.meta.url));
    function piecesFor(records: Boundary[], code?: number, ended?: number, reason?: string): Piece[] {
      return records.map(({ cwd, start, log, size, lines }, i) => {
        const next = records[i + 1];
        return { cwd, source: commands[i], pin: pins[i], exit: next?.previousStatus ?? code ?? 0,
          deadline: !next && code === undefined ? (start + seconds) * 1000 : undefined,
          elapsed: Math.max(0, (next?.start ?? ended ?? start) - start).toFixed(2),
          timeout: !next && reason === 'timeout' ? seconds : undefined,
          limited: !next && reason === 'output-limit', size, lines, log };
      });
    }
    // Only closed logs are ready to display. The last boundary is the running command.
    let timer: ReturnType<typeof setTimeout> | undefined;
    let stopped = false, consumed = 0;
    const controller = new AbortController();
    const cancel = () => controller.abort();
    const started = Promise.withResolvers<Piece[]>();
    let pid: number | undefined;
    async function poll() {
      const data = await readFile(script + '.progress', 'utf8').catch(() => '');
      if (stopped) return;
      const end = data.lastIndexOf('\n');
      if (end > consumed) {
        consumed = end;
        const records: Boundary[] = [];
        for (const line of data.slice(0, end).split('\n')) {
          const [record, previous] = JSON.parse(line);
          const last = records.at(-1);
          if (last) [last.size, last.lines] = previous;
          records.push(record);
        }
        const pieces = piecesFor(records);
        if (records.length < commands.length) pieces.push(commands.slice(records.length).join('\n') + '\n');
        if (background !== undefined && records.length === commands.length) {
          detached = true;
          pid = records.at(-1)!.pid;
          started.resolve(pieces);
          return;
        }
        progress?.(pieces);
      }
      timer = setTimeout(poll, 80);
    }
    const watch = progress || background !== undefined;
    if (watch) timer = setTimeout(poll, 80);
    if (signal?.aborted) cancel();
    signal?.addEventListener('abort', cancel);
    const done = finish();
    try {
      if (background === undefined) return await done;
      const result = await Promise.race([started.promise, done]);
      const last = result[commands.length - 1];
      if (last && typeof last !== 'string') {
        const job: Job = {
          command: last, start: last.deadline ? last.deadline - seconds * 1000 : Date.now(), notify: detached,
          done: done.then(pieces => {
            const result = pieces[commands.length - 1];
            if (typeof result !== 'string') job.result = result;
            return pieces.slice(commands.length - 1);
          }),
        };
        if (detached) {
          saved.record(result.slice(0, -1));
          job.pid = pid;
          job.cancel = cancel;
          job.done.finally(() => {
            delete job.cancel;
            return cleanup();
          }).catch(() => {});
        }
        jobs!.set(last.log, job);
      }
      return result;
    } finally {
      signal?.removeEventListener('abort', cancel);
    }

    async function finish(): Promise<Piece[]> {
      const { stdout, stderr, code, truncated } = await exec('env', [
        `SCRATCH=${join(saved.dir, 'scratch')}`,
        `BH_READ_DIR=${join(saved.dir, 'reads')}`,
        `OUTPUT=${join(saved.dir, 'output')}`, `PATH=${saved.dir}:${tools}:${process.env.PATH}`,
        'python3', supervisor, script, String(seconds), ...ids, ...(watch ? ['--progress'] : [])
      ], { cwd, signal: controller.signal }).finally(() => {
        stopped = true;
        clearTimeout(timer);
      });
      const meta = await readFile(script + '.json', 'utf8').catch(e => {
        if (e.code !== 'ENOENT') throw e;
        return '{"records":[]}';
      });
      const { records, ended, reason } = JSON.parse(meta) as {
        records: Boundary[]; ended: number; reason?: string
      };
      const pieces = piecesFor(records, code, ended, reason);
      saved.record(detached ? pieces.slice(-1) : pieces);
      const count = records.length;
      if (count && count < commands.length) {
        for (const source of commands.slice(count)) pieces.push(`$ ${source}\n[---] aborted.\n`);
      }
      return [...pieces, stdout + stderr + (truncated ? '\n[harness: process output limit reached]' : '')];
    }
  } finally {
    if (!detached) await cleanup();
  }
  function cleanup() {
    return rm(dir, { recursive: true, force: true });
  }
}
