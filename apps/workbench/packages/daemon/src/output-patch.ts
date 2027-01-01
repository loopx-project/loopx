import type { HistoryEvent } from './history.js';

/**
 * The next text of a growing output, told as what to keep of the last one: its first `head`
 * characters, then `middle`, then everything from `tail` on, then `end`. Appending is all `end`.
 * An output over the storage cap keeps its start and slides its end, which needs the other two.
 * The web page puts it back together (src/history.ts, wholeOutput).
 */
export interface OutputPatch { head: number; middle: string; tail: number; end: string }

/** How much of the last text's end is looked for in the next one. */
const PROBE = 64;

export function outputPatch(last: string, next: string): OutputPatch {
  if (next.startsWith(last)) return { head: last.length, middle: '', tail: last.length, end: next.slice(last.length) };
  let head = 0;
  while (head < next.length && last.charCodeAt(head) === next.charCodeAt(head)) head++;
  const probe = last.slice(-PROBE);
  let at = probe ? next.lastIndexOf(probe) : -1;
  if (at < head) return { head, middle: next.slice(head), tail: last.length, end: '' };
  const end = next.slice(at + probe.length);
  let tail = last.length - probe.length;
  while (at > head && tail > 0 && last.charCodeAt(tail - 1) === next.charCodeAt(at - 1)) { at--; tail--; }
  return { head, middle: next.slice(head, at), tail, end };
}

/**
 * Every update of a running command carries its whole output so far. On one connection, where the
 * page still holds the text it was last sent, only what changed goes out.
 */
export function outputPatches(): (ev: HistoryEvent) => HistoryEvent {
  const sent = new Map<string, string>();
  return ev => {
    if (ev.type !== 'tool.update' && ev.type !== 'tool.end') return ev;
    const key = `${ev.turnId}:${String(ev.data.id)}`;
    const last = sent.get(key);
    const { output, ...data } = ev.data;
    if (ev.type === 'tool.end') sent.delete(key);
    else if (typeof output === 'string') sent.set(key, output);
    if (typeof output !== 'string' || !last) return ev;
    const patch = outputPatch(last, output);
    return patch.middle.length + patch.end.length < output.length ? { ...ev, data: { ...data, outputPatch: patch } } : ev;
  };
}
