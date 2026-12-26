import assert from "node:assert/strict";
import test from "node:test";

import {
  DOMAIN_PACK_MANIFEST_SCHEMA_VERSION,
  DOMAIN_PACK_QUALIFICATION_SCHEMA_VERSION,
  EXTERNAL_EVENT_LEDGER_CONTRACT_VERSION,
  findForbiddenLocalPathKey,
  isSafeRelativeEntrypoint,
  qualifyDomainPackExecution,
  qualifyDomainPackExecutionFromRuntime,
  validateDomainPackManifest,
  validateDomainPackManifestFromRuntime,
} from "../../loopx/control_plane/domain_pack/index.ts";
import {
  createEffectRuntimeHandlers,
  dispatchEffectRuntimeMethod,
} from "../../loopx/control_plane/effect_runtime_handlers.ts";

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

test("validateDomainPackManifest validates external self-hosted domain_state_projection and cli_tools while preserving legacy digests", () => {
  const legacy = validateDomainPackManifest(makeValidManifest());
  assert.equal(legacy.ok, true);
  assert.equal(legacy.manifest?.domain_state_projection, undefined);
  assert.equal(legacy.manifest?.cli_tools, undefined);

  const extended = validateDomainPackManifest(
    makeValidManifest({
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
          side_effect: "workspace_write",
          requires_network: false,
        },
      ],
      domain_state_projection: {
        storage_backend: "self_hosted_postgres",
        namespace: "domain_pack.sample_eval",
        projection_mode: "digest_only",
        core_schema_coupling: false,
        zero_egress_required: true,
      },
      cli_tools: [
        {
          tool_id: "sample.cli.evaluate",
          command: "sample-evaluate",
          capability_id: "sample.operator.evaluate",
          extension_id: "loopx-domain-pack-reference",
          input_schema_version: "loopx_domain_pack_reference_request_v0",
          side_effect: "read_only",
          requires_execute_flag: false,
        },
        {
          tool_id: "sample.cli.audit",
          command: "sample-audit",
          capability_id: "sample.verifier.audit",
          extension_id: null,
          input_schema_version: "sample_audit_request_v0",
          side_effect: "workspace_write",
          requires_execute_flag: true,
        },
      ],
    }),
  );

  assert.equal(extended.ok, true);
  assert.ok(extended.manifest);
  assert.notEqual(extended.manifest_digest, legacy.manifest_digest);
  assert.equal(
    extended.manifest.domain_state_projection?.storage_backend,
    "self_hosted_postgres",
  );
  assert.equal(extended.manifest.domain_state_projection?.core_schema_coupling, false);
  assert.equal(extended.manifest.cli_tools?.length, 2);

  // State projection with zero_egress_required=true must enforce LOOPX_BYOC_ZERO_EGRESS=1
  // even when byoc_policy.zero_egress_required is false.
  const stateZeroEgressReceipt = qualifyDomainPackExecution({
    manifest: makeValidManifest({
      external_event_ledger: {
        enabled: false,
        schema_version: EXTERNAL_EVENT_LEDGER_CONTRACT_VERSION,
        editable_by_owner: true,
        zero_egress_required: false,
      },
      byoc_policy: {
        zero_egress_required: false,
        network_policy: "loopback_only",
        allowed_hosts: ["127.0.0.1"],
        require_telemetry_suppressed: true,
      },
      domain_state_projection: {
        storage_backend: "self_hosted_postgres",
        namespace: "domain_pack.private_eval",
        projection_mode: "opaque_summary_ref",
        core_schema_coupling: false,
        zero_egress_required: true,
      },
    }),
    env: {},
    byoc_guard: null,
  });
  assert.equal(stateZeroEgressReceipt.qualified, false);
  assert.equal(stateZeroEgressReceipt.zero_egress_enforced, true);
  assert.ok(
    stateZeroEgressReceipt.violations.some(
      (v) => v.code === "byoc_zero_egress_env_required",
    ),
  );
});

