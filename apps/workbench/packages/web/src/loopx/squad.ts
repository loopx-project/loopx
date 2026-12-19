import type { LeadMode, Squad } from './manager';
import { redactRawPathsInText } from './scope-paths';

export function sameRoster(squad: Squad, mode: LeadMode) {
  const agents = new Set(mode.members.map(m => m.agent_id));
  return squad.coordinator === mode.coordinator && agents.size === squad.members.length &&
    squad.members.every(m => agents.has(m.agent_id));
}

// Import only an explicit lesson. Never infer a standing rule from arbitrary
// prose, a worker's final answer, or a partial readback.
export function suggestedLesson(files: {ref: string; text: string}[]): string {
  for (const {ref, text} of files) {
    let value: unknown;
    if (/(^|\/)lesson\.(?:txt|md)$/i.test(ref)) value = text;
    else if (/\.json$/i.test(ref)) {
      try { value = JSON.parse(text)?.lesson; } catch { continue; }
    }
    if (typeof value === 'string' && value.trim() && value.trim().length <= 600) {
      return redactRawPathsInText(value.trim());
    }
  }
  return '';
}
