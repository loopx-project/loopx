/**
 * Owner-passive report review client for Core `/api/chat/report-reviews` and the daemon's
 * isolated-origin `/api/loopx/report-preview-link` sandbox.
 *
 * Reading a report never calls a Core mutation. Review decisions use canonical Todo
 * actions. An explicit feedback send uses the authorized native conversation.
 */
import { ActionError } from './actions';
import { loopxApiPath } from './host-url';
import type { TodoMutationKind } from './mutation-payload';

export interface ReportReviewRow {
  todoId: string;
  bundleSha256: string;
  title: string;
  status: string;
  createdBy: string | null;
  boundAgent: string | null;
  createdAt: string | null;
  updatedAt: string | null;
  completedAt: string | null;
  supersededBy: string | null;
}

export interface ReportReviewPage {
  available: boolean;
  reasonCode: string | null;
  items: ReportReviewRow[];
  total: number;
  nextCursor: string | null;
}

export interface ReportArtifact {
  artifactId: string;
  rendererId: string;
  rendererKind: string;
  content: string;
  contentDigest: string | null;
}

export interface ReportReviewDetail {
  goalId: string;
  row: ReportReviewRow;
  note: string | null;
  sourceSessionId: string | null;
  feedbackRouteAvailable: boolean;
  stewardFeedback: { bindingId: string; sessionId: string } | null;
  generationId: string | null;
  documentTitle: string | null;
  htmlArtifact: ReportArtifact | null;
  markdownArtifact: ReportArtifact | null;
}

/** A local copy of the already-read edition, never a fresh read or an acceptance receipt. */
export function reportMarkdownDownload(detail: ReportReviewDetail): { name: string; text: string } | null {
  if (!detail.markdownArtifact) return null;
  const stem = (detail.documentTitle ?? detail.row.title).normalize('NFC')
    .replace(/[^\p{L}\p{N}_-]+/gu, '-').replace(/^-+|-+$/g, '').slice(0, 80) || 'report';
  const edition = /^[a-f0-9]{64}$/i.test(detail.row.bundleSha256)
    ? detail.row.bundleSha256.slice(0, 12).toLowerCase() : 'readback';
  return { name: `report-${stem}-${edition}.md`, text: detail.markdownArtifact.content };
}

const rec = (value: unknown): Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {};

const str = (value: unknown): string | null =>
  typeof value === 'string' && value.trim() ? value : null;

async function call(token: string | undefined, path: string, signal?: AbortSignal, init: RequestInit = {}): Promise<Record<string, unknown>> {
  const res = await fetch(loopxApiPath(path), {
    ...init, signal,
    headers: { ...init.headers, ...(token ? { Authorization: `Bearer ${token}` } : {}) },
  });
  const json = rec(await res.json().catch(() => ({})));
  if (!res.ok) {
    throw new ActionError(
      res.status,
      typeof json.error_code === 'string' ? json.error_code : `http_${res.status}`,
      typeof json.error === 'string' ? json.error : `HTTP ${res.status}`,
    );
  }
  return json;
}

function parseRow(raw: Record<string, unknown>): ReportReviewRow | null {
  const todoId = str(raw.todo_id);
  const bundleSha256 = str(raw.bundle_sha256);
  if (!todoId || !bundleSha256) return null;
  return {
    todoId,
    bundleSha256,
    title: str(raw.title) ?? todoId,
    status: str(raw.status) ?? 'open',
    createdBy: str(raw.created_by),
    boundAgent: str(raw.bound_agent),
    createdAt: str(raw.created_at),
    updatedAt: str(raw.updated_at),
    completedAt: str(raw.completed_at),
    supersededBy: str(raw.superseded_by),
  };
}

function parseArtifacts(rawArtifacts: unknown): ReportArtifact[] {
  if (!Array.isArray(rawArtifacts)) return [];
  const out: ReportArtifact[] = [];
  for (const item of rawArtifacts) {
    const r = rec(item);
    const rendererId = str(r.renderer_id) ?? '';
    const rendererKind = str(r.renderer_kind) ?? '';
    const content = typeof r.content === 'string' ? r.content : '';
    if ((!rendererId && !rendererKind) || !content) continue;
    out.push({
      artifactId: str(r.artifact_id) ?? rendererId ?? rendererKind,
      rendererId,
      rendererKind,
      content,
      contentDigest: str(r.content_digest),
    });
  }
  return out;
}

export function parseReportReviewPage(raw: Record<string, unknown>): ReportReviewPage {
  if (raw.available === false) {
    return {
      available: false,
      reasonCode: str(raw.reason_code) ?? 'canonical_authority_required',
      items: [],
      total: 0,
      nextCursor: null,
    };
  }
  const items = raw.items;
  const next = raw.next_cursor ?? null;
  if (!Array.isArray(items) || (next !== null && typeof next !== 'string')) {
    throw new ActionError(502, 'bad_report_inventory', 'The report review inventory is incomplete');
  }
  const parsed = items.map(item => parseRow(rec(item))).filter((row): row is ReportReviewRow => row !== null);
  const total = typeof raw.total === 'number' && Number.isInteger(raw.total) && raw.total >= 0
    ? raw.total
    : parsed.length;
  return {
    available: true,
    reasonCode: null,
    items: parsed,
    total,
    nextCursor: next,
  };
}

