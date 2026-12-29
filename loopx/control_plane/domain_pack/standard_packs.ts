/**
 * TypeScript single authority for LoopX's neutral Standard Loop Pack catalog
 * and deterministic starter-scaffold planner.
 *
 * All standard pack manifests are validated through the existing single owner
 * (`validateDomainPackManifest` in `./manifest.ts`) and strictly enforce:
 * - Zero Lark, chat-bot, or cloud-credential dependencies
 * - Non-escalating authority (`grants_goal_authority: false`, `grants_merge_authority: false`)
 * - Public L0/L1 VerifyTree bindings with optional private L2/L3 degradation
 */

import type { JsonObject } from "../effect_program.ts";
import {
  DOMAIN_PACK_MANIFEST_SCHEMA_VERSION,
  EXTERNAL_EVENT_LEDGER_CONTRACT_VERSION,
  validateDomainPackManifest,
  type DomainPackManifest,
  type DomainPackViolation,
} from "./manifest.ts";

export const STANDARD_LOOP_PACK_CATALOG_SCHEMA_VERSION =
  "loopx_standard_loop_pack_catalog_v0" as const;
export const STANDARD_LOOP_PACK_SCAFFOLD_SCHEMA_VERSION =
  "loopx_standard_loop_pack_scaffold_v0" as const;

export type StandardLoopPackSlug =
  | "issue-fix"
  | "exact-head-pr-review"
  | "long-horizon-ablation";

interface StandardPackBlueprint {
  readonly slug: StandardLoopPackSlug;
  readonly summary: string;
  readonly smoke_relpath: string;
  readonly guide_relpath: string;
  readonly raw_manifest: Readonly<Record<string, unknown>>;
}

export interface StandardLoopPackEntry {
  readonly slug: StandardLoopPackSlug;
  readonly pack_id: string;
  readonly pack_version: string;
  readonly title: string;
  readonly summary: string;
  readonly smoke_relpath: string;
  readonly guide_relpath: string;
  readonly neutral: true;
  readonly grants_goal_authority: false;
  readonly grants_merge_authority: false;
  readonly manifest_digest: string;
  readonly manifest: DomainPackManifest;
}

export interface StandardLoopPackCatalogResult {
  readonly ok: true;
  readonly schema_version: typeof STANDARD_LOOP_PACK_CATALOG_SCHEMA_VERSION;
  readonly pack_count: number;
  readonly neutral: true;
  readonly grants_goal_authority: false;
  readonly grants_merge_authority: false;
  readonly packs: readonly StandardLoopPackEntry[];
}

export interface StandardLoopPackShowResult {
  readonly ok: boolean;
  readonly schema_version: typeof STANDARD_LOOP_PACK_CATALOG_SCHEMA_VERSION;
  readonly pack?: StandardLoopPackEntry;
  readonly error?: string;
  readonly available_slugs?: readonly StandardLoopPackSlug[];
}

export interface StandardLoopPackScaffoldInput {
  readonly template: unknown;
  readonly pack_id?: unknown;
  readonly title?: unknown;
  readonly pack_version?: unknown;
}

export interface StandardLoopPackScaffoldResult {
  readonly ok: boolean;
  readonly schema_version: typeof STANDARD_LOOP_PACK_SCAFFOLD_SCHEMA_VERSION;
  readonly template?: StandardLoopPackSlug;
  readonly pack_id?: string;
  readonly pack_version?: string;
  readonly title?: string;
  readonly smoke_relpath?: string;
  readonly manifest_digest?: string;
  readonly neutral?: true;
  readonly grants_goal_authority?: false;
  readonly grants_merge_authority?: false;
  readonly manifest?: DomainPackManifest;
  readonly files?: Readonly<Record<string, string>>;
  readonly violations?: readonly DomainPackViolation[];
  readonly error?: string;
  readonly available_slugs?: readonly StandardLoopPackSlug[];
}

