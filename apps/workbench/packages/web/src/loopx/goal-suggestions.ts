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
  | 'lesson_or_rule';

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
  'lesson_or_rule',
]);
const DRAFT_KINDS = new Set<SuggestionDraftKind>([
  'visual_preview',
  'artifact_draft',
  'workflow_change',
  'hybrid',
]);
const STATUSES = new Set<SuggestionStatus>(['open', 'adopted', 'deferred', 'dismissed']);
const SAFE_SVG_TAGS = new Set([
  'svg', 'g', 'defs', 'lineargradient', 'radialgradient', 'stop', 'clippath', 'mask', 'pattern',
  'marker', 'symbol', 'use', 'rect', 'circle', 'ellipse', 'line', 'polyline', 'polygon', 'path',
  'text', 'tspan', 'title', 'desc',
]);
const SAFE_SVG_ATTRS = new Set([
  'xmlns', 'xmlns:xlink', 'viewbox', 'width', 'height', 'preserveaspectratio', 'id', 'class',
  'role', 'aria-label', 'aria-hidden', 'transform', 'opacity', 'fill', 'fill-opacity', 'fill-rule',
  'stroke', 'stroke-width', 'stroke-opacity', 'stroke-linecap', 'stroke-linejoin',
  'stroke-dasharray', 'stroke-dashoffset', 'color', 'x', 'y', 'x1', 'y1', 'x2', 'y2', 'cx', 'cy',
  'r', 'rx', 'ry', 'd', 'points', 'dx', 'dy', 'text-anchor', 'dominant-baseline',
  'alignment-baseline', 'font-size', 'font-weight', 'font-family', 'font-style', 'letter-spacing',
  'clip-path', 'mask', 'marker-start', 'marker-mid', 'marker-end', 'offset', 'stop-color',
  'stop-opacity', 'gradientunits', 'gradienttransform', 'patternunits', 'orient', 'refx', 'refy',
  'markerwidth', 'markerheight', 'href', 'xlink:href', 'style',
]);
const NAMED_ENTITIES: Record<string, string> = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", colon: ':', tab: '\t', newline: '\n', sol: '/',
};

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

function isSafeFragmentRef(value: string): boolean {
  if (!value.startsWith('#') || value.length < 2 || value.length > 128) return false;
  for (let i = 1; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (!isIdentChar(code) && code !== 46) return false;
  }
  return true;
}

function decodeSvgEntities(raw: string): string | null {
  let out = '';
  for (let i = 0; i < raw.length;) {
    if (raw[i] !== '&') {
      out += raw[i]!;
      i += 1;
      continue;
    }
    let end = i + 1;
    while (end < raw.length && end - i <= 12 && raw[end] !== ';' && raw[end] !== '&' && raw.charCodeAt(end) > 32) {
      end += 1;
    }
    const token = raw.slice(i + 1, end);
    const nextPos = raw[end] === ';' ? end + 1 : end;
    if (!token) return null;
    if (token.startsWith('#')) {
      const hex = token[1] === 'x' || token[1] === 'X';
      const digits = hex ? token.slice(2) : token.slice(1);
      if (!digits || digits.length > 6) return null;
      let cp = 0;
      for (let j = 0; j < digits.length; j += 1) {
        const c = digits.charCodeAt(j);
        const d = c >= 48 && c <= 57 ? c - 48 : hex && c >= 65 && c <= 70 ? c - 55 : hex && c >= 97 && c <= 102 ? c - 87 : -1;
        if (d < 0) return null;
        cp = cp * (hex ? 16 : 10) + d;
      }
      if (cp <= 0 || cp > 0x10ffff) return null;
      out += String.fromCodePoint(cp);
      i = nextPos;
      continue;
    }
    const mapped = NAMED_ENTITIES[token.toLowerCase()];
    if (!mapped) return null;
    out += mapped;
    i = nextPos;
  }
  return out;
}

