import type { TurnStep } from '../../../../../../loopx/control_plane/presentation/turn_step_contract.ts';

/** Read-only subset of the existing Core TurnStep DTO. No raw reasoning or new fields. */
export type ManagerWorkStep = Pick<TurnStep, 'id' | 'kind' | 'state' | 'title' | 'verb' | 'detail' | 'exit_code' | 'duration_ms' | 'count' | 'reasoning_summary'> & {
  /** Visible answer text that preceded this action. Never supplied by a tool. */
  note?: string;
};

export const LIVE_WORK_LIMIT = 80;
export const WORK_NOTE_LIMIT = 16_384;

/**
 * Bound detail and identity separately. A long-running call keeps its row while
 * shorter calls finish. If even the running rows overflow, keep just their ids
 * so an output tick or completion cannot cut a new note out of the answer.
 */
export class WorkStepWindow {
  private readonly finished: Set<string>;
  private readonly hiddenRunning: Set<string>;
  private readonly hiddenFinished: Set<string>;
  uncertain: boolean;

  constructor(private readonly limit: number, previous?: WorkStepWindow) {
    this.finished = new Set(previous?.finished);
    this.hiddenRunning = new Set(previous?.hiddenRunning);
    this.hiddenFinished = new Set(previous?.hiddenFinished);
    this.uncertain = previous?.uncertain ?? false;
  }

  get partial() { return this.hiddenRunning.size > 0 || this.hiddenFinished.size > 0; }

  private retire(id: string) {
    this.hiddenFinished.add(id);
    if (this.hiddenFinished.size > this.limit) this.hiddenFinished.delete(this.hiddenFinished.values().next().value!);
  }

  omitted(step: ManagerWorkStep): boolean {
    if (this.hiddenFinished.has(step.id)) return true;
    if (!this.hiddenRunning.has(step.id)) return false;
    if (step.state !== 'running') {
      this.hiddenRunning.delete(step.id);
      this.retire(step.id);
    }
    return true;
  }

  retain(steps: Map<string, ManagerWorkStep>, step: ManagerWorkStep) {
    if (step.state !== 'running') this.finished.add(step.id);
    if (steps.size <= this.limit) return;
    const ended = this.finished.values().next().value;
    if (ended !== undefined) {
      steps.delete(ended);
      this.finished.delete(ended);
      this.retire(ended);
      return;
    }
    const oldest = steps.keys().next().value!;
    steps.delete(oldest);
    this.hiddenRunning.add(oldest);
    if (this.hiddenRunning.size > this.limit) {
      this.hiddenRunning.delete(this.hiddenRunning.values().next().value!);
      // Beyond both limits a fresh id may be an update. Leave text with the
      // answer from here on instead of guessing at another note boundary.
      this.uncertain = true;
    }
  }
}

// Core counts Unicode code points. Check UTF-16 bounds first so oversized
// frames never require scanning the entire string or allocating a copy.
function fitsStepText(value: unknown, limit: number): value is string {
  if (typeof value !== 'string' || value.length > limit * 2) return false;
  if (value.length <= limit) return true;
  let points = 0;
  for (const _ of value) if (++points > limit) return false;
  return true;
}

/** Returns true only for a distinct public action. Updates keep its original position and note. */
export function recordManagerWorkStep(
  steps: Map<string, ManagerWorkStep>, value: unknown, note = '', retention?: WorkStepWindow,
): boolean {
  if (!value || typeof value !== 'object') return false;
  const raw = value as Record<string, unknown>;
  // Only Core's explicit, bounded summary is displayable. Never infer one from a label or raw content.
  const summary = raw.kind === 'reasoning' && raw.reasoning_summary === true;
  if (typeof raw.kind !== 'string' || typeof raw.state !== 'string'
    || (!summary && !['command', 'tool', 'search', 'file_change'].includes(raw.kind))
    || !['running', 'completed', 'failed'].includes(raw.state)
    || typeof raw.id !== 'string' || !raw.id || raw.id.length > 160
    || !fitsStepText(raw.title, 200)
    || (raw.detail !== undefined && !fitsStepText(raw.detail, 4200))) return false;
  const detail = typeof raw.detail === 'string' ? raw.detail : '';
  if (summary && !detail.trim()) return false;
  const step: ManagerWorkStep = summary ? {
    id: raw.id, kind: 'reasoning', state: raw.state as ManagerWorkStep['state'], title: '',
    reasoning_summary: true, detail,
  } : {
    id: raw.id, kind: raw.kind as ManagerWorkStep['kind'], state: raw.state as ManagerWorkStep['state'], title: raw.title,
    ...(typeof raw.verb === 'string' && ['read', 'search', 'list', 'run'].includes(raw.verb)
      ? { verb: raw.verb as ManagerWorkStep['verb'] } : {}),
    ...(typeof raw.detail === 'string' ? { detail: raw.detail } : {}),
    ...(typeof raw.exit_code === 'number' && Number.isSafeInteger(raw.exit_code) ? { exit_code: raw.exit_code } : {}),
    ...(typeof raw.duration_ms === 'number' && Number.isSafeInteger(raw.duration_ms) && raw.duration_ms >= 0 ? { duration_ms: raw.duration_ms } : {}),
    ...(typeof raw.count === 'number' && Number.isSafeInteger(raw.count) && raw.count >= 0 ? { count: raw.count } : {}),
  };
  if (retention?.omitted(step)) return false;
  const previous = steps.get(step.id);
  if (!previous) {
    // A summary arriving after the last command must not consume the final answer.
    const boundary = !summary && !retention?.uncertain;
    const visible = boundary ? note.slice(0, WORK_NOTE_LIMIT).trim() : '';
    if (visible) step.note = note.length > WORK_NOTE_LIMIT ? visible + '…' : visible;
    steps.set(step.id, step);
    retention?.retain(steps, step);
    return boundary;
  }
  if (previous.kind === step.kind && (previous.state === 'running' || step.state !== 'running')) {
    steps.set(step.id, { ...previous, ...step, detail: step.detail || previous.detail });
    retention?.retain(steps, step);
  }
  return false;
}

/** A summary separates runs but has no action, failure or tool status of its own. */
export function workActions(steps: readonly ManagerWorkStep[]) {
  return steps.filter(step => step.kind !== 'reasoning');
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
