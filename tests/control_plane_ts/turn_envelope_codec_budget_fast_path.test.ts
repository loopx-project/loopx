import assert from "node:assert/strict";
import test from "node:test";

import type { JsonObject } from "../../loopx/control_plane/effect_program.ts";
import {
  contextProjectionChanges,
  contextProjectionIdentity,
  contextSourceIdentity,
} from "../../loopx/control_plane/quota/diagnostic_projection.ts";
import {
  measureTurnEnvelope,
  TURN_ENVELOPE_BUDGET_BYTES,
} from "../../loopx/control_plane/quota/turn_envelope_budget.ts";
import {
  canonicalHash,
  canonicalJsonString,
  canonicalValue,
} from "../../loopx/control_plane/quota/turn_envelope_codec.ts";

test("measureTurnEnvelope counts ASCII, CJK, astral surrogates, and over-budget sections identically to full serialization", () => {
  const source: JsonObject = {
    goal_id: "goal-unicode",
    summary: "核心路径🚀𐐷测试",
    items: Array.from({ length: 40 }, (_, index) => ({
      id: `todo_${index}`,
      text: `推进优化 #${index} 🚀 关键指标`,
    })),
  };
  const smallEnvelope: JsonObject = {
    schema_version: "loopx_turn_envelope_v0",
    action: { kind: "continue", title: "推进🚀" },
    boundary: { goal_id: "goal-unicode" },
  };
  measureTurnEnvelope(smallEnvelope, source);
  const smallJson = JSON.stringify(smallEnvelope);
  const smallCompaction = smallEnvelope.compaction as JsonObject;
  assert.equal(smallCompaction.source_json_bytes, [...JSON.stringify(source)].length);
  assert.equal(smallCompaction.envelope_json_bytes, [...smallJson].length);
  assert.equal(smallCompaction.envelope_utf8_bytes, Buffer.byteLength(smallJson, "utf8"));
  assert.equal(smallCompaction.within_budget, true);
  assert.equal(smallCompaction.warning, undefined);

  const largeEnvelope: JsonObject = {
    schema_version: "loopx_turn_envelope_v0",
    action: { kind: "continue", payload: "a".repeat(1200) },
    boundary: { goal_id: "goal-unicode", notes: "界🚀".repeat(900) },
    context: { blob: "x".repeat(6000) },
    required_reads: [
      { source: "turn_start_capability_hook", prompt_budget_bytes: 512 },
    ],
  };
  measureTurnEnvelope(largeEnvelope, source);
  const largeJson = JSON.stringify(largeEnvelope);
  const largeBytes = Buffer.byteLength(largeJson, "utf8");
  const largeCompaction = largeEnvelope.compaction as JsonObject;
  assert.equal(largeCompaction.envelope_json_bytes, [...largeJson].length);
  assert.equal(largeCompaction.envelope_utf8_bytes, largeBytes);
  assert.equal(largeCompaction.budget_bytes, TURN_ENVELOPE_BUDGET_BYTES + 512);
  assert.equal(largeCompaction.within_budget, false);
  const warning = largeCompaction.warning as JsonObject;
  assert.equal(warning.code, "turn_envelope_budget_exceeded");
  assert.equal(warning.excess_bytes, largeBytes - (TURN_ENVELOPE_BUDGET_BYTES + 512));
  const sectionSum = Object.values(warning.section_bytes as Record<string, number>)
    .reduce((sum, count) => sum + count, 0);
  assert.equal(sectionSum, largeBytes);
});

test("canonicalJsonString and canonicalHash match canonicalValue across Unicode keys, __proto__, null-proto, and toJSON", () => {
  const withProto: JsonObject = {};
  Object.defineProperty(withProto, "__proto__", {
    value: { b: 2, a: 1 },
    writable: true,
    enumerable: true,
    configurable: true,
  });
  withProto.zeta = [1, undefined, 3];
  withProto["\uE000"] = "private-use";
  withProto["\u{10000}"] = "supplementary";
  withProto.alpha = Object.assign(Object.create(null), { y: 2, x: 1 });
  withProto.when = new Date("2026-12-20T00:00:00Z");
  withProto.custom = { toJSON: () => ({ z: 9, a: 1 }) };

  const presorted = canonicalValue({
    a: 1,
    b: [{ c: 2, d: 3 }],
    e: { f: true, g: null },
  });

  for (const sample of [withProto, presorted]) {
    assert.equal(canonicalJsonString(sample), JSON.stringify(canonicalValue(sample)));
    assert.equal(
      canonicalHash(sample),
      canonicalHash(canonicalValue(sample)),
    );
  }
  assert.equal(canonicalJsonString({ "\u{10000}": 1, "\uE000": 2 }), '{"\uE000":2,"\u{10000}":1}');
});

test("ordered parent copy keeps a triggering own __proto__ field and leaves input unchanged", () => {
  const source = JSON.parse('{"__proto__":{"z":1,"a":2},"b":1}') as JsonObject;
  const before = JSON.stringify(source);
  assert.deepEqual(Object.keys(source), ["__proto__", "b"]);
  assert.equal(
    canonicalJsonString(source),
    '{"__proto__":{"a":2,"z":1},"b":1}',
  );
  assert.equal(
    canonicalHash(source),
    canonicalHash(JSON.parse('{"__proto__":{"a":2,"z":1},"b":1}')),
  );
  assert.equal(JSON.stringify(source), before);
  assert.deepEqual(source["__proto__"], { z: 1, a: 2 });
});

test("contextSourceIdentity and contextProjectionChanges preserve moved-object number tokens and path edits", () => {
  const movedRow: JsonObject = { score: 1, nested: { weight: 2.5 }, label: "row-a" };
  const removedRow: JsonObject = { score: 3 };
  const source: JsonObject = {
    rows: [movedRow, removedRow],
    meta: { count: 2, keep: "yes", drop: "old" },
  };
  const supplied = [
    [["rows", 0, "score"], "1.0"],
    [["rows", 0, "nested", "weight"], "2.50"],
    [["rows", 1, "score"], "3.0"],
  ];
  const projected: JsonObject = {
    featured: movedRow,
    rows: [movedRow],
    meta: { count: 1, keep: "yes", added: "new" },
  };

  const identity = contextSourceIdentity(source, supplied);
  const movedIdentity = identity(projected, []);
  const parsed = JSON.parse(movedIdentity) as [JsonObject, [Array<string | number>, string][]];
  assert.deepEqual(parsed[1], [
    [["featured", "nested", "weight"], "2.50"],
    [["featured", "score"], "1.0"],
    [["rows", 0, "nested", "weight"], "2.50"],
    [["rows", 0, "score"], "1.0"],
  ]);

  const diff = contextProjectionChanges(source, projected);
  assert.deepEqual(diff.changes, [
    { path: ["featured"], from: ["rows", 0] },
    { path: ["rows", 1], remove: true },
    { path: ["meta", "drop"], remove: true },
    { path: ["meta", "count"], value: 1 },
    { path: ["meta", "added"], value: "new" },
  ]);

  const projectedIdentity = contextProjectionIdentity(source, projected, supplied);
  assert.equal(projectedIdentity, movedIdentity);
});
