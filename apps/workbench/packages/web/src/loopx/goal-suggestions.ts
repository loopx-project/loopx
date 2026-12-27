import { loopxApiPath } from './host-url';

export type SuggestionSourceKind =
  | 'trajectory_friction'
  | 'metric'
  | 'community'
  | 'oss_teardown'
  | 'doc_registry'
  | 'acceptance';

export type SuggestionEvidenceLevel = 'verified' | 'observed' | 'community' | 'teardown';

export type SuggestionTargetLayer =
  | 'root_cause_fix'
  | 'product_capability'
  | 'automated_check'
  | 'workflow_rule';

export type SuggestionDraftKind = 'visual_preview' | 'artifact_draft' | 'workflow_change' | 'hybrid';

export type SuggestionStatus = 'open' | 'adopted' | 'deferred' | 'dismissed';

export type SuggestionCardDecision = 'adopt' | 'defer' | 'dismiss';

export interface SuggestionVisualPreview {
  format: 'inline_svg_safe' | 'before_after_spec';
  title: string;
  payload: string;
}

export interface SuggestionDraft {
  kind: SuggestionDraftKind;
  visualPreview: SuggestionVisualPreview | null;
  affectedArtifacts: string[];
  verificationPlan: string;
  falsificationCriterion: string;
}

export interface SuggestionProposal {
  proposalId: string;
  goalId: string;
  fingerprint: string;
  sourceKind: SuggestionSourceKind;
  evidenceLevel: SuggestionEvidenceLevel;
  frequencyCount: number | null;
  sampleHumanTurns: number | null;
  title: string;
  problemSummary: string;
  rootCause: string;
  proposedSolution: string;
  targetLayer: SuggestionTargetLayer;
  draft: SuggestionDraft;
  status: SuggestionStatus;
  adoptedTodoId: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface SuggestionReflectMetrics {
  adoptionRate: number | null;
  decisionCoverage: number | null;
}

export interface GoalSuggestionsSnapshot {
  available: boolean;
  providerRevision: string | null;
  activeProposals: SuggestionProposal[];
  proposals: SuggestionProposal[];
  reflectMetrics: SuggestionReflectMetrics | null;
  rejectedCount: number;
}

export interface GoalSuggestionDecisionResult {
  confirmed: boolean;
  proposalStatus: SuggestionStatus | null;
  adoptedTodoId: string | null;
  snapshot: GoalSuggestionsSnapshot;
  error: string | null;
}

const SOURCE_KINDS = new Set<SuggestionSourceKind>([
  'trajectory_friction',
  'metric',
  'community',
  'oss_teardown',
  'doc_registry',
  'acceptance',
]);
const EVIDENCE_LEVELS = new Set<SuggestionEvidenceLevel>(['verified', 'observed', 'community', 'teardown']);
const TARGET_LAYERS = new Set<SuggestionTargetLayer>([
  'root_cause_fix',
  'product_capability',
  'automated_check',
  'workflow_rule',
]);
const DRAFT_KINDS = new Set<SuggestionDraftKind>([
  'visual_preview',
  'artifact_draft',
  'workflow_change',
  'hybrid',
]);
const STATUSES = new Set<SuggestionStatus>(['open', 'adopted', 'deferred', 'dismissed']);
const FORBIDDEN_SVG_TAGS = new Set(['script', 'foreignobject', 'iframe', 'object', 'embed']);
const EXT_URL_ATTRS = new Set(['href', 'xlink:href', 'src']);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function nonEmptyText(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : null;
}

function finiteNonNegInt(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isInteger(value) || value < 0) return null;
  return value;
}

function isAsciiAlpha(code: number): boolean {
  return (code >= 65 && code <= 90) || (code >= 97 && code <= 122);
}

function isIdentChar(code: number): boolean {
  return isAsciiAlpha(code) || (code >= 48 && code <= 57) || code === 45 || code === 58 || code === 95;
}

