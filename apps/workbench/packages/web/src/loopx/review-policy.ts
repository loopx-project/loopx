import { getLoopxHostId, loopxApiPath } from './host-url';
type Configuration = Record<string, unknown>;
export interface ReviewPolicy {
  goalId: string; hostId: string | null; revision: string; current: Configuration | null;
  waitForCi: boolean; order: 'forward' | 'reverse'; override: boolean; writable: boolean;
}
export interface ReviewPolicyPlan { read: ReviewPolicy; revision: string; configuration: Configuration | null }
export class ReviewPolicyError extends Error {
  constructor(message: string, public readonly sourceWritten = false) { super(message); }
}
const object = (v: unknown): Configuration | null => v !== null && typeof v === 'object' && !Array.isArray(v) ? v as Configuration : null;
export function parseReviewPolicy(value: unknown, goalId: string, hostId: string | null): ReviewPolicy {
  const d = object(value), catalog = object(d?.capability_catalog);
  const entries = Array.isArray(catalog?.capabilities) ? catalog.capabilities.map(object).filter(e => e?.capability_id === 'pull_request_review') : [];
  const e = entries.length === 1 ? entries[0] : null;
  const effective = object(object(e?.effective_configuration)?.configuration);
  const current = object(e?.current), scopes = object(e?.configuration_editor)?.writable_scopes;
  if (!d || d.ok !== true || d.goal_id !== goalId || typeof d.revision !== 'string' || !d.revision || !e
    || (e.current != null && !current) || typeof effective?.wait_for_ci !== 'boolean'
    || !['forward', 'reverse'].includes(String(effective?.review_order))) throw new Error('Invalid Goal review policy readback');
  // CI and direction are a coupled override in Core, not independently inherited fields.
  return { goalId, hostId, revision: d.revision, current,
    waitForCi: effective.wait_for_ci, order: effective.review_order as ReviewPolicy['order'],
    override: !!current && ('wait_for_ci' in current || 'review_order' in current),
    writable: Array.isArray(scopes) && scopes.includes('goal') };
}
export function canRestoreReviewInheritance(read: ReviewPolicy): boolean {
  return !read.override || Object.keys(read.current ?? {}).every(key => ['wait_for_ci', 'review_order'].includes(key));
}
export function reviewPolicyChange(read: ReviewPolicy, override: boolean, waitForCi: boolean, order: ReviewPolicy['order']): Configuration | null {
  if (!read.writable || typeof waitForCi !== 'boolean' || !['forward', 'reverse'].includes(order)) throw new Error('Unsupported review policy');
  const next = { ...read.current };
  if (override) { next.wait_for_ci = waitForCi; next.review_order = order; }
  else {
    if (!canRestoreReviewInheritance(read)) throw new Error('Other Goal review settings must be preserved; this Core cannot reset only the global override.');
    delete next.wait_for_ci; delete next.review_order;
  }
  return Object.keys(next).length ? next : null;
}
async function request(token: string | undefined, read: Pick<ReviewPolicy, 'goalId' | 'hostId'>, suffix: string, body?: object) {
  if (getLoopxHostId() !== read.hostId) throw new Error('Selected machine changed. Reload before editing.');
  const response = await fetch(loopxApiPath(`/api/loopx/api/chat/goal-configuration${suffix}`, read.hostId), {
    method: body ? 'POST' : 'GET', signal: AbortSignal.timeout(20_000),
    headers: { ...(token ? { Authorization: `Bearer ${token}` } : {}), ...(body ? { 'Content-Type': 'application/json' } : {}) },
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  const data = object(await response.json());
  if (getLoopxHostId() !== read.hostId) throw new Error('Selected machine changed. Read the original target before retrying.');
  if (!response.ok || response.status === 207 || data?.ok !== true) throw new ReviewPolicyError(typeof data?.error === 'string' ? data.error : `HTTP ${response.status}`, data?.source_written === true || data?.status === 'partial_write');
  return data;
}
export async function readReviewPolicy(token: string | undefined, goalId: string, hostId: string | null) {
  return parseReviewPolicy(await request(token, { goalId, hostId }, `?goal_id=${encodeURIComponent(goalId)}`), goalId, hostId);
}
export async function previewReviewPolicy(token: string | undefined, read: ReviewPolicy, configuration: Configuration | null): Promise<ReviewPolicyPlan> {
  const data = await request(token, read, '/preview', { goal_id: read.goalId, capability_id: 'pull_request_review', configuration });
  if (data.goal_id !== read.goalId || data.capability_id !== 'pull_request_review' || data.base_revision !== read.revision
    || typeof data.plan_revision !== 'string' || data.status !== 'preview') throw new Error('The policy changed. Reload before editing.');
  return { read, revision: data.plan_revision, configuration };
}
export async function applyReviewPolicy(token: string | undefined, plan: ReviewPolicyPlan): Promise<ReviewPolicy> {
  const data = await request(token, plan.read, '/apply', { goal_id: plan.read.goalId, capability_id: 'pull_request_review',
    configuration: plan.configuration, expected_plan_revision: plan.revision });
  if (data.goal_id !== plan.read.goalId || data.capability_id !== 'pull_request_review' || data.plan_revision !== plan.revision
    || typeof data.applied_revision !== 'string' || data.readback_verified !== true || !['applied', 'unchanged'].includes(String(data.status))) throw new Error('Write not verified. Reload before editing.');
  const current = await readReviewPolicy(token, plan.read.goalId, plan.read.hostId);
  if (current.revision !== data.applied_revision) throw new Error('Policy changed during readback. Reload before editing.');
  return current;
}
