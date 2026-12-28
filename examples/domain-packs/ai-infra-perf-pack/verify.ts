import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

import { validateDomainPackManifest } from "../../../loopx/control_plane/domain_pack/manifest.ts";
import { runDomainPackOperator } from "../../../loopx/control_plane/verify_tree/domain_pack_validation.ts";
import type { DomainVerifyTreePack } from "../../../loopx/control_plane/verify_tree/types.ts";
import type { ReplayStep, ReplayWorkload } from "./operator.ts";

const folder = "examples/domain-packs/ai-infra-perf-pack";
const repository = fileURLToPath(new URL("../../../", import.meta.url));
const capabilityId = "ai-infra-perf.prefix-replay";
const packId = "ai-infra-perf-pack";
const title = "Verify deterministic prefix-cache scheduling";

const manifest = {
  schema_version: "loopx_domain_pack_manifest_v0",
  pack_id: packId,
  pack_version: "0.1.0",
  title,
  capabilities: [{
    capability_id: capabilityId, kind: "operator",
    entrypoint: folder + "/operator.ts", side_effect: "read_only", requires_network: false,
  }],
  verify_tree_pack: { pack_id: packId, tiers: ["L0_core", "L1_public"], optional_for_public_contributors: false },
  external_event_ledger: {
    enabled: false, schema_version: "loopx_external_event_ledger_v0",
    editable_by_owner: false, zero_egress_required: false,
  },
  byoc_policy: {
    zero_egress_required: false, network_policy: "loopback_only", allowed_hosts: [],
    require_telemetry_suppressed: true,
  },
  authority_policy: {
    grants_goal_authority: false, grants_merge_authority: false, require_explicit_owner_gate_for_external_writes: true,
  },
};

const tree: DomainVerifyTreePack = {
  packId, packVersion: manifest.pack_version, zeroEgressRequired: false,
  rfcPair: ["docs/architecture/rfcs/verify-tree-v0.md", "docs/architecture/rfcs/verify-tree-v0.zh-CN.md"],
  rootOutcome: { kind: "root_outcome", id: "root", statement: title, metaInvariants: [], domainIds: ["serving"] },
  domains: [{ kind: "domain", id: "serving", title, journeyIds: ["prefix-replay"], benchmarkIds: [] }],
  systemInvariants: [], subsystemBranches: [], benchmarks: [],
  journeys: [{
    kind: "journey", id: "prefix-replay", domainId: "serving", title, maturity: "planned_gap",
    productInvariants: ["Order and reused and computed token counts match the independent reference."],
    requiresSystemInvariants: [],
    counterexample: "A block from an unrelated prefix is treated as a hit.",
    leafBindings: [{
      id: "public-prefix-oracle", runner: "cli_blackbox", path: folder + "/verify.ts",
      lifecycle: "active", writeBoundaryIsolated: true, summary: "Compare the full replay trace with a literal-prefix oracle.",
    }],
  }],
};

const edgeCases: ReplayWorkload = {
  blockSize: 2,
  batches: [
    [{ id: "seed", tokens: [1, 2, 3, 4, 99] }, { id: "parent-seed", tokens: [8, 8, 42] }],
    [
      { id: "other-parent", tokens: [8, 8, 3, 4, 9] },
      { id: "short", tokens: [1, 2, 9] },
      { id: "first-tie", tokens: [1, 2, 3, 4, 99] },
      { id: "second-tie", tokens: [1, 2, 3, 4, 77] },
    ],
    [{ id: "other-parent-warm", tokens: [8, 8, 3, 4, 0] }, { id: "partial", tokens: [8] }],
    [
      { id: "new-prefix", tokens: [30, 31, 40, 41] },
      { id: "unrelated", tokens: [50, 51] },
      { id: "branch", tokens: [30, 31, 35, 36] },
      { id: "extend", tokens: [30, 31, 40, 41, 42, 43] },
      { id: "promoted-again", tokens: [30, 31, 40, 41, 42, 43, 99] },
      { id: "branch-late", tokens: [30, 31, 35, 36, 98] },
    ],
  ],
};

