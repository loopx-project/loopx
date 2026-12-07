import assert from "node:assert/strict";
import test from "node:test";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {reusableTurnContext} from "../../loopx/control_plane/capability_hooks.ts";
import {
  VERIFY_TREE_PACK_STATUSES,
  VERIFY_TREE_PACKS_CONTEXT_SCHEMA,
  verifyTreePacksReusableContextPaths,
} from "../../loopx/control_plane/capabilities/verify_tree_packs.ts";
import {
  prepareContextDelivery,
  restoreContextDelivery,
} from "../../loopx/control_plane/quota/context_delivery.ts";

const scope = {
  goal_id: "goal-vt",
  agent_id: "agent-vt",
  session_id: "session-vt",
  context_epoch: "epoch-1",
};

function makePack(overrides: JsonObject = {}): JsonObject {
  return {
    pack_id: "private-verify-pack",
    repository: "loopx-project/loopx-private-verify",
    status: "mounted_verified",
    access_mode: "read_only",
    tiers: ["L2_private_deep", "L3_held_out"],
    pinned_revision: "0123456789abcdef0123456789abcdef01234567",
    manifest_sha256: `sha256:${"a".repeat(64)}`,
    policy_summary: "mounted_verified; access_mode=read_only; tiers=L2_private_deep,L3_held_out; local_path_redacted",
    contribution_rule: "Mounted read_only pack: use for local verification only; do not modify or open PRs against this external pack.",
    ...overrides,
  };
}

function makeSource(packOverrides: JsonObject = {}, contentOverrides: JsonObject = {}): JsonObject {
  return {
    source: "turn_start_capability_hook",
    hook_id: "verify_tree_packs.turn_context",
    capability_id: "verify-tree-packs",
    kind: "external_verify_tree_packs",
    command: "loopx machine-config inspect --format json",
    reason: "Inspect mounted external VerifyTree pack status and contribution policy before work.",
    ordering: "before_work",
    content: {
      ok: true,
      status: "read",
      schema_version: VERIFY_TREE_PACKS_CONTEXT_SCHEMA,
      goal_id: scope.goal_id,
      agent_id: scope.agent_id,
      packs: [makePack(packOverrides)],
      ...contentOverrides,
    },
  };
}

function inlineValue(delivery: JsonObject, path: (string | number)[]): unknown {
  let node = delivery.changes as JsonObject;
  for (let i = 0; ; i++) {
    if (node?.from && node.edit) node = node.edit as JsonObject;
    if (!node) return undefined;
    if (Object.hasOwn(node, "value")) {
      let value = node.value;
      for (const key of path.slice(i)) value = (value as JsonObject)?.[key];
      return value;
    }
    if (i === path.length) return undefined;
    if (Object.hasOwn((node.values ?? {}) as JsonObject, path[i])) {
      let value = (node.values as Record<string | number, unknown>)[path[i]];
      for (const key of path.slice(i + 1)) value = (value as JsonObject)?.[key];
      return value;
    }
    node = ((node.changed ?? node.items) as Record<string | number, JsonObject>)?.[path[i]];
  }
}

