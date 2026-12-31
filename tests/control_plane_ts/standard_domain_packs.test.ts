import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  qualifyDomainPackExecution,
  validateDomainPackManifest,
} from "../../loopx/control_plane/domain_pack/manifest.ts";
import {
  STANDARD_LOOP_PACK_CATALOG_SCHEMA_VERSION,
  STANDARD_LOOP_PACK_SCAFFOLD_SCHEMA_VERSION,
  listStandardLoopPacks,
  listStandardLoopPacksFromRuntime,
  planStandardLoopPackScaffold,
  planStandardLoopPackScaffoldFromRuntime,
  showStandardLoopPack,
  showStandardLoopPackFromRuntime,
  stripDigestForFile,
} from "../../loopx/control_plane/domain_pack/standard_packs.ts";
import {
  createEffectRuntimeHandlers,
  dispatchEffectRuntimeMethod,
} from "../../loopx/control_plane/effect_runtime_handlers.ts";

const REPO_ROOT = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "..",
  "..",
);

test("listStandardLoopPacks returns three validated, neutral, non-escalating packs", () => {
  const catalog = listStandardLoopPacks();
  assert.equal(catalog.ok, true);
  assert.equal(catalog.schema_version, STANDARD_LOOP_PACK_CATALOG_SCHEMA_VERSION);
  assert.equal(catalog.pack_count, 3);
  assert.equal(catalog.neutral, true);
  assert.equal(catalog.grants_goal_authority, false);
  assert.equal(catalog.grants_merge_authority, false);

  const slugs = catalog.packs.map((entry) => entry.slug);
  assert.deepEqual(slugs, [
    "issue-fix",
    "exact-head-pr-review",
    "long-horizon-ablation",
  ]);

  const seenPackIds = new Set<string>();
  const seenCapabilities = new Set<string>();

  for (const entry of catalog.packs) {
    assert.equal(seenPackIds.has(entry.pack_id), false);
    seenPackIds.add(entry.pack_id);
    assert.match(entry.manifest_digest, /^[0-9a-f]{64}$/);
    assert.equal(entry.manifest.authority_policy.grants_goal_authority, false);
    assert.equal(entry.manifest.authority_policy.grants_merge_authority, false);
    assert.equal(
      JSON.stringify(entry).toLowerCase().includes("lark"),
      false,
      `standard pack ${entry.slug} must not depend on or reference Lark`,
    );

    const smokePath = path.join(REPO_ROOT, entry.smoke_relpath);
    assert.equal(
      fs.existsSync(smokePath),
      true,
      `missing bundled smoke for ${entry.slug}: ${entry.smoke_relpath}`,
    );

    const capabilityIds: string[] = [];
    for (const cap of entry.manifest.capabilities) {
      assert.equal(seenCapabilities.has(cap.capability_id), false);
      seenCapabilities.add(cap.capability_id);
      capabilityIds.push(cap.capability_id);
      assert.equal(
        fs.existsSync(path.join(REPO_ROOT, cap.entrypoint)),
        true,
        `missing declared entrypoint ${cap.entrypoint}`,
      );
    }

    const receipt = qualifyDomainPackExecution({
      manifest: entry.manifest,
      env: { LOOPX_BYOC_ZERO_EGRESS: "1" },
      byoc_guard: {
        ready: true,
        reason: "loopback_only",
        telemetry_suppressed: true,
      },
      mounted_verify_tree_packs: [],
      available_capabilities: capabilityIds,
    });
    assert.equal(receipt.qualified, true, JSON.stringify(receipt.violations));
  }
});

test("showStandardLoopPack resolves known slugs and fails closed on unknown slugs", () => {
  const found = showStandardLoopPack("exact-head-pr-review");
  assert.equal(found.ok, true);
  assert.equal(found.pack?.pack_id, "standard.exact_head_pr_review");

  const missing = showStandardLoopPack("nonexistent-pack");
  assert.equal(missing.ok, false);
  assert.deepEqual(missing.available_slugs, [
    "issue-fix",
    "exact-head-pr-review",
    "long-horizon-ablation",
  ]);
});

