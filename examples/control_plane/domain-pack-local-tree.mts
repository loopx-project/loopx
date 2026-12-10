import { readFileSync } from "node:fs";
import { evaluateVerifyTreeDrift } from "../../loopx/control_plane/verify_tree/drift_guard.ts";
import type { DomainVerifyTreePack } from "../../loopx/control_plane/verify_tree/types.ts";

// Input comes from the synthetic fixtures in the companion smoke.
const { packId, invariant, counterexample } = JSON.parse(readFileSync(0, "utf8"));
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
  valid: local.ok,
  violationCodes: local.findings.map(({ code }) => code),
  brokenReference: !negative.ok && negative.findings.some(({ code }) => code === "BROKEN_NODE_REF"),
}));
