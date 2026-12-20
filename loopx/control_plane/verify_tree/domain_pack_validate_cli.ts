import { readFileSync } from "node:fs";
import { validateDomainPackTree } from "./domain_pack_validation.ts";
import {
  LEAF_RUNNER_KINDS,
  type BenchmarkNode,
  type DomainVerifyTreePack,
  type ExternalVerifyTreeTier,
  type LeafBindingLifecycle,
  type LeafRunnerKind,
  type MetaInvariantSpec,
  type VerifyTreeMaturity,
} from "./types.ts";

type FieldCheck = (value: unknown) => boolean;

function object(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function fields(value: unknown, checks: Record<string, FieldCheck>): boolean {
  return object(value) && Object.entries(checks).every(([key, check]) => check(value[key]));
}

const text: FieldCheck = (value) => typeof value === "string";
const flag: FieldCheck = (value) => typeof value === "boolean";
const number: FieldCheck = (value) => typeof value === "number" && Number.isFinite(value);
const array = (check: FieldCheck): FieldCheck => (value) => Array.isArray(value) && value.every(check);
const optional = (check: FieldCheck): FieldCheck => (value) => value === undefined || check(value);

const oneOf = (allowed: Record<string, true>): FieldCheck =>
  (value) => typeof value === "string" && Object.hasOwn(allowed, value);

const strings = array(text);
const lifecycle = oneOf({ active: true, pending_pr_reservation: true } satisfies Record<LeafBindingLifecycle, true>);
const maturity = oneOf({ qualified_on_main: true, candidate_in_review: true, planned_gap: true } satisfies Record<VerifyTreeMaturity, true>);
const runner = oneOf(
  Object.fromEntries(LEAF_RUNNER_KINDS.map((kind) => [kind, true])) as Record<
    LeafRunnerKind,
    true
  >,
);
const metaInvariant = oneOf({ M1: true, M2: true, M3: true } satisfies Record<MetaInvariantSpec["id"], true>);
const externalTier = oneOf({ L2_private_deep: true, L3_private_eval: true } satisfies Record<ExternalVerifyTreeTier, true>);
const benchmarkTier = oneOf({ tier0_tier1_microbench: true, tier2_tier3_long_horizon_rsi: true } satisfies Record<BenchmarkNode["tier"], true>);
const leaves = array((value) => fields(value, {
  id: text, path: text, runner, summary: text, writeBoundaryIsolated: flag,
  lifecycle, reservedByPr: optional(number), transitionalPythonBridge: optional(flag),
}));
const ledgers = optional(array((value) => fields(value, {
  englishPath: text, chinesePath: text, lifecycle, reservedByPr: optional(number),
})));
const gate: FieldCheck = (value) => fields(value, {
  metricSummary: text, hardPrerequisiteIds: strings,
  maxControlPlaneTaxRatio: optional(number), requirePairedCausalUplift: optional(flag),
  onPrerequisiteFailure: (failure) => failure === "diagnostic_only",
});
const evidence = { id: text, title: text, maturity, counterexample: text, leafBindings: leaves };

function isTree(value: unknown): value is DomainVerifyTreePack {
  return fields(value, {
    packId: text, packVersion: text, zeroEgressRequired: flag,
    rfcPair: (pair) => Array.isArray(pair) && pair.length === 2 && pair.every(text),
    rootOutcome: (root) => fields(root, {
      kind: (kind) => kind === "root_outcome", id: text, statement: text, domainIds: strings,
      metaInvariants: array((invariant) => fields(invariant, { id: metaInvariant, title: text, rule: text })),
    }),
    domains: array((domain) => fields(domain, {
      kind: (kind) => kind === "domain", id: text, title: text, journeyIds: strings, benchmarkIds: strings,
    })),
    systemInvariants: array((invariant) => fields(invariant, {
      ...evidence, kind: (kind) => kind === "system_invariant", ownerContract: text,
      predicateSummary: text, ledgerRefs: ledgers,
    })),
    subsystemBranches: array((branch) => fields(branch, {
      ...evidence, kind: (kind) => kind === "subsystem_branch", ownerContract: text,
      parentJourneyIds: strings, parentBenchmarkIds: strings, requiresSystemInvariants: strings,
      ledgerRefs: ledgers, efficiencyGate: optional(gate),
    })),
    journeys: array((journey) => fields(journey, {
      ...evidence, kind: (kind) => kind === "journey", domainId: text, productInvariants: strings,
      requiresSystemInvariants: strings, subsystemBranchIds: optional(strings),
      ledgerRefs: ledgers, efficiencyGate: optional(gate),
    })),
    externalPackBindings: optional(array((binding) => fields(binding, {
      pack_id: text, repository: text, tier: externalTier, mount_env_var: text,
      pinned_revision: optional(text), manifest_sha256: optional(text), manifest_path: optional(text),
    }))),
    relatedOpenPrWatches: optional(array((watch) => fields(watch, {
      prNumber: number, title: text, targetNodeIds: strings, rationale: text,
    }))),
    benchmarks: array((benchmark) => fields(benchmark, {
      ...evidence, kind: (kind) => kind === "benchmark", domainId: text, tier: benchmarkTier,
      requiresSystemInvariants: strings, subsystemBranchIds: optional(strings),
      failureModesCovered: strings, efficiencyGate: gate,
    })),
  });
}

function reject(field: string, message: string) {
  const violation = { code: "invalid_domain_pack_validation_input", field, message };
  return { exitCode: 2, result: { ok: false, violations: [violation], findings: [] } };
}

/** Decode one request without reading stdin or changing process state. */
export function validateDomainPackInput(input: unknown) {
  if (!object(input) || !Object.hasOwn(input, "manifest") || !isTree(input.tree)) {
    return reject("tree", "Expected a manifest and an in-memory VerifyTree declaration.");
  }
  const result = validateDomainPackTree(input.manifest, input.tree);
  return { exitCode: result.ok ? 0 : 1, result };
}

function readRequest() {
  let input: unknown;
  try {
    input = JSON.parse(readFileSync(0, "utf8"));
  } catch {
    return reject("input", "Expected a JSON object on stdin.");
  }
  return validateDomainPackInput(input);
}

if (import.meta.main) {
  const { exitCode, result } = readRequest();
  process.stdout.write(JSON.stringify(result) + "\n");
  process.exitCode = exitCode;
}
