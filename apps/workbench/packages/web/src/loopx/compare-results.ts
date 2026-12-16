import { diffLines, numberLines } from '../diff';
import { redactRawPathsInText } from './scope-paths';

export interface Difference {
  field: string;
  left?: string;
  right?: string;
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

// Only use IDs when every entry in each list has a distinct scalar identity.
// Repeated IDs (for example the same check at several widths) stay positional.
function byId(items: unknown[]) {
  const indexed = new Map<string, unknown>();
  for (const item of items) {
    if (!record(item) || !(typeof item.id === 'string' || typeof item.id === 'number')) return;
    const key = JSON.stringify(item.id);
    if (indexed.has(key)) return;
    indexed.set(key, item);
  }
  return indexed;
}

function structured(text: string) {
  const value = JSON.parse(text);
  // Preserve duplicate keys and precision-sensitive numbers via the text view.
  const compact = text.replace(/"(?:[^"\\]|\\.)*"|\s+/g, token => token[0] === '"' ? token : '');
  if (JSON.stringify(value) === compact) return value;
}

function fields(a: unknown, b: unknown, path: string, out: Difference[], depth = 0) {
  if (a === b) return;
  if (depth < 24 && record(a) && record(b)) {
    for (const key of new Set([...Object.keys(a), ...Object.keys(b)])) {
      const next = /^[a-zA-Z_]\w*$/.test(key) ? (path ? '.' : '') + key : '[' + JSON.stringify(key) + ']';
      fields(Object.hasOwn(a, key) ? a[key] : undefined, Object.hasOwn(b, key) ? b[key] : undefined,
        path + next, out, depth + 1);
    }
  } else if (depth < 24 && Array.isArray(a) && Array.isArray(b)) {
    const left = byId(a), right = byId(b);
    if (left && right) {
      for (const key of new Set([...left.keys(), ...right.keys()])) {
        fields(left.get(key), right.get(key), path + '[id=' + key + ']', out, depth + 1);
      }
    } else {
      for (let i = 0; i < Math.max(a.length,b.length); i++) fields(a[i], b[i], path + '[' + i + ']', out, depth + 1);
    }
  } else {
    const left = JSON.stringify(a), right = JSON.stringify(b);
    if (left !== right) out.push({field: path || '$', left, right});
  }
}

export function compareResults(left: string, right: string) {
  const rows: Difference[] = [];
  try {
    const a = structured(left), b = structured(right);
    if (a !== undefined && b !== undefined) {
      fields(a, b, '', rows);
      return {structured: true, rows};
    }
  } catch {
    // A plain text report or excessively nested document uses the existing line diff.
    rows.length = 0;
  }
  // Keep the final newline significant despite diffLines' file display convention.
  const lines = numberLines(diffLines(left + '\n', right + '\n'));
  for (const line of lines) {
    if (line.type === 'del') rows.push({field: 'A · L' + line.oldNo, left: line.text});
    if (line.type === 'add') rows.push({field: 'B · L' + line.newNo, right: line.text});
  }
  return {structured: false, rows};
}

export function displayValue(text: string) {
  return redactRawPathsInText(text).replace(/@/g, '＠').replace(/[\r\n\u2028\u2029]+/g, ' ');
}

// Only subtract exact integer JSON values. Treat text and units as opaque.
export function integerDelta({left, right}: Difference) {
  const a = Number(left), b = Number(right);
  if (![a, b, b - a].every(Number.isSafeInteger) || !left || !right || a === b) return null;
  return b > a ? '+' + (b - a) : '−' + (a - b);
}
