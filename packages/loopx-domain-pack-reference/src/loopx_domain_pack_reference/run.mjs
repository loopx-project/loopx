import { execFile } from "node:child_process";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const { runtime, python, repository, commit, manifest, guard, sample, input } =
  JSON.parse(readFileSync(0, "utf8"));
const { runDomainPackOperator } = await import(
  pathToFileURL(join(runtime, "control_plane/verify_tree/domain_pack_validation.ts")).href
);
const { validateDomainPackManifest } = await import(
  pathToFileURL(join(runtime, "control_plane/domain_pack/manifest.ts")).href
);

const invariant = manifest.title;
const tree = {
  packId: manifest.verify_tree_pack.pack_id,
  packVersion: manifest.pack_version,
  zeroEgressRequired: true,
  rfcPair: ["verify-tree-v0.md", "verify-tree-v0.zh-CN.md"],
  rootOutcome: {
    kind: "root_outcome", id: "root", statement: invariant, metaInvariants: [], domainIds: ["samples"],
  },
  domains: [{ kind: "domain", id: "samples", title: invariant, journeyIds: ["sample"], benchmarkIds: [] }],
  systemInvariants: [],
  subsystemBranches: [],
  benchmarks: [],
  journeys: [{
    kind: "journey",
    id: "sample",
    domainId: "samples",
    title: invariant,
    maturity: "planned_gap",
    productInvariants: [invariant],
    requiresSystemInvariants: [],
    counterexample: "The operator output differs from the expected trace",
    leafBindings: [{
      id: "expected-trace",
      runner: "out_of_tree_oracle",
      path: "cases.json",
      lifecycle: "active",
      writeBoundaryIsolated: true, // The host verified the oracle's read-only mount.
      summary: "Expected output trace from the installed reference package",
    }],
  }],
};

function runSample(data, workspace) {
  const entry = join(workspace.cwd, manifest.capabilities[0].entrypoint);
  return new Promise((resolve, reject) => {
    const child = execFile(
      python, ["-I", entry, "--operator", sample],
      { cwd: workspace.cwd, timeout: 8000 },
      (error, stdout) => {
        if (error) {
          reject(error);
          return;
        }
        try {
          resolve(JSON.parse(stdout));
        } catch (error) {
          reject(error);
        }
      },
    );
    child.stdin.on("error", reject);
    child.stdin.end(JSON.stringify(data));
  });
}

const { manifest_digest } = validateDomainPackManifest(manifest);
const capabilityId = manifest.capabilities[0].capability_id;
const result = await runDomainPackOperator({ manifest, tree, capabilityId, input }, {
  workspace: { repository, commit },
  qualification: {
    byoc_guard: guard,
    env: { LOOPX_BYOC_ZERO_EGRESS: process.env.LOOPX_BYOC_ZERO_EGRESS },
    available_capabilities: [capabilityId],
  },
  operator: { manifestDigest: manifest_digest, capabilityId, run: runSample },
});
console.log(JSON.stringify(result.ok
  ? { ok: true, output: result.output, commit: result.commit }
  : { ok: false, code: result.violations[0]?.code ?? "invalid_reference_tree" }));
