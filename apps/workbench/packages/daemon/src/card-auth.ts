import { createHash, createHmac, timingSafeEqual } from 'node:crypto';

export const CARD_TICKET_TTL_S = 24 * 60 * 60;
export const SHORT_SESSION_TTL_S = 24 * 60 * 60;
export const CARD_TICKET_PREFIX = 'ct1.';
export const SHORT_SESSION_PREFIX = 'cs1.';
const CARD_TICKET_DOMAIN = 'loopx-workbench-card-ticket-v1\n';
const SHORT_SESSION_DOMAIN = 'loopx-workbench-short-session-v1\n';
const MAX_DATE_SECONDS = 8_640_000_000_000;

/** Hash first so secrets of any length compare without leaking their length. */
export function tokenMatches(given: string | undefined, expected: string): boolean {
  if (!given || !expected) return false;
  const a = createHash('sha256').update(given).digest();
  const b = createHash('sha256').update(expected).digest();
  return timingSafeEqual(a, b);
}

function signature(secret: string, domain: string, exp: number): Buffer {
  return createHmac('sha256', secret).update(`${domain}${exp}`).digest();
}

function encode(secret: string, domain: string, prefix: string, ttlSec: number, nowMs: number): string {
  const exp = Math.floor(nowMs / 1000) + Math.floor(ttlSec);
  return `${prefix}${exp}.${signature(secret, domain, exp).toString('base64url')}`;
}

type Parsed = { exp: number; validSignature: boolean };

function parse(secret: string, domain: string, prefix: string, token: string): Parsed | null {
  if (typeof token !== 'string' || !token.startsWith(prefix)) return null;
  const body = token.slice(prefix.length);
  const separator = body.lastIndexOf('.');
  if (separator <= 0 || separator === body.length - 1) return null;
  const rawExp = body.slice(0, separator);
  const rawSignature = body.slice(separator + 1);
  if (!/^-?\d{1,13}$/.test(rawExp)) return null;
  const exp = Number(rawExp);
  if (!Number.isSafeInteger(exp) || exp > MAX_DATE_SECONDS) return null;
  let given: Buffer;
  try { given = Buffer.from(rawSignature, 'utf8'); } catch { return null; }
  const expected = Buffer.from(signature(secret, domain, exp).toString('base64url'), 'utf8');
  return {
    exp,
    validSignature: given.length === expected.length && timingSafeEqual(given, expected),
  };
}

export function makeCardLinkTicket(secret: string, nowMs = Date.now(), ttlSec = CARD_TICKET_TTL_S): string {
  return encode(secret, CARD_TICKET_DOMAIN, CARD_TICKET_PREFIX, ttlSec, nowMs);
}

export function verifyCardLinkTicket(
  secret: string,
  ticket: string,
  nowMs = Date.now(),
): { ok: true; exp: number } | { ok: false; reason: 'invalid_ticket' | 'ticket_expired' } {
  const parsed = parse(secret, CARD_TICKET_DOMAIN, CARD_TICKET_PREFIX, ticket);
  if (!parsed?.validSignature) return { ok: false, reason: 'invalid_ticket' };
  if (parsed.exp * 1000 <= nowMs) return { ok: false, reason: 'ticket_expired' };
  return { ok: true, exp: parsed.exp };
}

export function makeShortSessionToken(
  secret: string,
  nowMs = Date.now(),
  ttlSec = SHORT_SESSION_TTL_S,
): { token: string; expiresAt: string } {
  const token = encode(secret, SHORT_SESSION_DOMAIN, SHORT_SESSION_PREFIX, ttlSec, nowMs);
  const exp = Number(token.slice(SHORT_SESSION_PREFIX.length).split('.')[0]);
  return { token, expiresAt: new Date(exp * 1000).toISOString() };
}

export function isShortSessionToken(bearer: string | undefined): bearer is string {
  return typeof bearer === 'string' && bearer.startsWith(SHORT_SESSION_PREFIX);
}

/** Only a validly signed, expired `cs1.` token may reveal that it expired. */
export function checkShortSessionToken(
  secret: string,
  bearer: string | undefined,
  nowMs = Date.now(),
): { ok: true; expiresAt: string } | { ok: false; reason: 'expired' } | null {
  if (!isShortSessionToken(bearer)) return null;
  const parsed = parse(secret, SHORT_SESSION_DOMAIN, SHORT_SESSION_PREFIX, bearer);
  if (!parsed?.validSignature) return null;
  const expiresAt = new Date(parsed.exp * 1000).toISOString();
  if (parsed.exp * 1000 <= nowMs) return { ok: false, reason: 'expired' };
  return { ok: true, expiresAt };
}

export type OwnerCardUrlSigner = (openUrl: string, expectedBaseUrl: string) => string;

/** Signs only same-origin HTTP(S) card links and keeps the ticket out of the HTTP query string. */
export function createOwnerCardUrlSigner(secret: string, now: () => number = Date.now): OwnerCardUrlSigner {
  return (openUrl, expectedBaseUrl) => {
    if (!secret) return openUrl;
    try {
      const target = new URL(openUrl);
      const base = new URL(expectedBaseUrl);
      if ((target.protocol !== 'http:' && target.protocol !== 'https:')
        || (base.protocol !== 'http:' && base.protocol !== 'https:')
        || target.origin !== base.origin) return openUrl;

      const rawHash = target.hash.startsWith('#') ? target.hash.slice(1) : target.hash;
      const queryAt = rawHash.indexOf('?');
      const route = queryAt === -1 ? rawHash : rawHash.slice(0, queryAt);
      const params = new URLSearchParams(queryAt === -1 ? '' : rawHash.slice(queryAt + 1));
      params.set('auth', makeCardLinkTicket(secret, now()));
      target.hash = `${route}?${params.toString()}`;
      return target.href;
    } catch {
      return openUrl;
    }
  };
}
