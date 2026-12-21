import { formatLine } from "./helper.js";

// eval("commented-out-call");
// fetch("https://example.invalid/ignored-comment");

export type LineReader = {
  fetch: (key: string) => string;
};

export function normalizeLines(reader: LineReader, text: string): string[] {
  const regex = /(\S+)/;
  const match = regex.exec(text);
  const nc = match ? 1 : 0;
  const raw = reader.fetch("header");
  return [formatLine(raw, nc)];
}