export function fetchReportReviews(
  token: string | undefined,
  goalId: string,
  cursor?: string,
  signal?: AbortSignal,
): Promise<ReportReviewPage> {
  const params = new URLSearchParams({ goal_id: goalId });
  if (cursor) params.set('cursor', cursor);
  return call(token, `/api/loopx/api/chat/report-reviews?${params}`, signal).then(parseReportReviewPage);
}

/**
 * Read one frozen report review bundle and fail closed (409) when the Goal, Todo, or
 * canonical `bundle_sha256` drifted from the selected inventory row.
 */
export async function readReportReview(
  token: string | undefined,
  goalId: string,
  row: ReportReviewRow,
  signal?: AbortSignal,
): Promise<ReportReviewDetail> {
  const path = `/api/loopx/api/chat/report-reviews/${encodeURIComponent(row.todoId)}?goal_id=${encodeURIComponent(goalId)}`;
  const raw = await call(token, path, signal);
  const reviewRaw = rec(raw.review);
  const parsedReview = parseRow(reviewRaw);
  if (
    raw.ok !== true ||
    raw.goal_id !== goalId ||
    !parsedReview ||
    parsedReview.todoId !== row.todoId ||
    parsedReview.bundleSha256 !== row.bundleSha256
  ) {
    throw new ActionError(409, 'report_edition_changed', 'The report edition or review target changed');
  }
  const todoRaw = rec(raw.todo);
  const docRaw = rec(raw.document);
  const sourceSessionId = str(raw.source_session_id);
  const route = rec(raw.feedback_route);
  const sessionId = str(route.session_id);
  const validSession = sessionId !== null && /^[a-f0-9]{32}$/.test(sessionId);
  const bindingId = str(route.binding_id);
  const stewardFeedback = route.kind === 'bound' && validSession && bindingId &&
    /^[a-f0-9]{24}$/.test(bindingId) ? { sessionId, bindingId } : null;
  const feedbackRouteAvailable = raw.feedback_route === undefined
    ? sourceSessionId !== null
    : stewardFeedback !== null || (route.kind === 'managed' && validSession);
  const artifacts = parseArtifacts(raw.artifacts);
  const htmlArtifact = artifacts.find(a => a.rendererKind === 'html' || a.rendererId === 'html_artifact_v0') ?? null;
  const markdownArtifact = artifacts.find(a => a.rendererKind === 'markdown' || a.rendererId === 'markdown_v0') ?? null;
  return {
    goalId,
    row: parsedReview,
    note: str(todoRaw.note),
    sourceSessionId,
    feedbackRouteAvailable,
    stewardFeedback,
    generationId: str(raw.generation_id),
    documentTitle: str(docRaw.title),
    htmlArtifact,
    markdownArtifact,
  };
}

export async function sendStewardReportFeedback(
  token: string | undefined, detail: ReportReviewDetail, feedback: string,
): Promise<void> {
  const route = detail.stewardFeedback;
  if (!route) throw new ActionError(409, 'report_feedback_route_changed', 'The feedback conversation has changed.');
  const query = new URLSearchParams({ goal_id: detail.goalId });
  const body = {
    bundle_sha256: detail.row.bundleSha256, session_id: route.sessionId,
    binding_id: route.bindingId, feedback: feedback.trim(),
  };
  const result = await call(token,
    `/api/loopx/api/chat/report-reviews/${encodeURIComponent(detail.row.todoId)}/feedback?${query}`,
    undefined, { method: 'POST', body: JSON.stringify(body), headers: { 'Content-Type': 'application/json' } });
  if (result.ok !== true || !str(result.turn_id)) {
    throw new ActionError(503, 'report_feedback_unavailable', 'The feedback receipt could not be verified.');
  }
}

/**
 * Issue a short-lived signed cookie on the app origin and return the isolated preview origin URL.
 * Propagates `ActionError(503)` when `previewPort` is disabled so callers can fall back to Markdown.
 */
export async function fetchReportPreviewLink(
  token: string | undefined,
  goalId: string,
  todoId: string,
  signal?: AbortSignal,
): Promise<{ url: string }> {
  const params = new URLSearchParams({ goal_id: goalId, todo_id: todoId });
  const raw = await call(token, `/api/loopx/report-preview-link?${params}`, signal);
  const url = str(raw.url);
  if (!url) throw new ActionError(502, 'bad_preview_link', 'Report preview URL is missing');
  return { url };
}

export function selectReportActorAgent(
  row: Pick<ReportReviewRow, 'boundAgent' | 'createdBy'>,
  availableAgents: readonly string[] = [],
): string {
  return row.boundAgent || row.createdBy || availableAgents[0] || '';
}

export function buildReportRevisionNote(feedback: string, prefix = '[Revision requested]'): string {
  const trimmed = feedback.trim();
  const cleanPrefix = prefix.trim();
  return cleanPrefix && !trimmed.startsWith(cleanPrefix) ? `${cleanPrefix} ${trimmed}` : trimmed;
}

export function reportRejectMutationKind(status: string): Extract<TodoMutationKind, 'resume' | 'edit'> {
  return status === 'open' ? 'edit' : 'resume';
}
