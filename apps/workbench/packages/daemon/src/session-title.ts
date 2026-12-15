/**
 * Sanitizes raw session titles produced by native agent stores so internal protocol JSON envelopes
 * (such as `loopx_start_goal_guided_v0`) or lone opening braces (`{`) from multi-line JSON prompts
 * never leak verbatim into the Workbench sidebar.
 */

const BARE_STRUCTURAL_RE = /^[\s"'`]*[{}\[\]]+[\s"'`]*$/;
const PROTOCOL_JSON_RE = /^\s*\{\s*"(?:ok|schema_version|goal_id|goal|turn_instance_id|activation_token|registry_path|runtime_root|request_id|event_type|type)"\s*:/;
const GENERIC_JSON_OBJECT_RE = /^\s*\{\s*"[^"\n]{1,64}"\s*:\s*(?:true|false|null|-?\d|"|\{|\[)/;

/** True when `raw` looks like a bare JSON brace or raw protocol/machine JSON object rather than a human title. */
export function isDirtyProtocolTitle(raw: string): boolean {
  const trimmed = raw.trim();
  if (!trimmed) return false;
  if (BARE_STRUCTURAL_RE.test(trimmed)) return true;
  if (trimmed.includes('loopx_start_goal_guided_v0') && trimmed.startsWith('{')) return true;
  if (PROTOCOL_JSON_RE.test(trimmed)) return true;
  if (GENERIC_JSON_OBJECT_RE.test(trimmed) && (trimmed.includes('"schema_version"') || trimmed.includes('"loopx_') || trimmed.includes('"goal_id"'))) {
    return true;
  }
  return false;
}

function cleanCandidate(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.replace(/\s+/g, ' ').trim();
  if (!trimmed || isDirtyProtocolTitle(trimmed)) return null;
  if (/^loopx_[a-z0-9_]+_v\d+$/i.test(trimmed)) return null;
  return trimmed.slice(0, 80);
}

/** Extract a human-readable title from a full or 80-char truncated JSON protocol envelope. */
export function extractProtocolTitle(raw: string): string | null {
  const trimmed = raw.trim();
  if (!trimmed.startsWith('{')) return null;

  try {
    const parsed = JSON.parse(trimmed) as Record<string, unknown>;
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      const goal = parsed.goal && typeof parsed.goal === 'object' && !Array.isArray(parsed.goal)
        ? (parsed.goal as Record<string, unknown>)
        : null;
      const candidates = [
        goal?.display_name,
        goal?.title,
        parsed.goal_title,
        parsed.display_name,
        parsed.title,
        parsed.objective,
        parsed.goal_id,
        goal?.id,
      ];
      for (const candidate of candidates) {
        const clean = cleanCandidate(candidate);
        if (clean) return clean;
      }
    }
  } catch {
    // Truncated JSON preview: fall back to targeted field extraction below.
  }

  for (const key of ['goal_title', 'display_name', 'title', 'objective', 'goal_id', 'id']) {
    const match = new RegExp(`"${key}"\\s*:\\s*"((?:\\\\.|[^"\\\\])+)"`).exec(trimmed);
    if (!match) continue;
    try {
      const decoded = JSON.parse(`"${match[1]}"`) as string;
      const clean = cleanCandidate(decoded);
      if (clean) return clean;
    } catch {
      const clean = cleanCandidate(match[1]);
      if (clean) return clean;
    }
  }

  return null;
}

/**
 * Return a human-readable session title. Normal human titles pass through unchanged; bare `{` and
 * LoopX protocol JSON envelopes resolve to `goalTitle`, an extracted JSON label, `goalId`, or `""`
 * so the caller's normal fallback (e.g. folder basename) takes over cleanly.
 */
export function sanitizeSessionTitle(
  raw: string,
  opts?: { goalTitle?: string | null; goalId?: string | null },
): string {
  const trimmed = (raw ?? '').trim();
  if (!trimmed) {
    return cleanCandidate(opts?.goalTitle) ?? cleanCandidate(opts?.goalId) ?? '';
  }
  if (!isDirtyProtocolTitle(trimmed)) {
    return trimmed.slice(0, 80);
  }
  return (
    cleanCandidate(opts?.goalTitle)
    ?? extractProtocolTitle(trimmed)
    ?? cleanCandidate(opts?.goalId)
    ?? ''
  );
}
