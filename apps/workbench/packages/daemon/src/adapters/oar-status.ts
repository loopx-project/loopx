import type { OarSessionObservation } from './types.js';

/** Project either driver's status onto the fields safe to return to a browser. */
export function oarSessionObservation(reading: Partial<Record<keyof OarSessionObservation, unknown>>): OarSessionObservation {
  const { kind, phase, last_outcome: lastOutcome, context_percent: percent, model, effort } = reading;
  if (kind !== 'running' && kind !== 'idle') throw new Error('Unsupported OAR session status');
  const observation: OarSessionObservation = { kind };
  if (kind === 'running') {
    if (phase === 'tool' || (phase && typeof phase === 'object' && 'tool' in phase && typeof phase.tool === 'string')) {
      observation.phase = 'tool';
    } else if (phase === 'waiting_model' || phase === 'thinking' || phase === 'responding' || phase === 'compacting') {
      observation.phase = phase;
    }
  } else if (lastOutcome === 'completed' || lastOutcome === 'aborted' || lastOutcome === 'failed') {
    observation.last_outcome = lastOutcome;
  }
  if (typeof percent === 'number' && percent >= 0 && percent <= 100) observation.context_percent = percent;
  for (const [field, value] of [['model', model], ['effort', effort]] as const) {
    if (typeof value === 'string' && value.length <= 160 && value.trim() && !/[\p{C}\p{Zl}\p{Zp}]/u.test(value)) {
      observation[field] = value;
    }
  }
  if (reading.persistence_degraded === true) {
    observation.persistence_degraded = true;
    const count = reading.failed_record_count;
    if (typeof count === 'number' && Number.isSafeInteger(count) && count > 0) observation.failed_record_count = count;
  }
  return observation;
}