function isSafeDecodedSvgAttr(attr: string, rawVal: string): boolean {
  const decoded = decodeSvgEntities(rawVal);
  if (decoded === null) return false;
  const trimmed = decoded.trim();
  if (attr === 'xmlns') return trimmed === 'http://www.w3.org/2000/svg';
  if (attr === 'xmlns:xlink') return trimmed === 'http://www.w3.org/1999/xlink';
  if (attr === 'href' || attr === 'xlink:href') return isSafeFragmentRef(trimmed);
  let compact = '';
  for (let i = 0; i < trimmed.length; i += 1) {
    if (trimmed.charCodeAt(i) > 32) compact += trimmed[i]!.toLowerCase();
  }
  if (
    compact.includes('\\') || compact.includes('<') || compact.includes('>') || compact.includes('javascript:')
    || compact.includes('vbscript:') || compact.includes('data:') || compact.includes('file:')
    || compact.includes('http://') || compact.includes('https://') || compact.includes('//')
    || compact.includes('@import') || compact.includes('expression(')
  ) {
    return false;
  }
  let searchFrom = 0;
  while (true) {
    const idx = compact.indexOf('url(', searchFrom);
    if (idx < 0) break;
    const close = compact.indexOf(')', idx + 4);
    if (close < 0) return false;
    let inner = compact.slice(idx + 4, close);
    if ((inner.startsWith('"') && inner.endsWith('"')) || (inner.startsWith("'") && inner.endsWith("'"))) {
      inner = inner.slice(1, -1);
    }
    if (!isSafeFragmentRef(inner)) return false;
    searchFrom = close + 1;
  }
  return true;
}

/** Strict tag/attribute allowlist + entity-decoding SVG validator matching Core suggestions.ts without regexes. */
export function isSafeInlineSvg(raw: string): boolean {
  const trimmed = raw.trim();
  if (!trimmed || [...trimmed].length > 16_384 || trimmed.includes('\0')) return false;
  const low = trimmed.toLowerCase();
  if (!low.startsWith('<svg') || !low.endsWith('</svg>')) return false;
  let pos = 0;
  while (pos < trimmed.length) {
    const lt = trimmed.indexOf('<', pos);
    if (lt < 0) break;
    const textChunk = decodeSvgEntities(trimmed.slice(pos, lt));
    if (textChunk === null) return false;
    const gt = trimmed.indexOf('>', lt + 1);
    if (gt < 0) return false;
    let cur = lt + 1;
    if (trimmed[cur] === '!' || trimmed[cur] === '?') return false;
    const closing = trimmed[cur] === '/';
    if (closing) cur += 1;
    if (cur >= gt || !isAsciiAlpha(trimmed.charCodeAt(cur))) return false;
    const nameStart = cur;
    while (cur < gt && isIdentChar(trimmed.charCodeAt(cur))) cur += 1;
    const tag = trimmed.slice(nameStart, cur).toLowerCase();
    if (!SAFE_SVG_TAGS.has(tag)) return false;
    if (closing) {
      while (cur < gt && trimmed.charCodeAt(cur) <= 32) cur += 1;
      if (cur !== gt) return false;
      pos = gt + 1;
      continue;
    }
    while (cur < gt) {
      const wsStart = cur;
      while (cur < gt && trimmed.charCodeAt(cur) <= 32) cur += 1;
      if (cur >= gt) break;
      if (trimmed[cur] === '/') {
        if (cur !== gt - 1) return false;
        break;
      }
      if (cur === wsStart || !isAsciiAlpha(trimmed.charCodeAt(cur))) return false;
      const attrStart = cur;
      while (cur < gt && isIdentChar(trimmed.charCodeAt(cur))) cur += 1;
      const attr = trimmed.slice(attrStart, cur).toLowerCase();
      if (attr.startsWith('on') || !SAFE_SVG_ATTRS.has(attr)) return false;
      while (cur < gt && trimmed.charCodeAt(cur) <= 32) cur += 1;
      if (trimmed[cur] !== '=') return false;
      cur += 1;
      while (cur < gt && trimmed.charCodeAt(cur) <= 32) cur += 1;
      const quote = trimmed[cur];
      if (quote !== '"' && quote !== "'") return false;
      const endQuote = trimmed.indexOf(quote, cur + 1);
      if (endQuote < 0 || endQuote >= gt) return false;
      if (!isSafeDecodedSvgAttr(attr, trimmed.slice(cur + 1, endQuote))) return false;
      cur = endQuote + 1;
    }
    pos = gt + 1;
  }
  return decodeSvgEntities(trimmed.slice(pos)) !== null;
}

