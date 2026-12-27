/**
 * Canonical Explore Lark Base record values, board styles, visual sync integrity guards,
 * and append-only source projection coverage checks.
 * Migrated from Python `loopx/extensions/lark/presentation/{explore_record_values,explore_visual_styles,explore_visual_integrity,explore_source_guard}.py`.
 */

import { createHash } from "node:crypto";

const GOAL_ID_FIELD = "LoopX Goal ID";
const RESULT_ID_FIELD = "LoopX Result ID";

export const BOARD_STYLE_AUTO_FLOW = "auto_flow";
export const BOARD_STYLE_SEMANTIC_LANE_COLUMNS = "semantic_lane_columns";

export interface ExploreBoardStyle {
  readonly name: string;
  readonly renderer: string;
  readonly source_key: string;
  readonly input_format: string;
  readonly extension: string;
}

const BOARD_STYLE_MAP: Record<string, ExploreBoardStyle> = {
  [BOARD_STYLE_AUTO_FLOW]: {
    name: BOARD_STYLE_AUTO_FLOW,
    renderer: "mermaid",
    source_key: "mermaid",
    input_format: "mermaid",
    extension: "mmd",
  },
  [BOARD_STYLE_SEMANTIC_LANE_COLUMNS]: {
    name: BOARD_STYLE_SEMANTIC_LANE_COLUMNS,
    renderer: "stage_svg",
    source_key: "svg",
    input_format: "svg",
    extension: "svg",
  },
};

export const BOARD_STYLES: readonly string[] = Object.keys(BOARD_STYLE_MAP);

const RENDERER_BOARD_STYLES: Record<string, ExploreBoardStyle> = Object.fromEntries(
  Object.values(BOARD_STYLE_MAP).map((s) => [s.renderer, s]),
);

const RESULT_COLLECTIONS: ReadonlyArray<[string, string, string]> = [
  ["nodes", "nodes", "node_id"],
  ["edges", "edges", "edge_id"],
  ["findings", "findings", "finding_id"],
];

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function valueError(msg: string): Error {
  const err = new Error(msg);
  err.name = "ValueError";
  return err;
}

function joined(values: unknown): string {
  if (Array.isArray(values)) {
    return values.map((i) => String(i ?? "")).filter((s) => s.trim().length > 0).join(", ");
  }
  return String(values ?? "");
}

function lifecycleValues(item: Record<string, unknown>, sourceId: string): Record<string, unknown> {
  const supersededBy = String(item.superseded_by ?? "");
  return {
    "Source ID": sourceId,
    "Row Lifecycle": supersededBy ? "superseded" : "current",
    Supersedes: joined(item.supersedes),
    "Superseded By": supersededBy,
  };
}

export function exploreNodeRecordValues(
  node: Record<string, unknown>,
  goalId: string,
  sourceId: string,
): Record<string, unknown> {
  const summaryParts = [String(node.summary ?? ""), String(node.research_summary ?? "")].filter(Boolean);
  return {
    Title: String(node.title ?? ""),
    Kind: String(node.node_kind ?? ""),
    Status: String(node.status ?? ""),
    Summary: summaryParts.join("\n"),
    "Blocked Reason": String(node.blocked_reason ?? ""),
    "Parent Node": String(node.parent_id ?? ""),
    Findings: node.finding_count ?? null,
    "Evidence Refs": joined(node.evidence_refs),
    Tags: joined(node.tags),
    "Agent ID": String(node.agent_id ?? ""),
    "First Recorded At": String(node.first_recorded_at ?? ""),
    "Last Updated At": String(node.last_updated_at ?? ""),
    [GOAL_ID_FIELD]: goalId,
    [RESULT_ID_FIELD]: String(node.node_id ?? ""),
    ...lifecycleValues(node, sourceId),
  };
}

export function exploreEdgeRecordValues(
  edge: Record<string, unknown>,
  goalId: string,
  sourceId: string,
): Record<string, unknown> {
  return {
    "From Node": String(edge.from_node ?? ""),
    "To Node": String(edge.to_node ?? ""),
    Type: String(edge.edge_type ?? ""),
    Confidence: edge.confidence ?? null,
    Condition: String(edge.summary ?? ""),
    "State Transition": String(edge.edge_type ?? ""),
    Summary: String(edge.summary ?? ""),
    "Last Updated At": String(edge.last_updated_at ?? ""),
    [GOAL_ID_FIELD]: goalId,
    [RESULT_ID_FIELD]: String(edge.edge_id ?? ""),
    "Source ID": sourceId,
  };
}

