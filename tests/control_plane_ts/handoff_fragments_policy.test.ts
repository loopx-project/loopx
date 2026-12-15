import assert from "node:assert/strict";
import test from "node:test";

import {
  createEffectRuntimeHandlers,
  dispatchEffectRuntimeMethod,
} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {
  ENVELOPE_PREFIX,
  FENCE_OPEN_MARKER,
  FENCE_RESUME_MARKER,
  HandoffShardPolicyError,
  LINE_CONTINUATION_MARKER,
  MANIFEST_SCHEMA_VERSION,
  buildHandoffShardManifest,
  codePointLength,
  evaluateHandoffFragments,
  extractHandoffShards,
  formatEnvelopeLine,
  parseHandoffShard,
  reassembleHandoffShards,
  renderHandoffTransport,
  restoreHandoffText,
  sha256Hex,
  splitHandoffText,
} from "../../loopx/control_plane/handoff/handoff_fragments_policy.ts";

function hasLoneSurrogate(text: string): boolean {
  for (let idx = 0; idx < text.length; idx += 1) {
    const code = text.charCodeAt(idx);
    if (code >= 0xd800 && code <= 0xdbff) {
      if (idx + 1 >= text.length) {
        return true;
      }
      const next = text.charCodeAt(idx + 1);
      if (next < 0xdc00 || next > 0xdfff) {
        return true;
      }
      idx += 1;
    } else if (code >= 0xdc00 && code <= 0xdfff) {
      return true;
    }
  }
  return false;
}

function assertShardErrorCode(fn: () => unknown, expectedCode: string): void {
  assert.throws(
    fn,
    (error: unknown) =>
      error instanceof HandoffShardPolicyError && error.code === expectedCode,
    `expected HandoffShardPolicyError(${expectedCode})`,
  );
}

test("budget-fit text passes through verbatim without envelope", () => {
  const text = "目标校验：本段只适用于 goal_id=`g`\n上下文规则：保持最小当前指令";
  const shards = splitHandoffText(text);
  assert.deepEqual(shards, [text]);
  assert.equal(restoreHandoffText(text), text);

  const rpc = evaluateHandoffFragments({
    operation: "split_handoff_text",
    text,
  });
  assert.deepEqual(rpc, { ok: true, unchanged: true });
});

test("supplementary-plane emoji boundaries split by Unicode code points without lone surrogates", () => {
  // Each emoji is 1 Unicode code point (2 UTF-16 code units, 4 UTF-8 bytes).
  const emojiLine = "🚀🎯🧪🔥".repeat(160);
  const spacedEmojiLine = Array.from({ length: 120 }, (_, i) => `🧭${i}🎉`).join(" ");
  const text = `目标校验：emoji-parity\n${emojiLine}\n${spacedEmojiLine}`;

  const shards = splitHandoffText(text, { max_lines: 8, max_chars: 300 });
  assert.ok(shards.length >= 2);

  for (const shard of shards) {
    assert.equal(hasLoneSurrogate(shard), false, "shard must never split a surrogate pair");
    assert.ok(shard.split("\n").length <= 8);
    assert.ok(codePointLength(shard) <= 300);
  }

  assert.equal(reassembleHandoffShards(shards), text);

  const manifest = buildHandoffShardManifest(text, shards);
  assert.equal(manifest.schema_version, MANIFEST_SCHEMA_VERSION);
  assert.equal(manifest.original_char_count, codePointLength(text));
  assert.notEqual(manifest.original_char_count, text.length);
  for (let idx = 0; idx < shards.length; idx += 1) {
    assert.equal(manifest.shards[idx].char_count, codePointLength(shards[idx]));
  }
});

