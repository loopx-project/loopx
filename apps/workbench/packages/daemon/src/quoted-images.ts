import { readFileSync } from 'node:fs';
import { MAX_IMAGE_BYTES, MAX_IMAGES, type ImageInput } from './attachments.js';

export type QuotedImageRef =
  | { kind: 'attachment'; id: string; raw: string }
  | { kind: 'file'; path: string; raw: string }
  | { kind: 'url'; url: string; raw: string };

const NOTE_HEAD = /^\[注释 \d+\]$/;
const NOTE_FILE = '文件：';
const NOTE_IMAGE = '图片：';
const NOTE_COMMENT = '评论：';
const NOTE_SOURCE = /^来源：(交接前的会话|另一个会话)，原文和上下文用 (?:loopx-context|loochat|calli) history \S+ --turn \S+ 读$/;
const ATTACHMENT_REF = /^attachment:([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$/i;
const BITMAP_TYPES = new Set(['image/png', 'image/jpeg', 'image/gif', 'image/webp']);

function parseRef(raw: string): QuotedImageRef | null {
  const value = raw.trim();
  if (!value) return null;
  const att = ATTACHMENT_REF.exec(value);
  if (att) return { kind: 'attachment', id: att[1], raw: value };
  if (/^https?:\/\//i.test(value)) return { kind: 'url', url: value, raw: value };
  return { kind: 'file', path: value, raw: value };
}

/**
 * Extracts deduplicated image references from leading `[注释 N]` blocks in a user message.
 * Only structured note headers are scanned so plain prose mentioning `图片：` is ignored.
 */
export function extractQuotedImages(text: string): QuotedImageRef[] {
  const lines = text.split('\n');
  const refs: QuotedImageRef[] = [];
  const seen = new Set<string>();
  let i = 0;
  while (i < lines.length) {
    while (i < lines.length && !lines[i].trim()) i += 1;
    if (i >= lines.length || !NOTE_HEAD.test(lines[i].trim())) break;
    i += 1;
    if (i < lines.length && lines[i].startsWith(NOTE_FILE)) i += 1;
    if (i < lines.length && lines[i].startsWith(NOTE_IMAGE)) {
      const parsed = parseRef(lines[i++].slice(NOTE_IMAGE.length));
      if (parsed && !seen.has(parsed.raw)) {
        seen.add(parsed.raw);
        refs.push(parsed);
      }
    }
    if (i < lines.length && NOTE_SOURCE.test(lines[i])) i += 1;
    while (i < lines.length && lines[i].startsWith('>')) i += 1;
    if (i < lines.length && lines[i].startsWith(NOTE_COMMENT)) i += 1;
  }
  return refs;
}

export interface ResolveQuotedImagesOptions {
  /** Whether the target agent/model accepts visual image inputs. */
  canSee: boolean;
  /** Number of explicit user-attached images already occupying the turn's image budget. */
  existingCount: number;
  /** Loads a thread-scoped attachment by UUID. */
  readAttachment: (id: string) => ImageInput | null;
  /** Validates and locates a thread-readable image file on disk. */
  readFileImage: (path: string) => { path: string; mimeType: string; size: number } | null;
}

/**
 * Resolves quoted images in leading `[注释 N]` blocks:
 * - Rewrites `图片：attachment:<uuid>` to the attachment's real disk path in the prompt text so
 *   agents see a readable path (while the visible `displayText` keeps `attachment:<uuid>`).
 * - Loads up to the remaining `MAX_IMAGES` bitmap slots when `canSee` is true, without duplicating
 *   stored turn attachments. Non-vision models, SVGs, missing files and web URLs degrade cleanly.
 */
export function resolveQuotedImages(
  text: string,
  opts: ResolveQuotedImagesOptions,
): { text: string; images: ImageInput[] } {
  const refs = extractQuotedImages(text);
  if (refs.length === 0) return { text, images: [] };

  const budget = opts.canSee ? Math.max(0, MAX_IMAGES - opts.existingCount) : 0;
  const images: ImageInput[] = [];
  const rewrites = new Map<string, string>();

  for (const ref of refs) {
    if (ref.kind === 'attachment') {
      const found = opts.readAttachment(ref.id);
      if (!found) continue;
      if (found.path) rewrites.set(ref.raw, found.path);
      if (images.length < budget) images.push(found);
      continue;
    }
    if (ref.kind === 'file') {
      if (images.length >= budget) continue;
      const info = opts.readFileImage(ref.path);
      if (!info || !BITMAP_TYPES.has(info.mimeType) || info.size > MAX_IMAGE_BYTES) continue;
      try {
        const bytes = readFileSync(info.path);
        if (bytes.length > 0 && bytes.length <= MAX_IMAGE_BYTES) {
          images.push({ data: bytes.toString('base64'), mimeType: info.mimeType, path: info.path });
        }
      } catch {
        // File vanished between stat and read: keep the path note without failing the turn.
      }
    }
  }

  if (rewrites.size === 0) return { text, images };

  // Rewrite only inside the leading `[注释 N]` blocks so body text is never altered.
  const lines = text.split('\n');
  let i = 0;
  while (i < lines.length) {
    while (i < lines.length && !lines[i].trim()) i += 1;
    if (i >= lines.length || !NOTE_HEAD.test(lines[i].trim())) break;
    i += 1;
    if (i < lines.length && lines[i].startsWith(NOTE_FILE)) i += 1;
    if (i < lines.length && lines[i].startsWith(NOTE_IMAGE)) {
      const raw = lines[i].slice(NOTE_IMAGE.length).trim();
      const target = rewrites.get(raw);
      if (target) lines[i] = `${NOTE_IMAGE}${target}`;
      i += 1;
    }
    if (i < lines.length && NOTE_SOURCE.test(lines[i])) i += 1;
    while (i < lines.length && lines[i].startsWith('>')) i += 1;
    if (i < lines.length && lines[i].startsWith(NOTE_COMMENT)) i += 1;
  }
  return { text: lines.join('\n'), images };
}