test("validateDomainPackManifest fails closed on core schema coupling, reserved/DSN namespaces, and invalid cli_tools", () => {
  const badState = validateDomainPackManifest(
    makeValidManifest({
      domain_state_projection: {
        storage_backend: "self_hosted_postgres",
        namespace: "pg_catalog",
        projection_mode: "raw_dump",
        core_schema_coupling: true,
        zero_egress_required: false,
      },
    }),
  );
  assert.equal(badState.ok, false);
  const stateCodes = new Set(badState.violations.map((v) => v.code));
  assert.ok(stateCodes.has("reserved_state_projection_namespace"));
  assert.ok(stateCodes.has("invalid_state_projection_mode"));
  assert.ok(stateCodes.has("core_schema_coupling_forbidden"));
  assert.ok(stateCodes.has("state_projection_zero_egress_mismatch"));

  const dsnLeak = validateDomainPackManifest(
    makeValidManifest({
      domain_state_projection: {
        storage_backend: "self_hosted_postgres",
        namespace: "postgresql://user:secret@127.0.0.1:5432/private_eval",
        projection_mode: "digest_only",
        core_schema_coupling: false,
        zero_egress_required: true,
      },
    }),
  );
  assert.equal(dsnLeak.ok, false);
  assert.ok(
    dsnLeak.violations.some((v) => v.code === "invalid_state_projection_namespace"),
  );

  const coreReserved = validateDomainPackManifest(
    makeValidManifest({
      domain_state_projection: {
        storage_backend: "self_hosted_postgres",
        namespace: "loopx_core.tasks",
        projection_mode: "digest_only",
        core_schema_coupling: false,
        zero_egress_required: true,
      },
    }),
  );
  assert.equal(coreReserved.ok, false);
  assert.ok(
    coreReserved.violations.some((v) => v.code === "reserved_state_projection_namespace"),
  );

  const badCli = validateDomainPackManifest(
    makeValidManifest({
      cli_tools: [
        {
          tool_id: "sample.cli.shadow",
          command: "quota",
          capability_id: "sample.operator.evaluate",
          extension_id: "loopx-domain-pack-reference",
          input_schema_version: "sample_req_v0",
          side_effect: "workspace_write",
          requires_execute_flag: false,
        },
        {
          tool_id: "sample.cli.shadow",
          command: "sample-dangling",
          capability_id: "missing.capability",
          extension_id: "https://example.invalid/ext",
          input_schema_version: "sample_req_v0",
          side_effect: "read_only",
          requires_execute_flag: false,
        },
      ],
    }),
  );
  assert.equal(badCli.ok, false);
  const cliCodes = new Set(badCli.violations.map((v) => v.code));
  assert.ok(cliCodes.has("cli_tool_reserved_command"));
  assert.ok(cliCodes.has("cli_tool_side_effect_escalation"));
  assert.ok(cliCodes.has("cli_tool_mutating_requires_execute_flag"));
  assert.ok(cliCodes.has("duplicate_cli_tool_id"));
  assert.ok(cliCodes.has("cli_tool_unknown_capability"));
  assert.ok(cliCodes.has("invalid_cli_tool_extension_id"));
});

test("validateDomainPackManifest blocks dotted reserved schemas, forbidden secret/path fields, and expanded Core CLI commands", () => {
  for (const ns of [
    "public.eval_state",
    "information_schema.tables",
    "loopx_internal.state",
    "domain_pack.pg_temp_1",
  ]) {
    const res = validateDomainPackManifest(
      makeValidManifest({
        domain_state_projection: {
          storage_backend: "self_hosted_postgres",
          namespace: ns,
          projection_mode: "digest_only",
          core_schema_coupling: false,
          zero_egress_required: true,
        },
      }),
    );
    assert.equal(res.ok, false, `expected reserved namespace rejection for ${ns}`);
    assert.ok(
      res.violations.some((v) => v.code === "reserved_state_projection_namespace"),
      `missing reserved_state_projection_namespace for ${ns}`,
    );
  }

  for (const badNs of ["foo..bar", ".leading", "trailing.", "a::b"]) {
    const res = validateDomainPackManifest(
      makeValidManifest({
        domain_state_projection: {
          storage_backend: "self_hosted_postgres",
          namespace: badNs,
          projection_mode: "digest_only",
          core_schema_coupling: false,
          zero_egress_required: true,
        },
      }),
    );
    assert.equal(res.ok, false, `expected invalid namespace rejection for ${badNs}`);
    assert.ok(
      res.violations.some((v) => v.code === "invalid_state_projection_namespace"),
    );
  }

  const secretFields = validateDomainPackManifest(
    makeValidManifest({
      domain_state_projection: {
        storage_backend: "self_hosted_postgres",
        namespace: "domain_pack.safe_eval",
        projection_mode: "digest_only",
        core_schema_coupling: false,
        zero_egress_required: true,
        dsn: "postgresql://admin:pw@127.0.0.1:5432/eval",
        local_path: "/private/pg",
      },
      cli_tools: [
        {
          tool_id: "sample.cli.shadow_dp",
          command: "domain-pack",
          capability_id: "sample.operator.evaluate",
          extension_id: null,
          input_schema_version: "sample_v0",
          side_effect: "read_only",
          requires_execute_flag: false,
          secret: "top-secret",
        },
        {
          tool_id: "sample.cli.shadow_cap",
          command: "capability",
          capability_id: "sample.operator.evaluate",
          extension_id: null,
          input_schema_version: "sample_v0",
          side_effect: "read_only",
          requires_execute_flag: false,
        },
        {
          tool_id: "sample.cli.shadow_diag",
          command: "diagnose",
          capability_id: "sample.operator.evaluate",
          extension_id: null,
          input_schema_version: "sample_v0",
          side_effect: "read_only",
          requires_execute_flag: false,
        },
      ],
    }),
  );
  assert.equal(secretFields.ok, false);
  const codes = new Set(secretFields.violations.map((v) => v.code));
  assert.ok(codes.has("state_projection_forbidden_field"));
  assert.ok(codes.has("cli_tool_forbidden_field"));
  assert.ok(codes.has("cli_tool_reserved_command"));
});