/** Linear tag/attribute validator matching Core suggestions.ts without multi-branch regexes. */
export function isSafeInlineSvg(raw: string): boolean {
  const trimmed = raw.trim();
  if (!trimmed || trimmed.length > 48_000) return false;
  const low = trimmed.toLowerCase();
  if (!low.startsWith('<svg') || !low.endsWith('</svg>') || low.includes('javascript:') || low.includes('data:text/html')) {
    return false;
  }
  let pos = 0;
  while (pos < low.length) {
    const lt = low.indexOf('<', pos);
    if (lt < 0) break;
    const gt = low.indexOf('>', lt + 1);
    if (gt < 0) return false;
    let cur = lt + 1;
    if (low[cur] === '/') cur += 1;
    while (cur < gt && low.charCodeAt(cur) <= 32) cur += 1;
    const nameStart = cur;
    while (cur < gt && isIdentChar(low.charCodeAt(cur))) cur += 1;
    const tag = low.slice(nameStart, cur);
    if (FORBIDDEN_SVG_TAGS.has(tag)) return false;
    while (cur < gt) {
      while (cur < gt && (low.charCodeAt(cur) <= 32 || low[cur] === '/')) cur += 1;
      const attrStart = cur;
      while (cur < gt && isIdentChar(low.charCodeAt(cur))) cur += 1;
      if (cur === attrStart) {
        cur += 1;
        continue;
      }
      const attr = low.slice(attrStart, cur);
      while (cur < gt && low.charCodeAt(cur) <= 32) cur += 1;
      let val = '';
      if (low[cur] === '=') {
        cur += 1;
        while (cur < gt && low.charCodeAt(cur) <= 32) cur += 1;
        const quote = low[cur];
        if (quote === '"' || quote === "'") {
          const endQuote = low.indexOf(quote, cur + 1);
          val = endQuote > cur && endQuote < gt ? low.slice(cur + 1, endQuote).trim() : '';
          cur = endQuote > cur ? endQuote + 1 : gt;
        } else {
          const valStart = cur;
          while (cur < gt && low.charCodeAt(cur) > 32) cur += 1;
          val = low.slice(valStart, cur).trim();
        }
      }
      if (attr.startsWith('on')) return false;
      if (EXT_URL_ATTRS.has(attr) && (val.startsWith('http://') || val.startsWith('https://') || val.startsWith('//'))) {
        return false;
      }
    }
    pos = gt + 1;
  }
  return true;
}

export function svgToDataUrl(svg: string): string {
  return `data:image/svg+xml;utf8,${encodeURIComponent(svg.trim())}`;
}

export function splitBeforeAfterSpec(payload: string): { before: string; after: string } {
  const divider = payload.indexOf('||');
  if (divider >= 0) {
    const before = payload.slice(0, divider).trim();
    const after = payload.slice(divider + 2).trim();
    if (before && after) return { before, after };
  }
  const lines = payload.split('\n').map(line => line.trim()).filter(Boolean);
  if (lines.length >= 2) {
    return { before: lines[0]!, after: lines.slice(1).join(' ') };
  }
  return { before: payload.trim(), after: '' };
}

function parseDraft(raw: unknown): SuggestionDraft | null {
  if (!isRecord(raw)) return null;
  const kind = raw.kind;
  if (typeof kind !== 'string' || !DRAFT_KINDS.has(kind as SuggestionDraftKind)) return null;
  const verificationPlan = nonEmptyText(raw.verification_plan ?? raw.verificationPlan);
  const falsificationCriterion = nonEmptyText(raw.falsification_criterion ?? raw.falsificationCriterion);
  if (!verificationPlan || !falsificationCriterion) return null;
  const rawArtifacts = raw.affected_artifacts ?? raw.affectedArtifacts;
  if (!Array.isArray(rawArtifacts)) return null;
  const affectedArtifacts: string[] = [];
  for (const entry of rawArtifacts) {
    const text = nonEmptyText(entry);
    if (!text) return null;
    affectedArtifacts.push(text);
  }
  let visualPreview: SuggestionVisualPreview | null = null;
  const rawVisual = raw.visual_preview ?? raw.visualPreview;
  if (rawVisual !== undefined && rawVisual !== null) {
    if (!isRecord(rawVisual)) return null;
    const format = rawVisual.format;
    const title = nonEmptyText(rawVisual.title) ?? '';
    const payload = nonEmptyText(rawVisual.payload);
    if ((format !== 'inline_svg_safe' && format !== 'before_after_spec') || !payload) return null;
    if (format === 'inline_svg_safe' && !isSafeInlineSvg(payload)) return null;
    visualPreview = { format, title, payload };
  }
  return {
    kind: kind as SuggestionDraftKind,
    visualPreview,
    affectedArtifacts,
    verificationPlan,
    falsificationCriterion,
  };
}