const expectedEdges: ReplayStep[] = [
  { id: "seed", reusedTokens: 0, computedTokens: 5 },
  { id: "parent-seed", reusedTokens: 0, computedTokens: 3 },
  { id: "first-tie", reusedTokens: 4, computedTokens: 1 },
  { id: "second-tie", reusedTokens: 4, computedTokens: 1 },
  { id: "other-parent", reusedTokens: 2, computedTokens: 3 },
  { id: "short", reusedTokens: 2, computedTokens: 1 },
  { id: "other-parent-warm", reusedTokens: 4, computedTokens: 1 },
  { id: "partial", reusedTokens: 0, computedTokens: 1 },
  { id: "new-prefix", reusedTokens: 0, computedTokens: 4 },
  { id: "extend", reusedTokens: 4, computedTokens: 2 },
  { id: "promoted-again", reusedTokens: 6, computedTokens: 1 },
  { id: "branch", reusedTokens: 2, computedTokens: 2 },
  { id: "branch-late", reusedTokens: 4, computedTokens: 1 },
  { id: "unrelated", reusedTokens: 0, computedTokens: 2 },
];

const skewed: ReplayWorkload = {
  blockSize: 4,
  batches: Array.from({ length: 8 }, (_, wave) => Array.from({ length: 16 }, (_, rank) => {
    const route = rank % 5 === 0 ? 4 + wave * 16 + rank : rank % 3;
    return {
      id: String(wave * 16 + rank),
      tokens: [route, 1, 2, 3, 4, 5, 6, 7, rank % 4, 10, 11, 12, wave],
    };
  })),
};

// Compare literal token arrays from previous requests. This oracle shares no
// hash, cache index, prefix-matching code, or scheduling implementation.
function referenceReplay({ blockSize, batches }: ReplayWorkload): ReplayStep[] {
  const served: (readonly number[])[] = [];
  return batches.flatMap((batch) => {
    const pending = batch.map((request, arrival) => ({ request, arrival }));
    const steps: ReplayStep[] = [];
    while (pending.length > 0) {
      const ranked = pending.map(({ request, arrival }) => {
        const longest = Math.max(0, ...served.map((previous) => {
          const end = Math.min(request.tokens.length, previous.length);
          let length = 0;
          while (length < end && request.tokens[length] === previous[length]) length++;
          return Math.floor(length / blockSize) * blockSize;
        }));
        return { request, arrival, longest };
      });
      ranked.sort((left, right) => right.longest - left.longest || left.arrival - right.arrival);
      const { request, arrival, longest } = ranked[0]!;
      steps.push({ id: request.id, reusedTokens: longest, computedTokens: request.tokens.length - longest });
      served.push(request.tokens);
      pending.splice(pending.findIndex((item) => item.arrival === arrival), 1);
    }
    return steps;
  });
}

const timedReplay = `
import assert from "node:assert/strict";
assert.equal(process.permission.has("fs.write"), false);
let input = "";
for await (const chunk of process.stdin) input += chunk.toString();
const workload = JSON.parse(input);
const start = process.hrtime.bigint();
const trace = replay(workload);
console.log(JSON.stringify({ trace, elapsedNs: Number(process.hrtime.bigint() - start) }));
`;
const operatorProgram = `
import { pathToFileURL } from "node:url";
const { replayPrefixCache: replay } = await import(pathToFileURL(process.argv[1]).href);
` + timedReplay;
const referenceProgram = "const replay = " + referenceReplay.toString() + ";\n" + timedReplay;

interface TimedReplay {
  readonly trace: ReplayStep[];
  readonly elapsedNs: number;
}

function runTimedReplay(cwd: string, workload: ReplayWorkload, entry?: string): TimedReplay {
  const argumentsForReplay = entry
    ? ["--allow-fs-read=" + entry, "--eval", operatorProgram, entry]
    : ["--eval", referenceProgram];
  const child = spawnSync(process.execPath, [
    "--permission", "--experimental-strip-types", "--input-type=module", ...argumentsForReplay,
  ], { cwd, env: {}, input: JSON.stringify(workload), encoding: "utf8", timeout: 8000 });
  if (child.error) throw child.error;
  assert.equal(child.status, 0, child.stderr);
  return JSON.parse(child.stdout) as TimedReplay;
}