test("builtin_capabilities validation and CapabilityRegistry qualification enforce readiness, origin, and zero-egress", () => {
  const readyGuard = {
    ready: true,
    reason: "loopback_only",
    telemetry_suppressed: true,
  };
  const withBuiltins = validateDomainPackManifest(
    makeValidManifest({
      builtin_capabilities: [
        { capability_id: "change-quality-qualification", required: true },
        { capability_id: "explore", required: true },
        { capability_id: "reward-memory", required: false },
      ],
    }),
  );
  assert.equal(withBuiltins.ok, true);
  assert.equal(withBuiltins.manifest?.builtin_capabilities?.length, 3);

  const missingRegistry = qualifyDomainPackExecution({
    manifest: withBuiltins.manifest,
    env: { LOOPX_BYOC_ZERO_EGRESS: "1" },
    byoc_guard: readyGuard,
  });
  assert.equal(missingRegistry.qualified, false);
  assert.ok(
    missingRegistry.violations.some(
      (v) => v.code === "builtin_capability_registry_unavailable",
    ),
  );

  const passed = qualifyDomainPackExecution({
    manifest: withBuiltins.manifest,
    env: { LOOPX_BYOC_ZERO_EGRESS: "1" },
    byoc_guard: readyGuard,
    registered_capabilities: [
      {
        capability_id: "change-quality-qualification",
        origin: "builtin",
        installed: true,
        enabled: true,
        ready: true,
        requires_network: false,
      },
      {
        capability_id: "explore",
        origin: "builtin",
        installed: true,
        enabled: true,
        ready: true,
        requires_network: false,
      },
    ],
  });
  assert.equal(passed.qualified, true, JSON.stringify(passed.violations));

  const failed = qualifyDomainPackExecution({
    manifest: makeValidManifest({
      builtin_capabilities: [
        { capability_id: "change-quality-qualification", required: true },
        { capability_id: "external-evidence-research", required: true },
        { capability_id: "spoofed-extension-cap", required: true },
        { capability_id: "missing-required-cap", required: true },
      ],
    }),
    env: { LOOPX_BYOC_ZERO_EGRESS: "1" },
    byoc_guard: readyGuard,
    registered_capabilities: [
      {
        capability_id: "change-quality-qualification",
        origin: "builtin",
        installed: true,
        enabled: true,
        ready: false,
        requires_network: false,
      },
      {
        capability_id: "external-evidence-research",
        origin: "builtin",
        installed: true,
        enabled: true,
        ready: true,
        requires_network: true,
      },
      {
        capability_id: "spoofed-extension-cap",
        origin: "extension",
        installed: true,
        enabled: true,
        ready: true,
        requires_network: false,
      },
    ],
  });
  assert.equal(failed.qualified, false);
  const failedCodes = new Set(failed.violations.map((v) => v.code));
  assert.ok(failedCodes.has("builtin_capability_not_ready"));
  assert.ok(failedCodes.has("byoc_zero_egress_builtin_capability_requires_network"));
  assert.ok(failedCodes.has("builtin_capability_origin_mismatch"));
  assert.ok(failedCodes.has("missing_builtin_capability"));

  const leakedReg = qualifyDomainPackExecution({
    manifest: withBuiltins.manifest,
    env: { LOOPX_BYOC_ZERO_EGRESS: "1" },
    byoc_guard: readyGuard,
    registered_capabilities: [
      {
        capability_id: "change-quality-qualification",
        origin: "builtin",
        installed: true,
        enabled: true,
        ready: true,
        local_path: "/private/cap",
      },
    ],
  });
  assert.equal(leakedReg.qualified, false);
  assert.ok(
    leakedReg.violations.some((v) => v.code === "private_local_path_leaked"),
  );

  // Under BYOC zero-egress, omitting requires_network on a registered built-in
  // capability observation must fail closed rather than assuming offline safety.
  const unattestedNetwork = qualifyDomainPackExecution({
    manifest: withBuiltins.manifest,
    env: { LOOPX_BYOC_ZERO_EGRESS: "1" },
    byoc_guard: readyGuard,
    registered_capabilities: [
      {
        capability_id: "change-quality-qualification",
        origin: "builtin",
        installed: true,
        enabled: true,
        ready: true,
      },
    ],
  });
  assert.equal(unattestedNetwork.qualified, false);
  assert.ok(
    unattestedNetwork.violations.some(
      (v) => v.code === "byoc_zero_egress_builtin_capability_network_unattested",
    ),
  );

  const badManifestBuiltins = validateDomainPackManifest(
    makeValidManifest({
      builtin_capabilities: [
        {
          capability_id: "sample.operator.evaluate",
          required: true,
          secret: "no",
        },
        { capability_id: "change-quality-qualification", required: true },
        { capability_id: "change-quality-qualification", required: false },
      ],
    }),
  );
  assert.equal(badManifestBuiltins.ok, false);
  const badManifestCodes = new Set(
    badManifestBuiltins.violations.map((v) => v.code),
  );
  assert.ok(badManifestCodes.has("builtin_capability_collides_with_custom_capability"));
  assert.ok(badManifestCodes.has("builtin_capability_forbidden_field"));
  assert.ok(badManifestCodes.has("duplicate_builtin_capability_id"));
});

