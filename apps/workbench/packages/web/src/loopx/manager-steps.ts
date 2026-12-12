import type { TurnStep } from '../../../../../../loopx/control_plane/presentation/turn_step_contract.ts';

/** Read-only subset of the existing Core TurnStep DTO. No raw reasoning or new fields. */
export type ManagerWorkStep = Pick<TurnStep, 'id' | 'kind' | 'state' | 'title' | 'verb' | 'detail' | 'exit_code' | 'duration_ms' | 'count'>;

export function mergeManagerWorkStep(current: readonly ManagerWorkStep[] = [], value: unknown): ManagerWorkStep[] {
  if (!value || typeof value !== 'object') return [...current];
  const raw = value as Record<string, unknown>;
  // Reasoning remains on the existing activity-label path, not this detail reader.
  if (typeof raw.kind !== 'string' || typeof raw.state !== 'string'
    || !['command', 'tool', 'search', 'file_change'].includes(raw.kind)
    || !['running', 'completed', 'failed'].includes(raw.state)
    || typeof raw.id !== 'string' || !raw.id || raw.id.length > 160
    || typeof raw.title !== 'string' || raw.title.length > 200
    || (raw.detail !== undefined && (typeof raw.detail !== 'string' || raw.detail.length > 4200))) return [...current];
  const step: ManagerWorkStep = {
    id: raw.id, kind: raw.kind as ManagerWorkStep['kind'], state: raw.state as ManagerWorkStep['state'], title: raw.title,
    ...(typeof raw.verb === 'string' && ['read', 'search', 'list', 'run'].includes(raw.verb)
      ? { verb: raw.verb as ManagerWorkStep['verb'] } : {}),
    ...(typeof raw.detail === 'string' ? { detail: raw.detail } : {}),
    ...(typeof raw.exit_code === 'number' && Number.isSafeInteger(raw.exit_code) ? { exit_code: raw.exit_code } : {}),
    ...(typeof raw.duration_ms === 'number' && Number.isSafeInteger(raw.duration_ms) && raw.duration_ms >= 0 ? { duration_ms: raw.duration_ms } : {}),
    ...(typeof raw.count === 'number' && Number.isSafeInteger(raw.count) && raw.count >= 0 ? { count: raw.count } : {}),
  };
  const index = current.findIndex(item => item.id === step.id);
  if (index < 0) return [...current, step].slice(-80);
  const previous = current[index];
  if (previous.kind !== step.kind || (previous.state !== 'running' && step.state === 'running')) return [...current];
  return current.map((item, i) => i === index ? { ...previous, ...step, detail: step.detail || previous.detail } : item);
}
