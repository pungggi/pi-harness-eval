import { Text, stripTerminalSequences } from '@earendil-works/pi-tui';

// UTF-16 offsets into the original, uncolored tool result.
export type Row = [prompt: number, cwdEnd: number, output: number, status: number, end: number, deadline?: number, started?: number];

const clean = (s: string) => stripTerminalSequences(s).replace(/[\x00-\x08\x0b-\x1f\x7f-\x9f]/g, '');
function fg(rgb: string, s: string) {
  if (!s) return '';
  const newline = s.endsWith('\n');
  return `\x1b[38;2;${rgb}m${newline ? s.slice(0, -1) : s}\x1b[39m` + (newline ? '\n' : '');
}
const muted = '142;163;153';
const green = '112;220;147';
const white = '240;248;242';

export const renderInput = (s: string) => fg(white, clean(s));
export function panel(text: string, pad: number, pending: boolean) {
  const bg = pending ? '25;43;35' : '21;34;29';
  return new Text(text, pad, 0, line => `\x1b[48;2;${bg}m${line}\x1b[49m`);
}

export function renderTranscript(text: string, rows: Row[], expanded: boolean) {
  function preview(s: string) {
    const body = clean(s);
    const lines = body.split('\n', 14);
    const clipped = !expanded && lines.length > 13;
    return fg('208;224;214', clipped ? lines.slice(0, 12).join('\n') + '\n…\n' : body);
  }
  let pos = text.match(/^#!\S+ llm\n\n/)?.[0].length ?? 0;
  let result = '';
  const now = Date.now();
  const spinner = '⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏';
  for (const [prompt, cwdEnd, output, status, end, deadline, started] of rows) {
    const cwd = text.indexOf(' ', prompt);
    result += preview(text.slice(pos, prompt));
    result += fg(muted, clean(text.slice(prompt, cwd))) + fg(green, clean(text.slice(cwd, cwdEnd)));
    const command = clean(text.slice(cwdEnd, output));
    result += command.startsWith(' $ ') ? fg(green, ' $ ') + fg(white, command.slice(3)) : command;
    if (started !== undefined || deadline !== undefined) {
      const time = started !== undefined ? `経過 ${Math.floor((now - started) / 1000)}秒`
        : `残り ${Math.max(0, Math.ceil((deadline! - now) / 1000))}秒`;
      const frame = spinner[Math.floor(now / 100) % spinner.length];
      result += fg(green, `  ${frame} ${time}\n`);
    }
    result += preview(text.slice(output, status));
    const footer = clean(text.slice(status, end));
    if (footer) result += fg(footer.includes('] exit=0 ') || footer.includes('] pid=') ? muted : '255;123;123', footer);
    pos = end;
  }
  return (result + preview(text.slice(pos))).trimEnd();
}