const STANDARD_PACK_BLUEPRINTS: readonly StandardPackBlueprint[] = [
  {
    slug: "issue-fix",
    summary:
      "Closed-loop issue reproduction, workspace fix, acceptance-loop verification, and evidence writeback.",
    smoke_relpath: "examples/issue-fix-acceptance-loop-smoke.py",
    guide_relpath: "docs/guides/first-bugfix-loop.md",
    raw_manifest: {
      schema_version: DOMAIN_PACK_MANIFEST_SCHEMA_VERSION,
      pack_id: "standard.issue_fix",
      pack_version: "0.1.0",
      title: "Standard Issue Closed-Loop Fix Pack",
      capabilities: [
        {
          capability_id: "standard.issue_fix.operator.loop",
          kind: "operator",
          entrypoint: "loopx/domain_packs/issue_fix.py",
          side_effect: "workspace_write",
          requires_network: false,
        },
        {
          capability_id: "standard.issue_fix.verifier.acceptance",
          kind: "verifier",
          entrypoint: "examples/issue-fix-acceptance-loop-smoke.py",
          side_effect: "read_only",
          requires_network: false,
        },
      ],
      verify_tree_pack: {
        pack_id: "standard.issue_fix.verify_tree",
        tiers: ["L0_core", "L1_public"],
        manifest_sha256: null,
        pinned_revision: null,
        optional_for_public_contributors: true,
      },
      external_event_ledger: {
        enabled: true,
        schema_version: EXTERNAL_EVENT_LEDGER_CONTRACT_VERSION,
        editable_by_owner: true,
        zero_egress_required: true,
      },
      byoc_policy: {
        zero_egress_required: true,
        network_policy: "loopback_only",
        allowed_hosts: ["127.0.0.1", "localhost"],
        require_telemetry_suppressed: true,
      },
      authority_policy: {
        grants_goal_authority: false,
        grants_merge_authority: false,
        require_explicit_owner_gate_for_external_writes: true,
      },
    },
  },
  {
    slug: "exact-head-pr-review",
    summary:
      "Deterministic exact-head PR review packet, diff audit, and local-first readiness (wait_for_ci=false) with read-only review boundaries.",
    smoke_relpath: "examples/pr-review-command-smoke.py",
    guide_relpath: "CONTRIBUTING.md#5-minute-neutral-quickstart-standard-loop-packs",
    raw_manifest: {
      schema_version: DOMAIN_PACK_MANIFEST_SCHEMA_VERSION,
      pack_id: "standard.exact_head_pr_review",
      pack_version: "0.1.0",
      title: "Standard Exact-Head PR Review Pack",
      capabilities: [
        {
          capability_id: "standard.pr_review.operator.packet",
          kind: "operator",
          entrypoint: "loopx/pr_review.py",
          side_effect: "read_only",
          requires_network: false,
        },
        {
          capability_id: "standard.pr_review.verifier.contract",
          kind: "verifier",
          entrypoint: "examples/pr-review-command-smoke.py",
          side_effect: "read_only",
          requires_network: false,
        },
      ],
      verify_tree_pack: {
        pack_id: "standard.exact_head_pr_review.verify_tree",
        tiers: ["L0_core", "L1_public"],
        manifest_sha256: null,
        pinned_revision: null,
        optional_for_public_contributors: true,
      },
      external_event_ledger: {
        enabled: false,
        schema_version: EXTERNAL_EVENT_LEDGER_CONTRACT_VERSION,
        editable_by_owner: true,
        zero_egress_required: true,
      },
      byoc_policy: {
        zero_egress_required: true,
        network_policy: "zero_egress",
        allowed_hosts: [],
        require_telemetry_suppressed: true,
      },
      authority_policy: {
        grants_goal_authority: false,
        grants_merge_authority: false,
        require_explicit_owner_gate_for_external_writes: true,
      },
    },
  },
  {
    slug: "long-horizon-ablation",
    summary:
      "Versioned hypothesis ledger, train/eval dataset window guards, and paired long-horizon ablation replanning.",
    smoke_relpath: "examples/ml-experiment-domain-pack-smoke.py",
    guide_relpath: "CONTRIBUTING.md#5-minute-neutral-quickstart-standard-loop-packs",
    raw_manifest: {
      schema_version: DOMAIN_PACK_MANIFEST_SCHEMA_VERSION,
      pack_id: "standard.long_horizon_ablation",
      pack_version: "0.1.0",
      title: "Standard Long-Horizon Ablation Pack",
      capabilities: [
        {
          capability_id: "standard.ablation.operator.experiment",
          kind: "operator",
          entrypoint: "loopx/domain_packs/ml_experiment.py",
          side_effect: "read_only",
          requires_network: false,
        },
        {
          capability_id: "standard.ablation.verifier.evidence",
          kind: "verifier",
          entrypoint: "examples/ml-experiment-domain-pack-smoke.py",
          side_effect: "read_only",
          requires_network: false,
        },
      ],
      verify_tree_pack: {
        pack_id: "standard.long_horizon_ablation.verify_tree",
        tiers: ["L0_core", "L1_public"],
        manifest_sha256: null,
        pinned_revision: null,
        optional_for_public_contributors: true,
      },
      external_event_ledger: {
        enabled: true,
        schema_version: EXTERNAL_EVENT_LEDGER_CONTRACT_VERSION,
        editable_by_owner: true,
        zero_egress_required: true,
      },
      byoc_policy: {
        zero_egress_required: true,
        network_policy: "zero_egress",
        allowed_hosts: [],
        require_telemetry_suppressed: true,
      },
      authority_policy: {
        grants_goal_authority: false,
        grants_merge_authority: false,
        require_explicit_owner_gate_for_external_writes: true,
      },
    },
  },
];