test("external_verify_tree_packs deduplicates when unchanged and re-delivers on metadata changes", () => {
  const longGoal = "Preserve VerifyTree invariants and stop boundaries. ".repeat(120);
  const workBase = {
    complete: true,
    instruction: "Read current sources before work.",
    sources: [
      {
        source: "goal_state",
        command: "read-goal",
        content: {
          state_file: "ACTIVE_GOAL_STATE.md",
          revision: `sha256:${"b".repeat(64)}`,
          excluded_todo_regions: [{role: "agent", start_line: 1, end_line: 2, revision: "sha256:" + "c".repeat(64)}],
          text: longGoal,
        },
      },
      makeSource(),
    ],
  };

  for (const surface of ["work_context", "quota_packet", "turn_envelope"] as const) {
    const wrap = (value: JsonObject): JsonObject =>
      surface === "quota_packet"
        ? {interaction_contract: {agent_channel: {work_context: value}}}
        : surface === "turn_envelope"
          ? {work_context: value}
          : value;
    const root =
      surface === "quota_packet"
        ? ["interaction_contract", "agent_channel", "work_context"]
        : surface === "turn_envelope"
          ? ["work_context"]
          : [];
    const packsPath = [...root, "sources", 1, "content", "packs"];

    const original = wrap(workBase);
    const baseline = prepareContextDelivery({context: original, scope, capture_id: "cap-1", surface});
    assert.deepEqual(baseline.context, original);

    // Turn N+1 with unchanged packs: packs subtree is completely deduplicated.
    const unchangedDelta = prepareContextDelivery({
      context: original,
      scope,
      capture_id: "cap-2",
      surface,
      baseline,
      retained: {complete: true, target: baseline.target},
    });
    assert.equal(unchangedDelta.mode, "delta");
    assert.equal(inlineValue(unchangedDelta, packsPath), undefined);
    assert.equal(
      JSON.stringify(unchangedDelta.changes).includes("Mounted read_only pack"),
      false,
    );
    assert.deepEqual(
      restoreContextDelivery({
        delivery: unchangedDelta,
        baseline,
        current: prepareContextDelivery({context: original, scope, capture_id: "cap-2", surface}),
      }).context,
      original,
    );

    // Any change to status, access_mode, pinned_revision, or manifest_sha256 re-delivers.
    const mutations: Array<[string, JsonObject]> = [
      ["status", {status: "mounted_unverified"}],
      ["access_mode", {access_mode: "read_write_pr"}],
      ["pinned_revision", {pinned_revision: "fedcba9876543210fedcba9876543210fedcba98"}],
      ["manifest_sha256", {manifest_sha256: `sha256:${"d".repeat(64)}`}],
    ];
    for (const [field, override] of mutations) {
      const updatedWork: JsonObject = {
        ...workBase,
        sources: [workBase.sources[0], makeSource(override)],
      };
      const updated = wrap(updatedWork);
      const delta = prepareContextDelivery({
        context: updated,
        scope,
        capture_id: `cap-${field}`,
        surface,
        baseline,
        retained: {complete: true, target: baseline.target},
      });
      assert.equal(delta.mode, "delta", `${surface}:${field} should stay delta`);
      assert.equal(
        inlineValue(delta, [...packsPath, 0, field]),
        override[field],
        `${surface}:${field} must re-deliver updated ${field}`,
      );
      const restored = restoreContextDelivery({
        delivery: delta,
        baseline,
        current: prepareContextDelivery({context: updated, scope, capture_id: `cap-${field}`, surface}),
      });
      assert.deepEqual(restored.context, updated);
    }
  }
});

test("external_verify_tree_packs reusableTurnContext fails closed on local_path or mismatched scope", () => {
  const valid = makeSource();
  assert.deepEqual(verifyTreePacksReusableContextPaths(valid.content as JsonObject), [["packs"]]);
  assert.deepEqual(reusableTurnContext(valid, scope), {
    identity: [
      "turn_start_capability_hook",
      "verify_tree_packs.turn_context",
      "verify-tree-packs",
      scope.goal_id,
      scope.agent_id,
      null,
    ],
    paths: [["packs"]],
  });

  // local_path leak or tampered metadata is never reusable.
  for (const invalid of [
    makeSource({local_path: "/Users/maintainer/private-pack"}),
    makeSource({}, {local_path: "/Users/maintainer/private-pack"}),
    makeSource({status: "unknown_status"}),
    makeSource({access_mode: "admin"}),
    makeSource({tiers: []}),
    makeSource({}, {packs: []}),
    makeSource({}, {packs: [makePack(), makePack()]}),
    makeSource({}, {goal_id: "other-goal"}),
    makeSource({}, {agent_id: "other-agent"}),
    {...valid, hook_id: "other.hook"},
    {...valid, capability_id: "other-cap"},
    {...valid, kind: "other_kind"},
  ]) {
    assert.equal(reusableTurnContext(invalid, scope), null);
  }
});

