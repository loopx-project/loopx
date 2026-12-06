import { createHmac, timingSafeEqual } from 'node:crypto';
import { readFileSync, statSync } from 'node:fs';
import { HttpError } from './errors.js';

/**
 * Serving a thread's files for an <iframe> to render: pages an agent wrote, with the CSS and
 * pictures they reference next to them. Two properties shape this file:
 *
 * - The iframe gets its own port, so a real origin of its own. A sandboxed frame without
 *   same-origin is opaque, and the browser then refuses its subresource loads outright
 *   (opaque-response blocking) — a page could never load its own stylesheet. On a separate
 *   origin the page loads its siblings as same-origin, while staying cross-origin to the app
 *   itself: its scripts reach neither the app's storage nor its API.
 *
 * - Entry is a cookie, not a signature in the URL: relative references the page makes carry no
 *   query string, so a per-path signature could never reach them. A cookie rides along on its
 *   own, and `Path` scopes it to this thread's files alone — nothing else on either port will
 *   ever be sent it.
 */

/** How long a preview grant works. Reading a page someone's agent just wrote is a short visit. */
export const PREVIEW_TTL_S = 30 * 60;

/** How big a served file may be. Previews are pages and their assets, not videos. */
export const MAX_BYTES = 8 * 1024 * 1024;

export const REPORT_PREVIEW_CSP =
  "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; font-src data:; base-uri 'none'; form-action 'none'";

const SAFE_REPORT_SEGMENT_RE = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}$/;

/** Validate a single path segment ID (`goal_id` or `todo_id`) for report preview routes. */
export function isValidReportSegmentId(value: string | null | undefined): value is string {
  return typeof value === 'string' && SAFE_REPORT_SEGMENT_RE.test(value) && !value.includes('..');
}

/** Distinct HMAC scope for isolated-origin Goal report previews (separate from thread file previews). */
export function reportPreviewScope(goalId: string, todoId: string): string {
  return `report:${encodeURIComponent(goalId)}/${encodeURIComponent(todoId)}`;
}

/** Extract and size-check the verified HTML artifact from a Core `/api/chat/report-reviews/:todoId` payload. */
export function extractReportHtmlArtifact(payload: unknown): Buffer {
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
    throw new HttpError(502, 'report review payload is invalid');
  }
  const record = payload as { ok?: unknown; artifacts?: unknown };
  if (record.ok !== true || !Array.isArray(record.artifacts)) {
    throw new HttpError(502, 'report review payload is incomplete');
  }
  const artifact = record.artifacts.find((item) => {
    if (!item || typeof item !== 'object' || Array.isArray(item)) return false;
    const candidate = item as { renderer_kind?: unknown; renderer_id?: unknown; content?: unknown };
    return (
      (candidate.renderer_kind === 'html' || candidate.renderer_id === 'html_artifact_v0') &&
      typeof candidate.content === 'string' &&
      candidate.content.length > 0
    );
  }) as { content: string } | undefined;
  if (!artifact) throw new HttpError(404, 'no HTML artifact exists for this report review');
  const body = Buffer.from(artifact.content, 'utf8');
  if (body.length > MAX_BYTES) throw new HttpError(413, 'report HTML exceeds preview size limit');
  return body;
}

export const PREVIEW_COOKIE = 'loopx-preview';
/** Cookie names from before the rename to LoopX Workbench; grants set then still work until they expire. */
export const LEGACY_PREVIEW_COOKIES = ['loochat-preview', 'rah-preview'] as const;
export const LEGACY_PREVIEW_COOKIE = 'loochat-preview';

/** The cookie value: a grant for one thread's files, valid until it expires. */
export function makeGrant(secret: string, threadId: string, now = Date.now()): { value: string; maxAge: number } {
  const exp = Math.floor((now + PREVIEW_TTL_S * 1000) / 1000);
  return { value: `${exp}.${grantSignature(secret, threadId, exp)}`, maxAge: PREVIEW_TTL_S };
}

/** Whether this cookie value still opens the thread's files. */
export function checkGrant(secret: string, threadId: string, value: string | undefined, now = Date.now()): void {
  if (!value) throw new HttpError(403, 'this preview has expired; open it again from the thread');
  const dot = value.indexOf('.');
  if (dot <= 0) throw new HttpError(403, 'this preview has expired; open it again from the thread');
  const exp = value.slice(0, dot);
  const sig = value.slice(dot + 1);
  if (!/^\d+$/.test(exp) || Number(exp) * 1000 < now) throw new HttpError(403, 'this preview has expired; open it again from the thread');
  const want = grantSignature(secret, threadId, Number(exp));
  const a = Buffer.from(want, 'utf8');
  const b = Buffer.from(sig, 'utf8');
  if (a.length !== b.length || !timingSafeEqual(a, b)) throw new HttpError(403, 'this preview has expired; open it again from the thread');
}

/** Reads one cookie out of a Cookie header, the way node serves it. */
export function cookieValue(header: string | undefined, name: string): string | undefined {
  if (!header) return undefined;
  for (const part of header.split(';')) {
    const eq = part.indexOf('=');
    if (eq < 0) continue;
    if (part.slice(0, eq).trim() === name) return part.slice(eq + 1).trim();
  }
  return undefined;
}

/** Content types a preview may carry; anything else is not something an iframe should run. */
const CONTENT_TYPES: Record<string, string> = {
  '.html': 'text/html; charset=utf-8',
  '.htm': 'text/html; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.gif': 'image/gif',
  '.webp': 'image/webp',
  '.avif': 'image/avif',
  '.ico': 'image/x-icon',
  '.txt': 'text/plain; charset=utf-8',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
};

/** A served file: its bytes and the content type to send them as. */
export function readPreviewFile(real: string): { body: Buffer; contentType: string } {
  let size = 0;
  try {
    size = statSync(real).size;
  } catch {
    throw new HttpError(404, 'no such file in this thread');
  }
  if (size > MAX_BYTES) throw new HttpError(413, 'this file is too large to preview');
  const dot = real.lastIndexOf('.');
  const contentType = CONTENT_TYPES[dot < 0 ? '' : real.slice(dot).toLowerCase()] ?? 'application/octet-stream';
  return { body: readFileSync(real), contentType };
}

function grantSignature(secret: string, threadId: string, exp: number): string {
  return createHmac('sha256', secret).update(`${threadId}\n${exp}`).digest('hex');
}
