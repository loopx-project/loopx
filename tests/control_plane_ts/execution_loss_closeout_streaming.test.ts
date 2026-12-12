import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  scanHistoryJsonlSync,
  streamHistoryDigestSync,
} from "../../loopx/control_plane/quota/execution_loss_closeout.ts";

function makeTempDir(t: test.TestContext): string {
  const dir = mkdtempSync(join(tmpdir(), "loopx-elc-stream-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

test("streamHistoryDigestSync and scanHistoryJsonlSync match full-buffer semantics across 256 KiB multi-byte UTF-8 boundaries", t => {
  const dir = makeTempDir(t);
  const missing = join(dir, "missing.jsonl");
  const emptyDigest = createHash("sha256").digest("hex");

  assert.equal(streamHistoryDigestSync(missing), emptyDigest);
  assert.deepEqual(scanHistoryJsonlSync(missing), { digest: emptyDigest, matches: [] });

  const file = join(dir, "index.jsonl");
  // Place a 3-byte UTF-8 character across the exact 256 KiB chunk boundary
  const targetOffset = 256 * 1024 - 1;
  const prefix = `${JSON.stringify({ seq: 0, text: "a".repeat(targetOffset - 24) })}\n`;
  const boundaryRow = {
    seq: 1,
    settlement_identity: { effect_id: "goal:agent:todo_match:t1" },
    note: "跨块边界中文内容🎉",
  };
  const thirdRow = {
    seq: 2,
    settlement_identity: { effect_id: "goal:agent:todo_other:t2" },
    note: "crlf-row",
  };
  const payload =
    `${prefix}` +
    `${JSON.stringify(boundaryRow)}\n` +
    `\n` +
    `${JSON.stringify(thirdRow)}\r\n` +
    `${JSON.stringify({ seq: 3, filler: "z".repeat(300 * 1024) })}\n`;
  writeFileSync(file, payload, "utf8");

  const expectedDigest = createHash("sha256").update(Buffer.from(payload, "utf8")).digest("hex");
  assert.equal(streamHistoryDigestSync(file), expectedDigest);

  const scanned = scanHistoryJsonlSync(
    file,
    row => (row.settlement_identity as { effect_id?: string } | undefined)?.effect_id === "goal:agent:todo_match:t1",
  );
  assert.equal(scanned.digest, expectedDigest);
  assert.deepEqual(scanned.matches, [boundaryRow]);
});

test("scanHistoryJsonlSync preserves error precedence: incomplete tail before malformed line, and rejects malformed/non-object rows", t => {
  const dir = makeTempDir(t);

  // Incomplete tail takes precedence even when an earlier line is malformed JSON
  const doublyCorrupt = join(dir, "doubly-corrupt.jsonl");
  writeFileSync(doublyCorrupt, `not-json\n{"ok":true}`, "utf8");
  assert.throws(
    () => scanHistoryJsonlSync(doublyCorrupt),
    (err: unknown) =>
      err instanceof EffectRuntimeRequestError &&
      err.code === "execution_loss_commit_unknown" &&
      err.message.includes("incomplete history tail"),
  );

  // Malformed JSON row with valid trailing LF
  const malformed = join(dir, "malformed.jsonl");
  writeFileSync(malformed, `{"ok":true}\n{broken\n`, "utf8");
  assert.throws(
    () => scanHistoryJsonlSync(malformed),
    (err: unknown) =>
      err instanceof EffectRuntimeRequestError &&
      err.code === "execution_loss_commit_unknown" &&
      err.message.includes("malformed history"),
  );

  // Non-object JSON row with valid trailing LF
  const nonObject = join(dir, "non-object.jsonl");
  writeFileSync(nonObject, `[1, 2, 3]\n`, "utf8");
  assert.throws(
    () => scanHistoryJsonlSync(nonObject),
    (err: unknown) =>
      err instanceof EffectRuntimeRequestError &&
      err.code === "execution_loss_commit_unknown" &&
      err.message.includes("malformed history"),
  );
});
