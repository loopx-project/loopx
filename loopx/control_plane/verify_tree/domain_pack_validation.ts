import { BARE_SHA256_PATTERN } from "../content_digest.ts";
import {
  type DomainPackManifest,
  type DomainPackQualificationInput,
  type DomainPackQualificationReceipt,
  type DomainPackViolation,
  type MountedVerifyTreePackSummary,
  domainPackManifestRequiresZeroEgress,
  qualifyDomainPackExecution,
  validateDomainPackManifest,
} from "../domain_pack/manifest.ts";
import { evaluateVerifyTreeDrift, observeExternalVerifyTreeBinding } from "./drift_guard.ts";
import { type LocalVerifyTreeWorkspace, withLocalVerifyTreeWorkspace } from "./local_workspace.ts";
import type { DomainVerifyTreePack, DriftFinding, ExternalPackBinding } from "./types.ts";

export { validateDomainPackManifest };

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
  /** Trusted host configuration for an isolated external mount. */
  readonly externalVerifyTree?: ExternalPackBinding;
  readonly operator: {
    readonly manifestDigest: string;
    readonly capabilityId: string;
    /** Binds this handler to one CLI declaration in the pinned manifest. */
    readonly cliToolId?: string;
    readonly run: (input: Input, workspace: LocalVerifyTreeWorkspace) => Promise<Output>;
  };
}

type OperatorRefusal = {
  readonly ok: false;
  readonly violations: readonly DomainPackViolation[];
  readonly findings: readonly DriftFinding[];
};

export type DomainPackOperatorResult<Output> =
  | OperatorRefusal
  | { readonly ok: true; readonly qualification: DomainPackQualificationReceipt;
      readonly observedExternalVerifyTree?: MountedVerifyTreePackSummary;
      readonly commit: string; readonly output: Output };

function qualifyExternalMount(
  manifest: DomainPackManifest,
  binding: ExternalPackBinding,
  env: Readonly<Record<string, string | undefined>>,
): OperatorRefusal | { readonly ok: true; readonly observation: MountedVerifyTreePackSummary } {
  const expected = manifest.verify_tree_pack;
  const refuse = (code: string, message: string, findings: readonly DriftFinding[] = []): OperatorRefusal => ({
    ok: false,
    violations: [{ code, field: "verify_tree_pack", message }],
    findings,
  });
  if (
    expected.pack_id !== binding.pack_id ||
    !expected.tiers.some((tier) => tier === binding.tier) ||
    !expected.tiers.every((tier) => tier === "L0_core" || tier === "L1_public" || tier === binding.tier) ||
    !binding.pinned_revision ||
    !binding.manifest_sha256
  ) {
    return refuse(
      "domain_verify_tree_external_binding_mismatch",
      "The host binding must cover the required external tier and pin the checkout and manifest.",
    );
  }

  const { result, findings } = observeExternalVerifyTreeBinding(binding, env);
  if (result.status === "skipped_unmounted_public_contributor") {
    return refuse("verify_tree_pack_not_mounted", "The required host VerifyTree checkout is unavailable.");
  }
  if (result.status !== "passed" || !result.actual_revision || !result.actual_manifest_sha256) {
    return refuse(
      "verify_tree_pack_unverified", "The host VerifyTree checkout did not match its pinned binding.", findings,
    );
  }
  return {
    ok: true,
    observation: {
      pack_id: result.pack_id,
      status: "mounted_verified",
      pinned_revision: result.actual_revision,
      manifest_sha256: result.actual_manifest_sha256,
      tiers: [result.tier],
    },
  };
}

/**
 * Dispatch a registered read-only operator after declaration and live
 * qualification checks. The host supplies the code, workspace and observed
 * qualification facts for the same execution environment. A local worktree
 * inherits that environment, including its network and privilege boundary.
 * Declaration entrypoints are descriptive here.
 * Projected operators return only a primitive digest or opaque reference.
 * Their error details stay with the host. Workspace errors still propagate.
 */
export async function runDomainPackOperator<Input, Output>(
  request: {
    readonly manifest: unknown;
    readonly tree: DomainVerifyTreePack;
    readonly capabilityId: string;
    readonly cli?: {
      readonly command: string;
      readonly inputSchemaVersion: string;
      readonly execute?: boolean;
    };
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

  const refuse = (code: string, field: string, message: string): OperatorRefusal => ({
    ok: false, findings: [], violations: [{ code, field, message }],
  });
  const operator = host.operator;
  if (operator.manifestDigest !== manifest.manifest_digest || operator.capabilityId !== request.capabilityId) {
    return refuse("domain_pack_operator_not_registered", "capability_id",
      "Register the requested operator for this exact manifest before execution.");
  }
  const capability = manifest.capabilities.find((entry) => entry.capability_id === request.capabilityId);
  if (capability?.kind !== "operator" || capability.side_effect !== "read_only" || capability.requires_network) {
    return refuse("domain_pack_operator_not_local_read_only", "capability_id",
      "This workspace runner accepts read-only operators without network requirements.");
  }
  const cli = request.cli;
  if (operator.cliToolId !== undefined || cli !== undefined) {
    const tool = manifest.cli_tools?.find((entry) => entry.tool_id === operator.cliToolId);
    if (!tool || !cli || tool.capability_id !== capability.capability_id ||
        tool.command !== cli.command || tool.input_schema_version !== cli.inputSchemaVersion ||
        (tool.requires_execute_flag && cli.execute !== true)) {
      return refuse("domain_pack_cli_binding_mismatch", "cli_tools",
        "Match the registered tool, capability, command, input schema and required execution flag.");
    }
  }
  const external = host.externalVerifyTree === undefined
    ? undefined
    : qualifyExternalMount(manifest, host.externalVerifyTree, host.qualification.env ?? {});
  if (external?.ok === false) {
    return external;
  }
  const qualification = qualifyDomainPackExecution({
    ...host.qualification,
    manifest,
    ...(external === undefined ? {} : { mounted_verify_tree_packs: [external.observation] }),
  });
  if (!qualification.qualified) {
    return { ok: false, findings: [], violations: qualification.violations };
  }
  const projection = manifest.domain_state_projection;
  return withLocalVerifyTreeWorkspace(host.workspace, async (workspace) => {
    let output: Output;
    try {
      output = await operator.run(request.input, workspace);
    } catch (error) {
      if (!projection) throw error;
      return refuse("domain_pack_projected_operator_failed", "output",
        "The projected operator failed. Inspect the private host diagnostics.");
    }
    if (projection) {
      // Never stringify provider objects or echo their contents on failure.
      const valid = typeof output === "string" && (
        projection.projection_mode === "digest_only"
          ? BARE_SHA256_PATTERN.test(output)
          : projection.projection_mode === "opaque_summary_ref" && /^ref:[0-9a-f]{32}$/.test(output)
      );
      if (!valid) {
        return refuse("domain_pack_invalid_state_projection", "output",
          "Return only the digest or opaque reference declared by the pack.");
      }
    }
    return {
      ok: true,
      qualification,
      ...(external === undefined ? {} : { observedExternalVerifyTree: external.observation }),
      commit: workspace.commit,
      output,
    };
  });
}