test("planStandardLoopPackScaffold produces validated neutral files and rejects invalid overrides", () => {
  const planned = planStandardLoopPackScaffold({
    template: "long-horizon-ablation",
    pack_id: "community.ablation.demo",
    title: "Community Ablation Demo Pack",
    pack_version: "1.2.3",
  });
  assert.equal(planned.ok, true);
  assert.equal(planned.schema_version, STANDARD_LOOP_PACK_SCAFFOLD_SCHEMA_VERSION);
  assert.equal(planned.pack_id, "community.ablation.demo");
  assert.equal(planned.pack_version, "1.2.3");
  assert.equal(planned.neutral, true);
  assert.equal(planned.grants_goal_authority, false);
  assert.equal(planned.grants_merge_authority, false);
  assert.ok(planned.files);
  assert.equal(typeof planned.files["manifest.json"], "string");
  assert.equal(typeof planned.files["README.md"], "string");
  assert.equal(planned.files["README.md"].toLowerCase().includes("lark"), false);
  assert.equal(planned.files["README.md"].includes("24.21.0"), true);

  const reparsed = JSON.parse(planned.files["manifest.json"]);
  const validated = validateDomainPackManifest(reparsed);
  assert.equal(validated.ok, true);
  assert.equal(validated.manifest_digest, planned.manifest_digest);

  const badVersion = planStandardLoopPackScaffold({
    template: "issue-fix",
    pack_version: "not-semver",
  });
  assert.equal(badVersion.ok, false);
  assert.ok((badVersion.violations?.length ?? 0) > 0);

  const badTemplate = planStandardLoopPackScaffold({
    template: "unknown",
  });
  assert.equal(badTemplate.ok, false);

  const multilineTitle = planStandardLoopPackScaffold({
    template: "issue-fix",
    title: "Injected\n## Fake Heading\n```bash\necho pwned\n```",
  });
  assert.equal(multilineTitle.ok, false);
  assert.equal(
    multilineTitle.violations?.some(
      (v) => v.code === "invalid_scaffold_control_chars" && v.field === "title",
    ),
    true,
  );

  const nonStringOverride = planStandardLoopPackScaffold({
    template: "issue-fix",
    pack_id: { nested: true },
    title: 12345,
    pack_version: ["1.0.0"],
  });
  assert.equal(nonStringOverride.ok, false);
  assert.deepEqual(
    nonStringOverride.violations?.map((v) => `${v.code}:${v.field}`),
    [
      "invalid_scaffold_override_type:pack_id",
      "invalid_scaffold_override_type:title",
      "invalid_scaffold_override_type:pack_version",
    ],
  );
});

test("stripDigestForFile removes manifest_digest while preserving optional CRD extension fields", () => {
  const catalog = listStandardLoopPacks();
  const baseManifest = catalog.packs[0].manifest;
  const builtinCapabilities = [
    { capability_id: "change-quality-qualification", required: true },
  ] as const;
  const domainStateProjection = {
    storage_backend: "self_hosted_postgres" as const,
    namespace: "domain_pack.demo",
    projection_mode: "digest_only" as const,
    core_schema_coupling: false as const,
    zero_egress_required: true,
  };
  const cliTools = [
    {
      tool_id: "demo.cli.check",
      command: "demo-check",
      capability_id: baseManifest.capabilities[0].capability_id,
      extension_id: null,
      input_schema_version: "demo_v0",
      side_effect: "read_only" as const,
      requires_execute_flag: false,
    },
  ] as const;
  const extendedManifest = {
    ...baseManifest,
    builtin_capabilities: builtinCapabilities,
    domain_state_projection: domainStateProjection,
    cli_tools: cliTools,
  } as unknown as typeof baseManifest;

  const stripped = stripDigestForFile(extendedManifest);
  assert.equal("manifest_digest" in stripped, false);
  assert.deepEqual(stripped.builtin_capabilities, builtinCapabilities);
  assert.deepEqual(stripped.domain_state_projection, domainStateProjection);
  assert.deepEqual(stripped.cli_tools, cliTools);
});

test("Effect RPC handlers dispatch standard_packs list, show, and scaffold identically to direct exports", async () => {
  const handlers = createEffectRuntimeHandlers({
    fingerprint: "standard-packs-test",
    requestShutdown: () => {},
  });

  const rpcList = await dispatchEffectRuntimeMethod(
    handlers,
    "domain_pack.standard_packs.list",
    {},
  );
  assert.deepEqual(rpcList, listStandardLoopPacksFromRuntime());

  const rpcShow = await dispatchEffectRuntimeMethod(
    handlers,
    "domain_pack.standard_packs.show",
    { slug: "issue-fix" },
  );
  assert.deepEqual(rpcShow, showStandardLoopPackFromRuntime({ slug: "issue-fix" }));

  const scaffoldParams = {
    template: "exact-head-pr-review",
    pack_id: "community.review.rpc",
    title: "Community Review RPC Pack",
    pack_version: "0.2.0",
  };
  const rpcScaffold = await dispatchEffectRuntimeMethod(
    handlers,
    "domain_pack.standard_packs.scaffold",
    scaffoldParams,
  );
  assert.deepEqual(rpcScaffold, planStandardLoopPackScaffoldFromRuntime(scaffoldParams));
});
