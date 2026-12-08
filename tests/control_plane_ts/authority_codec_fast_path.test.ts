import assert from "node:assert/strict";
import test from "node:test";

import {
  canonicalAuthorityBytes,
  canonicalAuthorityJson,
  canonicalAuthoritySha256,
  isCanonicalParsedAuthorityJson,
} from "../../loopx/control_plane/coordination/authority_store_codec.ts";

test("isCanonicalParsedAuthorityJson accepts strictly canonical parsed trees and rejects non-canonical shapes", () => {
  const parsedCanonical = JSON.parse('{"a":1,"b":[true,null,"ok",{"x":0,"y":2}]}') as Record<string, unknown>;
  assert.equal(isCanonicalParsedAuthorityJson(parsedCanonical), true);
  assert.deepEqual(
    Buffer.from(JSON.stringify(parsedCanonical), "utf8"),
    canonicalAuthorityBytes(parsedCanonical),
  );

  assert.equal(isCanonicalParsedAuthorityJson(JSON.parse('{"b":1,"a":2}')), false);
  assert.equal(isCanonicalParsedAuthorityJson(Object.assign(Object.create(null), {a: 1})), false);
  assert.equal(isCanonicalParsedAuthorityJson({a: Number.NaN}), false);
  assert.equal(isCanonicalParsedAuthorityJson({a: Number.POSITIVE_INFINITY}), false);

  const sparse = [1, , 3]; // eslint-disable-line no-sparse-arrays
  assert.equal(isCanonicalParsedAuthorityJson(sparse), false);

  const cyclic: Record<string, unknown> = {a: 1};
  cyclic.self = cyclic;
  assert.equal(isCanonicalParsedAuthorityJson(cyclic), false);

  const withProto = JSON.parse('{"__proto__":{"polluted":true},"a":1}') as Record<string, unknown>;
  assert.equal(isCanonicalParsedAuthorityJson(withProto), false);

  const withHiddenToJson: Record<string, unknown> = {a: 1};
  Object.defineProperty(withHiddenToJson, "toJSON", {
    value: () => ({spoofed: true}),
    enumerable: false,
  });
  assert.equal(isCanonicalParsedAuthorityJson(withHiddenToJson), false);
  assert.deepEqual(
    canonicalAuthorityBytes(withHiddenToJson).toString("utf8"),
    '{"a":1}',
  );
});

test("generic canonicalAuthorityBytes and canonicalAuthoritySha256 preserve single-read canonical normalization", () => {
  const unsorted = {z: [{b: 2, a: 1}], a: "hello", m: true};
  const canonical = canonicalAuthorityJson(unsorted);
  assert.equal(isCanonicalParsedAuthorityJson(canonical), true);
  assert.deepEqual(canonicalAuthorityBytes(canonical), canonicalAuthorityBytes(unsorted));
  assert.equal(canonicalAuthoritySha256(canonical), canonicalAuthoritySha256(unsorted));

  // A generic runtime object with a stateful getter must be read only once by
  // canonicalAuthorityJson rather than pre-scanned and re-read by JSON.stringify.
  let reads = 0;
  const withGetter: Record<string, unknown> = {};
  Object.defineProperty(withGetter, "a", {
    enumerable: true,
    get() {
      reads += 1;
      return reads;
    },
  });
  assert.equal(canonicalAuthorityBytes(withGetter).toString("utf8"), '{"a":1}');
  assert.equal(reads, 1);

  reads = 0;
  assert.equal(
    canonicalAuthoritySha256(withGetter),
    canonicalAuthoritySha256({a: 1}),
  );
  assert.equal(reads, 1);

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
