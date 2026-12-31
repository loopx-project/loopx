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
  type DomainPackSideEffectMode,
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
  readonly pack_id: string;
  readonly title: string;
  readonly operator_id: string;
  readonly operator_path: string;
  readonly operator_effect: DomainPackSideEffectMode;
  readonly verifier_id: string;
  readonly ledger_enabled: boolean;
  readonly loopback: boolean;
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
    pack_id: "standard.issue_fix",
    title: "Standard Issue Closed-Loop Fix Pack",
    operator_id: "standard.issue_fix.operator.loop",
    operator_path: "loopx/domain_packs/issue_fix.py",
    operator_effect: "workspace_write",
    verifier_id: "standard.issue_fix.verifier.acceptance",
    ledger_enabled: true,
    loopback: true,
  },
  {
    slug: "exact-head-pr-review",
    summary:
      "Deterministic exact-head PR review packet, diff audit, and local-first readiness (wait_for_ci=false) with read-only review boundaries.",
    smoke_relpath: "examples/pr-review-command-smoke.py",
    guide_relpath: "CONTRIBUTING.md#5-minute-neutral-quickstart-standard-loop-packs",
    pack_id: "standard.exact_head_pr_review",
    title: "Standard Exact-Head PR Review Pack",
    operator_id: "standard.pr_review.operator.packet",
    operator_path: "loopx/pr_review.py",
    operator_effect: "read_only",
    verifier_id: "standard.pr_review.verifier.contract",
    ledger_enabled: false,
    loopback: false,
  },
  {
    slug: "long-horizon-ablation",
    summary:
      "Versioned hypothesis ledger, train/eval dataset window guards, and paired long-horizon ablation replanning.",
    smoke_relpath: "examples/ml-experiment-domain-pack-smoke.py",
    guide_relpath: "CONTRIBUTING.md#5-minute-neutral-quickstart-standard-loop-packs",
    pack_id: "standard.long_horizon_ablation",
    title: "Standard Long-Horizon Ablation Pack",
    operator_id: "standard.ablation.operator.experiment",
    operator_path: "loopx/domain_packs/ml_experiment.py",
    operator_effect: "read_only",
    verifier_id: "standard.ablation.verifier.evidence",
    ledger_enabled: true,
    loopback: false,
  },
];

const AVAILABLE_SLUGS: readonly StandardLoopPackSlug[] =
  STANDARD_PACK_BLUEPRINTS.map((bp) => bp.slug);

const DEFAULT_PACK_VERSION = "0.1.0";

// List, show and init share the same operator, verifier and authority policy.
function standardManifest(
  pack: StandardPackBlueprint,
  packId = pack.pack_id,
  title = pack.title,
  version = DEFAULT_PACK_VERSION,
): Omit<DomainPackManifest, "manifest_digest"> {
  return {
    schema_version: DOMAIN_PACK_MANIFEST_SCHEMA_VERSION,
    pack_id: packId,
    pack_version: version,
    title,
    capabilities: [
      {
        capability_id: pack.operator_id,
        kind: "operator",
        entrypoint: pack.operator_path,
        side_effect: pack.operator_effect,
        requires_network: false,
      },
      {
        capability_id: pack.verifier_id,
        kind: "verifier",
        entrypoint: pack.smoke_relpath,
        side_effect: "read_only",
        requires_network: false,
      },
    ],
    verify_tree_pack: {
      pack_id: `${packId}.verify_tree`,
      tiers: ["L0_core", "L1_public"],
      manifest_sha256: null,
      pinned_revision: null,
      optional_for_public_contributors: true,
    },
    external_event_ledger: {
      enabled: pack.ledger_enabled,
      schema_version: EXTERNAL_EVENT_LEDGER_CONTRACT_VERSION,
      editable_by_owner: true,
      zero_egress_required: true,
    },
    byoc_policy: {
      zero_egress_required: true,
      network_policy: pack.loopback ? "loopback_only" : "zero_egress",
      allowed_hosts: pack.loopback ? ["127.0.0.1", "localhost"] : [],
      require_telemetry_suppressed: true,
    },
    authority_policy: {
      grants_goal_authority: false,
      grants_merge_authority: false,
      require_explicit_owner_gate_for_external_writes: true,
    },
  };
}

function buildValidatedEntry(blueprint: StandardPackBlueprint): StandardLoopPackEntry {
  const result = validateDomainPackManifest(standardManifest(blueprint));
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

  const overrideViolations: DomainPackViolation[] = [];
  const packId = resolveOptionalStringOverride(
    "pack_id",
    input.pack_id,
    blueprint.pack_id,
    overrideViolations,
  );
  const title = resolveOptionalStringOverride(
    "title",
    input.title,
    blueprint.title,
    overrideViolations,
  );
  const packVersion = resolveOptionalStringOverride(
    "pack_version",
    input.pack_version,
    DEFAULT_PACK_VERSION,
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

  const validated = validateDomainPackManifest(
    standardManifest(blueprint, packId, title, packVersion),
  );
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