function executionSummary(finding: Record<string, unknown>): string {
  const obs = finding.execution_observation;
  if (!isPlainRecord(obs)) return "";
  const measured = (field: string): string => {
    const v = obs[field];
    return v === null || v === undefined ? "not measured" : String(v);
  };
  const details = [
    `Planned -> executed method: ${obs.planned_method_id} -> ${obs.executed_method_id}`,
    `Elapsed / limit seconds: ${measured("elapsed_seconds")} / ${measured("limit_seconds")}`,
    `Search iterations: ${measured("search_iterations")}`,
    `Termination reason: ${measured("stop_reason")}`,
    `Input revision: ${obs.input_revision}`,
    `Executed candidate SHA-256: ${obs.candidate_sha256}`,
  ];
  if (obs.change_reason) details.push(`Reason for change: ${obs.change_reason}`);
  if (obs.result_ref) details.push(`Result for this candidate: ${obs.result_ref}`);
  details.push("Source-recorded execution; method benefit and acceptance remain independently assessed.");
  return details.join("\n");
}

function findingSummary(finding: Record<string, unknown>): string {
  const summary = String(finding.summary ?? "");
  const capture = finding.work_yardstick;
  if (!isPlainRecord(capture)) {
    return [summary, executionSummary(finding)].filter(Boolean).join("\n");
  }
  const decision = capture.decision as Record<string, any>;
  const target = decision.target as Record<string, any>;
  const outcome = decision.authoritative as Record<string, any>;
  const proxy = decision.proxy as Record<string, any> | null;
  const nextAction = decision.next_action as Record<string, any>;
  const binding = capture.binding as Record<string, any>;
  const details = [
    `Target: ${target.summary}`,
    `Scope: ${target.scope}`,
    `Outcome metric: ${outcome.metric} (${outcome.unit}); ${outcome.comparison_scope}; ${outcome.input_revision}; ${outcome.evaluation_ref}`,
    proxy
      ? `Proxy: ${proxy.metric} (${proxy.unit}); ${proxy.comparison_scope}; ${proxy.input_revision}; ${proxy.evaluation_ref}`
      : "Proxy: none (direct evaluation)",
    `Acceptance source: ${target.acceptance_ref}`,
    `Next action: ${nextAction.reason} (${nextAction.method_id})`,
    `Cost bound: ${nextAction.cost_bound}`,
    `Task: ${binding.todo_id}`,
  ];
  if (Array.isArray(decision.counterevidence_refs) && decision.counterevidence_refs.length > 0) {
    details.push("Proxy counterevidence: " + decision.counterevidence_refs.join(", "));
  }
  details.push("Recorded research decision; fidelity and acceptance remain independently assessed.");
  const recorded = [summary, ...details].join("\n");
  const exec = executionSummary(finding);
  return exec ? `${recorded}\n${exec}` : recorded;
}

export function exploreFindingRecordValues(
  finding: Record<string, unknown>,
  goalId: string,
  sourceId: string,
): Record<string, unknown> {
  return {
    Finding: String(finding.finding ?? ""),
    Summary: findingSummary(finding),
    Status: String(finding.status ?? ""),
    Confidence: finding.confidence ?? null,
    Node: String(finding.node_id ?? ""),
    "Evidence Refs": joined(finding.evidence_refs),
    Tags: joined(finding.tags),
    "Agent ID": String(finding.agent_id ?? ""),
    "First Recorded At": String(finding.first_recorded_at ?? ""),
    "Last Updated At": String(finding.last_updated_at ?? ""),
    [GOAL_ID_FIELD]: goalId,
    [RESULT_ID_FIELD]: String(finding.finding_id ?? ""),
    ...lifecycleValues(finding, sourceId),
  };
}

// ---------------------------------------------------------------------------
// explore_visual_styles.py
// ---------------------------------------------------------------------------

export function exploreBoardStyle(name: string): ExploreBoardStyle {
  const styleName = String(name || BOARD_STYLE_AUTO_FLOW).trim();
  const style = BOARD_STYLE_MAP[styleName];
  if (!style) {
    const sorted = [...BOARD_STYLES].sort().map((s) => `'${s}'`).join(", ");
    throw valueError(`board_style must be one of [${sorted}]`);
  }
  return style;
}

