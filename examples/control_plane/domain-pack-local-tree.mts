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
    writeBoundaryIsolated: true, // The synthetic leaf uses a read-only operator in a separate process.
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
const positive = evaluateVerifyTreeDrift({ pack, checkRepoFilesystem: false });
const negative = evaluateVerifyTreeDrift({
  pack: { ...pack, journeys: [{ ...journey, requiresSystemInvariants: ["missing-invariant"] }] },
  checkRepoFilesystem: false,
});
console.log(JSON.stringify({
  valid: positive.ok,
  brokenReference: !negative.ok && negative.findings.some(({ code }) => code === "BROKEN_NODE_REF"),
}));
