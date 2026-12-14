import type { TurnStep } from '../../../../../../loopx/control_plane/presentation/turn_step_contract.ts';

/** Read-only subset of the existing Core TurnStep DTO. No raw reasoning or new fields. */
export type ManagerWorkStep = Pick<TurnStep, 'id' | 'kind' | 'state' | 'title' | 'verb' | 'detail' | 'exit_code' | 'duration_ms' | 'count'> & {
  /** Visible answer text that preceded this action. Never supplied by a tool. */
  note?: string;
};

export const LIVE_WORK_LIMIT = 80;
export const WORK_NOTE_LIMIT = 16_384;

/** Returns true only for a distinct public action. Updates keep its original position and note. */
export function recordManagerWorkStep(
  steps: Map<string, ManagerWorkStep>, value: unknown, note = '',
): boolean {
  if (!value || typeof value !== 'object') return false;
  const raw = value as Record<string, unknown>;
  // Reasoning remains on the existing activity-label path, not this detail reader.
  if (typeof raw.kind !== 'string' || typeof raw.state !== 'string'
    || !['command', 'tool', 'search', 'file_change'].includes(raw.kind)
    || !['running', 'completed', 'failed'].includes(raw.state)
    || typeof raw.id !== 'string' || !raw.id || raw.id.length > 160
    || typeof raw.title !== 'string' || raw.title.length > 200
    || (raw.detail !== undefined && (typeof raw.detail !== 'string' || raw.detail.length > 4200))) return false;
  const step: ManagerWorkStep = {
    id: raw.id, kind: raw.kind as ManagerWorkStep['kind'], state: raw.state as ManagerWorkStep['state'], title: raw.title,
    ...(typeof raw.verb === 'string' && ['read', 'search', 'list', 'run'].includes(raw.verb)
      ? { verb: raw.verb as ManagerWorkStep['verb'] } : {}),
    ...(typeof raw.detail === 'string' ? { detail: raw.detail } : {}),
    ...(typeof raw.exit_code === 'number' && Number.isSafeInteger(raw.exit_code) ? { exit_code: raw.exit_code } : {}),
    ...(typeof raw.duration_ms === 'number' && Number.isSafeInteger(raw.duration_ms) && raw.duration_ms >= 0 ? { duration_ms: raw.duration_ms } : {}),
    ...(typeof raw.count === 'number' && Number.isSafeInteger(raw.count) && raw.count >= 0 ? { count: raw.count } : {}),
  };
  const previous = steps.get(step.id);
  if (!previous) {
    const visible = note.trim();
    if (visible) step.note = visible.length > WORK_NOTE_LIMIT ? visible.slice(0, WORK_NOTE_LIMIT) + '…' : visible;
    steps.set(step.id, step);
    return true;
  }
  if (previous.kind === step.kind && (previous.state === 'running' || step.state !== 'running')) {
    steps.set(step.id, { ...previous, ...step, detail: step.detail || previous.detail });
  }
  return false;
}

/** Compaction checkpoints must never promote arbitrary fields to visible step detail. */
export function compactWorkSummary(values: unknown[]): { count: number; failed: number } {
  const outcomes = new Map<string, ManagerWorkStep>();
  for (const row of values.slice(-LIVE_WORK_LIMIT)) {
    if (!row || typeof row !== 'object') continue;
    const { id, kind, state } = row as Record<string, unknown>;
    if (state === 'completed' || state === 'failed') recordManagerWorkStep(outcomes, { id, kind, state, title: '' });
  }
  return { count: outcomes.size, failed: [...outcomes.values()].filter(step => step.state === 'failed').length };
}
