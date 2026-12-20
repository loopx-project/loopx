import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  cardTicketFailureMessageKey, captureCardTicketFromLocation, exchangeCardTicket,
  extractCardTicketFromLocation, isShortSessionToken, nextTokenAfterTicket,
  shouldApplyExchangedToken, shouldExchangeCardTicket, shouldShowCardTicketLoading,
} from '../src/card-auth';

const ticket = 'ct1.1700000000.signature';

test('extractCardTicketFromLocation scrubs only auth from hash and search routes', () => {
  assert.deepEqual(
    extractCardTicketFromLocation(`https://hub.example/#/thread/abc?x=1&auth=${ticket}&y=2`),
    { ticket, rest: '/#/thread/abc?x=1&y=2' },
  );
  assert.deepEqual(
    extractCardTicketFromLocation(`https://hub.example/workbench?x=1&auth=${ticket}#/desk?tab=goals`),
    { ticket, rest: '/workbench?x=1#/desk?tab=goals' },
  );
  assert.deepEqual(
    extractCardTicketFromLocation(`https://hub.example/#/desk?auth=${ticket}&tab=goals`),
    { ticket, rest: '/#/desk?tab=goals' },
  );
  assert.equal(extractCardTicketFromLocation('https://hub.example/#/desk?tab=goals'), null);
});

test('card tickets never replace permanent or wl_ credentials and may refresh cs1 only', () => {
  assert.equal(shouldExchangeCardTicket(undefined), true);
  assert.equal(shouldExchangeCardTicket(null), true);
  assert.equal(shouldExchangeCardTicket(''), true);
  assert.equal(shouldExchangeCardTicket('cs1.expired'), true);
  assert.equal(shouldExchangeCardTicket('permanent-owner-token'), false);
  assert.equal(shouldExchangeCardTicket('wl_link-token'), false);
  assert.equal(isShortSessionToken('cs1.active'), true);
  assert.equal(isShortSessionToken('wl_link-token'), false);
  assert.equal(nextTokenAfterTicket('permanent-owner-token', 'cs1.new'), 'permanent-owner-token');
  assert.equal(nextTokenAfterTicket('wl_link-token', 'cs1.new'), 'wl_link-token');
  assert.equal(nextTokenAfterTicket('cs1.old', 'cs1.new'), 'cs1.new');
  assert.equal(nextTokenAfterTicket('', 'cs1.new'), 'cs1.new');
  assert.equal(shouldApplyExchangedToken('permanent-owner-token', 'cs1.new'), false);
  assert.equal(shouldApplyExchangedToken('wl_link-token', 'cs1.new'), false);
  assert.equal(shouldApplyExchangedToken('cs1.old', 'cs1.new'), true);
  assert.equal(shouldApplyExchangedToken(undefined, 'cs1.new'), true);
  assert.equal(shouldShowCardTicketLoading(false), true);
  assert.equal(shouldShowCardTicketLoading(true), false);
});

test('ticket capture returns the ticket even when restricted history cannot be scrubbed', () => {
  const href = `https://hub.example/#/desk?x=1&auth=${ticket}`;
  let scrubbed = '';
  assert.equal(captureCardTicketFromLocation(href, rest => { scrubbed = rest; }), ticket);
  assert.equal(scrubbed, '/#/desk?x=1');
  assert.equal(captureCardTicketFromLocation(href, () => { throw new Error('SecurityError'); }), ticket);
});

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}

test('exchangeCardTicket posts the ticket and accepts only cs1 session payloads', async () => {
  let request: { url: string; init?: RequestInit } | undefined;
  const valid = await exchangeCardTicket(ticket, {
    fetchImpl: async (url, init) => {
      request = { url: String(url), init };
      return jsonResponse({ token: 'cs1.session', expiresAt: '2026-12-20T00:00:00.000Z' });
    },
  });
  assert.equal(valid.ok, true);
  if (valid.ok) {
    assert.equal(valid.token, 'cs1.session');
    assert.equal(valid.expiresAt, '2026-12-20T00:00:00.000Z');
  }
  assert.equal(request?.url, '/api/auth/ticket');
  assert.equal(request?.init?.method, 'POST');
  assert.equal(request?.init?.body, JSON.stringify({ ticket }));
  for (const token of ['permanent-owner-token', 'wl_link-token', '', undefined]) {
    const rejected = await exchangeCardTicket(ticket, { fetchImpl: async () => jsonResponse({ token }) });
    assert.deepEqual(rejected, { ok: false, reason: 'unavailable' });
  }
});

test('exchangeCardTicket maps expiry, invalidity, throttling, HTTP failure, and network failure', async () => {
  const cases: Array<[number, unknown, string]> = [
    [401, { error: 'ticket_expired' }, 'ticket_expired'],
    [401, { error: 'invalid_ticket' }, 'invalid_ticket'],
    [429, { error: 'rate_limited' }, 'rate_limited'],
    [500, { error: 'internal' }, 'unavailable'],
    [401, { error: 'something_else' }, 'unavailable'],
  ];
  for (const [status, body, reason] of cases) {
    const result = await exchangeCardTicket(ticket, { fetchImpl: async () => jsonResponse(body, status) });
    assert.deepEqual(result, { ok: false, reason }, `${status} ${JSON.stringify(body)}`);
  }
  const network = await exchangeCardTicket(ticket, { fetchImpl: async () => { throw new Error('offline'); } });
  assert.deepEqual(network, { ok: false, reason: 'unavailable' });
  assert.equal(cardTicketFailureMessageKey('ticket_expired'), 'auth.cardTicketExpired');
  assert.equal(cardTicketFailureMessageKey('invalid_ticket'), 'auth.cardTicketUnavailable');
  assert.equal(cardTicketFailureMessageKey('rate_limited'), 'auth.cardTicketUnavailable');
});