test("fenced code blocks stay balanced per shard and strip transport markers on reassembly", () => {
  const command = "loopx " + Array.from({ length: 120 }, (_, i) => `--opt${i}=value${i}`).join(" ");
  const text = `目标校验：g\n停止条件：停下等授权\n\`\`\`bash\n${command}\n\`\`\``;

  const shards = splitHandoffText(text, { max_chars: 400 });
  assert.ok(shards.length >= 2);

  for (const shard of shards) {
    const fenceMatches = shard.match(/```/g) ?? [];
    assert.equal(fenceMatches.length % 2, 0);
    assert.ok(shard.split("\n").length <= 16);
    assert.ok(codePointLength(shard) <= 400);
  }

  const payloads = shards.map((s) => s.slice(s.indexOf("\n") + 1)).join("\n");
  assert.ok(payloads.includes(FENCE_OPEN_MARKER));
  assert.ok(payloads.includes(FENCE_RESUME_MARKER));
  assert.ok(payloads.includes(LINE_CONTINUATION_MARKER));

  const restored = reassembleHandoffShards(shards);
  assert.equal(restored, text);
  assert.equal(restored.includes(FENCE_OPEN_MARKER), false);
  assert.equal(restored.includes(FENCE_RESUME_MARKER), false);
});

test("tamper, missing-shard, out-of-order, duplicate, set-mismatch, and digest-mismatch reject", () => {
  const text = Array.from({ length: 60 }, (_, i) => `第 ${i} 行：${"甲乙丙丁".repeat(12)}`).join("\n");
  const shards = splitHandoffText(text);
  assert.ok(shards.length >= 3);

  // Missing shard
  assertShardErrorCode(
    () => reassembleHandoffShards([shards[0], ...shards.slice(2)]),
    "missing",
  );

  // Out-of-order delivery
  assertShardErrorCode(
    () => reassembleHandoffShards([shards[0], shards[2], shards[1], ...shards.slice(3)]),
    "out_of_order",
  );

  // Payload tampering
  const tampered = shards[1].replace("甲乙", "丙丁");
  assertShardErrorCode(
    () => reassembleHandoffShards([shards[0], tampered, ...shards.slice(2)]),
    "integrity",
  );

  // Duplicate shard
  assertShardErrorCode(
    () => reassembleHandoffShards([...shards, shards[shards.length - 1]]),
    "duplicate",
  );

  // Foreign set mix
  const foreignShards = splitHandoffText(
    Array.from({ length: 40 }, (_, i) => `foreign ${i} ${"z".repeat(40)}`).join("\n"),
  );
  assertShardErrorCode(
    () => reassembleHandoffShards([shards[0], foreignShards[1], ...shards.slice(2)]),
    "set_mismatch",
  );

  // Broken hash chain
  const parsed2 = parseHandoffShard(shards[2]);
  const brokenChainShard =
    `${formatEnvelopeLine({
      set_id: parsed2.set_id,
      index: parsed2.index,
      total: parsed2.total,
      chunk_hash: parsed2.chunk_hash,
      prev_hash: "0".repeat(16),
      digest_hex: parsed2.digest_hex,
    })}\n${parsed2.payload}`;
  assertShardErrorCode(
    () => reassembleHandoffShards([shards[0], shards[1], brokenChainShard, ...shards.slice(3)]),
    "out_of_order",
  );

  // Full-content digest mismatch
  const foreignDigest = sha256Hex("something else");
  const forged = shards.map((shardText) => {
    const parsed = parseHandoffShard(shardText);
    return `${formatEnvelopeLine({
      set_id: foreignDigest.slice(0, 16),
      index: parsed.index,
      total: parsed.total,
      chunk_hash: parsed.chunk_hash,
      prev_hash: parsed.prev_hash,
      digest_hex: foreignDigest,
    })}\n${parsed.payload}`;
  });
  assertShardErrorCode(() => reassembleHandoffShards(forged), "digest");

  // Reserved marker in over-budget input
  const reserved = `${ENVELOPE_PREFIX}fake\n` + "a".repeat(2000);
  assertShardErrorCode(() => splitHandoffText(reserved), "reserved_marker");
});

test("relay transport rendering, extraction, and effect_runtime_handlers dispatch work end-to-end", async () => {
  const text = Array.from({ length: 45 }, (_, i) => `line-${i}: ${"x".repeat(40)}`).join("\n");
  const shards = splitHandoffText(text);
  const rendered = renderHandoffTransport(text, shards);
  assert.deepEqual(extractHandoffShards(rendered), shards);
  assert.equal(restoreHandoffText(rendered), text);

  const handlers = createEffectRuntimeHandlers({
    fingerprint: "test-handoff-fragments",
    requestShutdown: () => undefined,
  });
  const splitRes = (await dispatchEffectRuntimeMethod(
    handlers,
    "handoff.fragments.evaluate",
    { operation: "split_handoff_text", text },
  )) as Record<string, unknown>;
  assert.equal(splitRes.ok, true);
  assert.equal(splitRes.unchanged, false);
  assert.deepEqual(splitRes.shards, shards);

  const reassembleRes = (await dispatchEffectRuntimeMethod(
    handlers,
    "handoff.fragments.evaluate",
    { operation: "reassemble_handoff_shards", shard_texts: shards },
  )) as Record<string, unknown>;
  assert.equal(reassembleRes.ok, true);
  assert.equal(reassembleRes.text, text);

  const errorRes = (await dispatchEffectRuntimeMethod(
    handlers,
    "handoff.fragments.evaluate",
    { operation: "reassemble_handoff_shards", shard_texts: [] },
  )) as Record<string, unknown>;
  assert.equal(errorRes.ok, false);
  assert.equal(errorRes.error_code, "missing");
});
