import { readFileSync } from "node:fs";
import assert from "node:assert/strict";
import {
  appendExternalEvent, createExternalEventLedger, projectActiveExternalEvents,
  reviseExternalEvent, verifyExternalEventLedgerIntegrity,
} from "../../loopx/control_plane/domain_pack/external_event_ledger.ts";
import { evaluateVerifyTreeDrift } from "../../loopx/control_plane/verify_tree/drift_guard.ts";
import type { DomainVerifyTreePack } from "../../loopx/control_plane/verify_tree/types.ts";

// Keep the full history on the oracle side. Only the current revision leaves it.
function interactionLedger(domain_pack_id: string, events: [string, number][]) {
  let ledger = createExternalEventLedger({ domain_pack_id, zero_egress_required: true });
  let previous: string | undefined;
  for (const [index, [action, target]] of events.entries()) {
    const at = new Date(Date.UTC(2026, 8, 1, 12, 0, index)).toISOString();
    const id = `step.${index}`;
    const event = {
      actor_kind: action === "apply" ? "system" : "owner",
      actor_id: "sample", recorded_at: at, effective_at: at,
      summary: action, payload: { target },
    } as const;
    if (action === "revise" && previous) {
      ledger = reviseExternalEvent(ledger, {
        ...event, target_event_id: previous, new_event_id: id, edit_reason: "New draft",
      });
    } else {
      ledger = appendExternalEvent(ledger, { ...event, event_id: id, event_kind: action });
    }
    if (action === "revise") previous = id;
  }
  const projection = projectActiveExternalEvents(ledger);
  assert.equal(projection.total_entries, events.length);
  assert.equal(projection.superseded_count, 1);
  const drafts = projection.active_events.filter(e => e.event_kind === "revise");
  assert.equal(drafts.length, 1);
  const [current] = drafts;
  assert.ok(current && current.event_id === previous && current.revision === 2);
  const replay = JSON.parse(JSON.stringify(ledger));
  assert.deepEqual(projectActiveExternalEvents(replay), projection);
  replay.entries[0].summary = "Changed after recording";
  assert.throws(() => verifyExternalEventLedgerIntegrity(replay), { code: "external_event_digest_mismatch" });
  return { event: current.event_id, revision: current.revision, digest: projection.ledger_digest };
}

// Input comes from the synthetic fixtures in the companion smoke.
const { packId, invariant, counterexample, interactionPack, traces } = JSON.parse(readFileSync(0, "utf8"));
const journey = {
  kind: "journey",
  id: "check",
  domainId: "sample",
  title: invariant,
  maturity: "planned_gap",
  productInvariants: [invariant],
  requiresSystemInvariants: [],
  counterexample,
  leafBindings: [{
    id: "local-oracle",
    runner: "out_of_tree_oracle",
    path: "examples/control_plane/domain-pack-local-worktree-smoke.py",
    lifecycle: "active",
    writeBoundaryIsolated: false, // The operator and oracle share the worktree's write permissions.
    summary: "Offline synthetic oracle",
  }],
} satisfies DomainVerifyTreePack["journeys"][number];
const pack = {
  packId,
  packVersion: "0.1.0",
  zeroEgressRequired: true,
  rfcPair: [
    "docs/architecture/rfcs/verify-tree-v0.md",
    "docs/architecture/rfcs/verify-tree-v0.zh-CN.md",
  ],
  rootOutcome: {
    kind: "root_outcome", id: "root", statement: invariant,
    metaInvariants: [], domainIds: ["sample"],
  },
  domains: [{ kind: "domain", id: "sample", title: packId, journeyIds: [journey.id], benchmarkIds: [] }],
  systemInvariants: [],
  subsystemBranches: [],
  journeys: [journey],
  benchmarks: [],
} satisfies DomainVerifyTreePack;
const local = evaluateVerifyTreeDrift({ pack, checkRepoFilesystem: false });
const negative = evaluateVerifyTreeDrift({
  pack: { ...pack, journeys: [{ ...journey, requiresSystemInvariants: ["missing-invariant"] }] },
  checkRepoFilesystem: false,
});
console.log(JSON.stringify({
  ledgers: interactionPack ? traces.map((events: [string, number][]) => interactionLedger(interactionPack, events)) : undefined,
  valid: local.ok,
  violationCodes: local.findings.map(({ code }) => code),
  brokenReference: !negative.ok && negative.findings.some(({ code }) => code === "BROKEN_NODE_REF"),
}));
