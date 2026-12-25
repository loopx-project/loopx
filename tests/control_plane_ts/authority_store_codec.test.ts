import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import test from "node:test";
import {authorityUnicodeCompare, canonicalAuthorityBytes, canonicalAuthorityJson, canonicalAuthoritySha256, copyAuthorityJson, hasExactAuthorityKeys}
  from "../../loopx/control_plane/coordination/authority_store_codec.ts";

// Frozen pre-optimization comparator: persisted revisions depend on code points,
// including unpaired surrogates, rather than the default UTF-16 sort order.
function referenceCompare(a: string, b: string): number {
  const x = Array.from(a, c => c.codePointAt(0)!);
  const y = Array.from(b, c => c.codePointAt(0)!);
  for (let i = 0; i < Math.min(x.length, y.length); i++) {
    if (x[i] !== y[i]) return x[i]! - y[i]!;
  }
  return x.length - y.length;
}

test("canonical key ordering preserves the persisted Unicode comparator", () => {
  const alphabet = ["", "a", "\0", "é", "中", "\ud800", "\udfff", "\ue000", "😀", "𐀀", "\u{10ffff}"];
  const keys = [...alphabet, ...alphabet.flatMap(a => alphabet.map(b => a + b))];
  for (const a of keys) for (const b of keys) {
    assert.equal(Math.sign(authorityUnicodeCompare(a, b)), Math.sign(referenceCompare(a, b)));
  }
  assert.deepEqual([...keys].sort(authorityUnicodeCompare), [...keys].sort(referenceCompare));
});

test("copying JSON defines own data even when a key names an inherited setter", () => {
  const key = "authorityCopySentinel";
  const previous = Object.getOwnPropertyDescriptor(Object.prototype, key);
  let setterCalls = 0;
  Object.defineProperty(Object.prototype, key, {
    configurable: true, set: () => { setterCalls++; },
  });
  try {
    const input = JSON.parse('{"authorityCopySentinel":{"nested":1},"constructor":{"marker":2}}');
    const copy = copyAuthorityJson(input) as Record<string, unknown>;
    assert.equal(setterCalls, 0);
    assert.deepEqual(copy, input);
    assert.equal(Object.getPrototypeOf(copy), Object.prototype);
    assert.equal(Object.hasOwn(copy, key), true);
    (copy[key] as {nested: number}).nested = 99;
    assert.deepEqual(input[key], {nested: 1});
  } finally {
    if (previous) Object.defineProperty(Object.prototype, key, previous);
    else Reflect.deleteProperty(Object.prototype, key);
  }
});

test("canonical bytes and digest retain JSON enumeration, scalar and special-key semantics", () => {
  const input = JSON.parse('{"😀":4,"\\ue000":3,"__proto__":{"z":2,"a":1},"2":2,"10":10,"":0}');
  input.scalars = [-0, 1e30, "\ud800", true, null];
  input.sparse = Array(2);
  const expected = '{"2":2,"10":10,"":0,"__proto__":{"a":1,"z":2},"scalars":[0,1e+30,"\\ud800",true,null],"sparse":[null,null],"\ue000":3,"😀":4}';
  assert.equal(canonicalAuthorityBytes(input).toString(), expected);
  assert.equal(canonicalAuthoritySha256(input), createHash("sha256").update(expected).digest("hex"));
  assert.equal(Object.getPrototypeOf(input), Object.prototype);
  const cyclic: Record<string, unknown> = {}; cyclic.self = cyclic;
  for (const invalid of [cyclic, {n: NaN}, {n: Infinity}, {x: undefined}, {x: new Date()}, [undefined]]) {
    assert.throws(() => canonicalAuthorityBytes(invalid));
  }
});

test("canonicalAuthorityJson preserves __proto__, integer keys, and supplementary Unicode keys", () => {
  const input = JSON.parse('{"😀":4,"\\ue000":3,"__proto__":{"z":2,"a":1},"2":2,"0":0,"10":10}');
  const canonical = canonicalAuthorityJson(input) as Record<string, unknown>;
  assert.equal(Object.getPrototypeOf(canonical), Object.prototype);
  assert.equal(Object.hasOwn(canonical, "__proto__"), true);
  assert.deepEqual(Object.keys(canonical), ["0", "2", "10", "__proto__", "\ue000", "😀"]);
  assert.deepEqual(
    JSON.stringify(canonical),
    canonicalAuthorityBytes(input).toString("utf8"),
  );
  assert.equal(
    createHash("sha256").update(JSON.stringify(canonical), "utf8").digest("hex"),
    canonicalAuthoritySha256(input),
  );
});

test("hasExactAuthorityKeys matches enumerable own keys, rejects duplicates and non-enumerables", () => {
  assert.equal(hasExactAuthorityKeys({}, []), true);
  assert.equal(hasExactAuthorityKeys({a: 1, b: 2}, ["b", "a"]), true);
  assert.equal(hasExactAuthorityKeys({a: 1, b: 2}, ["a", "a"]), false);
  assert.equal(hasExactAuthorityKeys({a: 1}, ["a", "b"]), false);
  const nullProto = Object.assign(Object.create(null), {x: 1, y: 2});
  assert.equal(hasExactAuthorityKeys(nullProto, ["y", "x"]), true);
  const withHidden: Record<string, unknown> = {visible: 1};
  Object.defineProperty(withHidden, "hidden", {value: 2, enumerable: false});
  assert.equal(hasExactAuthorityKeys(withHidden, ["hidden"]), false);
  assert.equal(hasExactAuthorityKeys(withHidden, ["visible"]), true);
  const wideKeys = Array.from({length: 16}, (_, i) => `k${i}`);
  const wideObj = Object.fromEntries(wideKeys.map(k => [k, 1]));
  assert.equal(hasExactAuthorityKeys(wideObj, [...wideKeys].reverse()), true);
  assert.equal(hasExactAuthorityKeys(wideObj, [...wideKeys.slice(0, 15), "k0"]), false);
});
