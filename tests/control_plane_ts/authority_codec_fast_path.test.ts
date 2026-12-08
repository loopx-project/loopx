import assert from "node:assert/strict";
import test from "node:test";

import {
  canonicalAuthorityBytes,
  canonicalAuthorityJson,
  canonicalAuthoritySha256,
  isCanonicalAuthorityJson,
} from "../../loopx/control_plane/coordination/authority_store_codec.ts";

test("isCanonicalAuthorityJson accepts strictly canonical objects and rejects every non-canonical shape", () => {
  assert.equal(isCanonicalAuthorityJson({a: 1, b: [true, null, "ok", {x: 0, y: 2}]}), true);
  assert.equal(isCanonicalAuthorityJson({b: 1, a: 2}), false);
  assert.equal(isCanonicalAuthorityJson(Object.assign(Object.create(null), {a: 1})), false);
  assert.equal(isCanonicalAuthorityJson({a: Number.NaN}), false);
  assert.equal(isCanonicalAuthorityJson({a: Number.POSITIVE_INFINITY}), false);

  const sparse = [1, , 3]; // eslint-disable-line no-sparse-arrays
  assert.equal(isCanonicalAuthorityJson(sparse), false);

  const cyclic: Record<string, unknown> = {a: 1};
  cyclic.self = cyclic;
  assert.equal(isCanonicalAuthorityJson(cyclic), false);

  const withProto = JSON.parse('{"__proto__":{"polluted":true},"a":1}') as Record<string, unknown>;
  assert.equal(isCanonicalAuthorityJson(withProto), false);

  const withHiddenToJson: Record<string, unknown> = {a: 1};
  Object.defineProperty(withHiddenToJson, "toJSON", {
    value: () => ({spoofed: true}),
    enumerable: false,
  });
  assert.equal(isCanonicalAuthorityJson(withHiddenToJson), false);
  assert.deepEqual(
    canonicalAuthorityBytes(withHiddenToJson).toString("utf8"),
    '{"a":1}',
  );
});

test("canonicalAuthorityBytes, canonicalAuthoritySha256, and cloneAuthorityJson preserve exact bytes and __proto__ safety", () => {
  const unsorted = {z: [{b: 2, a: 1}], a: "hello", m: true};
  const canonical = canonicalAuthorityJson(unsorted);
  assert.equal(isCanonicalAuthorityJson(canonical), true);

  // Fast path on already-canonical object must match unsorted fallback byte-for-byte.
  assert.deepEqual(canonicalAuthorityBytes(canonical), canonicalAuthorityBytes(unsorted));
  assert.equal(canonicalAuthoritySha256(canonical), canonicalAuthoritySha256(unsorted));

  // __proto__ own property must remain an own data property without mutating prototype.
  const withProto = JSON.parse('{"__proto__":{"polluted":true},"a":1}') as Record<string, unknown>;
  const cloned = canonicalAuthorityJson(withProto) as Record<string, unknown>;
  assert.equal(Object.getPrototypeOf(cloned), Object.prototype);
  assert.equal(Object.prototype.hasOwnProperty.call(cloned, "__proto__"), true);
  assert.equal(({} as Record<string, unknown>).polluted, undefined);
  assert.equal(
    canonicalAuthoritySha256(withProto),
    canonicalAuthoritySha256(cloned),
  );
});
