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

test("direct canonical serialization matches canonicalAuthorityJson across array-index boundaries and escape characters", () => {
  const input: Record<string, unknown> = {
    "4294967295": "not-array-index-max-uint32",
    "4294967294": "max-array-index",
    "01": "leading-zero-not-index",
    "0": "zero-index",
    "2": "two-index",
    "10": "ten-index",
    "z": "line\nwith\"quotes\"and\\slash\x00\x1f",
    "a": "plain ascii 123",
    "\ud800": "lone-surrogate-key",
    "surrogate_val": "prefix-\ud800-suffix",
    "nested": [1, -0, true, false, null, {b: 2, a: 1}],
  };
  const referenceBytes = Buffer.from(JSON.stringify(canonicalAuthorityJson(input)), "utf8");
  assert.deepEqual(canonicalAuthorityBytes(input), referenceBytes);
  assert.equal(
    canonicalAuthoritySha256(input),
    canonicalAuthoritySha256(canonicalAuthorityJson(input)),
  );
});

test("direct canonical serialization preserves legacy getter order and array length semantics", () => {
  const numericGetters = (): {record: Record<string, unknown>; reads: () => number} => {
    let reads = 0;
    const record: Record<string, unknown> = {};
    Object.defineProperty(record, "2", {
      enumerable: true,
      get() {
        reads += 1;
        return reads;
      },
    });
    Object.defineProperty(record, "10", {
      enumerable: true,
      get() {
        reads += 1;
        return reads;
      },
    });
    return {record, reads: () => reads};
  };
  const referenceInput = numericGetters();
  const referenceCanonical = canonicalAuthorityJson(referenceInput.record);
  assert.deepEqual(Buffer.from(JSON.stringify(referenceCanonical), "utf8"), Buffer.from('{"2":2,"10":1}', "utf8"));
  assert.equal(referenceInput.reads(), 2);

  const directInput = numericGetters();
  assert.deepEqual(canonicalAuthorityBytes(directInput.record), Buffer.from('{"2":2,"10":1}', "utf8"));
  assert.equal(directInput.reads(), 2);
  const hashInput = numericGetters();
  assert.equal(canonicalAuthoritySha256(hashInput.record), canonicalAuthoritySha256(referenceCanonical));
  assert.equal(hashInput.reads(), 2);

  const growingArray = (): {value: unknown[]; reads: () => number} => {
    let reads = 0;
    const value: unknown[] = ["placeholder"];
    Object.defineProperty(value, "0", {
      enumerable: true,
      configurable: true,
      get() {
        reads += 1;
        value.push("extra");
        return "v";
      },
    });
    return {value, reads: () => reads};
  };
  const referenceArray = growingArray();
  const referenceArrayJson = JSON.stringify(canonicalAuthorityJson(referenceArray.value));
  assert.equal(referenceArrayJson, '["v"]');
  assert.equal(referenceArray.reads(), 1);

  const directArray = growingArray();
  assert.equal(canonicalAuthorityBytes(directArray.value).toString("utf8"), '["v"]');
  assert.equal(directArray.reads(), 1);
  const hashArray = growingArray();
  assert.equal(canonicalAuthoritySha256(hashArray.value), canonicalAuthoritySha256(JSON.parse(referenceArrayJson)));
  assert.equal(hashArray.reads(), 1);
});
