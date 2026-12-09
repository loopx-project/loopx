import {
  type DomainPackManifest,
  type DomainPackQualificationInput,
  type DomainPackQualificationReceipt,
  type DomainPackViolation,
  domainPackManifestRequiresZeroEgress,
  qualifyDomainPackExecution,
  validateDomainPackManifest,
} from "../domain_pack/manifest.ts";
import { evaluateVerifyTreeDrift } from "./drift_guard.ts";
import { type LocalVerifyTreeWorkspace, withLocalVerifyTreeWorkspace } from "./local_workspace.ts";
import type { DomainVerifyTreePack, DriftFinding } from "./types.ts";

export interface DomainPackTreeValidationResult {
  readonly ok: boolean;
  readonly violations: readonly DomainPackViolation[];
  readonly findings: readonly DriftFinding[];
}

/** Check declarations without inspecting mounted packs, running leaves, or granting execution. */
export function validateDomainPackTree(
  rawManifest: unknown,
  tree: DomainVerifyTreePack,
): DomainPackTreeValidationResult {
  const validation = validateDomainPackManifest(rawManifest);
  if (!validation.ok || validation.manifest === null) {
    return { ok: false, violations: validation.violations, findings: [] };
  }
  return checkTreeBinding(validation.manifest, tree);
}

function checkTreeBinding(manifest: DomainPackManifest, tree: DomainVerifyTreePack): DomainPackTreeValidationResult {
  if (manifest.verify_tree_pack.pack_id !== tree.packId) {
    return {
      ok: false,
      violations: [{
        code: "domain_verify_tree_pack_id_mismatch",
        field: "verify_tree_pack.pack_id",
        message: "The supplied verification tree must match the manifest binding.",
      }],
      findings: [],
    };
  }

  if (domainPackManifestRequiresZeroEgress(manifest) && !tree.zeroEgressRequired) {
    return {
      ok: false,
      violations: [{
        code: "domain_verify_tree_zero_egress_required",
        field: "zeroEgressRequired",
        message: "The verification tree must retain the manifest's zero-egress policy.",
      }],
      findings: [],
    };
  }

  const drift = evaluateVerifyTreeDrift({ pack: tree, checkRepoFilesystem: false });
  return { ok: drift.ok, violations: [], findings: drift.findings };
}

export interface DomainPackOperatorHost<Input, Output> {
  readonly workspace: { readonly repository: string; readonly commit: string };
  readonly qualification: Omit<DomainPackQualificationInput, "manifest">;
  readonly operator: {
    readonly manifestDigest: string;
    readonly capabilityId: string;
    readonly run: (input: Input, workspace: LocalVerifyTreeWorkspace) => Promise<Output>;
  };
}

export type DomainPackOperatorResult<Output> =
  | { readonly ok: false; readonly violations: readonly DomainPackViolation[]; readonly findings: readonly DriftFinding[] }
  | { readonly ok: true; readonly qualification: DomainPackQualificationReceipt;
      readonly commit: string; readonly output: Output };

/**
 * Dispatch a registered read-only operator after declaration and live
 * qualification checks. The host supplies the code, workspace and observed
 * qualification facts for the same execution environment. A local worktree
 * inherits that environment, including its network and privilege boundary.
 * Declaration entrypoints are descriptive here.
 * Operator and workspace errors propagate after cleanup.
 */
export async function runDomainPackOperator<Input, Output>(
  request: {
    readonly manifest: unknown;
    readonly tree: DomainVerifyTreePack;
    readonly capabilityId: string;
    readonly input: Input;
  },
  host: DomainPackOperatorHost<Input, Output>,
): Promise<DomainPackOperatorResult<Output>> {
  const { manifest, violations } = validateDomainPackManifest(request.manifest);
  if (manifest === null) {
    return { ok: false, violations, findings: [] };
  }
  const binding = checkTreeBinding(manifest, request.tree);
  if (!binding.ok) {
    return { ok: false, violations: binding.violations, findings: binding.findings };
  }

  const operator = host.operator;
  if (operator.manifestDigest !== manifest.manifest_digest || operator.capabilityId !== request.capabilityId) {
    return {
      ok: false,
      findings: [],
      violations: [{
        code: "domain_pack_operator_not_registered",
        field: "capability_id",
        message: "Register the requested operator for this exact manifest before execution.",
      }],
    };
  }
  const capability = manifest.capabilities.find((entry) => entry.capability_id === request.capabilityId);
  if (capability?.kind !== "operator" || capability.side_effect !== "read_only" || capability.requires_network) {
    return {
      ok: false,
      findings: [],
      violations: [{
        code: "domain_pack_operator_not_local_read_only",
        field: "capability_id",
        message: "This workspace runner accepts read-only operators without network requirements.",
      }],
    };
  }
  const qualification = qualifyDomainPackExecution({ ...host.qualification, manifest });
  if (!qualification.qualified) {
    return { ok: false, findings: [], violations: qualification.violations };
  }
  return withLocalVerifyTreeWorkspace(host.workspace, async (workspace) => ({
    ok: true,
    qualification,
    commit: workspace.commit,
    output: await operator.run(request.input, workspace),
  }));
}