function verify(cwd: string, entry: string) {
  assert.deepEqual(referenceReplay(edgeCases), expectedEdges);
  assert.deepEqual(runTimedReplay(cwd, edgeCases, entry).trace, expectedEdges);
  const expected = referenceReplay(skewed);
  assert.deepEqual(runTimedReplay(cwd, skewed, entry).trace, expected);

  // New cache state on every replay. Timing starts before key construction or
  // literal matching. Every sample must reproduce the same complete trace.
  const samples = [false, true, true, false].map((hashed) => {
    const { trace, elapsedNs } = runTimedReplay(cwd, skewed, hashed ? entry : undefined);
    assert.deepEqual(trace, expected);
    assert(Number.isSafeInteger(elapsedNs) && elapsedNs >= 0);
    return { algorithm: hashed ? "hashed" : "reference", elapsedNs };
  });
  return {
    tier0: {
      matched: true, workloads: 2, comparedRequests: expectedEdges.length + expected.length,
      traceSha256: createHash("sha256").update(JSON.stringify([expectedEdges, expected])).digest("hex"),
    },
    tier1: {
      workloadSha256: createHash("sha256").update(JSON.stringify(skewed)).digest("hex"),
      timingClassification: "diagnostic_only", samples,
    },
  };
}

const [commit, command, ...extra] = process.argv.slice(2);
assert(commit && /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/.test(commit) && extra.length === 0,
  "Pass a full Git commit ID and optionally trace-digest or trace-ref.");
const privateTrace = command === "trace-ref";
for (const file of privateTrace ? ["verify.ts", "private-trace.ts"] : ["verify.ts"]) {
  const verifier = readFileSync(new URL(file, import.meta.url));
  const pinned = execFileSync("git", ["-C", repository, "show", commit + ":" + folder + "/" + file]);
  assert(verifier.equals(pinned), "The verifier source must match the pinned revision.");
}
// The host owns the handler. Never evaluate a command or path from CLI input.
const toolId = "ai-infra-perf.trace";
const inputSchemaVersion = "prefix_replay_v0";
const projected = command !== undefined;
const declaration = projected ? {
  ...manifest,
  cli_tools: [{
    tool_id: toolId, command: privateTrace ? "trace-ref" : "trace-digest", capability_id: capabilityId,
    input_schema_version: inputSchemaVersion, side_effect: "read_only", requires_execute_flag: false,
  }],
  domain_state_projection: privateTrace ? {
    storage_backend: "self_hosted_postgres", namespace: "sample_prefix",
    projection_mode: "opaque_summary_ref", core_schema_coupling: false, zero_egress_required: false,
  } : {
    storage_backend: "external_out_of_tree", namespace: "sample.prefix",
    projection_mode: "digest_only", core_schema_coupling: false, zero_egress_required: false,
  },
} : manifest;
const binding = validateDomainPackManifest(declaration);
assert(binding.ok && binding.manifest_digest, JSON.stringify(binding.violations));
const manifestDigest = binding.manifest_digest;
type Report = string | ReturnType<typeof verify>;
const dispatch = (lookup?: (digest: string) => string) => runDomainPackOperator<null, Report>({
  manifest: declaration, tree, capabilityId, input: null,
  cli: projected ? { command, inputSchemaVersion } : undefined,
}, {
  workspace: { repository, commit },
  qualification: {
    env: { LOOPX_BYOC_ZERO_EGRESS: process.env.LOOPX_BYOC_ZERO_EGRESS },
    available_capabilities: [capabilityId],
  },
  operator: {
    capabilityId, manifestDigest,
    cliToolId: projected ? toolId : undefined,
    run: async (_input, { cwd }) => {
      const entry = resolve(cwd, manifest.capabilities[0]!.entrypoint);
      const report = verify(cwd, entry);
      if (lookup) return lookup(report.tier0.traceSha256);
      return projected ? report.tier0.traceSha256 : report;
    },
  },
});
const result = privateTrace
  ? await (await import("./private-trace.ts")).withPrivateTrace(
      commit, JSON.stringify([expectedEdges, referenceReplay(skewed)]), dispatch,
    )
  : await dispatch();
if (result.ok) {
  console.log(JSON.stringify({
    ok: true, commit: result.commit, manifestSha256: result.qualification.manifest_digest,
    zeroEgressEnforced: result.qualification.zero_egress_enforced,
    ...(typeof result.output === "string"
      ? { [privateTrace ? "summaryRef" : "traceSha256"]: result.output }
      : result.output),
  }));
} else {
  console.log(JSON.stringify(result));
  process.exitCode = 1;
}