export function resolveExploreBoardStyle(visualSink: Record<string, unknown>): ExploreBoardStyle {
  const styleName = String(visualSink.board_style ?? "").trim();
  const renderer = String(visualSink.renderer ?? "").trim();
  if (styleName) {
    const style = exploreBoardStyle(styleName);
    if (renderer && renderer !== style.renderer) {
      throw valueError(`board_style ${style.name} requires renderer ${style.renderer}`);
    }
    return style;
  }
  const effectiveRenderer = renderer || "mermaid";
  const byRenderer = RENDERER_BOARD_STYLES[effectiveRenderer];
  if (!byRenderer) {
    throw valueError(
      "legacy grid/SVG Explore renderers were removed; use board_style=auto_flow or board_style=semantic_lane_columns",
    );
  }
  return byRenderer;
}

export function resolveExploreBoardStyleUpdate(
  requestedStyle: string | null | undefined,
  existingSink: Record<string, unknown>,
): ExploreBoardStyle {
  if (requestedStyle !== null && requestedStyle !== undefined) {
    return exploreBoardStyle(requestedStyle);
  }
  if (Object.keys(existingSink).length > 0) {
    return resolveExploreBoardStyle(existingSink);
  }
  return exploreBoardStyle(BOARD_STYLE_AUTO_FLOW);
}

export function summarizeExploreVisualSync(params: {
  views: Record<string, Record<string, unknown>>;
  configuredRoles: string[];
  recommendedRoles: string[];
  execute: boolean;
}): Record<string, unknown> {
  const { views, configuredRoles, recommendedRoles, execute } = params;
  const missingRoles = recommendedRoles.filter((r) => !configuredRoles.includes(r));
  const retryableRoles = Object.entries(views)
    .filter(([, v]) => isPlainRecord(v) && Boolean(v.retryable))
    .map(([role]) => role);
  const viewList = Object.values(views);
  const configuredViewsOk = viewList.every((v) => Boolean(v.ok));
  const ok = configuredViewsOk && missingRoles.length === 0;
  let status: string;
  if (missingRoles.length > 0 && (viewList.length === 0 || configuredViewsOk)) {
    status = "sink_unsatisfied";
  } else if (viewList.length === 0) {
    status = "not_configured";
  } else if (!configuredViewsOk) {
    status = execute ? "publish_failed" : "invalid_projection";
  } else {
    status = execute ? "published" : "would_publish";
  }
  const missingLabel = missingRoles.join(", ");
  const retryableLabel = retryableRoles.join(", ");
  return {
    ok,
    status,
    published: Boolean(execute && ok),
    retryable: missingRoles.length > 0 || retryableRoles.length > 0,
    required_action:
      missingRoles.length > 0
        ? `configure the ${missingLabel} visual role${missingRoles.length !== 1 ? "s" : ""} and retry Explore visual sync`
        : retryableRoles.length > 0
          ? `retry Explore visual sync for the ${retryableLabel} marker readback`
          : null,
    configured_roles: configuredRoles,
    missing_recommended_roles: missingRoles,
  };
}

export function boardSourceWithDeliveryMarker(
  source: string,
  marker: string,
  style: Pick<ExploreBoardStyle, "input_format">,
): string {
  if (style.input_format === "svg") {
    const markerText = `<text x="1" y="1" fill="#ffffff" font-size="1">${marker}</text>`;
    const closing = source.lastIndexOf("</svg>");
    if (closing < 0) throw valueError("stage SVG source is missing the closing </svg> tag");
    return source.slice(0, closing) + markerText + source.slice(closing);
  }
  const markerId =
    "loopx_delivery_" + createHash("sha256").update(marker, "utf8").digest("hex").slice(0, 10);
  return [
    source.trimEnd(),
    `    ${markerId}["${marker}"]`,
    `    style ${markerId} fill:#ffffff,stroke:#ffffff,color:#ffffff`,
  ].join("\n");
}

// ---------------------------------------------------------------------------
// explore_visual_integrity.py
// ---------------------------------------------------------------------------

function configuredStageTokens(roleSink: Record<string, unknown>): Array<[number, string]> {
  const rawStages = Array.isArray(roleSink.stage_whiteboards) ? roleSink.stage_whiteboards : [];
  const stages: Array<[number, string]> = [];
  for (const item of rawStages) {
    if (!isPlainRecord(item)) continue;
    const idx = Number(item.stage_index ?? 0);
    const token = String(item.whiteboard_token ?? "").trim();
    if (Number.isFinite(idx) && idx > 0 && token) {
      stages.push([Math.trunc(idx), token]);
    }
  }
  if (stages.length > 0) return stages;
  const fallback = String(roleSink.whiteboard_token ?? "").trim();
  return fallback ? [[1, fallback]] : [];
}

