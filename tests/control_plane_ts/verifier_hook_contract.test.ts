import { strict as assert } from "node:assert";
import test from "node:test";
import {createHash} from "node:crypto";
import {chmodSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";

import {
  evaluateSemanticUnitVerifierGate,
  negotiateVerifierHooks,
  normalizeExternalVerifierScopeReceipt,
  recommendVerifiedClose,
  validateReplayedSemanticUnitVerifierGate,
  type VerifiedCloseReader,
  type VerifiedCloseRequest,
  type VerifiedScopeEvidence,
  type VerifierHookEvent,
  type VerifierScopeReceipt,
} from "../../loopx/control_plane/turn_driver/verifier_hook_contract.ts";
import {canonicalAuthoritySha256} from "../../loopx/control_plane/coordination/authority_store_codec.ts";
import {capturedContextSelection} from "../../loopx/control_plane/quota/context_selection.ts";

const l1 = { session_lineage: true, boundary_context: true };
const l2 = { ...l1, milestone_observation: true, isolated_subscope: true, verified_return: true };

test("enabled negotiation uses observed capabilities and never infers pre-tool opt-in", () => {
  const policy = { enabled: true };
  assert.equal(negotiateVerifierHooks({ enabled: false, pre_tool_use: true }, l2), null);
  assert.deepEqual(negotiateVerifierHooks(policy), { tier: "L0", pre_tool_use: false });
  assert.deepEqual(negotiateVerifierHooks(policy, { ...l2, session_lineage: false }),
    { tier: "L0", pre_tool_use: false });
  assert.deepEqual(negotiateVerifierHooks(policy, l1), { tier: "L1", pre_tool_use: false });
  assert.deepEqual(negotiateVerifierHooks(policy, { ...l2, verified_return: false }),
    { tier: "L1", pre_tool_use: false });
  assert.deepEqual(negotiateVerifierHooks(policy, { ...l2, pre_tool_use: true }),
    { tier: "L2", pre_tool_use: false });
  assert.deepEqual(negotiateVerifierHooks({ ...policy, pre_tool_use: true }, l2),
    { tier: "L2", pre_tool_use: false });
  assert.deepEqual(negotiateVerifierHooks({ ...policy, pre_tool_use: true }, { ...l2, pre_tool_use: true }),
    { tier: "L2", pre_tool_use: true });
});

const acceptanceR1 = canonicalAuthoritySha256({ criteria: [{ id: "R1", required: true }] });
const acceptanceR2 = canonicalAuthoritySha256({ criteria: [{ id: "R1", required: true }, { id: "R2", required: true }] });
const identity = {
  goal_id: "goal", todo_id: "todo", parent_epoch_ref: "epoch:9", child_scope_ref: "scope:3",
  candidate_sha: "sha256:" + "a".repeat(64), acceptance_digest: acceptanceR1, verifier_version: "verifier:4",
};
const request: VerifiedCloseRequest = {
  identity, receipt_ref: "receipt:21", overlap: "low", open_obligations: false,
};
const source = {
  identity, oracle_evidence_ref: "oracle:result", yardstick_evidence_ref: "probe:result",
  source_ref: "capture:raw-child", falsification_refs: ["finding:invalid-shortcut"],
};

const passed = { ...source, verdict: "passed", summary_ref: "capture:child-receipt" } as const;
const evidence = new Map<string, VerifiedScopeEvidence>([
  [source.oracle_evidence_ref, { ref: source.oracle_evidence_ref, role: "oracle_evidence", identity }],
  [source.source_ref, { ref: source.source_ref, role: "source", identity }],
  [passed.summary_ref, { ref: passed.summary_ref, role: "summary", identity }],
  ["oracle:counterexample", { ref: "oracle:counterexample", role: "counterexample", identity }],
]);
function authority(
  receipt?: VerifierScopeReceipt,
  readEvidence: VerifiedCloseReader["readEvidence"] = ref => evidence.get(ref),
): VerifiedCloseReader {
  return {
    readReceipt(ref) {
      assert.equal(ref, request.receipt_ref);
      return receipt;
    },
    readEvidence,
  };
}

test("verified return resolves the named oracle receipt and stages the exact source reference", () => {
  const result = recommendVerifiedClose(request, authority(passed));
  assert.deepEqual(result, {
    action: "FoldToReceipt", receipt_ref: "receipt:21",
    source_ref: "capture:raw-child", summary_ref: "capture:child-receipt",
  });
});

test("matching candidate and acceptance identifiers must still identify immutable content", () => {
  const cases: readonly ["candidate_sha" | "acceptance_digest", readonly string[]][] = [
    ["candidate_sha", ["main", "candidate:26", "a".repeat(64),
      "sha256:" + "a".repeat(63), "sha256:" + "g".repeat(64), "sha256:" + "A".repeat(64)]],
    ["acceptance_digest", ["main", "R1", "sha256:" + "a".repeat(64),
      "a".repeat(63), "g".repeat(64), "A".repeat(64)]],
  ];
  for (const [field, malformed] of cases) {
    for (const digest of malformed) {
      const invalid = { ...identity, [field]: digest };
      const reads: string[] = [];
      const reader = {
        readReceipt(ref: string): VerifierScopeReceipt {
          reads.push(ref);
          return { ...passed, identity: invalid };
        },
        readEvidence(ref: string): VerifiedScopeEvidence | undefined {
          reads.push(ref);
          const record = evidence.get(ref);
          return record && { ...record, identity: invalid };
        },
      };
      assert.deepEqual(recommendVerifiedClose({ ...request, identity: invalid }, reader),
        { action: "KeepRaw" }, `${field}:${digest}`);
      assert.deepEqual(reads, [], `${field}:${digest}`);
    }
  }
});

test("open, overlapping, unknown and mismatched work stays raw", () => {
  for (const variant of [
    { ...request, overlap: "high" as const },
    { ...request, overlap: "unknown" as const },
    { ...request, open_obligations: true },
  ]) {
    assert.deepEqual(recommendVerifiedClose(variant, authority(passed)), { action: "KeepRaw" });
  }
  const missingObligations = { ...request, open_obligations: undefined } as unknown as VerifiedCloseRequest;
  assert.deepEqual(recommendVerifiedClose(missingObligations, authority(passed)), { action: "KeepRaw" });
  for (const key of Object.keys(identity) as (keyof typeof identity)[]) {
    const different = key === "candidate_sha"
      ? "sha256:" + "b".repeat(64)
      : key === "acceptance_digest"
        ? "b".repeat(64)
        : "different";
    const mismatch = { ...identity, [key]: different };
    assert.deepEqual(recommendVerifiedClose(request, authority({ ...passed, identity: mismatch })),
      { action: "KeepRaw" });
  }
  assert.deepEqual(recommendVerifiedClose(request, authority()), { action: "KeepRaw" });
  assert.deepEqual(recommendVerifiedClose(request, authority({ ...source, verdict: "unknown" })),
    { action: "KeepRaw" });
  assert.deepEqual(recommendVerifiedClose(request, authority({
    ...source, verdict: "failed", counterexample_ref: "oracle:counterexample",
  })), { action: "KeepRaw", counterexample_ref: "oracle:counterexample" });
});

test("the verifier, raw source and compact result must each remain readable", () => {
  for (const field of ["oracle_evidence_ref", "source_ref", "summary_ref"] as const) {
    for (const ref of ["", "  ", "capture:unavailable"]) {
      const result = recommendVerifiedClose(request, authority({ ...passed, [field]: ref }));
      assert.deepEqual(result, { action: "KeepRaw" }, field);
    }
  }
  assert.deepEqual(recommendVerifiedClose({ ...request, receipt_ref: "" }, authority(passed)),
    { action: "KeepRaw" });
  assert.deepEqual(recommendVerifiedClose(request, authority({
    ...source, verdict: "failed", counterexample_ref: "capture:unavailable",
  })), { action: "KeepRaw" });
});

test("readable evidence must match the recorded role, reference and exact work scope", () => {
  for (const receipt of [
    { ...passed, source_ref: passed.summary_ref, summary_ref: passed.source_ref },
    { ...passed, oracle_evidence_ref: passed.summary_ref },
    { ...passed, source_ref: passed.oracle_evidence_ref },
  ]) {
    assert.deepEqual(recommendVerifiedClose(request, authority(receipt)), { action: "KeepRaw" });
  }
  for (const ref of [passed.oracle_evidence_ref, passed.source_ref, passed.summary_ref]) {
    for (const field of Object.keys(identity) as (keyof typeof identity)[]) {
      const scopedReader = (key: string) => {
        const record = evidence.get(key);
        return record && key === ref
          ? { ...record, identity: { ...identity, [field]: "another-scope" } }
          : record;
      };
      assert.deepEqual(recommendVerifiedClose(request, authority(passed, scopedReader)), { action: "KeepRaw" });
    }
  }
  assert.deepEqual(recommendVerifiedClose(request, authority(passed, ref => {
    const record = evidence.get(ref);
    return record && ref === passed.source_ref ? { ...record, ref: "another-source" } : record;
  })), { action: "KeepRaw" });
  assert.deepEqual(recommendVerifiedClose(request, authority({
    ...source, verdict: "failed", counterexample_ref: passed.summary_ref,
  })), { action: "KeepRaw" });
});

test("files missing, unreadable or wrong-kind at receipt or evidence readers preserve raw scope", async (t) => {
  const directory = mkdtempSync(join(tmpdir(), "loopx-verifier-hook-"));
  const protectedPaths: string[] = [];
  t.after(() => {
    for (const target of protectedPaths) {
      try {
        chmodSync(target, 0o600);
      } catch {
        // Best-effort restore before directory cleanup.
      }
    }
    rmSync(directory, { recursive: true, force: true });
  });
  const readJsonFile = <T>(filePath: string): T => JSON.parse(readFileSync(filePath, "utf8")) as T;
  const readMissingFile = (): never => readJsonFile(join(directory, "unavailable.json"));
  const subDir = join(directory, "record-dir");
  mkdirSync(subDir);
  const regularFile = join(directory, "regular-file.txt");
  writeFileSync(regularFile, "not-a-directory", "utf8");
  const wrongKindParentPath = join(regularFile, "entry.json");
  const lockedReceiptFile = join(directory, "locked-receipt.json");
  const lockedEvidenceFile = join(directory, "locked-evidence.json");
  writeFileSync(lockedReceiptFile, JSON.stringify(passed), "utf8");
  writeFileSync(lockedEvidenceFile, JSON.stringify(evidence.get(passed.source_ref)), "utf8");

  const runReadBackCounterfactual = (label: string, path: string): void => {
    assert.deepEqual(recommendVerifiedClose(request, {
      readReceipt: () => readJsonFile<VerifierScopeReceipt>(path),
      readEvidence: () => assert.fail(`evidence read after receipt became unavailable (${label})`),
    }), { action: "KeepRaw" }, `receipt ${label}`);
    for (const ref of [passed.oracle_evidence_ref, passed.source_ref, passed.summary_ref]) {
      assert.deepEqual(recommendVerifiedClose(request, authority(passed, key =>
        key === ref ? readJsonFile<VerifiedScopeEvidence>(path) : evidence.get(key),
      )), { action: "KeepRaw" }, `evidence ${ref} (${label})`);
    }
    const failed = { ...source, verdict: "failed", counterexample_ref: "oracle:counterexample" } as const;
    assert.deepEqual(recommendVerifiedClose(request, authority(failed, key =>
      key === "oracle:counterexample" ? readJsonFile<VerifiedScopeEvidence>(path) : evidence.get(key),
    )), { action: "KeepRaw" }, `counterexample ${label}`);
  };

  await t.test("a missing receipt short-circuits all evidence reads", () => {
    assert.deepEqual(recommendVerifiedClose(request, {
      readReceipt: readMissingFile,
      readEvidence: () => assert.fail("evidence read after receipt disappeared"),
    }), { action: "KeepRaw" });
  });
  await t.test("a missing required evidence file or counterexample retains the raw scope", () => {
    for (const ref of [passed.oracle_evidence_ref, passed.source_ref, passed.summary_ref]) {
      assert.deepEqual(recommendVerifiedClose(request, authority(passed, key =>
        key === ref ? readMissingFile() : evidence.get(key),
      )), { action: "KeepRaw" }, ref);
    }
    const failed = { ...source, verdict: "failed", counterexample_ref: "oracle:counterexample" } as const;
    assert.deepEqual(recommendVerifiedClose(request, authority(failed, readMissingFile)), { action: "KeepRaw" });
  });
  await t.test("wrong-kind directory and non-directory paths (EISDIR / ENOTDIR) keep raw scope", () => {
    runReadBackCounterfactual("EISDIR", subDir);
    runReadBackCounterfactual("ENOTDIR", wrongKindParentPath);
  });
  await t.test("permission-denied receipt and evidence files (EACCES) keep raw scope while readable files fold", () => {
    const readableOracle = join(directory, "ok-oracle.json");
    const readableSource = join(directory, "ok-source.json");
    const readableSummary = join(directory, "ok-summary.json");
    writeFileSync(readableOracle, JSON.stringify(evidence.get(passed.oracle_evidence_ref)), "utf8");
    writeFileSync(readableSource, JSON.stringify(evidence.get(passed.source_ref)), "utf8");
    writeFileSync(readableSummary, JSON.stringify(evidence.get(passed.summary_ref)), "utf8");
    const fileBackedMap = new Map([
      [passed.oracle_evidence_ref, readableOracle],
      [passed.source_ref, readableSource],
      [passed.summary_ref, readableSummary],
    ]);
    assert.deepEqual(recommendVerifiedClose(request, {
      readReceipt: () => readJsonFile<VerifierScopeReceipt>(lockedReceiptFile),
      readEvidence: ref => {
        const target = fileBackedMap.get(ref);
        return target ? readJsonFile<VerifiedScopeEvidence>(target) : undefined;
      },
    }), {
      action: "FoldToReceipt",
      receipt_ref: "receipt:21",
      source_ref: passed.source_ref,
      summary_ref: passed.summary_ref,
    });

    if (typeof process.getuid === "function" && process.getuid() === 0) {
      t.skip("root bypasses POSIX chmod 0o000 EACCES restrictions");
      return;
    }
    chmodSync(lockedReceiptFile, 0o000);
    chmodSync(lockedEvidenceFile, 0o000);
    protectedPaths.push(lockedReceiptFile, lockedEvidenceFile);
    assert.throws(
      () => readFileSync(lockedReceiptFile, "utf8"),
      error => error instanceof Error && "code" in error && error.code === "EACCES",
    );
    runReadBackCounterfactual("EACCES-receipt", lockedReceiptFile);
    runReadBackCounterfactual("EACCES-evidence", lockedEvidenceFile);
  });
});

test("unexpected authority reader and parse errors remain observable", () => {
  const directory = mkdtempSync(join(tmpdir(), "loopx-verifier-parse-"));
  try {
    const corruptFile = join(directory, "corrupt.json");
    writeFileSync(corruptFile, "{invalid-json", "utf8");
    const readCorrupt = (): never => JSON.parse(readFileSync(corruptFile, "utf8")) as never;
    for (const reader of [
      { readReceipt: readCorrupt, readEvidence: () => assert.fail("evidence read after parse failure") },
      authority(passed, readCorrupt),
    ]) {
      assert.throws(() => recommendVerifiedClose(request, reader), error => error instanceof SyntaxError);
    }

    const failure = new TypeError("invalid authority record");
    const fail = (): never => { throw failure; };
    for (const reader of [
      { readReceipt: fail, readEvidence: () => assert.fail("evidence read after unexpected failure") },
      authority(passed, fail),
    ]) {
      assert.throws(() => recommendVerifiedClose(request, reader), error => error === failure);
    }
  } finally {
    rmSync(directory, { recursive: true, force: true });
  }
});

test("matching blank identity fields do not authorize a receipt read", () => {
  const reader = {
    readReceipt: () => assert.fail("invalid identity reached receipt authority"),
    readEvidence: () => assert.fail("invalid identity reached evidence authority"),
  };
  for (const field of Object.keys(identity) as (keyof typeof identity)[]) {
    const invalid = { ...identity, [field]: "  " };
    assert.deepEqual(recommendVerifiedClose({ ...request, identity: invalid }, reader), { action: "KeepRaw" });
  }
});

test("startup and recovery use the same captured C1 Goal boundary", () => {
  const context = { goal_boundary: {
    rule: "stay_in_scope_or_stop", write_scope: ["candidate"], stop_condition: "Stop before publishing.",
  } };
  const captureSha256 = createHash("sha256").update(JSON.stringify(context)).digest("hex");
  const boundary = { capture_sha256: captureSha256, pointer: "/goal_boundary" } as const;
  const start: Extract<VerifierHookEvent, {boundary: "start"}> = {
    boundary: "start", goal_id: "goal", todo_id: "todo", session_ref: "session",
    epoch_ref: "before-compact",
    view: {
      objective: "Verify the selected delivery.", acceptance_refs: ["acceptance:1"],
      goal_boundary_ref: boundary, verifier: { oracle_ref: "oracle:1", verifier_version: "v1" },
      falsification_refs: [],
    },
  };
  const recovery: typeof start = { ...start, epoch_ref: "after-compact" };
  for (const event of [start, recovery]) {
    const ref = event.view.goal_boundary_ref;
    assert.equal(ref.capture_sha256, captureSha256);
    const read = capturedContextSelection({context, select: [ref.pointer]});
    assert.deepEqual(read.selections, [{pointer: "/goal_boundary", path: ["goal_boundary"]}]);
  }
  assert.throws(() => capturedContextSelection({context: {}, select: [boundary.pointer]}),
    /pointer does not exist/);
});

test("acceptance revision drift R1 -> R2 forces KeepRaw against identical file-backed receipt while R1 folds", () => {
  const directory = mkdtempSync(join(tmpdir(), "loopx-verifier-acceptance-"));
  const protectedPaths: string[] = [];
  try {
    const receiptPath = join(directory, "receipt.json");
    const oraclePath = join(directory, "oracle.json");
    const sourcePath = join(directory, "source.json");
    const summaryPath = join(directory, "summary.json");
    writeFileSync(receiptPath, JSON.stringify(passed), "utf8");
    writeFileSync(oraclePath, JSON.stringify(evidence.get(passed.oracle_evidence_ref)), "utf8");
    writeFileSync(sourcePath, JSON.stringify(evidence.get(passed.source_ref)), "utf8");
    writeFileSync(summaryPath, JSON.stringify(evidence.get(passed.summary_ref)), "utf8");
    const filePaths = new Map([
      [passed.oracle_evidence_ref, oraclePath],
      [passed.source_ref, sourcePath],
      [passed.summary_ref, summaryPath],
    ]);
    const fileReader: VerifiedCloseReader = {
      readReceipt: ref => (ref === request.receipt_ref ? JSON.parse(readFileSync(receiptPath, "utf8")) : undefined),
      readEvidence: ref => {
        const target = filePaths.get(ref);
        return target ? JSON.parse(readFileSync(target, "utf8")) : undefined;
      },
    };

    assert.deepEqual(recommendVerifiedClose(request, fileReader), {
      action: "FoldToReceipt",
      receipt_ref: request.receipt_ref,
      source_ref: passed.source_ref,
      summary_ref: passed.summary_ref,
    });

    // Only Goal acceptance changes (R1 -> R2); candidate, other 5 fields and verifier_version remain identical.
    assert.notEqual(acceptanceR1, acceptanceR2);
    assert.deepEqual(
      recommendVerifiedClose({ ...request, identity: { ...identity, acceptance_digest: acceptanceR2 } }, fileReader),
      { action: "KeepRaw" },
    );

    // Control 1: verifier_version mismatch still returns KeepRaw.
    assert.deepEqual(
      recommendVerifiedClose({ ...request, identity: { ...identity, verifier_version: "verifier:5" } }, fileReader),
      { action: "KeepRaw" },
    );

    // Control 2: EACCES unreadable receipt still returns KeepRaw rather than folding.
    if (typeof process.getuid !== "function" || process.getuid() !== 0) {
      chmodSync(receiptPath, 0o000);
      protectedPaths.push(receiptPath);
      const unavailableFsReader: VerifiedCloseReader = {
        readReceipt: () => {
          try {
            return JSON.parse(readFileSync(receiptPath, "utf8"));
          } catch (error) {
            if (error instanceof Error && "code" in error && error.code === "EACCES") return undefined;
            throw error;
          }
        },
        readEvidence: fileReader.readEvidence,
      };
      assert.deepEqual(recommendVerifiedClose(request, unavailableFsReader), { action: "KeepRaw" });
    }
  } finally {
    for (const target of protectedPaths) {
      try { chmodSync(target, 0o600); } catch {}
    }
    rmSync(directory, { recursive: true, force: true });
  }
});

test("external domain operator verdict normalizes by VerifiedScopeIdentity with zero domain_state leak", () => {
  const privateOrder = "order-secret-alpha-99";
  const privateStore = "postgresql:0123456789abcdef0123456789abcdef";
  const refs = {
    receipt_ref: "verifier:byoc:receipt:1",
    oracle_evidence_ref: "verifier:byoc:oracle:1",
    source_ref: "capture:raw-scope:1",
    summary_ref: "capture:summary:1",
    counterexample_ref: "verifier:byoc:counterexample:1",
  };

  // 1. Passed external operator output (wrapped in extension run receipt with extra private fields) -> passed VerifierScopeReceipt
  const passedNorm = normalizeExternalVerifierScopeReceipt({
    identity,
    provider_result: {
      schema_version: "loopx_extension_run_receipt_v0",
      ok: true,
      provider_result: {
        schema_version: "byoc_domain_operator_example_v0",
        ok: true,
        accepted: true,
        candidate_sha: identity.candidate_sha,
        checks: { shape: "passed", store_binding: "passed", allocation: "passed" },
        domain_state: { order: privateOrder, store_identity: privateStore, requested: 5, reserved: 10 },
      },
    },
    evidence_refs: refs,
  });
  assert.equal(passedNorm.ok, true);
  assert.equal(passedNorm.verdict, "passed");
  assert.equal(passedNorm.reason, null);
  const serializedPassed = JSON.stringify(passedNorm);
  assert.equal(serializedPassed.includes(privateOrder), false);
  assert.equal(serializedPassed.includes(privateStore), false);
  assert.equal(serializedPassed.includes("domain_state"), false);

  const normalizedReceipt = passedNorm.receipt as unknown as VerifierScopeReceipt;
  const normalizedEvidence = new Map(
    (passedNorm.evidence_records as unknown as VerifiedScopeEvidence[]).map(item => [item.ref, item]),
  );
  assert.deepEqual(
    recommendVerifiedClose(
      { identity, receipt_ref: refs.receipt_ref, overlap: "low", open_obligations: false },
      {
        readReceipt: ref => (ref === refs.receipt_ref ? normalizedReceipt : undefined),
        readEvidence: ref => normalizedEvidence.get(ref),
      },
    ),
    {
      action: "FoldToReceipt",
      receipt_ref: refs.receipt_ref,
      source_ref: refs.source_ref,
      summary_ref: refs.summary_ref,
    },
  );

  // 2. Failed atomic check (allocation=failed) -> failed verdict with check falsification ref & counterexample_ref
  const failedNorm = normalizeExternalVerifierScopeReceipt({
    identity,
    provider_result: {
      schema_version: "byoc_domain_operator_example_v0",
      ok: true,
      accepted: false,
      candidate_sha: identity.candidate_sha,
      checks: { shape: "passed", store_binding: "passed", allocation: "failed" },
    },
    evidence_refs: refs,
  });
  assert.equal(failedNorm.ok, true);
  assert.equal(failedNorm.verdict, "failed");
  assert.deepEqual((failedNorm.receipt as Record<string, unknown>).falsification_refs, ["check:allocation"]);
  const failedReceipt = failedNorm.receipt as unknown as VerifierScopeReceipt;
  const failedEvidence = new Map(
    (failedNorm.evidence_records as unknown as VerifiedScopeEvidence[]).map(item => [item.ref, item]),
  );
  assert.deepEqual(
    recommendVerifiedClose(
      { identity, receipt_ref: refs.receipt_ref, overlap: "low", open_obligations: false },
      {
        readReceipt: ref => (ref === refs.receipt_ref ? failedReceipt : undefined),
        readEvidence: ref => failedEvidence.get(ref),
      },
    ),
    { action: "KeepRaw", counterexample_ref: refs.counterexample_ref },
  );

  // 3. Atomic verifier tree rejects unavailable checks, candidate_sha mismatch, and provider_unavailable
  const unavailableCheck = normalizeExternalVerifierScopeReceipt({
    identity,
    provider_result: {
      ok: true,
      accepted: true,
      candidate_sha: identity.candidate_sha,
      checks: { shape: "passed", store_binding: "unavailable" },
    },
    evidence_refs: refs,
  });
  assert.equal(unavailableCheck.verdict, "unknown");
  assert.equal(unavailableCheck.reason, "incomplete_verifier_checks");

  const shaMismatch = normalizeExternalVerifierScopeReceipt({
    identity,
    provider_result: {
      ok: true,
      accepted: true,
      candidate_sha: "sha256:" + "f".repeat(64),
      checks: { shape: "passed" },
    },
    evidence_refs: refs,
  });
  assert.equal(shaMismatch.verdict, "unknown");
  assert.equal(shaMismatch.reason, "candidate_sha_mismatch");

  const providerErr = normalizeExternalVerifierScopeReceipt({
    identity,
    provider_result: { ok: false, error: "store_binding_unavailable" },
    evidence_refs: refs,
  });
  assert.equal(providerErr.verdict, "unknown");
  assert.equal(providerErr.reason, "provider_unavailable");
});

test("evaluate and validateReplayed enforce live file readability when summary disappears before delivery", () => {
  const dir = mkdtempSync(join(tmpdir(), "loopx-vg-live-readback-"));
  try {
    const receiptPath = join(dir, "receipt.json");
    const oraclePath = join(dir, "oracle.json");
    const sourcePath = join(dir, "raw-source.json");
    const summaryPath = join(dir, "summary.md");
    for (const p of [receiptPath, oraclePath, sourcePath, summaryPath]) {
      writeFileSync(p, "{\"ok\":true}\n", "utf8");
    }
    const id = {
      goal_id: "goal_live_1",
      todo_id: "todo_live_1",
      parent_epoch_ref: "epoch-live-1",
      child_scope_ref: "scope:live:1",
      candidate_sha: "sha256:" + "d".repeat(64),
      acceptance_digest: "a".repeat(64),
      verifier_version: "verifier:live:v1",
    };
    const gate = {
      enabled: true,
      identity: id,
      receipt_ref: receiptPath,
      overlap: "low",
      open_obligations: false,
      receipt: {
        identity: id,
        oracle_evidence_ref: oraclePath,
        source_ref: sourcePath,
        falsification_refs: [],
        verdict: "passed",
        summary_ref: summaryPath,
      },
      evidence_records: [
        { ref: oraclePath, role: "oracle_evidence", identity: id },
        { ref: sourcePath, role: "source", identity: id },
        { ref: summaryPath, role: "summary", identity: id },
      ],
    };

    const evalOk = evaluateSemanticUnitVerifierGate(gate, {
      todo_id: "todo_live_1",
      context_epoch: "epoch-live-1",
      goal_id: "goal_live_1",
      has_open_obligations: false,
    });
    assert.equal(evalOk.passed, true);
    assert.equal(evalOk.outcome?.action, "FoldToReceipt");

    const cachedFold = {
      operator: "FoldToReceipt",
      todo_id: "todo_live_1",
      context_epoch: "epoch-live-1",
      verifier_gate: evalOk.outcome,
    };
    const beforeDelete = validateReplayedSemanticUnitVerifierGate({
      cached_fold: cachedFold,
      verifier_gate: { enabled: true },
      context: {
        todo_id: "todo_live_1",
        context_epoch: "epoch-live-1",
        goal_id: "goal_live_1",
        has_open_obligations: false,
      },
      mode: "next_turn_projection",
    });
    assert.equal(beforeDelete.valid, true);

    rmSync(summaryPath);
    const afterDelete = validateReplayedSemanticUnitVerifierGate({
      cached_fold: cachedFold,
      verifier_gate: { enabled: true },
      context: {
        todo_id: "todo_live_1",
        context_epoch: "epoch-live-1",
        goal_id: "goal_live_1",
        has_open_obligations: false,
      },
      mode: "next_turn_projection",
    });
    assert.equal(afterDelete.valid, false);
    assert.equal(afterDelete.fallback_reason, "missing_verifier_evidence");
    assert.equal(afterDelete.outcome?.action, "KeepRaw");
    assert.equal(afterDelete.outcome?.summary_ref, null);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("malformed file:// URIs fail closed and never bypass disk readability checks", () => {
  const dir = mkdtempSync(join(tmpdir(), "loopx-vg-bad-file-uri-"));
  try {
    const receiptPath = join(dir, "receipt.json");
    const oraclePath = join(dir, "oracle.json");
    const sourcePath = join(dir, "raw-source.json");
    const summaryPath = join(dir, "summary.md");
    for (const p of [receiptPath, oraclePath, sourcePath, summaryPath]) {
      writeFileSync(p, "{\"ok\":true}\n", "utf8");
    }
    const id = {
      goal_id: "goal_uri_1",
      todo_id: "todo_uri_1",
      parent_epoch_ref: "epoch-uri-1",
      child_scope_ref: "scope:uri:1",
      candidate_sha: "sha256:" + "e".repeat(64),
      acceptance_digest: "b".repeat(64),
      verifier_version: "verifier:uri:v1",
    };

    for (const badUri of ["file://remote-host/tmp/summary.md", "file:///%zz/invalid.md", "FILE://remote-host/bad.md"]) {
      const directBadSummary = evaluateSemanticUnitVerifierGate({
        enabled: true,
        identity: id,
        receipt_ref: receiptPath,
        overlap: "low",
        open_obligations: false,
        receipt: {
          identity: id,
          oracle_evidence_ref: oraclePath,
          source_ref: sourcePath,
          falsification_refs: [],
          verdict: "passed",
          summary_ref: badUri,
        },
        evidence_records: [
          { ref: oraclePath, role: "oracle_evidence", identity: id },
          { ref: sourcePath, role: "source", identity: id },
          { ref: badUri, role: "summary", identity: id },
        ],
      }, {
        todo_id: "todo_uri_1",
        context_epoch: "epoch-uri-1",
        goal_id: "goal_uri_1",
        has_open_obligations: false,
      });
      assert.equal(directBadSummary.passed, false);
      assert.equal(directBadSummary.fallback_reason, "missing_verifier_evidence");
      assert.equal(directBadSummary.outcome?.action, "KeepRaw");

      const directBadReceipt = evaluateSemanticUnitVerifierGate({
        enabled: true,
        identity: id,
        receipt_ref: badUri,
        overlap: "low",
        open_obligations: false,
        receipt: {
          identity: id,
          oracle_evidence_ref: oraclePath,
          source_ref: sourcePath,
          falsification_refs: [],
          verdict: "passed",
          summary_ref: summaryPath,
        },
        evidence_records: [
          { ref: oraclePath, role: "oracle_evidence", identity: id },
          { ref: sourcePath, role: "source", identity: id },
          { ref: summaryPath, role: "summary", identity: id },
        ],
      }, {
        todo_id: "todo_uri_1",
        context_epoch: "epoch-uri-1",
        goal_id: "goal_uri_1",
        has_open_obligations: false,
      });
      assert.equal(directBadReceipt.passed, false);
      assert.equal(directBadReceipt.fallback_reason, "missing_verifier_receipt");
      assert.equal(directBadReceipt.outcome?.action, "KeepRaw");

      const mappedBadSummary = evaluateSemanticUnitVerifierGate({
        enabled: true,
        identity: id,
        receipt_ref: "verifier:logical:receipt:uri",
        overlap: "low",
        open_obligations: false,
        evidence_paths: { "verifier:logical:summary:uri": badUri },
        receipt: {
          identity: id,
          oracle_evidence_ref: oraclePath,
          source_ref: sourcePath,
          falsification_refs: [],
          verdict: "passed",
          summary_ref: "verifier:logical:summary:uri",
        },
        evidence_records: [
          { ref: oraclePath, role: "oracle_evidence", identity: id },
          { ref: sourcePath, role: "source", identity: id },
          { ref: "verifier:logical:summary:uri", role: "summary", identity: id },
        ],
      }, {
        todo_id: "todo_uri_1",
        context_epoch: "epoch-uri-1",
        goal_id: "goal_uri_1",
        has_open_obligations: false,
      });
      assert.equal(mappedBadSummary.passed, false);
      assert.equal(mappedBadSummary.fallback_reason, "missing_verifier_evidence");
      assert.equal(mappedBadSummary.outcome?.action, "KeepRaw");
    }
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("implicit relative refs resolved via evidence_base_dir persist into evidence_paths for Turn 2 and scope downstream evidence_paths", () => {
  const dir = mkdtempSync(join(tmpdir(), "loopx-vg-rel-basedir-"));
  const otherDir = mkdtempSync(join(tmpdir(), "loopx-vg-other-todo-"));
  try {
    const receiptPath = join(dir, "receipt.json");
    const oraclePath = join(dir, "oracle.json");
    const sourcePath = join(dir, "raw-source.json");
    const summaryPath = join(dir, "summary.md");
    for (const p of [receiptPath, oraclePath, sourcePath, summaryPath]) {
      writeFileSync(p, "{\"ok\":true}\n", "utf8");
    }
    const id = {
      goal_id: "goal_rel_1",
      todo_id: "todo_rel_1",
      parent_epoch_ref: "epoch-rel-1",
      child_scope_ref: "scope:rel:1",
      candidate_sha: "sha256:" + "c".repeat(64),
      acceptance_digest: "a".repeat(64),
      verifier_version: "verifier:rel:v1",
    };

    const evalRel = evaluateSemanticUnitVerifierGate({
      enabled: true,
      evidence_base_dir: dir,
      identity: id,
      receipt_ref: "./receipt.json",
      overlap: "low",
      open_obligations: false,
      receipt: {
        identity: id,
        oracle_evidence_ref: "./oracle.json",
        source_ref: "./raw-source.json",
        falsification_refs: [],
        verdict: "passed",
        summary_ref: "./summary.md",
      },
      evidence_records: [
        { ref: "./oracle.json", role: "oracle_evidence", identity: id },
        { ref: "./raw-source.json", role: "source", identity: id },
        { ref: "./summary.md", role: "summary", identity: id },
      ],
    }, {
      todo_id: "todo_rel_1",
      context_epoch: "epoch-rel-1",
      goal_id: "goal_rel_1",
      has_open_obligations: false,
    });
    assert.equal(evalRel.passed, true);
    assert.equal(evalRel.outcome?.action, "FoldToReceipt");
    const persistedPaths = evalRel.outcome?.evidence_paths as Record<string, string> | undefined;
    assert.equal(persistedPaths?.["./receipt.json"], receiptPath);
    assert.equal(persistedPaths?.["./oracle.json"], oraclePath);
    assert.equal(persistedPaths?.["./raw-source.json"], sourcePath);
    assert.equal(persistedPaths?.["./summary.md"], summaryPath);

    const cachedFold = {
      operator: "FoldToReceipt",
      todo_id: "todo_rel_1",
      context_epoch: "epoch-rel-1",
      verifier_gate: evalRel.outcome,
    };

    // Turn 2 with bare { enabled: true } (no evidence_base_dir) succeeds while ./summary.md is intact.
    const bareTurn2Ok = validateReplayedSemanticUnitVerifierGate({
      cached_fold: cachedFold,
      verifier_gate: { enabled: true },
      context: {
        todo_id: "todo_rel_1",
        context_epoch: "epoch-rel-1",
        goal_id: "goal_rel_1",
        has_open_obligations: false,
      },
      mode: "next_turn_projection",
    });
    assert.equal(bareTurn2Ok.valid, true);

    // A downstream Todo's verifier_gate colliding on "./summary.md" must NOT shadow todo_rel_1's persisted path.
    const downstreamShadowGuard = validateReplayedSemanticUnitVerifierGate({
      cached_fold: cachedFold,
      verifier_gate: {
        enabled: true,
        evidence_base_dir: otherDir,
        identity: { ...id, todo_id: "todo_rel_2" },
        evidence_paths: { "./summary.md": join(otherDir, "nonexistent-summary.md") },
      },
      context: {
        todo_id: "todo_rel_1",
        context_epoch: "epoch-rel-1",
        goal_id: "goal_rel_1",
        has_open_obligations: false,
      },
      mode: "next_turn_projection",
    });
    assert.equal(downstreamShadowGuard.valid, true);

    // Deleting summaryPath makes Turn 2 fail closed with missing_verifier_evidence even without evidence_base_dir.
    rmSync(summaryPath);
    const bareTurn2Missing = validateReplayedSemanticUnitVerifierGate({
      cached_fold: cachedFold,
      verifier_gate: { enabled: true },
      context: {
        todo_id: "todo_rel_1",
        context_epoch: "epoch-rel-1",
        goal_id: "goal_rel_1",
        has_open_obligations: false,
      },
      mode: "next_turn_projection",
    });
    assert.equal(bareTurn2Missing.valid, false);
    assert.equal(bareTurn2Missing.fallback_reason, "missing_verifier_evidence");
    assert.equal(bareTurn2Missing.outcome?.action, "KeepRaw");
  } finally {
    rmSync(dir, { recursive: true, force: true });
    rmSync(otherDir, { recursive: true, force: true });
  }
});

test("next_turn_projection scopes acceptance_digest to folded Todo so successor Todo digest preserves FoldToReceipt while target-Todo drift fails closed", () => {
  const dir1 = mkdtempSync(join(tmpdir(), "loopx-vg-succ-t1-"));
  const dir2 = mkdtempSync(join(tmpdir(), "loopx-vg-succ-t2-"));
  try {
    const receipt1 = join(dir1, "receipt.json");
    const oracle1 = join(dir1, "oracle.json");
    const source1 = join(dir1, "raw-source.json");
    const summary1 = join(dir1, "summary.md");
    const receipt2 = join(dir2, "receipt.json");
    const oracle2 = join(dir2, "oracle.json");
    const source2 = join(dir2, "raw-source.json");
    const summary2 = join(dir2, "summary.md");
    for (const p of [receipt1, oracle1, source1, summary1, receipt2, oracle2, source2, summary2]) {
      writeFileSync(p, "{\"ok\":true}\n", "utf8");
    }

    const digestTodo1 = "1".repeat(64);
    const digestTodo2 = "2".repeat(64);
    const idTodo1 = {
      goal_id: "goal_succ_1",
      todo_id: "todo_succ_1",
      parent_epoch_ref: "epoch-succ-1",
      child_scope_ref: "scope:succ:1",
      candidate_sha: "sha256:" + "c".repeat(64),
      acceptance_digest: digestTodo1,
      verifier_version: "verifier:succ:v1",
    };
    const idTodo2 = {
      goal_id: "goal_succ_1",
      todo_id: "todo_succ_2",
      parent_epoch_ref: "epoch-succ-1",
      child_scope_ref: "scope:succ:2",
      candidate_sha: "sha256:" + "d".repeat(64),
      acceptance_digest: digestTodo2,
      verifier_version: "verifier:succ:v1",
    };
    const idTodo1Changed = { ...idTodo1, acceptance_digest: digestTodo2 };

    const evalTodo1 = evaluateSemanticUnitVerifierGate({
      enabled: true,
      identity: idTodo1,
      receipt_ref: receipt1,
      overlap: "low",
      open_obligations: false,
      receipt: {
        identity: idTodo1,
        oracle_evidence_ref: oracle1,
        source_ref: source1,
        falsification_refs: [],
        verdict: "passed",
        summary_ref: summary1,
      },
      evidence_records: [
        { ref: oracle1, role: "oracle_evidence", identity: idTodo1 },
        { ref: source1, role: "source", identity: idTodo1 },
        { ref: summary1, role: "summary", identity: idTodo1 },
      ],
    }, {
      todo_id: "todo_succ_1",
      context_epoch: "epoch-succ-1",
      goal_id: "goal_succ_1",
      has_open_obligations: false,
    });
    assert.equal(evalTodo1.passed, true);
    assert.equal(evalTodo1.outcome?.action, "FoldToReceipt");

    const cachedFold = {
      operator: "FoldToReceipt",
      todo_id: "todo_succ_1",
      context_epoch: "epoch-succ-1",
      verifier_gate: evalTodo1.outcome,
    };
    const replayCtx = {
      todo_id: "todo_succ_1",
      context_epoch: "epoch-succ-1",
      goal_id: "goal_succ_1",
      has_open_obligations: false,
    };

    // 1. Successor Todo (todo_succ_2) supplying its own distinct acceptance_digest (identity-only AND full payload) keeps todo_succ_1 folded.
    const successorIdentityOnly = validateReplayedSemanticUnitVerifierGate({
      cached_fold: cachedFold,
      verifier_gate: {
        enabled: true,
        identity: idTodo2,
      },
      context: replayCtx,
      mode: "next_turn_projection",
    });
    assert.equal(successorIdentityOnly.valid, true);
    assert.equal(successorIdentityOnly.fallback_reason, null);
    assert.equal(successorIdentityOnly.outcome?.action, "FoldToReceipt");

    const successorFullGate = validateReplayedSemanticUnitVerifierGate({
      cached_fold: cachedFold,
      verifier_gate: {
        enabled: true,
        identity: idTodo2,
        receipt_ref: receipt2,
        overlap: "low",
        open_obligations: false,
        receipt: {
          identity: idTodo2,
          oracle_evidence_ref: oracle2,
          source_ref: source2,
          falsification_refs: [],
          verdict: "passed",
          summary_ref: summary2,
        },
        evidence_records: [
          { ref: oracle2, role: "oracle_evidence", identity: idTodo2 },
          { ref: source2, role: "source", identity: idTodo2 },
          { ref: summary2, role: "summary", identity: idTodo2 },
        ],
      },
      context: replayCtx,
      mode: "next_turn_projection",
    });
    assert.equal(successorFullGate.valid, true);
    assert.equal(successorFullGate.fallback_reason, null);
    assert.equal(successorFullGate.outcome?.action, "FoldToReceipt");

    // 2. Unscoped acceptance_digest change (reqTodoId === null) STILL fails closed with verifier_scope_mismatch.
    const unscopedDigestDrift = validateReplayedSemanticUnitVerifierGate({
      cached_fold: cachedFold,
      verifier_gate: {
        enabled: true,
        acceptance_digest: digestTodo2,
      },
      context: replayCtx,
      mode: "next_turn_projection",
    });
    assert.equal(unscopedDigestDrift.valid, false);
    assert.equal(unscopedDigestDrift.fallback_reason, "verifier_scope_mismatch");

    // 3. Same-Todo (reqTodoId === todo_succ_1) changed acceptance_digest STILL fails closed with verifier_scope_mismatch.
    const sameTodoDigestDrift = validateReplayedSemanticUnitVerifierGate({
      cached_fold: cachedFold,
      verifier_gate: {
        enabled: true,
        identity: idTodo1Changed,
        receipt_ref: receipt1,
        overlap: "low",
        open_obligations: false,
        receipt: {
          identity: idTodo1Changed,
          oracle_evidence_ref: oracle1,
          source_ref: source1,
          falsification_refs: [],
          verdict: "passed",
          summary_ref: summary1,
        },
        evidence_records: [
          { ref: oracle1, role: "oracle_evidence", identity: idTodo1Changed },
          { ref: source1, role: "source", identity: idTodo1Changed },
          { ref: summary1, role: "summary", identity: idTodo1Changed },
        ],
      },
      context: replayCtx,
      mode: "next_turn_projection",
    });
    assert.equal(sameTodoDigestDrift.valid, false);
    assert.equal(sameTodoDigestDrift.fallback_reason, "verifier_scope_mismatch");

    // 4. Even with a distinct successor Todo identity, deleting todo_succ_1's summary file STILL fails closed.
    rmSync(summary1);
    const successorAfterSummaryDeleted = validateReplayedSemanticUnitVerifierGate({
      cached_fold: cachedFold,
      verifier_gate: {
        enabled: true,
        identity: idTodo2,
      },
      context: replayCtx,
      mode: "next_turn_projection",
    });
    assert.equal(successorAfterSummaryDeleted.valid, false);
    assert.equal(successorAfterSummaryDeleted.fallback_reason, "missing_verifier_evidence");
    assert.equal(successorAfterSummaryDeleted.outcome?.action, "KeepRaw");
  } finally {
    rmSync(dir1, { recursive: true, force: true });
    rmSync(dir2, { recursive: true, force: true });
  }
});
