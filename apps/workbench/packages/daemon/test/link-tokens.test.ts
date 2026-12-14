import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createHash } from 'node:crypto';
import { linkTokenDenial, LinkTokens } from '../src/link-tokens.js';

const day = (from: Date, days: number) => new Date(from.getTime() + days * 24 * 60 * 60 * 1000);

test('an issued link defaults to read scope and is accepted until it expires, then says expired', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'link-tokens-'));
  try {
    const start = new Date('2026-11-16T00:00:00Z');
    let now = start;
    const links = new LinkTokens(dir, () => now);
    await links.load();
    const { token, record } = await links.issue(7);
    assert.match(token, /^wl_[0-9a-f]{48}$/);
    assert.equal(record.scope, 'read');
    assert.equal(record.revokedAt, null);
    assert.equal(Date.parse(record.expiresAt), day(start, 7).getTime());

    assert.deepEqual(links.check(token), { ok: true, id: record.id, scope: 'read', expiresAt: record.expiresAt });
    now = day(start, 8);
    assert.deepEqual(links.check(token), { ok: false, reason: 'expired' });
    await links.flush();
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});

test('a revoked link says revoked, not expired, even before its time', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'link-tokens-'));
  try {
    const links = new LinkTokens(dir);
    await links.load();
    const { token, record } = await links.issue();
    assert.equal(await links.revoke(record.id), true);
    assert.equal(await links.revoke(record.id), false);
    assert.deepEqual(links.check(token), { ok: false, reason: 'revoked' });
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});

test('anything else is not a link token: null, so the hub token decides', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'link-tokens-'));
  try {
    const links = new LinkTokens(dir);
    await links.load();
    await links.issue();
    assert.equal(links.check(undefined), null);
    assert.equal(links.check(''), null);
    assert.equal(links.check('not-a-link-token'), null);
    assert.equal(links.check('wl_deadbeef'), null);
    // Two links live side by side; neither disturbs the other.
    const a = await links.issue();
    const b = await links.issue();
    assert.equal(links.check(a.token)?.ok, true);
    assert.equal(links.check(b.token)?.ok, true);
    await links.revoke(a.record.id);
    assert.deepEqual(links.check(a.token), { ok: false, reason: 'revoked' });
    assert.equal(links.check(b.token)?.ok, true);
    await links.flush();
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});

test('links survive a restart, keep explicit scopes, and the stored file holds hashes only', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'link-tokens-'));
  try {
    const first = new LinkTokens(dir);
    await first.load();
    const { token, record } = await first.issue(3);
    const op = await first.issue(3, 'operator');
    const again = new LinkTokens(dir);
    await again.load();
    assert.deepEqual(again.check(token), { ok: true, id: record.id, scope: 'read', expiresAt: record.expiresAt });
    assert.deepEqual(again.check(op.token), { ok: true, id: op.record.id, scope: 'operator', expiresAt: op.record.expiresAt });
    const listed = again.list();
    assert.equal(listed.length, 2);
    assert.equal(listed[0].id, record.id);
    assert.equal(listed[0].scope, 'read');
    assert.equal(listed[1].scope, 'operator');
    const stored = await readFile(join(dir, 'link-tokens.json'), 'utf8');
    assert.ok(!stored.includes(token), 'the token string itself must not be persisted');
    assert.ok(!stored.includes(op.token), 'operator token string must not be persisted');
    assert.ok(stored.includes('hash'), 'the hash is what is persisted');
    await first.flush();
    await again.flush();
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});

test('legacy stored records without a valid scope fail closed to read-only', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'link-tokens-'));
  try {
    const legacyToken = `wl_${'a'.repeat(48)}`;
    const unknownScopeToken = `wl_${'b'.repeat(48)}`;
    const future = new Date(Date.now() + 7 * 24 * 60 * 60 * 1000).toISOString();
    await writeFile(join(dir, 'link-tokens.json'), JSON.stringify([
      {
        id: 'legacy01',
        hash: createHash('sha256').update(legacyToken).digest('hex'),
        createdAt: new Date().toISOString(),
        expiresAt: future,
        revokedAt: null,
        lastUsedAt: null,
      },
      {
        id: 'legacy02',
        scope: 'admin',
        hash: createHash('sha256').update(unknownScopeToken).digest('hex'),
        createdAt: new Date().toISOString(),
        expiresAt: future,
        revokedAt: null,
        lastUsedAt: null,
      },
    ]));
    const links = new LinkTokens(dir);
    await links.load();
    const legacyCheck = links.check(legacyToken);
    assert.equal(legacyCheck?.ok, true);
    assert.equal(legacyCheck.scope, 'read');
    const unknownCheck = links.check(unknownScopeToken);
    assert.equal(unknownCheck?.ok, true);
    assert.equal(unknownCheck.scope, 'read');
    await links.flush();
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});

test('linkTokenDenial hard-blocks privileged routes for all scopes and writes for read scope', () => {
  for (const scope of ['read', 'operator'] as const) {
    assert.ok(linkTokenDenial(scope, 'POST', '/api/hosts/devbox/exec'));
    assert.ok(linkTokenDenial(scope, 'GET', '/api/hosts/devbox/proxy/threads'));
    assert.ok(linkTokenDenial(scope, 'POST', '/api/hosts'));
    assert.ok(linkTokenDenial(scope, 'DELETE', '/api/hosts/devbox'));
    assert.ok(linkTokenDenial(scope, 'POST', '/api/hosts/devbox/reconnect'));
    assert.ok(linkTokenDenial(scope, 'GET', '/api/terminals'));
    assert.ok(linkTokenDenial(scope, 'POST', '/api/terminals'));
    assert.ok(linkTokenDenial(scope, 'POST', '/api/agents/claude/login-terminal'));
    assert.ok(linkTokenDenial(scope, 'GET', '/api/desktop'));
    assert.ok(linkTokenDenial(scope, 'GET', '/api/desktop/ticket'));
    assert.ok(linkTokenDenial(scope, 'GET', '/api/auth/link-tokens'));
    assert.ok(linkTokenDenial(scope, 'POST', '/api/auth/link-tokens'));
    assert.equal(linkTokenDenial(scope, 'GET', '/api/threads'), null);
    assert.equal(linkTokenDenial(scope, 'POST', '/api/threads/t1/paths'), null);
  }
  assert.ok(linkTokenDenial('read', 'POST', '/api/threads'));
  assert.ok(linkTokenDenial('read', 'PATCH', '/api/threads/t1'));
  assert.ok(linkTokenDenial('read', 'DELETE', '/api/threads/t1'));
  assert.ok(linkTokenDenial('read', 'PUT', '/api/general-settings'));
  assert.equal(linkTokenDenial('operator', 'POST', '/api/threads'), null);
});
