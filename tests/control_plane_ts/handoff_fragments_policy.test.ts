import assert from "node:assert/strict";
import test from "node:test";
import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  MANIFEST_SCHEMA_VERSION,
  buildHandoffShardManifest,
  extractHandoffShardsCore,
  parseHandoffShardCore,
  reassembleHandoffShardsCore,
  restoreHandoffTextCore,
  splitHandoffTextCore,
} from "../../loopx/control_plane/handoff/handoff_fragments_policy.ts";

test("handoff fragments split, extract, manifest, and reassemble losslessly across fences and long lines", () => {
  const original = [
    "# Handoff Header",
    "Line with unicode 甲乙丙丁 and astral 🚀 marker " + "word ".repeat(60).trim(),
    "```python",
    ...Array.from({ length: 18 }, (_, i) => `print("line-${i}-" + "${"x".repeat(40)}")`),
    "```",
    "Final line",
  ].join("\n");

  const shards = splitHandoffTextCore(original, 10, 420);
  assert.ok(shards.length >= 3);
  assert.equal(reassembleHandoffShardsCore(shards), original);

  const wrapped = shards
    .map((s, idx) => `【交接分片 ${idx + 1}/${shards.length}】\n${s}\nnoise footer`)
    .join("\n\n");
  assert.deepEqual(extractHandoffShardsCore(wrapped), shards);
  assert.equal(restoreHandoffTextCore(wrapped), original);

  const manifest = (buildHandoffShardManifest({ original_text: original, shard_texts: shards })
    .manifest as Record<string, unknown>);
  assert.equal(manifest.schema_version, MANIFEST_SCHEMA_VERSION);
  assert.equal(manifest.total, shards.length);
});

test("handoff fragments fail closed on tampered payload, out-of-order shards, and reserved markers", () => {
  const longText = Array.from({ length: 24 }, (_, i) => `item ${i}: ${"abc ".repeat(20).trim()}`).join("\n");
  const shards = splitHandoffTextCore(longText, 8, 420);
  const tampered = shards[1].replace("item", "ITEM");
  assert.throws(
    () => reassembleHandoffShardsCore([shards[0], tampered, ...shards.slice(2)]),
    (err: unknown) => err instanceof EffectRuntimeRequestError && err.code === "integrity",
  );
  assert.throws(
    () => reassembleHandoffShardsCore([shards[1], shards[0], ...shards.slice(2)]),
    (err: unknown) => err instanceof EffectRuntimeRequestError && err.code === "out_of_order",
  );
  assert.throws(
    () => parseHandoffShardCore("not-an-envelope\npayload"),
    (err: unknown) => err instanceof EffectRuntimeRequestError && err.code === "envelope",
  );
});
