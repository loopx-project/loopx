/**
 * Pure Core TypedAction contract & sanitization helpers shared by the Workbench
 * daemon (`steward-inbox.ts`) and browser client (`web/src/loopx/actions.ts`).
 * Keep zero Node/DOM imports so both runtime surfaces consume one typed owner.
 */

export const CORE_ACTION_KINDS = [
  'goal.acceptance.check',
  'goal.create',
  'goal.update',
  'goal.lifecycle',
  'todo.create',
  'todo.update',
  'agent.bind',
  'heartbeat.bind',
  'monitor.create',
  'monitor.update',
  'gate.resolve',
  'run.correct',
  'operation.execute',
  'pr.merge',
  'team.plan',
] as const;

export type CoreActionKind = (typeof CORE_ACTION_KINDS)[number];
export type CoreActionRiskLevel = 'high' | 'medium' | 'low';

export interface CoreActionGate {
  kind: string;
  summary: string;
  nextAction: string | null;
}

const CORE_ACTION_KIND_SET = new Set<string>(CORE_ACTION_KINDS);

const SENSITIVE_SNAKE_KEY_RE =
  /(?:^|_)(?:token|secret|password|passwd|api_?key|authorization|auth|credential|credentials|private_?key|cookie)(?:$|_)/i;
const SENSITIVE_CAMEL_SUFFIX_RE =
  /(?:^|[a-z0-9])(?:Token|Secret|Password|Passwd|ApiKey|Authorization|Auth|Credential|Credentials|PrivateKey|Cookie)$/;

export function isCoreActionKind(value: unknown): value is CoreActionKind {
  return typeof value === 'string' && CORE_ACTION_KIND_SET.has(value);
}

export function isSensitiveCoreActionKey(key: string): boolean {
  if (!key) return true;
  if (SENSITIVE_CAMEL_SUFFIX_RE.test(key)) return true;
  const normalized = key.replace(/[^a-z0-9]+/gi, '_').toLowerCase();
  return SENSITIVE_SNAKE_KEY_RE.test(normalized);
}

/** Strip sensitive keys (snake_case, kebab-case, and camelCase secrets) and clip oversized strings. */
export function sanitizeCoreActionParams(raw: unknown): Record<string, unknown> {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {};
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(raw as Record<string, unknown>)) {
    if (isSensitiveCoreActionKey(key)) continue;
    if (typeof value === 'string') {
      out[key] = value.length > 240 ? `${value.slice(0, 239)}…` : value;
    } else if (typeof value === 'number' || typeof value === 'boolean' || value === null) {
      out[key] = value;
    } else if (Array.isArray(value)) {
      out[key] = value.slice(0, 10).map((item) => {
        if (typeof item === 'string') return item.length > 160 ? `${item.slice(0, 159)}…` : item;
        if (typeof item === 'number' || typeof item === 'boolean' || item === null) return item;
        return sanitizeCoreActionParams(item);
      });
    } else if (typeof value === 'object') {
      out[key] = sanitizeCoreActionParams(value);
    }
  }
  return out;
}

export function parseCoreActionGate(raw: unknown): CoreActionGate | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const g = raw as Record<string, unknown>;
  const summary = typeof g.summary === 'string' ? g.summary.trim() : '';
  if (!summary) return null;
  return {
    kind: typeof g.kind === 'string' && g.kind.trim() ? g.kind.trim() : 'protected_action',
    summary,
    nextAction: typeof g.next_action === 'string' && g.next_action.trim() ? g.next_action.trim() : null,
  };
}

export function deriveCoreActionRisk(
  actionKind: CoreActionKind,
  permissionClassification: string | null,
  parameters: Record<string, unknown>,
  hasGate: boolean,
): CoreActionRiskLevel {
  if (
    permissionClassification === 'protected' ||
    actionKind === 'pr.merge' ||
    actionKind === 'operation.execute' ||
    (actionKind === 'goal.lifecycle' && parameters.operation === 'delete') ||
    hasGate
  ) {
    return 'high';
  }
  if (permissionClassification === 'read_only' || actionKind === 'goal.acceptance.check') {
    return 'low';
  }
  return 'medium';
}

export interface CoreActionCommonFields {
  goalId: string | null;
  evidence: string[];
  availableTransitions: string[];
  permissionClassification: string | null;
  gate: CoreActionGate | null;
  error: string | null;
  stale: boolean;
  riskLevel: CoreActionRiskLevel;
  requiresConfirmation: boolean;
  regeneratedFrom: string | null;
  createdAt: string | null;
  updatedAt: string | null;
}

export function parseCoreActionCommonFields(
  record: Record<string, unknown>,
  opts: {
    actionKind: CoreActionKind;
    status: string;
    context: Record<string, unknown>;
    parameters: Record<string, unknown>;
  },
): CoreActionCommonFields {
  const { actionKind, status, context, parameters } = opts;

  const goalId =
    (typeof context.goal_id === 'string' && context.goal_id.trim()) ||
    (typeof parameters.goal_id === 'string' && parameters.goal_id.trim()) ||
    (typeof record.goal_id === 'string' && record.goal_id.trim()) ||
    null;

  const evidence = Array.isArray(record.validation_evidence)
    ? record.validation_evidence.flatMap((item) => {
        if (typeof item === 'string' && item.trim()) return [item.trim()];
        if (item && typeof item === 'object' && typeof (item as { summary?: unknown }).summary === 'string') {
          const text = (item as { summary: string }).summary.trim();
          return text ? [text] : [];
        }
        return [];
      })
    : [];

  const availableTransitions = Array.isArray(record.available_transitions)
    ? record.available_transitions.filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
    : [];

  const permissionClassification =
    typeof record.permission_classification === 'string' && record.permission_classification.trim()
      ? record.permission_classification.trim()
      : null;

  const gate = parseCoreActionGate(record.gate);
  const stale = status === 'stale' || (record.stale !== null && record.stale !== undefined && record.stale !== false);

  const failureObj =
    record.failure && typeof record.failure === 'object' && !Array.isArray(record.failure)
      ? (record.failure as Record<string, unknown>)
      : null;
  const errorObj =
    record.error && typeof record.error === 'object' && !Array.isArray(record.error)
      ? (record.error as Record<string, unknown>)
      : null;
  const error =
    (failureObj && typeof failureObj.message === 'string' && failureObj.message.trim()) ||
    (errorObj && typeof errorObj.message === 'string' && errorObj.message.trim()) ||
    (typeof record.error === 'string' && record.error.trim()) ||
    null;

  const rawRisk = typeof record.risk_level === 'string' ? record.risk_level.trim().toLowerCase() : '';
  const riskLevel: CoreActionRiskLevel =
    rawRisk === 'high' || rawRisk === 'medium' || rawRisk === 'low'
      ? rawRisk
      : deriveCoreActionRisk(actionKind, permissionClassification, parameters, gate !== null);

  const requiresConfirmation =
    typeof record.requires_confirmation === 'boolean'
      ? record.requires_confirmation
      : permissionClassification === 'protected' ||
        permissionClassification === 'durable_write' ||
        availableTransitions.includes('apply') ||
        actionKind === 'operation.execute';

  return {
    goalId,
    evidence,
    availableTransitions,
    permissionClassification,
    gate,
    error,
    stale,
    riskLevel,
    requiresConfirmation,
    regeneratedFrom:
      typeof record.regenerated_from === 'string' && record.regenerated_from.trim()
        ? record.regenerated_from.trim()
        : null,
    createdAt: typeof record.created_at === 'string' ? record.created_at : null,
    updatedAt: typeof record.updated_at === 'string' ? record.updated_at : null,
  };
}
