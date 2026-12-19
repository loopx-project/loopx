export const SHORT_SESSION_PREFIX = 'cs1.';

export type CardTicketFailureReason = 'rate_limited' | 'ticket_expired' | 'invalid_ticket' | 'unavailable';
export type CardTicketExchange =
  | { ok: true; token: string; expiresAt?: string }
  | { ok: false; reason: CardTicketFailureReason };

type LocationLike = { href: string } | string;

/** Removes only `auth`, leaving the SPA route and every other query parameter intact. */
export function extractCardTicketFromLocation(loc: LocationLike): { ticket: string; rest: string } | null {
  let url: URL;
  try {
    url = new URL(typeof loc === 'string' ? loc : loc.href, 'http://localhost');
  } catch {
    return null;
  }
  let ticket = url.searchParams.get('auth')?.trim() ?? '';
  const inSearch = url.searchParams.has('auth');
  url.searchParams.delete('auth');

  const rawHash = url.hash.startsWith('#') ? url.hash.slice(1) : url.hash;
  const queryAt = rawHash.indexOf('?');
  const route = queryAt === -1 ? rawHash : rawHash.slice(0, queryAt);
  const bare = queryAt === -1 && route.startsWith('auth=');
  const params = new URLSearchParams(bare ? rawHash : queryAt === -1 ? '' : rawHash.slice(queryAt + 1));
  const inHash = params.has('auth');
  if (params.has('auth')) ticket ||= params.get('auth')?.trim() ?? '';
  params.delete('auth');

  if (!inSearch && !inHash) return null;
  const keptHash = bare
    ? params.toString()
    : [route, params.toString() ? `?${params.toString()}` : ''].join('');
  return { ticket, rest: url.pathname + url.search + (keptHash ? `#${keptHash}` : '') };
}

export function isShortSessionToken(token: string | null | undefined): token is string {
  return typeof token === 'string' && token.startsWith(SHORT_SESSION_PREFIX);
}

/** A card may establish or refresh only a temporary session, never replace a real login. */
export function shouldExchangeCardTicket(existingToken: string | null | undefined): boolean {
  return !existingToken || isShortSessionToken(existingToken);
}

/** Re-read storage when the exchange settles so a login completed meanwhile is not overwritten. */
export function nextTokenAfterTicket(
  existingToken: string | null | undefined,
  exchangedToken: string,
): string {
  return shouldExchangeCardTicket(existingToken) ? exchangedToken : existingToken!;
}

/** A protected concurrent login must also keep the current React app instance untouched. */
export function shouldApplyExchangedToken(
  existingToken: string | null | undefined,
  exchangedToken: string,
): boolean {
  return nextTokenAfterTicket(existingToken, exchangedToken) === exchangedToken;
}

/** Only a signed-out navigation replaces the app with the blocking boot view. */
export function shouldShowCardTicketLoading(hadToken: boolean): boolean {
  return !hadToken;
}

/** Best-effort address-bar scrubbing must not prevent the app from mounting in restricted WebViews. */
export function captureCardTicketFromLocation(
  loc: LocationLike,
  replaceState: (rest: string) => void,
): string {
  const found = extractCardTicketFromLocation(loc);
  if (!found) return '';
  try { replaceState(found.rest); } catch { /* history can be unavailable in embedded viewers */ }
  return found.ticket;
}

export async function exchangeCardTicket(
  ticket: string,
  options: { fetchImpl?: typeof fetch } | typeof fetch = {},
): Promise<CardTicketExchange> {
  const fetchImpl = typeof options === 'function' ? options : options.fetchImpl ?? globalThis.fetch;
  let response: Response;
  try {
    response = await fetchImpl('/api/auth/ticket', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ticket }),
      cache: 'no-store',
      credentials: 'same-origin',
    });
  } catch {
    return { ok: false, reason: 'unavailable' };
  }

  if (response.status === 429) return { ok: false, reason: 'rate_limited' };
  if (response.status === 401) {
    const body = await response.json().catch(() => ({})) as { error?: unknown };
    if (body.error === 'ticket_expired') return { ok: false, reason: 'ticket_expired' };
    if (body.error === 'invalid_ticket') return { ok: false, reason: 'invalid_ticket' };
    return { ok: false, reason: 'unavailable' };
  }
  if (!response.ok) return { ok: false, reason: 'unavailable' };

  const body = await response.json().catch(() => ({})) as { token?: unknown; expiresAt?: unknown };
  if (typeof body.token !== 'string' || !isShortSessionToken(body.token)) {
    return { ok: false, reason: 'unavailable' };
  }
  return {
    ok: true,
    token: body.token,
    ...(typeof body.expiresAt === 'string' ? { expiresAt: body.expiresAt } : {}),
  };
}

export function cardTicketFailureMessageKey(
  reason: CardTicketFailureReason | string | null | undefined,
): 'auth.cardTicketExpired' | 'auth.cardTicketUnavailable' {
  return reason === 'ticket_expired' ? 'auth.cardTicketExpired' : 'auth.cardTicketUnavailable';
}