/** Fail-closed parser: unknown enums, missing root cause, or unsafe SVG return null. */
export function parseSuggestionProposal(raw: unknown): SuggestionProposal | null {
  if (!isRecord(raw)) return null;
  const proposalId = nonEmptyText(raw.proposal_id ?? raw.proposalId);
  const goalId = nonEmptyText(raw.goal_id ?? raw.goalId) ?? '';
  const fingerprint = nonEmptyText(raw.fingerprint);
  const sourceKind = raw.source_kind ?? raw.sourceKind;
  const evidenceLevel = raw.evidence_level ?? raw.evidenceLevel;
  const targetLayer = raw.target_layer ?? raw.targetLayer;
  const status = raw.status;
  const title = nonEmptyText(raw.title);
  const problemSummary = nonEmptyText(raw.problem_summary ?? raw.problemSummary);
  const rootCause = nonEmptyText(raw.root_cause ?? raw.rootCause);
  const proposedSolution = nonEmptyText(raw.proposed_solution ?? raw.proposedSolution);
  const draft = parseDraft(raw.draft);
  if (
    !proposalId
    || !fingerprint
    || typeof sourceKind !== 'string' || !SOURCE_KINDS.has(sourceKind as SuggestionSourceKind)
    || typeof evidenceLevel !== 'string' || !EVIDENCE_LEVELS.has(evidenceLevel as SuggestionEvidenceLevel)
    || typeof targetLayer !== 'string' || !TARGET_LAYERS.has(targetLayer as SuggestionTargetLayer)
    || typeof status !== 'string' || !STATUSES.has(status as SuggestionStatus)
    || !title
    || !problemSummary
    || !rootCause
    || !proposedSolution
    || !draft
  ) {
    return null;
  }
  const adoptedTodoId = nonEmptyText(raw.adopted_todo_id ?? raw.adoptedTodoId ?? raw.promoted_todo_id);
  return {
    proposalId,
    goalId,
    fingerprint,
    sourceKind: sourceKind as SuggestionSourceKind,
    evidenceLevel: evidenceLevel as SuggestionEvidenceLevel,
    frequencyCount: finiteNonNegInt(raw.frequency_count ?? raw.frequencyCount),
    sampleHumanTurns: finiteNonNegInt(raw.sample_human_turns ?? raw.sampleHumanTurns),
    title,
    problemSummary,
    rootCause,
    proposedSolution,
    targetLayer: targetLayer as SuggestionTargetLayer,
    draft,
    status: status as SuggestionStatus,
    adoptedTodoId,
    createdAt: nonEmptyText(raw.created_at ?? raw.createdAt) ?? '',
    updatedAt: nonEmptyText(raw.updated_at ?? raw.updatedAt) ?? '',
  };
}

export function parseGoalSuggestionsPayload(raw: unknown): GoalSuggestionsSnapshot {
  if (!isRecord(raw) || raw.ok !== true) {
    throw new Error(isRecord(raw) && typeof raw.error === 'string' ? raw.error : 'Invalid suggestions response');
  }
  const providerRevision = nonEmptyText(raw.provider_revision ?? raw.providerRevision);
  const rawAll = Array.isArray(raw.proposals) ? raw.proposals : [];
  const rawActive = Array.isArray(raw.active_proposals) ? raw.active_proposals : null;
  const proposals: SuggestionProposal[] = [];
  let rejectedCount = 0;
  for (const item of rawAll) {
    const parsed = parseSuggestionProposal(item);
    if (parsed) proposals.push(parsed);
    else rejectedCount += 1;
  }
  let activeProposals: SuggestionProposal[];
  if (rawActive) {
    activeProposals = [];
    for (const item of rawActive) {
      const parsed = parseSuggestionProposal(item);
      if (parsed && parsed.status === 'open') activeProposals.push(parsed);
      else if (!parsed) rejectedCount += 1;
    }
  } else {
    activeProposals = proposals.filter(item => item.status === 'open');
  }
  let reflectMetrics: SuggestionReflectMetrics | null = null;
  if (isRecord(raw.reflect_metrics)) {
    const ar = raw.reflect_metrics.adoption_rate;
    const dc = raw.reflect_metrics.decision_coverage;
    reflectMetrics = {
      adoptionRate: typeof ar === 'number' && Number.isFinite(ar) ? ar : null,
      decisionCoverage: typeof dc === 'number' && Number.isFinite(dc) ? dc : null,
    };
  }
  return {
    available: true,
    providerRevision,
    activeProposals,
    proposals,
    reflectMetrics,
    rejectedCount,
  };
}

