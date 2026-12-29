import type { WorkerSessionTimelineItem } from './worker-session-retrieval.js';

type Row = Pick<WorkerSessionTimelineItem, 'turn_index' | 'compact_summary' | 'session_ref' | 'event_ref'>
  & { has_error?: boolean };

const stopWords = new Set([
  'the', 'for', 'and', 'not', 'use', 'only', 'with', 'this', 'from', 'test', 'tests',
  'return', 'target', 'choose', 'evidence', 'one',
]);

export function evidenceTerms(text: string, purpose: 'rank' | 'slice' = 'rank') {
  const words = text.toLowerCase().match(purpose === 'slice' ? /[a-z0-9_]{4,}/g : /[a-z0-9]{3,}/g) ?? [];
  const terms = new Set(words.filter(word => purpose === 'slice' || !stopWords.has(word)));
  // Overlapping Han pairs work without an ICU dictionary. Never bridge punctuation.
  for (const run of text.match(/\p{Script=Han}{2,}/gu) ?? []) {
    const chars = [...run];
    for (let i = 1; i < chars.length; i++) terms.add(chars[i - 1] + chars[i]);
  }
  return terms;
}

// Rank only within a caller-authorized page. Text contributes relevance, never authority.
export function selectEvidence<T extends Row>(question: string, page: readonly T[]): T[] {
  if (page.some(row => row.session_ref !== page[0].session_ref)) {
    throw new Error('Expected a single authorized session');
  }
  const rows = [...page].sort((a, b) => a.turn_index - b.turn_index);
  const query = evidenceTerms(question);
  const occurrences = new Map<string, number[]>();
  const scores = rows.map((row, i) => {
    const text = row.compact_summary;
    const matches = [...evidenceTerms(text)].filter(word => query.has(word));
    if (matches.length >= 2) {
      const key = text.trim();
      const positions = occurrences.get(key) ?? [];
      positions.push(i);
      occurrences.set(key, positions);
    }
    let score = 0;
    for (const word of matches) score += /^\d+$/.test(word) ? 5 : 2;
    if (/\b(revert(?:ed)?|rollback|restored|revoked|retry|rerun|backout)\b/i.test(text)) score += 4;
    if (row.has_error || /\b(assert|assertionerror|failed|failure|error)\b/i.test(text)) score += 3;
    if (/^[+-]\s/.test(text)) score += 4;
    if (/assertionerror:|^E\s+assert\s/i.test(text)) score += 6;
    return score;
  });

  const continuous = (left: number, right: number) => {
    for (let i = left; i < right; i++) {
      if (rows[i + 1].turn_index !== rows[i].turn_index + 1) return false;
    }
    return true;
  };
  const ranked = scores.map((score, i) => {
    let near = 0;
    for (let j = Math.max(0, i - 2); j <= Math.min(rows.length - 1, i + 2); j++) {
      if (i !== j && continuous(Math.min(i, j), Math.max(i, j))) {
        near += scores[j] / (1 + Math.abs(i - j));
      }
    }
    return { i, priority: score + near };
  }).sort((a, b) => b.priority - a.priority || b.i - a.i);
  const chosen = ranked.slice(0, 5).map(entry => entry.i).sort((a, b) => a - b);

  // Preserve both attempts, their immediate failures and any intervening action.
  for (const positions of occurrences.values()) {
    if (positions.length !== 2) continue;
    const [left, right] = positions;
    if (right - left > 3 || right + 1 >= rows.length || !continuous(left, right + 1)) continue;
    if (!positions.every(i => /\b(error|failed|failure)\b/i.test(rows[i + 1].compact_summary))) continue;
    const span = rows.slice(left, right + 2).map((_, offset) => left + offset);
    return [...new Set([...span, ...chosen])].slice(0, 5).sort((a, b) => a - b).map(i => rows[i]);
  }
  return chosen.map(i => rows[i]);
}
