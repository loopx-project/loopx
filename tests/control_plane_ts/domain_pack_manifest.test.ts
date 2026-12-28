import assert from "node:assert/strict";
import test from "node:test";

import {
  DOMAIN_PACK_MANIFEST_SCHEMA_VERSION,
  DOMAIN_PACK_QUALIFICATION_SCHEMA_VERSION,
  EXTERNAL_EVENT_LEDGER_CONTRACT_VERSION,
  qualifyDomainPackExecution,
  validateDomainPackManifest,
} from "../../loopx/control_plane/domain_pack/manifest.ts";

function makeValidManifest(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    schema_version: DOMAIN_PACK_MANIFEST_SCHEMA_VERSION,
    pack_id: "sample.domain.pack",
    pack_version: "0.1.0",
    title: "Sample Domain-Neutral Pack",
    capabilities: [
      {
        capability_id: "sample.operator.evaluate",
        kind: "operator",
        entrypoint: "operators/evaluate.ts",
        side_effect: "read_only",
        requires_network: false,
      },
      {
        capability_id: "sample.verifier.audit",
        kind: "verifier",
        entrypoint: "verifiers/audit.ts",
        side_effect: "read_only",
        requires_network: false,
      },
    ],
    verify_tree_pack: {
      pack_id: "sample.verify_tree",
      tiers: ["L0_core", "L1_public", "L2_private_deep"],
      manifest_sha256: null,
      pinned_revision: null,
      optional_for_public_contributors: true,
    },
    external_event_ledger: {
      enabled: true,
      schema_version: EXTERNAL_EVENT_LEDGER_CONTRACT_VERSION,
      editable_by_owner: true,
      zero_egress_required: true,
    },
    byoc_policy: {
      zero_egress_required: true,
      network_policy: "loopback_only",
      allowed_hosts: ["127.0.0.1", "localhost"],
      require_telemetry_suppressed: true,
    },
    authority_policy: {
      grants_goal_authority: false,
      grants_merge_authority: false,
      require_explicit_owner_gate_for_external_writes: true,
    },
    ...overrides,
  };
}

test("validateDomainPackManifest computes stable canonical digest and verifies exact match", () => {
  const first = validateDomainPackManifest(makeValidManifest());
  assert.equal(first.ok, true);
  assert.ok(first.manifest);
  assert.match(first.manifest_digest ?? "", /^[0-9a-f]{64}$/);

  const withDigest = validateDomainPackManifest(
    makeValidManifest({ manifest_digest: first.manifest_digest }),
  );
  assert.equal(withDigest.ok, true);
  assert.equal(withDigest.manifest_digest, first.manifest_digest);

  const mismatched = validateDomainPackManifest(
    makeValidManifest({ manifest_digest: "0".repeat(64) }),
  );
  assert.equal(mismatched.ok, false);
  assert.ok(
    mismatched.violations.some((v) => v.code === "manifest_digest_mismatch"),
  );
});

test("validateDomainPackManifest fails closed on authority escalation, path traversal, URLs, duplicates, and local_path leaks", () => {
  const escalated = validateDomainPackManifest(
    makeValidManifest({
      authority_policy: {
        grants_goal_authority: true,
        grants_merge_authority: true,
        require_explicit_owner_gate_for_external_writes: true,
      },
    }),
  );
  assert.equal(escalated.ok, false);
  assert.equal(
    escalated.violations.filter((v) => v.code === "authority_escalation_forbidden").length,
    2,
  );

  const traversal = validateDomainPackManifest(
    makeValidManifest({
      capabilities: [
        {
          capability_id: "cap.bad.traversal",
          kind: "operator",
          entrypoint: "../escape.ts",
          side_effect: "read_only",
          requires_network: false,
        },
        {
          capability_id: "cap.bad.abs",
          kind: "verifier",
          entrypoint: "/etc/passwd",
          side_effect: "read_only",
          requires_network: false,
        },
        {
          capability_id: "cap.bad.abs",
          kind: "adapter",
          entrypoint: "https://example.invalid/plugin.ts",
          side_effect: "read_only",
          requires_network: false,
        },
      ],
    }),
  );
  assert.equal(traversal.ok, false);
  const codes = new Set(traversal.violations.map((v) => v.code));
  assert.ok(codes.has("invalid_capability_entrypoint"));
  assert.ok(codes.has("duplicate_capability_id"));

  const leakedPath = validateDomainPackManifest(
    makeValidManifest({
      verify_tree_pack: {
        pack_id: "sample.verify_tree",
        tiers: ["L0_core"],
        manifest_sha256: null,
        pinned_revision: null,
        optional_for_public_contributors: true,
        local_path: "/private/checkout",
      },
    }),
  );
  assert.equal(leakedPath.ok, false);
  assert.ok(
    leakedPath.violations.some((v) => v.code === "private_local_path_leaked"),
  );
});

