import { findPathRefs } from './path-refs';
import { IMAGE_FILE, relativePath } from './paths';
import type { WorkEntry } from './timeline';

const MAX_WORK_IMAGES = 16;
const ATTACHMENT_PATH_RE = /\/attachments\/[0-9a-f-]{36}\/[0-9a-f-]{36}\.(?:png|jpe?g|gif|webp)$/i;
const REMOTE_SCHEME_RE = /^(?:https?:|data:|blob:|\/\/)/i;

function normalizeCandidatePath(raw: string): string | null {
  let path = raw.trim().replace(/^["'`(<]+|["'`)>,.;:!?]+$/g, '');
  if (!path || REMOTE_SCHEME_RE.test(path)) return null;
  if (/^file:\/\//i.test(path)) {
    try {
      path = decodeURIComponent(path.slice('file://'.length));
    } catch {
      path = path.slice('file://'.length);
    }
  }
  path = path.replace(/[?#].*$/, '').trim();
  if (!path || !IMAGE_FILE.test(path)) return null;
  if (ATTACHMENT_PATH_RE.test(path)) return null;
  return path;
}

function collectFromString(text: string, push: (raw: string) => void): void {
  if (!text) return;
  const direct = normalizeCandidatePath(text);
  if (direct && !/\s/.test(direct)) {
    push(direct);
  }
  const refs = findPathRefs(text, 24);
  for (const ref of refs) {
    if (IMAGE_FILE.test(ref.path)) push(ref.path);
  }
}

function collectFromUnknown(value: unknown, push: (raw: string) => void, depth = 0): void {
  if (depth > 4 || value === null || value === undefined) return;
  if (typeof value === 'string') {
    if (value.length <= 8000) collectFromString(value, push);
    return;
  }
  if (Array.isArray(value)) {
    for (const item of value.slice(0, 40)) collectFromUnknown(item, push, depth + 1);
    return;
  }
  if (typeof value === 'object') {
    for (const val of Object.values(value as Record<string, unknown>).slice(0, 40)) {
      collectFromUnknown(val, push, depth + 1);
    }
  }
}

/**
 * Extracts deduplicated local image paths read or produced during a turn's work steps (`Fold.images`),
 * so `WorkGroup` can render a compact thumbnail strip directly beneath the fold toggle without
 * expanding every tool call or jumping into a child thread.
 */
export function extractWorkImagePaths(
  entries: readonly WorkEntry[],
  opts: {
    roots?: readonly string[];
    extraFiles?: ReadonlyArray<{ path: string }>;
    precomputed?: readonly string[];
    limit?: number;
  } = {},
): string[] {
  const limit = opts.limit ?? MAX_WORK_IMAGES;
  const roots = opts.roots ? [...opts.roots] : [];
  const out: string[] = [];
  const seenCanonical = new Set<string>();

  const push = (raw: string) => {
    if (out.length >= limit) return;
    const clean = normalizeCandidatePath(raw);
    if (!clean) return;
    const canonical = relativePath(clean, roots).replace(/^\.\//, '');
    if (seenCanonical.has(canonical)) return;
    seenCanonical.add(canonical);
    out.push(clean);
  };

  if (opts.precomputed) {
    for (const p of opts.precomputed) push(p);
  }
  if (opts.extraFiles) {
    for (const file of opts.extraFiles) {
      if (file?.path) push(file.path);
    }
  }

  for (const entry of entries) {
    if (out.length >= limit) break;
    if (entry.kind === 'note') {
      collectFromString(entry.text, push);
      continue;
    }
    if (entry.kind !== 'step') continue;
    const { step } = entry;
    if (step.files) {
      for (const f of step.files) push(f.path);
    }
    if (step.diffs) {
      for (const d of step.diffs) push(d.path);
    }
    if (step.title) collectFromString(step.title, push);
    if (step.input !== undefined) collectFromUnknown(step.input, push);
    if (step.output) collectFromString(step.output, push);
  }

  return out;
}