test("missing_checkout stays reusable without contribution_rule and invalidates when cloned", () => {
  assert.deepEqual(VERIFY_TREE_PACK_STATUSES, [
    "mounted_verified",
    "mounted_unverified",
    "missing_checkout",
  ]);
  const missingPack: JsonObject = {
    pack_id: "private-verify-pack",
    repository: "loopx-project/loopx-private-verify",
    status: "missing_checkout",
    access_mode: "read_write_pr",
    tiers: ["L2_private_deep", "L3_held_out"],
    pinned_revision: null,
    manifest_sha256: null,
    policy_summary: "missing_checkout; access_mode=read_write_pr; tiers=L2_private_deep,L3_held_out; local_path_redacted",
  };
  const missingSource: JsonObject = {
    ...makeSource(),
    content: {
      ok: true,
      status: "read",
      schema_version: VERIFY_TREE_PACKS_CONTEXT_SCHEMA,
      goal_id: scope.goal_id,
      agent_id: scope.agent_id,
      packs: [missingPack],
    },
  };
  const longGoal = "Preserve VerifyTree invariants and stop boundaries. ".repeat(120);
  const goalSource: JsonObject = {
    source: "goal_state",
    command: "read-goal",
    content: {
      state_file: "ACTIVE_GOAL_STATE.md",
      revision: `sha256:${"b".repeat(64)}`,
      excluded_todo_regions: [{role: "agent", start_line: 1, end_line: 2, revision: "sha256:" + "c".repeat(64)}],
      text: longGoal,
    },
  };
  const workMissing = {
    complete: true,
    instruction: "Read current sources before work.",
    sources: [goalSource, missingSource],
  };
  const mountedSource = makeSource({
    status: "mounted_verified",
    access_mode: "read_write_pr",
    contribution_rule:
      "Mounted read_write_pr pack: maintainers may open L2/L3 verification follow-up PRs in this pack repository; local_path stays machine-private.",
  });
  const workMounted = {
    complete: true,
    instruction: "Read current sources before work.",
    sources: [goalSource, mountedSource],
  };

  for (const surface of ["work_context", "quota_packet", "turn_envelope"] as const) {
    const wrap = (value: JsonObject): JsonObject =>
      surface === "quota_packet"
        ? {interaction_contract: {agent_channel: {work_context: value}}}
        : surface === "turn_envelope"
          ? {work_context: value}
          : value;
    const baseCtx = wrap(workMissing);
    const baseline = prepareContextDelivery({context: baseCtx, scope, capture_id: "cap-miss-1", surface});

    // Unchanged missing_checkout deduplicates across turns without contribution_rule.
    const unchanged = prepareContextDelivery({
      context: baseCtx,
      scope,
      capture_id: "cap-miss-2",
      surface,
      baseline,
      retained: {complete: true, target: baseline.target},
    });
    assert.equal(unchanged.mode, "delta");
    assert.equal(JSON.stringify(unchanged.changes).includes("missing_checkout"), false);

    // Cloning checkout later transitions status -> mounted_verified and adds contribution_rule.
    const mountedCtx = wrap(workMounted);
    const delta = prepareContextDelivery({
      context: mountedCtx,
      scope,
      capture_id: "cap-cloned",
      surface,
      baseline,
      retained: {complete: true, target: baseline.target},
    });
    assert.equal(delta.mode, "delta");
    assert.equal(JSON.stringify(delta.changes).includes("mounted_verified"), true);
    assert.equal(JSON.stringify(delta.changes).includes("Mounted read_write_pr pack"), true);
    const restored = restoreContextDelivery({
      delivery: delta,
      baseline,
      current: prepareContextDelivery({context: mountedCtx, scope, capture_id: "cap-cloned", surface}),
    });
    assert.deepEqual(restored.context, mountedCtx);
  }
});