test("qualifyDomainPackExecution enforces BYOC zero-egress and degrades optional private VerifyTree cleanly", () => {
  const receipt = qualifyDomainPackExecution({
    manifest: makeValidManifest(),
    env: { LOOPX_BYOC_ZERO_EGRESS: "1" },
    byoc_guard: {
      ready: true,
      reason: "loopback_only",
      telemetry_suppressed: true,
    },
    mounted_verify_tree_packs: [],
    available_capabilities: [
      "sample.operator.evaluate",
      "sample.verifier.audit",
    ],
  });

  assert.equal(receipt.schema_version, DOMAIN_PACK_QUALIFICATION_SCHEMA_VERSION);
  assert.equal(receipt.qualified, true);
  assert.equal(receipt.zero_egress_enforced, true);
  assert.equal(receipt.byoc_guard_ready, true);
  assert.equal(receipt.verify_tree_status, "skipped_unmounted_public_contributor");
  assert.deepEqual(receipt.violations, []);
  assert.match(receipt.receipt_digest, /^[0-9a-f]{64}$/);
});

test("qualifyDomainPackExecution fails closed on BYOC zero-egress violations", () => {
  const receipt = qualifyDomainPackExecution({
    manifest: makeValidManifest({
      capabilities: [
        {
          capability_id: "sample.connector.outbound",
          kind: "connector",
          entrypoint: "connectors/outbound.ts",
          side_effect: "external_gated",
          requires_network: true,
        },
      ],
      byoc_policy: {
        zero_egress_required: true,
        network_policy: "external",
        allowed_hosts: ["127.0.0.1", "api.example.invalid"],
        require_telemetry_suppressed: false,
      },
      authority_policy: {
        grants_goal_authority: false,
        grants_merge_authority: false,
        require_explicit_owner_gate_for_external_writes: false,
      },
    }),
    env: { LOOPX_BYOC_ZERO_EGRESS: "1" },
    byoc_guard: {
      ready: false,
      reason: "non_loopback_interface",
      telemetry_suppressed: true,
    },
    available_capabilities: [],
  });

  assert.equal(receipt.qualified, false);
  const codes = new Set(receipt.violations.map((v) => v.code));
  assert.ok(codes.has("missing_external_write_owner_gate"));
  assert.ok(codes.has("byoc_zero_egress_network_policy_violation"));
  assert.ok(codes.has("byoc_zero_egress_capability_requires_network"));
  assert.ok(codes.has("byoc_zero_egress_non_loopback_host"));
  assert.ok(codes.has("byoc_zero_egress_telemetry_not_suppressed"));
  assert.ok(codes.has("byoc_zero_egress_guard_not_ready"));
  assert.ok(codes.has("missing_runtime_capability"));
});

test("a private mount must cover all declared tiers in one unambiguous observation", () => {
  const pack_id = "sample.verify_tree";
  const manifest = makeValidManifest({
    verify_tree_pack: {
      pack_id, tiers: ["L0_core", "L2_private_deep", "L3_held_out"],
      optional_for_public_contributors: false,
    },
  });
  const qualify = (...mounts: unknown[]) => qualifyDomainPackExecution({
    manifest, mounted_verify_tree_packs: mounts,
    env: { LOOPX_BYOC_ZERO_EGRESS: "1" },
    byoc_guard: { ready: true, reason: "loopback_only", telemetry_suppressed: true },
  });
  const mount = { pack_id, status: "mounted_verified", tiers: ["L3_private_eval", "L2_private_deep"] };
  const unrelated = { ...mount, pack_id: "other.tree", status: "missing_checkout" };
  assert.equal(qualify(unrelated, mount).qualified, true);
  const missing = { ...mount, status: "missing_checkout" };
  const { tiers: _tiers, ...unscoped } = mount;
  for (const batch of [
    [unscoped], [mount, missing], [missing, mount], [{ ...mount, status: [mount.status] }],
    [{ ...mount, status: "untrusted-status-detail" }], [{ ...mount, tiers: null }],
    [{ ...mount, tiers: ["L2_private_deep"] }], [{ ...mount, tiers: ["L3_held_out"] }],
    [{ ...mount, tiers: [...mount.tiers, 1] }],
  ]) {
    const receipt = qualify(...batch);
    assert.equal(receipt.qualified, false, JSON.stringify(batch));
    assert.equal(receipt.verify_tree_status, "failed");
    assert.equal(receipt.violations[0]?.code, "verify_tree_pack_unverified");
    assert.ok(!JSON.stringify(receipt).includes("untrusted-status-detail"));
  }
});