test("rejects duplicate registered_capabilities observations and dispatches manifest handlers via Effect RPC", async () => {
  const readyGuard = {
    ready: true,
    reason: "loopback_only",
    telemetry_suppressed: true,
  };
  const manifest = makeValidManifest({
    builtin_capabilities: [
      { capability_id: "change-quality-qualification", required: true },
    ],
  });

  const duplicateObs = qualifyDomainPackExecution({
    manifest,
    env: { LOOPX_BYOC_ZERO_EGRESS: "1" },
    byoc_guard: readyGuard,
    registered_capabilities: [
      {
        capability_id: "change-quality-qualification",
        origin: "builtin",
        installed: true,
        enabled: true,
        ready: false,
        requires_network: false,
      },
      {
        capability_id: "change-quality-qualification",
        origin: "builtin",
        installed: true,
        enabled: true,
        ready: true,
        requires_network: false,
      },
    ],
  });
  assert.equal(duplicateObs.qualified, false);
  const dupCodes = new Set(duplicateObs.violations.map((v) => v.code));
  assert.ok(dupCodes.has("duplicate_registered_capability_observation"));
  assert.ok(dupCodes.has("builtin_capability_not_ready"));

  // Barrel helper exports preserved for domain_pack consumers.
  assert.equal(
    findForbiddenLocalPathKey({ nested: { local_path: "/tmp/x" } }, "root"),
    "root.nested.local_path",
  );
  assert.equal(isSafeRelativeEntrypoint("operators/run.ts"), true);
  assert.equal(isSafeRelativeEntrypoint("../escape.ts"), false);

  // Direct runtime handlers and Effect RPC lazy dispatch match canonical output.
  const directValidated = validateDomainPackManifestFromRuntime({ manifest });
  assert.equal(directValidated.ok, true);

  const handlers = createEffectRuntimeHandlers({
    fingerprint: "test-fingerprint",
    requestShutdown: () => {},
  });
  const rpcValidated = (await dispatchEffectRuntimeMethod(
    handlers,
    "domain_pack.manifest.validate",
    { manifest },
  )) as Record<string, unknown>;
  assert.deepEqual(rpcValidated, directValidated);
  const rpcBareValidated = (await dispatchEffectRuntimeMethod(
    handlers,
    "domain_pack.manifest.validate",
    manifest as unknown as Record<string, unknown>,
  )) as Record<string, unknown>;
  assert.deepEqual(rpcBareValidated, directValidated);

  const qualifyParams = {
    manifest,
    env: { LOOPX_BYOC_ZERO_EGRESS: "1" },
    byoc_guard: readyGuard,
    registered_capabilities: [
      {
        capability_id: "change-quality-qualification",
        origin: "builtin",
        installed: true,
        enabled: true,
        ready: true,
        requires_network: false,
      },
    ],
  };
  const directQualified = qualifyDomainPackExecutionFromRuntime(qualifyParams);
  const rpcQualified = (await dispatchEffectRuntimeMethod(
    handlers,
    "domain_pack.manifest.qualify",
    qualifyParams,
  )) as Record<string, unknown>;
  assert.equal(rpcQualified.qualified, true);
  assert.deepEqual(rpcQualified, directQualified);
});