export function crossRoleStageTokenConflictDelivery(params: {
  bundle: Record<string, unknown>;
  visualSinks: Record<string, unknown>;
  requestedRoles: string[];
  activeRoles: string[];
  execute: boolean;
  schemaVersion: string;
}): Record<string, unknown> | null {
  const { bundle, visualSinks, requestedRoles, activeRoles, execute, schemaVersion } = params;
  const tokenRefs = new Map<string, Array<{ view_role: string; stage_index: number }>>();
  for (const role of activeRoles) {
    const roleSink = visualSinks[role];
    if (!isPlainRecord(roleSink)) continue;
    for (const [stageIndex, token] of configuredStageTokens(roleSink)) {
      const list = tokenRefs.get(token) ?? [];
      list.push({ view_role: role, stage_index: stageIndex });
      tokenRefs.set(token, list);
    }
  }
  const conflicts: Array<{ token_fingerprint: string; stage_refs: Array<{ view_role: string; stage_index: number }> }> = [];
  for (const [token, refs] of tokenRefs.entries()) {
    const distinctRoles = new Set(refs.map((r) => r.view_role));
    if (distinctRoles.size > 1) {
      conflicts.push({
        token_fingerprint: createHash("sha256").update(token, "utf8").digest("hex").slice(0, 12),
        stage_refs: refs,
      });
    }
  }
  if (conflicts.length === 0) return null;
  const error = "each Explore visual role/stage must use a distinct whiteboard token";
  const views: Record<string, unknown> = {};
  for (const role of requestedRoles) {
    if (!activeRoles.includes(role)) continue;
    views[role] = {
      ok: false,
      status: "stage_whiteboard_token_conflict",
      execute,
      published: false,
      retryable: false,
      view_role: role,
      source_digest: bundle.source_digest ?? null,
      source_revision: bundle.source_revision ?? null,
      conflicts,
      error,
    };
  }
  return {
    ok: false,
    status: "configuration_conflict",
    published: false,
    retryable: false,
    required_action: error,
    configured_roles: requestedRoles,
    missing_recommended_roles: activeRoles.filter((r) => !requestedRoles.includes(r)),
    schema_version: schemaVersion,
    execute,
    presentation_mode: bundle.presentation_mode ?? null,
    reason_codes: bundle.reason_codes ?? [],
    source_digest: bundle.source_digest ?? null,
    source_revision: bundle.source_revision ?? null,
    recommended_roles: activeRoles,
    conflicts,
    views,
    error,
  };
}

export function finalizeVisualRoleResults(
  results: Record<string, Record<string, unknown>>,
  execute: boolean,
): Record<string, Record<string, unknown>> {
  const updated: Record<string, Record<string, unknown>> = {};
  for (const [role, raw] of Object.entries(results)) {
    const result = { ...raw };
    const stages = result.stages;
    if (Array.isArray(stages)) {
      const roleOk = stages.every((s) => isPlainRecord(s) && Boolean(s.ok));
      const retryable = stages.some((s) => isPlainRecord(s) && Boolean(s.retryable));
      result.ok = roleOk;
      result.status = execute && roleOk ? "published" : roleOk ? "would_publish" : "publish_failed";
      result.published = Boolean(execute && roleOk);
      result.retryable = retryable;
      result.required_action = retryable
        ? `retry Explore visual sync for the ${role} marker readback`
        : null;
    }
    updated[role] = result;
  }
  return updated;
}

// ---------------------------------------------------------------------------
// explore_source_guard.py
// ---------------------------------------------------------------------------