export function svgToDataUrl(svg: string): string {
  const trimmed = svg.trim();
  const gt = trimmed.indexOf('>');
  let normalized = trimmed;
  if (gt > 3 && trimmed.slice(0, 4).toLowerCase() === '<svg') {
    const openLower = trimmed.slice(4, gt).toLowerCase();
    let hasXmlns = false;
    for (let i = 0; i < openLower.length; i += 1) {
      if (openLower.charCodeAt(i) <= 32 && openLower.startsWith('xmlns', i + 1)) {
        let eq = i + 6;
        while (eq < openLower.length && openLower.charCodeAt(eq) <= 32) eq += 1;
        if (openLower[eq] === '=') { hasXmlns = true; break; }
      }
    }
    if (!hasXmlns) normalized = `${trimmed.slice(0, 4)} xmlns="http://www.w3.org/2000/svg"${trimmed.slice(4)}`;
  }
  return `data:image/svg+xml;utf8,${encodeURIComponent(normalized)}`;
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
  const hasAll = Array.isArray(raw.proposals);
  const rawAll = hasAll ? (raw.proposals as unknown[]) : [];
  const rawActive = Array.isArray(raw.active_proposals) ? (raw.active_proposals as unknown[]) : null;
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
      else if (!parsed && !hasAll) rejectedCount += 1;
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

function extractSuggestionError(body: unknown, status: number): string {
  if (isRecord(body)) {
    for (const key of ['error', 'reason', 'reason_code', 'error_kind']) {
      const val = nonEmptyText(body[key]);
      if (val) return val;
    }
  }
  return `HTTP ${status}`;
}

export async function fetchGoalSuggestions(
  goalId: string,
  token?: string,
  signal?: AbortSignal,
): Promise<GoalSuggestionsSnapshot> {
  const url = suggestionsUrl(goalId);
  let res: Response;
  try {
    res = await fetch(url, { method: 'GET', headers: authHeaders(token), cache: 'no-store', signal });
  } catch (err) {
    if (typeof window === 'undefined' && url.startsWith('/') && err instanceof TypeError) {
      return { available: false, providerRevision: null, activeProposals: [], proposals: [], reflectMetrics: null, rejectedCount: 0 };
    }
    throw err;
  }
  if (res.status === 404) {
    return { available: false, providerRevision: null, activeProposals: [], proposals: [], reflectMetrics: null, rejectedCount: 0 };
  }
  const body = await res.json().catch(() => null);
  if (!res.ok) throw new Error(extractSuggestionError(body, res.status));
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
  let res: Response;
  try {
    res = await fetch(suggestionsUrl(params.goalId), {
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
  } catch (postErr) {
    return {
      confirmed: false,
      proposalStatus: null,
      adoptedTodoId: null,
      snapshot: params.currentSnapshot,
      error: postErr instanceof Error ? postErr.message : 'Suggestion request failed',
    };
  }
  const writeBody = await res.json().catch(() => null);
  if (!res.ok || !isRecord(writeBody) || writeBody.ok !== true) {
    const reasonCode = isRecord(writeBody) && typeof writeBody.reason_code === 'string'
      ? writeBody.reason_code
      : isRecord(writeBody) && typeof writeBody.error_kind === 'string' ? writeBody.error_kind : '';
    const msg = extractSuggestionError(writeBody, res.status);
    let fallbackSnapshot = params.currentSnapshot;
    if (res.status === 409 || reasonCode === 'suggestion_revision_conflict') {
      try {
        fallbackSnapshot = await fetchGoalSuggestions(params.goalId, params.token, params.signal);
      } catch {
        // Keep currentSnapshot if refresh also fails.
      }
    }
    return { confirmed: false, proposalStatus: null, adoptedTodoId: null, snapshot: fallbackSnapshot, error: msg };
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