test("qualifyDomainPackExecution rejects unset or invalid LOOPX_BYOC_ZERO_EGRESS for zero-egress packs", () => {
  const missingEnv = qualifyDomainPackExecution({
    manifest: makeValidManifest(),
    env: {},
    byoc_guard: null,
  });
  assert.equal(missingEnv.qualified, false);
  assert.ok(
    missingEnv.violations.some((v) => v.code === "byoc_zero_egress_env_required"),
  );
  assert.ok(
    missingEnv.violations.some((v) => v.code === "byoc_zero_egress_guard_unavailable"),
  );

  const invalidEnv = qualifyDomainPackExecution({
    manifest: makeValidManifest(),
    env: { LOOPX_BYOC_ZERO_EGRESS: "maybe" },
    byoc_guard: {
      ready: false,
      reason: "invalid_mode",
      telemetry_suppressed: true,
    },
  });
  assert.equal(invalidEnv.qualified, false);
  assert.ok(
    invalidEnv.violations.some((v) => v.code === "invalid_byoc_zero_egress_env"),
  );
});

test("qualifyDomainPackExecution verifies mounted VerifyTree pins and blocks local_path leaks", () => {
  const sha256 = "a".repeat(64);
  const rev = "b".repeat(40);
  const pinnedManifest = makeValidManifest({
    verify_tree_pack: {
      pack_id: "sample.verify_tree",
      tiers: ["L2_private_deep"],
      manifest_sha256: sha256,
      pinned_revision: rev,
      optional_for_public_contributors: false,
    },
  });

  const passed = qualifyDomainPackExecution({
    manifest: pinnedManifest,
    env: { LOOPX_BYOC_ZERO_EGRESS: "1" },
    byoc_guard: { ready: true, reason: "loopback_only", telemetry_suppressed: true },
    mounted_verify_tree_packs: [
      {
        pack_id: "sample.verify_tree",
        status: "mounted_verified",
        manifest_sha256: sha256,
        pinned_revision: rev,
      },
    ],
  });
  assert.equal(passed.qualified, true);
  assert.equal(passed.verify_tree_status, "verified");

  const mismatch = qualifyDomainPackExecution({
    manifest: pinnedManifest,
    env: { LOOPX_BYOC_ZERO_EGRESS: "1" },
    byoc_guard: { ready: true, reason: "loopback_only", telemetry_suppressed: true },
    mounted_verify_tree_packs: [
      {
        pack_id: "sample.verify_tree",
        status: "mounted_unverified",
        manifest_sha256: "c".repeat(64),
        pinned_revision: "d".repeat(40),
      },
    ],
  });
  assert.equal(mismatch.qualified, false);
  assert.equal(mismatch.verify_tree_status, "failed");
  const mismatchCodes = new Set(mismatch.violations.map((v) => v.code));
  assert.ok(mismatchCodes.has("verify_tree_pack_unverified"));
  assert.ok(mismatchCodes.has("verify_tree_manifest_sha256_mismatch"));
  assert.ok(mismatchCodes.has("verify_tree_revision_mismatch"));

  const leakedMount = qualifyDomainPackExecution({
    manifest: pinnedManifest,
    env: { LOOPX_BYOC_ZERO_EGRESS: "1" },
    byoc_guard: { ready: true, reason: "loopback_only", telemetry_suppressed: true },
    mounted_verify_tree_packs: [
      {
        pack_id: "sample.verify_tree",
        status: "mounted_verified",
        manifest_sha256: sha256,
        pinned_revision: rev,
        local_path: "/private/verify-tree",
      },
    ],
  });
  assert.equal(leakedMount.qualified, false);
  assert.ok(
    leakedMount.violations.some((v) => v.code === "private_local_path_leaked"),
  );
});