export function sourceProjectionCoverageGuard(params: {
  local: Record<string, unknown>;
  projection: Record<string, unknown>;
  goalId: string;
}): Record<string, unknown> {
  const { local, projection, goalId } = params;
  const recordMap = isPlainRecord(local.result_records) ? local.result_records : {};
  const allRegistered = new Set<string>();
  for (const key of Object.keys(recordMap)) {
    if (RESULT_COLLECTIONS.some(([tableKey]) => key.startsWith(`${goalId}:${tableKey}:`))) {
      allRegistered.add(key);
    }
  }
  const projectionDerived = new Set<string>();
  for (const key of allRegistered) {
    if (key.startsWith(`${goalId}:edges:parent_`)) projectionDerived.add(key);
  }
  const registered = new Set([...allRegistered].filter((k) => !projectionDerived.has(k)));
  const candidate = new Set<string>();
  for (const [tableKey, collectionKey, resultIdKey] of RESULT_COLLECTIONS) {
    const items = projection[collectionKey];
    if (!Array.isArray(items)) continue;
    for (const item of items) {
      if (!isPlainRecord(item)) continue;
      const resultId = String(item[resultIdKey] ?? "").trim();
      if (resultId) candidate.add(`${goalId}:${tableKey}:${resultId}`);
    }
  }
  const missing = [...registered].filter((k) => !candidate.has(k)).sort();
  const retiredDerived = [...projectionDerived].filter((k) => !candidate.has(k)).sort();
  let missingDigest: string | null = null;
  if (missing.length > 0) {
    const encoded = JSON.stringify(missing).replace(/[\u007f-\uffff]/g, (ch) => {
      return "\\u" + ch.charCodeAt(0).toString(16).padStart(4, "0");
    });
    missingDigest = createHash("sha256").update(encoded, "utf8").digest("hex").slice(0, 16);
  }
  return {
    schema_version: "explore_source_projection_coverage_guard_v0",
    ok: missing.length === 0,
    status:
      allRegistered.size === 0
        ? "no_registered_baseline"
        : missing.length === 0 && retiredDerived.length === 0
          ? "covered"
          : missing.length === 0
            ? "covered_with_projection_derived_omissions"
            : "registered_results_missing",
    candidate_result_count: candidate.size,
    registered_result_count: allRegistered.size,
    append_only_registered_result_count: registered.size,
    projection_derived_registered_result_count: projectionDerived.size,
    retired_projection_derived_result_count: retiredDerived.length,
    missing_result_count: missing.length,
    missing_result_ids_sha256_16: missingDigest,
    append_only_contract: true,
  };
}

export function exploreProjectionRpcDispatch(payload: Record<string, unknown>): unknown {
  const op = String(payload.op ?? "");
  switch (op) {
    case "node_record_values":
      return exploreNodeRecordValues(
        isPlainRecord(payload.node) ? payload.node : {},
        String(payload.goalId ?? ""),
        String(payload.sourceId ?? ""),
      );
    case "edge_record_values":
      return exploreEdgeRecordValues(
        isPlainRecord(payload.edge) ? payload.edge : {},
        String(payload.goalId ?? ""),
        String(payload.sourceId ?? ""),
      );
    case "finding_record_values":
      return exploreFindingRecordValues(
        isPlainRecord(payload.finding) ? payload.finding : {},
        String(payload.goalId ?? ""),
        String(payload.sourceId ?? ""),
      );
    case "board_style":
      return exploreBoardStyle(String(payload.name ?? ""));
    case "resolve_board_style":
      return resolveExploreBoardStyle(isPlainRecord(payload.visualSink) ? payload.visualSink : {});
    case "resolve_board_style_update":
      return resolveExploreBoardStyleUpdate(
        payload.requestedStyle === null || payload.requestedStyle === undefined
          ? null
          : String(payload.requestedStyle),
        isPlainRecord(payload.existingSink) ? payload.existingSink : {},
      );
    case "summarize_visual_sync":
      return summarizeExploreVisualSync({
        views: isPlainRecord(payload.views)
          ? (payload.views as Record<string, Record<string, unknown>>)
          : {},
        configuredRoles: Array.isArray(payload.configuredRoles)
          ? payload.configuredRoles.map(String)
          : [],
        recommendedRoles: Array.isArray(payload.recommendedRoles)
          ? payload.recommendedRoles.map(String)
          : [],
        execute: payload.execute === true,
      });
    case "board_source_with_marker":
      return boardSourceWithDeliveryMarker(
        String(payload.source ?? ""),
        String(payload.marker ?? ""),
        { input_format: String(payload.inputFormat ?? "mermaid") },
      );
    case "cross_role_stage_token_conflict":
      return crossRoleStageTokenConflictDelivery({
        bundle: isPlainRecord(payload.bundle) ? payload.bundle : {},
        visualSinks: isPlainRecord(payload.visualSinks) ? payload.visualSinks : {},
        requestedRoles: Array.isArray(payload.requestedRoles)
          ? payload.requestedRoles.map(String)
          : [],
        activeRoles: Array.isArray(payload.activeRoles) ? payload.activeRoles.map(String) : [],
        execute: payload.execute === true,
        schemaVersion: String(payload.schemaVersion ?? ""),
      });
    case "finalize_visual_role_results":
      return finalizeVisualRoleResults(
        isPlainRecord(payload.results)
          ? (payload.results as Record<string, Record<string, unknown>>)
          : {},
        payload.execute === true,
      );
    case "source_projection_coverage_guard":
      return sourceProjectionCoverageGuard({
        local: isPlainRecord(payload.local) ? payload.local : {},
        projection: isPlainRecord(payload.projection) ? payload.projection : {},
        goalId: String(payload.goalId ?? ""),
      });
    default:
      throw valueError(`unsupported explore_projection operation: ${op}`);
  }
}
