// Shared by the writer and the browser. Briefing prose has no action or verification authority.
export const briefingTypes = ['MilestoneTrack', 'ComparisonMatrix', 'InsightDeck'] as const;
export const bannerTones = ['neutral', 'info', 'success', 'warning', 'danger'] as const;
export const milestoneStatuses = ['done', 'active', 'blocked', 'pending'] as const;
export const highlights = ['positive', 'warning', 'neutral'] as const;
export const insightKinds = ['conclusion', 'decision', 'risk'] as const;

export interface MilestoneTrack {
  id: string;
  type: 'MilestoneTrack';
  title: string | { $bind: string };
  subtitle?: string;
  items: { id?: string; title: string; status: typeof milestoneStatuses[number]; summary?: string; badge?: string; ref?: string }[];
}

export interface ComparisonMatrix {
  id: string;
  type: 'ComparisonMatrix';
  title: string;
  subtitle?: string;
  columns: string[];
  rows: { label: string; cells: string[]; highlight?: typeof highlights[number]; badge?: string }[];
}

export interface InsightDecisionOption {
  id: string;
  label: string;
  summary?: string;
  recommended?: boolean;
  tradeoffs?: string[];
  previewUrl?: string;
}

export interface InsightDeckItem {
  kind: typeof insightKinds[number];
  title: string;
  detail?: string;
  actionPrompt?: string;
  actionLabel?: string;
  /** Declarative hint pointing to a canonical Core user todo_id; never grants authority by itself. */
  todoId?: string;
  /** Declarative structured options for in-place AUI decision selection (kind='decision' only). */
  options?: InsightDecisionOption[];
}

export interface InsightDeck {
  id: string;
  type: 'InsightDeck';
  title: string;
  items: InsightDeckItem[];
}

type Fields = Record<string, unknown>;
const record = (v: unknown): v is Fields => !!v && typeof v === 'object' && !Array.isArray(v);
const only = (v: Fields, keys: string[]) => Object.keys(v).every(key => keys.includes(key));
const list = (v: unknown, min: number, max: number): v is unknown[] => Array.isArray(v) && v.length >= min && v.length <= max;
const plain = (v: unknown, max: number) => typeof v === 'string' && v.length <= max && !!v.trim()
  && !/[\x00-\x1f\x7f]|<\s*[a-z!/?]|\b(?:javascript|vbscript)\s*:|\b(?:data:text\/html|file:\/\/)|\/data\d+\//i.test(v);
const optional = (v: unknown, max: number) => v === undefined || plain(v, max);
const member = (v: unknown, values: readonly string[]) => typeof v === 'string' && values.includes(v);
const safeHttpUrl = (v: unknown) => {
  if (typeof v !== 'string' || v.length > 512 || !plain(v, 512)) return false;
  try {
    const parsed = new URL(v);
    return (parsed.protocol === 'https:' || parsed.protocol === 'http:') && !parsed.username && !parsed.password;
  } catch {
    return false;
  }
};
const validDecisionOptions = (v: unknown): boolean => {
  if (v === undefined) return true;
  if (!list(v, 1, 6)) return false;
  const seen = new Set<string>();
  return v.every(opt => {
    if (!record(opt) || !only(opt, ['id', 'label', 'summary', 'recommended', 'tradeoffs', 'previewUrl'])) return false;
    if (!plain(opt.id, 32) || !plain(opt.label, 80) || !optional(opt.summary, 200)) return false;
    if (seen.has(opt.id as string)) return false;
    seen.add(opt.id as string);
    if (opt.recommended !== undefined && typeof opt.recommended !== 'boolean') return false;
    if (opt.tradeoffs !== undefined && (!list(opt.tradeoffs, 1, 4) || !opt.tradeoffs.every(entry => plain(entry, 120)))) return false;
    if (opt.previewUrl !== undefined && !safeHttpUrl(opt.previewUrl)) return false;
    return true;
  });
};

export const bannerFields = {
  title: (v: unknown) => plain(v, 96), subtitle: (v: unknown) => plain(v, 240),
  tone: (v: unknown) => member(v, bannerTones),
};

// A matrix can include the label header or leave it implicit. Never shift headers halfway down.
export function validBriefing(node: Fields, binding: (v: unknown) => boolean): boolean {
  const { id, type, props = {}, ...fields } = node;
  if (!record(props) || Object.keys(props).some(key => Object.hasOwn(fields, key))) return false;
  const data = { ...props, ...fields };
  const { title, subtitle, items, rows, columns } = data;
  if (!plain(title, 96) && !(type === 'MilestoneTrack' && binding(title))) return false;
  if (!optional(subtitle, 160)) return false;
  switch (type) {
    case 'MilestoneTrack':
      return only(data, ['title', 'subtitle', 'items']) && list(items, 1, 8)
        && items.every(row => record(row) && only(row, ['id', 'title', 'status', 'summary', 'badge', 'ref'])
          && plain(row.title, 96) && member(row.status, milestoneStatuses) && optional(row.id, 64)
          && optional(row.summary, 160) && optional(row.badge, 48) && optional(row.ref, 120));
    case 'ComparisonMatrix': {
      if (!only(data, ['title', 'subtitle', 'columns', 'rows']) || !list(columns, 2, 4) || !columns.every(v => plain(v, 32))
        || !list(rows, 1, 8) || !record(rows[0]) || !list(rows[0].cells, columns.length - 1, columns.length)) return false;
      const width = rows[0].cells.length;
      return rows.every(row => record(row) && only(row, ['label', 'cells', 'highlight', 'badge'])
        && plain(row.label, 64) && optional(row.badge, 48) && (row.highlight === undefined || member(row.highlight, highlights))
        && list(row.cells, width, width) && row.cells.every(v => plain(v, 120)));
    }
    case 'InsightDeck':
      return only(data, ['title', 'items']) && list(items, 1, 5)
        && items.every(row => record(row) && only(row, ['kind', 'title', 'detail', 'actionPrompt', 'actionLabel', 'todoId', 'options'])
          && member(row.kind, insightKinds) && plain(row.title, 96) && optional(row.detail, 200)
          && optional(row.actionPrompt, 360) && optional(row.actionLabel, 32)
          && optional(row.todoId, 64)
          && (row.kind === 'decision' || (row.todoId === undefined && row.options === undefined))
          && validDecisionOptions(row.options)
          && (row.actionLabel === undefined || row.actionPrompt !== undefined || row.todoId !== undefined || row.options !== undefined));
    default:
      return false;
  }
}
