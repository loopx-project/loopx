import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { linkSync, mkdirSync, mkdtempSync, realpathSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import { canonicalAuthoritySha256 } from "../../loopx/control_plane/coordination/authority_store_codec.ts";
import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  scanHistoryJsonlSync,
  streamHistoryDigestSync,
} from "../../loopx/control_plane/quota/execution_loss_closeout.ts";
import { evaluateSemanticUnitVerifierGate } from "../../loopx/control_plane/turn_driver/verifier_hook_contract.ts";

function makeTempDir(t: test.TestContext): string {
  const dir = realpathSync(mkdtempSync(join(tmpdir(), "loopx-quota-io-fc-")));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

const isPosix = process.platform !== "win32";

test("execution_loss_closeout history readers reject dangling symlinks, live symlinks, hard links, directories, and FIFOs", { skip: !isPosix }, t => {
  const dir = makeTempDir(t);
  const outside = join(dir, "outside.jsonl");
  writeFileSync(outside, '{"ok":true}\n', "utf8");

  const dangling = join(dir, "dangling.jsonl");
  symlinkSync(join(dir, "absent.jsonl"), dangling);

  const live = join(dir, "live.jsonl");
  symlinkSync(outside, live);

  const hard = join(dir, "hard.jsonl");
  linkSync(outside, hard);

  const subDir = join(dir, "dir.jsonl");
  mkdirSync(subDir);

  const fifo = join(dir, "pipe.jsonl");
  const mkfifo = spawnSync("mkfifo", [fifo], { encoding: "utf8" });
  assert.equal(mkfifo.status, 0, mkfifo.stderr);

  const cases: readonly [string, RegExp][] = [
    [dangling, /symbolic link/],
    [live, /symbolic link/],
    [hard, /hard link/],
    [subDir, /not a regular file/],
    [fifo, /not a regular file/],
  ];

  for (const [candidate, pattern] of cases) {
    assert.throws(
      () => streamHistoryDigestSync(candidate),
      (err: unknown) =>
        err instanceof EffectRuntimeRequestError &&
        err.code === "execution_loss_commit_unknown" &&
        pattern.test(err.message),
    );
    assert.throws(
      () => scanHistoryJsonlSync(candidate),
      (err: unknown) =>
        err instanceof EffectRuntimeRequestError &&
        err.code === "execution_loss_commit_unknown" &&
        pattern.test(err.message),
    );
  }
});

test("evaluateSemanticUnitVerifierGate rejects FIFO evidence paths without blocking", { skip: !isPosix }, t => {
  const dir = makeTempDir(t);
  const oraclePath = join(dir, "oracle.json");
  const sourcePath = join(dir, "source.json");
  const fifoSummary = join(dir, "summary.fifo");
  writeFileSync(oraclePath, '{"ok":true}\n', "utf8");
  writeFileSync(sourcePath, '{"ok":true}\n', "utf8");
  const mkfifo = spawnSync("mkfifo", [fifoSummary], { encoding: "utf8" });
  assert.equal(mkfifo.status, 0, mkfifo.stderr);

  const id = {
    goal_id: "goal_fifo_1",
    todo_id: "todo_fifo_1",
    parent_epoch_ref: "epoch-fifo-1",
    child_scope_ref: "scope:1",
    candidate_sha: "sha256:" + "b".repeat(64),
    acceptance_digest: canonicalAuthoritySha256({ criteria: [{ id: "R1", required: true }] }),
    verifier_version: "verifier:1",
  };

  const result = evaluateSemanticUnitVerifierGate({
    enabled: true,
    identity: id,
    receipt_ref: "verifier:logical:receipt:fifo",
    overlap: "low",
    open_obligations: false,
    evidence_paths: { "verifier:logical:summary:fifo": fifoSummary },
    receipt: {
      identity: id,
      oracle_evidence_ref: oraclePath,
      source_ref: sourcePath,
      falsification_refs: [],
      verdict: "passed",
      summary_ref: "verifier:logical:summary:fifo",
    },
    evidence_records: [
      { ref: oraclePath, role: "oracle_evidence", identity: id },
      { ref: sourcePath, role: "source", identity: id },
      { ref: "verifier:logical:summary:fifo", role: "summary", identity: id },
    ],
  }, {
    todo_id: "todo_fifo_1",
    context_epoch: "epoch-fifo-1",
    goal_id: "goal_fifo_1",
    has_open_obligations: false,
  });

  assert.equal(result.passed, false);
  assert.equal(result.fallback_reason, "missing_verifier_evidence");
  assert.equal(result.outcome?.action, "KeepRaw");
});
