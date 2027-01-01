// Paths a message names, as Persona finds them: what looks like a file on the machine, so the page can ask
// which are there (path-presence.ts) and link only those.
//
// - `file: /x/y`, `file:/x/y` or `file:///x/y` with the label, ~/x/y, /x/y (two parts at least: /tmp alone is a
//   word), or relative with a folder and an extension (src/a.ts; a letter-led extension, so deepseek/v4.1 is not a
//   file). A line may follow: path:12, path:12:5, path:12-20, path#L12.
// - Its names may be in any script (Chinese, Japanese, accented). Outside backticks it ends at a space, at punctuation
//   other than _ . @ + - (full-width commas, full stops and brackets too), and before a Chinese word right after an
//   extension (/tmp/a.md followed by one); a relative one starts with an ASCII folder, so the words before it stay out.
// - Not inside a URL or a longer word; a sentence's full stop after it is not part of it.

export type PathRef = {
  /** Where it is in the text: [start, end) covers the `file:` label if there was one, the path and its line. */
  start: number;
  end: number;
  /** The path as written, without the label and without the line: what the daemon is asked about and opens. */
  path: string;
  /** The words shown for it: the path and its line, as written. */
  text: string;
  line?: number;
  /** Set for a web address a plain text carries, which needs no daemon to be followed. */
  url?: string;
};

// A name: ASCII, or a letter or digit of any script not right after an extension. The second branch never takes an ASCII
// letter or digit, so each character has one way to match: overlapping branches backtrack exponentially on a long
// extensionless part such as a 32-character hash.
const SEG = "(?:[A-Za-z0-9_.@+%\\-]|(?<!\\.[A-Za-z][A-Za-z0-9]{0,7})(?![A-Za-z0-9])[\\p{L}\\p{M}\\p{N}])+";
const LINE = String.raw`(?::(\d{1,7})(?::(\d{1,5}))?(?:[-–]\d{1,7})?|#L(\d{1,7})(?:-L?\d{1,7})?)?`;
// `file://` is the URL form, its slashes gone with the label; `file:` alone (with or without a space) leaves the path whole.
const PATH = String.raw`((?:file://[ \t\n]*|file:[ \t\n]*)?)(~(?:/${SEG})+/?|/${SEG}(?:/${SEG})+/?|[A-Za-z0-9_.@\-]+(?:/${SEG})+\.[A-Za-z][A-Za-z0-9]{0,7})${LINE}`;
// A label is not a word: the look-behind is asked of what stands before it, and the path right after `file:` alone.
const TEXT = new RegExp(String.raw`(?<![A-Za-z0-9_/:.\-~])${PATH}(?![A-Za-z0-9_/\-])`, 'gu');
const INLINE_FILE = new RegExp(String.raw`^([A-Za-z0-9_@\-][A-Za-z0-9_.@\-]*\.[A-Za-z][A-Za-z0-9]{0,7})${LINE}$`);

/** Matches a standalone filename inside inline code (e.g. `styles.css`, `sidebar.spec.mjs:12`). */
export function findInlineFileRef(value: string): PathRef | undefined {
  const m = INLINE_FILE.exec(value);
  if (!m) return undefined;
  const path = m[1]!;
  if (!path || path.includes('..')) return undefined;
  const num = (s?: string) => (s ? Number(s) : undefined);
  const line = num(m[2] ?? m[4]);
  return { start: 0, end: value.length, path, text: value, line: line || undefined };
}

/** The paths in a text, in order, at most `limit`. */
export function findPathRefs(text: string, limit = 40): PathRef[] {
  const out: PathRef[] = [];
  for (const m of text.matchAll(TEXT)) {
    const label = m[1] ?? '';
    const ref = fromMatch(m, m.index! + label.length, label);
    if (ref) out.push(ref);
  }
  return out.slice(0, limit);
}

function fromMatch(m: RegExpMatchArray, at: number, label: string): PathRef | undefined {
  let path = m[2]!;
  const hasLine = m[0].length !== label.length + path.length;
  // A sentence's full stop (or an ellipsis) is not part of the path, unless the path is only dots.
  if (!hasLine) path = path.replace(/(?<=[^./])\.+$/, '');
  if (!path || path === '~' || path === '/' || /^~?\/+$/.test(path)) return undefined;
  const end = at + (hasLine ? m[0].length - label.length : path.length);
  // An address, so a space in a name was written as %20.
  if (label.startsWith('file://')) {
    try { path = decodeURIComponent(path); } catch { /* not encoded after all */ }
  }
  const num = (s?: string) => (s ? Number(s) : undefined);
  const line = num(m[3] ?? m[5]);
  return { start: at - label.length, end, path, text: m[0].slice(label.length, label.length + (end - at)), line: line || undefined };
}

/** Each path once, in order, for asking the daemon. */
export function uniquePaths(refs: PathRef[], limit = 24): string[] {
  const out: string[] = [];
  for (const r of refs) if (r.path && !out.includes(r.path) && out.length < limit) out.push(r.path);
  return out;
}

/** Text cut at the refs that `linkable` says yes to: strings between, refs at odd places. */
export function splitAtRefs<T extends { start: number; end: number }>(text: string, refs: T[], linkable: (ref: T) => boolean): (string | T)[] {
  const out: (string | T)[] = [];
  let at = 0;
  for (const r of refs) {
    if (r.start < at || !linkable(r)) continue;
    out.push(text.slice(at, r.start), r);
    at = r.end;
  }
  out.push(text.slice(at));
  return out;
}

/** A web address in plain text, as a person writes it: up to the first space or closing mark. */
const WEB_ADDRESS = /https?:\/\/[^\s<>()\[\]{}'"`，。；！？、）】》]+/gi;
const addressRefs = (text: string): PathRef[] =>
  [...text.matchAll(WEB_ADDRESS)].map(match => {
    // A sentence's stop after it is not part of the address.
    let end = match.index! + match[0].length;
    while (end > match.index! && /[.,;:!?]/.test(text[end - 1]!)) end--;
    return { start: match.index!, end, path: '', text: text.slice(match.index!, end) + (match[0].endsWith(')') ? ')' : ''), url: text.slice(match.index!, end) };
  });

export function findMessageRefs(text: string): PathRef[] {
  return [...addressRefs(text), ...findPathRefs(text)].sort((a, b) => a.start - b.start || b.end - a.end);
}
