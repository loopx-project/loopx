import assert from 'node:assert/strict';
import test from 'node:test';
import { randomUuid } from '../src/random-id';

const UUID_V4_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

function withCrypto(ctx: test.TestContext, value: unknown) {
  const prev = Object.getOwnPropertyDescriptor(globalThis, 'crypto');
  Object.defineProperty(globalThis, 'crypto', { configurable: true, value });
  ctx.after(() => {
    if (prev) Object.defineProperty(globalThis, 'crypto', prev);
    else Reflect.deleteProperty(globalThis, 'crypto');
  });
}

test('randomUuid delegates to crypto.randomUUID when available', ctx => {
  withCrypto(ctx, { randomUUID: () => '11111111-2222-4333-8444-555555555555' });
  assert.equal(randomUuid(), '11111111-2222-4333-8444-555555555555');
});

test('randomUuid falls back to crypto.getRandomValues in non-secure contexts without randomUUID', ctx => {
  withCrypto(ctx, {
    randomUUID: undefined,
    getRandomValues(bytes: Uint8Array) {
      for (let i = 0; i < bytes.length; i++) bytes[i] = (i * 17 + 5) & 0xff;
      return bytes;
    },
  });
  const first = randomUuid();
  assert.match(first, UUID_V4_RE);
  assert.equal(first, '05162738-495a-4b7c-8d9e-afc0d1e2f304');
});

test('randomUuid falls back to a valid UUID v4 when crypto is unavailable', ctx => {
  withCrypto(ctx, undefined);
  const a = randomUuid();
  const b = randomUuid();
  assert.match(a, UUID_V4_RE);
  assert.match(b, UUID_V4_RE);
  assert.notEqual(a, b);
});
