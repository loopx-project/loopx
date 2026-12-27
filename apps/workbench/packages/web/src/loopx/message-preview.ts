/** Prefer an admitted task title when a saved host prompt carries a typed Turn request. */
export function collapsedMessagePreview(text: string): string {
  let display = text;
  for (const line of text.split('\n')) {
    if (!line.startsWith('{') || !line.includes('"loopx_turn_model_context_v0"')) continue;
    try {
      const request = JSON.parse(line);
      const task = request?.task_context?.selected_todo?.text;
      if (request?.schema_version === 'loopx_turn_model_context_v0' && typeof task === 'string' && task.trim()) {
        display = task.trim();
        break;
      }
    } catch {
      // Historical or partial transcripts keep their original text preview.
    }
  }
  return display.length > 180 ? display.slice(0, 180).trimEnd() + '…' : display;
}

export type KnownTurnResultKind =
  | 'validated_progress'
  | 'validated_completion'
  | 'replan_required'
  | 'repair_required'
  | 'user_action_required'
  | 'wait'
  | 'iteration_failed';

const KNOWN_TURN_RESULT_KINDS = new Set<KnownTurnResultKind>([
  'validated_progress',
  'validated_completion',
  'replan_required',
  'repair_required',
  'user_action_required',
  'wait',
  'iteration_failed',
]);

export interface ParsedTurnResult {
  resultKind: string;
  knownKind: KnownTurnResultKind | null;
  summary: string | null;
  workEvidence: string[];
  validationEvidence: string[];
  nextAction: string | null;
}

function collectBoundedStrings(raw: unknown, maxItems: number, skip?: string | null): string[] {
  if (!Array.isArray(raw)) return [];
  const out: string[] = [];
  for (const item of raw) {
    if (typeof item !== 'string') continue;
    const trimmed = item.trim();
    if (!trimmed || (skip && trimmed === skip) || out.includes(trimmed)) continue;
    out.push(trimmed);
    if (out.length >= maxItems) break;
  }
  return out;
}

/** Parse a complete typed `loopx_turn_result_v0` JSON payload for structured human-facing rendering. */
export function parseTurnResult(text: string): ParsedTurnResult | null {
  const value = text.trim();
  if (!value.startsWith('{') || !value.endsWith('}')) return null;
  try {
    const result = JSON.parse(value);
    if (!result || typeof result !== 'object' || Array.isArray(result)) return null;
    if (result.schema_version !== 'loopx_turn_result_v0') return null;
    const resultKind = typeof result.result_kind === 'string' ? result.result_kind.trim() : '';
    if (!resultKind) return null;
    const summary = typeof result.summary === 'string' && result.summary.trim() ? result.summary.trim() : null;
    const rawNext = typeof result.next_action === 'string' && result.next_action.trim() ? result.next_action.trim() : null;
    const nextAction = rawNext && rawNext !== summary ? rawNext : null;
    const workEvidence = collectBoundedStrings(result.work_evidence, 4, summary);
    const validationEvidence = collectBoundedStrings(result.validation_evidence, 3, summary);
    if (!summary && !nextAction && workEvidence.length === 0) return null;
    const knownKind = KNOWN_TURN_RESULT_KINDS.has(resultKind as KnownTurnResultKind)
      ? (resultKind as KnownTurnResultKind)
      : null;
    return {
      resultKind,
      knownKind,
      summary,
      workEvidence,
      validationEvidence,
      nextAction,
    };
  } catch {
    // Ordinary chat, including partial or malformed JSON, keeps its original rendering.
    return null;
  }
}

/** Only an entire, typed Turn result has a separate human-facing summary. */
export function turnResultSummary(text: string): string | null {
  return parseTurnResult(text)?.summary ?? null;
}