const AVAILABLE_SLUGS: readonly StandardLoopPackSlug[] =
  STANDARD_PACK_BLUEPRINTS.map((bp) => bp.slug);

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function buildValidatedEntry(blueprint: StandardPackBlueprint): StandardLoopPackEntry {
  const result = validateDomainPackManifest(blueprint.raw_manifest);
  if (!result.ok || result.manifest === null || result.manifest_digest === null) {
    throw new Error(
      `built-in standard pack '${blueprint.slug}' failed manifest validation: ${JSON.stringify(result.violations)}`,
    );
  }
  return {
    slug: blueprint.slug,
    pack_id: result.manifest.pack_id,
    pack_version: result.manifest.pack_version,
    title: result.manifest.title,
    summary: blueprint.summary,
    smoke_relpath: blueprint.smoke_relpath,
    guide_relpath: blueprint.guide_relpath,
    neutral: true,
    grants_goal_authority: false,
    grants_merge_authority: false,
    manifest_digest: result.manifest_digest,
    manifest: result.manifest,
  };
}

function findBlueprint(slug: unknown): StandardPackBlueprint | null {
  if (typeof slug !== "string") {
    return null;
  }
  const normalized = slug.trim();
  for (const blueprint of STANDARD_PACK_BLUEPRINTS) {
    if (blueprint.slug === normalized) {
      return blueprint;
    }
  }
  return null;
}

export function listStandardLoopPacks(): StandardLoopPackCatalogResult {
  const packs = STANDARD_PACK_BLUEPRINTS.map((bp) => buildValidatedEntry(bp));
  return {
    ok: true,
    schema_version: STANDARD_LOOP_PACK_CATALOG_SCHEMA_VERSION,
    pack_count: packs.length,
    neutral: true,
    grants_goal_authority: false,
    grants_merge_authority: false,
    packs,
  };
}

export function showStandardLoopPack(slug: unknown): StandardLoopPackShowResult {
  const blueprint = findBlueprint(slug);
  if (blueprint === null) {
    return {
      ok: false,
      schema_version: STANDARD_LOOP_PACK_CATALOG_SCHEMA_VERSION,
      error: `unknown standard loop pack '${String(slug ?? "")}'`,
      available_slugs: AVAILABLE_SLUGS,
    };
  }
  return {
    ok: true,
    schema_version: STANDARD_LOOP_PACK_CATALOG_SCHEMA_VERSION,
    pack: buildValidatedEntry(blueprint),
  };
}

function renderScaffoldReadme(entry: {
  readonly slug: StandardLoopPackSlug;
  readonly pack_id: string;
  readonly pack_version: string;
  readonly title: string;
  readonly summary: string;
  readonly smoke_relpath: string;
}): string {
  return [
    `# ${entry.title}`,
    "",
    entry.summary,
    "",
    `- Template: \`${entry.slug}\``,
    `- Pack ID: \`${entry.pack_id}\``,
    `- Version: \`${entry.pack_version}\``,
    "- Authority boundary: `grants_goal_authority: false`, `grants_merge_authority: false`",
    "- Neutral runtime: zero chat-bot or cloud-credential dependencies",
    "",
    "## Validate and Qualify",
    "",
    "Use the same `loopx` CLI that created this pack and Node.js 24 LTS (`>=24.21.0`).",
    "If working from source, run `uv sync --extra test` in the LoopX checkout",
    "and activate its virtual environment (`source .venv/bin/activate` in Bash).",
    "Then change to the directory containing this README and `manifest.json`.",
    "",
    "```bash",
    "loopx domain-pack validate --manifest manifest.json --format json",
    "loopx domain-pack qualify --manifest manifest.json --offline-preview --format json",
    "```",
    "",
    "Check that both commands return `ok: true` and the same `manifest_digest`.",
    "The offline preview uses a synthetic BYOC observation and runs no workflow.",
    "",
    "To run against the live host BYOC zero-egress probe instead of the offline preview,",
    "omit `--offline-preview` and run inside an isolated loopback-only environment with",
    "`LOOPX_BYOC_ZERO_EGRESS=1`.",
    "",
    "## Run the Template Check from Source",
    "",
    "This optional check exercises the original template in a LoopX source checkout.",
    "From its root, use Git, Python 3.11+ and `uv`.",
    "",
    "```bash",
    `PYTHONOPTIMIZE=0 uv run --extra test python ${entry.smoke_relpath}`,
    "```",
    "",
  ].join("\n");
}

const SCAFFOLD_CONTROL_CHAR_RE = /[\u0000-\u001f\u007f]/;

