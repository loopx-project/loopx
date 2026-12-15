import { createHash, randomBytes, timingSafeEqual } from 'node:crypto';
import { mkdir, rename, writeFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';

export type LinkTokenScope = 'read' | 'operator';

export const LINK_TOKEN_SCOPES: readonly LinkTokenScope[] = ['read', 'operator'] as const;

export function isLinkTokenScope(value: unknown): value is LinkTokenScope {
  return value === 'read' || value === 'operator';
}

/**
 * Authorization boundary for temporary link tokens (`wl_…`).
 *
 * All link tokens — regardless of scope — are barred from link management, host administration and
 * remote execution/proxying, interactive terminals, and desktop VNC control. Default `read` link
 * tokens are additionally restricted to safe read-only routes (GET/HEAD plus the read-only batch
 * path-presence query used to render thread links).
 */
export function linkTokenDenial(scope: LinkTokenScope, method: string, path: string): string | null {
  if (path === '/api/auth/link-tokens' || path.startsWith('/api/auth/link-tokens/')) {
    return 'link tokens cannot manage links';
  }
  if (/^\/api\/hosts\/[^/]+\/exec(?:\/|$)/.test(path)) {
    return 'link tokens cannot execute host commands';
  }
  if (/^\/api\/hosts\/[^/]+\/proxy(?:\/|$)/.test(path)) {
    return 'link tokens cannot proxy to other hosts';
  }
  if ((path === '/api/hosts' || path.startsWith('/api/hosts/')) && method !== 'GET' && method !== 'HEAD') {
    return 'link tokens cannot administer hosts';
  }
  if (
    path === '/api/terminals'
    || path.startsWith('/api/terminals/')
    || /^\/api\/agents\/[^/]+\/login-terminal(?:\/|$)/.test(path)
  ) {
    return 'link tokens cannot access terminals';
  }
  if (path === '/api/desktop' || path.startsWith('/api/desktop/')) {
    return 'link tokens cannot access desktop control';
  }
  if (scope === 'read') {
    const isReadOnlyPost = method === 'POST' && /^\/api\/threads\/[^/]+\/paths$/.test(path);
    if (method !== 'GET' && method !== 'HEAD' && !isReadOnlyPost) {
      return 'read-only link token cannot perform write actions';
    }
  }
  return null;
}

/** One issued link token, as the settings page lists it. The token itself is kept only at issue
 * time — what is stored is its hash, so the file at rest cannot be used to log in. */
export interface LinkTokenRecord {
  id: string;
  scope: LinkTokenScope;
  createdAt: string;
  expiresAt: string;
  revokedAt: string | null;
  lastUsedAt: string | null;
}

interface StoredToken extends LinkTokenRecord {
  /** sha256 hex of the token string; compared the same constant-time way as the hub's own token. */
  hash: string;
}

export type LinkCheck =
  | { ok: true; id: string; scope: LinkTokenScope; expiresAt: string }
  | { ok: false; reason: 'expired' | 'revoked' }
  | null;

const DAY_MS = 24 * 60 * 60 * 1000;

function sameHex(a: string, b: string): boolean {
  const ba = Buffer.from(a, 'utf8');
  const bb = Buffer.from(b, 'utf8');
  return ba.length === bb.length && timingSafeEqual(ba, bb);
}

function hashToken(token: string): string {
  return createHash('sha256').update(token).digest('hex');
}

/**
 * The daemon's link tokens: temporary credentials for opening a link (`#/token=<token>`) that can read
 * and write this Workbench and nothing else. They expire (7 days by default), can be revoked one
 * by one, never reach the permanent token, and live in the data directory so a restart keeps them.
 *
 * The token strings look like `wl_…` so logs and error messages cannot confuse them with the hub's
 * own token.
 */
export class LinkTokens {
  private file: string;
  private now: () => Date;
  private entries: StoredToken[] = [];
  private writing: Promise<void> = Promise.resolve();

  constructor(dataDir: string, now: () => Date = () => new Date()) {
    this.file = join(dataDir, 'link-tokens.json');
    this.now = now;
  }

  /** Reads what was persisted. Missing or unreadable file starts empty, as a fresh install would. */
  async load(): Promise<void> {
    let raw = '';
    try {
      raw = (await import('node:fs')).readFileSync(this.file, 'utf8');
    } catch {
      this.entries = [];
      return;
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(raw);
    } catch {
      // A damaged file is not a reason to lock the person out; links can be reissued.
      this.entries = [];
      return;
    }
    const list = Array.isArray(parsed) ? parsed : [];
    const loaded: StoredToken[] = [];
    for (const rawEntry of list) {
      if (
        typeof rawEntry !== 'object'
        || rawEntry === null
        || typeof (rawEntry as StoredToken).id !== 'string'
        || typeof (rawEntry as StoredToken).hash !== 'string'
        || typeof (rawEntry as StoredToken).createdAt !== 'string'
        || typeof (rawEntry as StoredToken).expiresAt !== 'string'
      ) {
        continue;
      }
      const entry = rawEntry as Partial<StoredToken>;
      loaded.push({
        id: entry.id!,
        hash: entry.hash!,
        // Legacy records without a scope (or unknown scopes) fail closed to read-only.
        scope: isLinkTokenScope(entry.scope) ? entry.scope : 'read',
        createdAt: entry.createdAt!,
        expiresAt: entry.expiresAt!,
        revokedAt: typeof entry.revokedAt === 'string' ? entry.revokedAt : null,
        lastUsedAt: typeof entry.lastUsedAt === 'string' ? entry.lastUsedAt : null,
      });
    }
    this.entries = loaded;
  }

  /** Issues a new link token and returns it with its record. The token string exists only here. */
  async issue(ttlDays = 7, scope: LinkTokenScope = 'read'): Promise<{ token: string; record: LinkTokenRecord }> {
    if (!isLinkTokenScope(scope)) {
      throw new Error(`invalid link token scope: ${String(scope)}`);
    }
    const token = `wl_${randomBytes(24).toString('hex')}`;
    const at = this.now();
    const entry: StoredToken = {
      id: randomBytes(8).toString('hex'),
      hash: hashToken(token),
      scope,
      createdAt: at.toISOString(),
      expiresAt: new Date(at.getTime() + Math.max(1, Math.min(90, ttlDays)) * DAY_MS).toISOString(),
      revokedAt: null,
      lastUsedAt: null,
    };
    this.entries.push(entry);
    await this.enqueueSave();
    const { hash, ...record } = entry;
    void hash;
    return { token, record };
  }

  /** Is this bearer one of ours? `null` when it is not a link token at all (the hub's own check decides those). */
  check(token: string | undefined): LinkCheck {
    if (!token || !token.startsWith('wl_')) return null;
    const at = this.now().getTime();
    for (const entry of this.entries) {
      if (!sameHex(entry.hash, hashToken(token))) continue;
      if (entry.revokedAt) return { ok: false, reason: 'revoked' };
      if (Date.parse(entry.expiresAt) <= at) return { ok: false, reason: 'expired' };
      const used = new Date().toISOString();
      entry.lastUsedAt = used;
      // Best-effort persistence of the usage stamp; a lost stamp costs the settings page a date, nothing more.
      void this.enqueueSave().catch(() => {});
      return { ok: true, id: entry.id, scope: entry.scope, expiresAt: entry.expiresAt };
    }
    return null;
  }

  list(): LinkTokenRecord[] {
    return this.entries.map(({ hash, ...record }) => { void hash; return record; });
  }

  /** Takes one link out of service. Unknown ids are said so, not thrown: the caller shows the list anyway. */
  async revoke(id: string): Promise<boolean> {
    const entry = this.entries.find(e => e.id === id);
    if (!entry || entry.revokedAt) return false;
    entry.revokedAt = this.now().toISOString();
    await this.enqueueSave();
    return true;
  }

  /** Waits for any queued persistence write (such as a best-effort usage stamp) to settle. */
  flush(): Promise<void> {
    return this.writing;
  }

  /** Every write goes through one queue: a usage stamp landing while a revoke saves must not
   * fight it over the temp file. Callers still see their own failure; the queue itself never breaks. */
  private enqueueSave(): Promise<void> {
    const run = this.writing.then(() => this.save());
    this.writing = run.catch(() => {});
    return run;
  }

  private async save(): Promise<void> {
    const body = JSON.stringify(this.entries, null, 2) + '\n';
    const dir = dirname(this.file);
    await mkdir(dir, { recursive: true });
    const tmp = `${this.file}.tmp`;
    await writeFile(tmp, body, { mode: 0o600 });
    await rename(tmp, this.file);
  }
}