function authHeaders(token?: string, json = false): Record<string, string> {
  const headers: Record<string, string> = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  if (json) headers['Content-Type'] = 'application/json';
  return headers;
}

function suggestionsUrl(goalId: string): string {
  return loopxApiPath(`/api/loopx/api/chat/goals/${encodeURIComponent(goalId)}/suggestions`);
}

export async function fetchGoalSuggestions(
  goalId: string,
  token?: string,
  signal?: AbortSignal,
): Promise<GoalSuggestionsSnapshot> {
  const url = suggestionsUrl(goalId);
  let res: Response;
  try {
    res = await fetch(url, {
      method: 'GET',
      headers: authHeaders(token),
      cache: 'no-store',
      signal,
    });
  } catch (err) {
    if (typeof window === 'undefined' && url.startsWith('/') && err instanceof TypeError) {
      return {
        available: false,
        providerRevision: null,
        activeProposals: [],
        proposals: [],
        reflectMetrics: null,
        rejectedCount: 0,
      };
    }
    throw err;
  }
  if (res.status === 404) {
    return {
      available: false,
      providerRevision: null,
      activeProposals: [],
      proposals: [],
      reflectMetrics: null,
      rejectedCount: 0,
    };
  }
  const body = await res.json().catch(() => null);
  if (!res.ok) {
    const detail = isRecord(body) && typeof body.error === 'string' ? body.error : `HTTP ${res.status}`;
    throw new Error(detail);
  }
  return parseGoalSuggestionsPayload(body);
}

const EXPECTED_STATUS: Record<SuggestionCardDecision, SuggestionStatus> = {
  adopt: 'adopted',
  defer: 'deferred',
  dismiss: 'dismissed',
};

export async function decideGoalSuggestion(params: {
  goalId: string;
  token?: string;
  proposalId: string;
  decision: SuggestionCardDecision;
  operationId: string;
  expectedProviderRevision?: string | null;
  reason?: string;
  currentSnapshot: GoalSuggestionsSnapshot;
  signal?: AbortSignal;
}): Promise<GoalSuggestionDecisionResult> {
  const res = await fetch(suggestionsUrl(params.goalId), {
    method: 'POST',
    headers: authHeaders(params.token, true),
    body: JSON.stringify({
      operation: 'decide',
      operation_id: params.operationId,
      proposal_id: params.proposalId,
      decision: params.decision,
      ...(params.expectedProviderRevision ? { expected_provider_revision: params.expectedProviderRevision } : {}),
      ...(params.reason?.trim() ? { reason: params.reason.trim() } : {}),
    }),
    signal: params.signal,
  });
  const writeBody = await res.json().catch(() => null);
  if (!res.ok || !isRecord(writeBody) || writeBody.ok !== true) {
    const msg = isRecord(writeBody) && typeof writeBody.error === 'string'
      ? writeBody.error
      : isRecord(writeBody) && typeof writeBody.reason_code === 'string'
        ? writeBody.reason_code
        : `HTTP ${res.status}`;
    return {
      confirmed: false,
      proposalStatus: null,
      adoptedTodoId: null,
      snapshot: params.currentSnapshot,
      error: msg,
    };
  }

  // Fail-closed readback: verify Core persisted the transition (and adopted_todo_id on adopt) before receding the card.
  let snapshot: GoalSuggestionsSnapshot;
  try {
    snapshot = await fetchGoalSuggestions(params.goalId, params.token, params.signal);
  } catch (readErr) {
    return {
      confirmed: false,
      proposalStatus: null,
      adoptedTodoId: null,
      snapshot: params.currentSnapshot,
      error: readErr instanceof Error ? readErr.message : 'Readback failed',
    };
  }
  const matched = snapshot.proposals.find(item => item.proposalId === params.proposalId) ?? null;
  const expected = EXPECTED_STATUS[params.decision];
  const adoptedTodoId = matched?.adoptedTodoId ?? null;
  const confirmed = Boolean(
    matched
    && matched.status === expected
    && (params.decision !== 'adopt' || Boolean(adoptedTodoId)),
  );
  return {
    confirmed,
    proposalStatus: matched?.status ?? null,
    adoptedTodoId,
    snapshot: confirmed ? snapshot : params.currentSnapshot,
    error: confirmed ? null : 'Readback did not confirm suggestion decision',
  };
}