function resolveOptionalStringOverride(
  field: "pack_id" | "title" | "pack_version",
  rawValue: unknown,
  fallback: string,
  violations: DomainPackViolation[],
): string {
  if (rawValue === undefined || rawValue === null) {
    return fallback;
  }
  if (typeof rawValue !== "string") {
    violations.push({
      code: "invalid_scaffold_override_type",
      field,
      message: `${field} override must be a string`,
    });
    return fallback;
  }
  if (SCAFFOLD_CONTROL_CHAR_RE.test(rawValue)) {
    violations.push({
      code: "invalid_scaffold_control_chars",
      field,
      message: `${field} override must be single-line text without ASCII control characters`,
    });
    return fallback;
  }
  const trimmed = rawValue.trim();
  return trimmed !== "" ? trimmed : fallback;
}

export function stripDigestForFile(
  manifest: DomainPackManifest,
): Record<string, unknown> {
  const { manifest_digest: _omittedDigest, ...rest } = manifest;
  return { ...rest };
}

export function planStandardLoopPackScaffold(
  input: StandardLoopPackScaffoldInput,
): StandardLoopPackScaffoldResult {
  const blueprint = findBlueprint(input.template);
  if (blueprint === null) {
    return {
      ok: false,
      schema_version: STANDARD_LOOP_PACK_SCAFFOLD_SCHEMA_VERSION,
      error: `unknown standard loop pack template '${String(input.template ?? "")}'`,
      available_slugs: AVAILABLE_SLUGS,
    };
  }

  const baseRaw = blueprint.raw_manifest;
  const overrideViolations: DomainPackViolation[] = [];
  const packId = resolveOptionalStringOverride(
    "pack_id",
    input.pack_id,
    String(baseRaw.pack_id),
    overrideViolations,
  );
  const title = resolveOptionalStringOverride(
    "title",
    input.title,
    String(baseRaw.title),
    overrideViolations,
  );
  const packVersion = resolveOptionalStringOverride(
    "pack_version",
    input.pack_version,
    String(baseRaw.pack_version),
    overrideViolations,
  );
  if (overrideViolations.length > 0) {
    return {
      ok: false,
      schema_version: STANDARD_LOOP_PACK_SCAFFOLD_SCHEMA_VERSION,
      template: blueprint.slug,
      violations: overrideViolations,
      error: "scaffolded domain pack overrides failed validation",
    };
  }

  const rawVerifyTree = isPlainRecord(baseRaw.verify_tree_pack)
    ? baseRaw.verify_tree_pack
    : {};
  const candidateRaw: Record<string, unknown> = {
    ...baseRaw,
    pack_id: packId,
    pack_version: packVersion,
    title,
    verify_tree_pack: {
      ...rawVerifyTree,
      pack_id: `${packId}.verify_tree`,
    },
  };

  const validated = validateDomainPackManifest(candidateRaw);
  if (!validated.ok || validated.manifest === null || validated.manifest_digest === null) {
    return {
      ok: false,
      schema_version: STANDARD_LOOP_PACK_SCAFFOLD_SCHEMA_VERSION,
      template: blueprint.slug,
      violations: validated.violations,
      error: "scaffolded domain pack manifest failed schema validation",
    };
  }

  const manifestJson = JSON.stringify(stripDigestForFile(validated.manifest), null, 2) + "\n";
  const readmeMd = renderScaffoldReadme({
    slug: blueprint.slug,
    pack_id: validated.manifest.pack_id,
    pack_version: validated.manifest.pack_version,
    title: validated.manifest.title,
    summary: blueprint.summary,
    smoke_relpath: blueprint.smoke_relpath,
  });

  return {
    ok: true,
    schema_version: STANDARD_LOOP_PACK_SCAFFOLD_SCHEMA_VERSION,
    template: blueprint.slug,
    pack_id: validated.manifest.pack_id,
    pack_version: validated.manifest.pack_version,
    title: validated.manifest.title,
    smoke_relpath: blueprint.smoke_relpath,
    manifest_digest: validated.manifest_digest,
    neutral: true,
    grants_goal_authority: false,
    grants_merge_authority: false,
    manifest: validated.manifest,
    files: {
      "manifest.json": manifestJson,
      "README.md": readmeMd,
    },
  };
}

export function listStandardLoopPacksFromRuntime(): JsonObject {
  return listStandardLoopPacks() as unknown as JsonObject;
}

export function showStandardLoopPackFromRuntime(
  params: JsonObject,
): JsonObject {
  return showStandardLoopPack(params.slug) as unknown as JsonObject;
}

export function planStandardLoopPackScaffoldFromRuntime(
  params: JsonObject,
): JsonObject {
  return planStandardLoopPackScaffold({
    template: params.template,
    pack_id: params.pack_id,
    title: params.title,
    pack_version: params.pack_version,
  }) as unknown as JsonObject;
}
