import type { TrajectorySolverUsage } from '../../../../../../loopx/control_plane/capabilities/trajectory_assessment_types';
import { ActionError } from './actions';
import { getLoopxHostId, loopxApiPath } from './host-url';

export interface Capture {
  pack_id: string; owner_goal_id?: string; analysis_key: string; title: string; scope: { goal_id: string };
  solver_usage?: { artifact: string; artifact_sha256: string; applicability: string; projection: TrajectorySolverUsage };
}
export interface Captures { catalog: { packs: Capture[]; unreadable_pack_ids?: string[] }; pack: Capture | null }
export type Turn = { id: string; ordinal: number; start: string; partial: boolean; seconds: number | null;
  usage: TrajectorySolverUsage['turns'][number]['usage'] | null };
const count = (n: unknown): n is number => typeof n === 'number' && Number.isFinite(n) && n >= 0;
export function usageTurns(usage: TrajectorySolverUsage): Turn[] {
  const rows = [...usage.turns.map(turn => ({ ...turn, partial: false, seconds: count(turn.elapsed_seconds) ? turn.elapsed_seconds : null })),
    ...[...(usage.interrupted_turns ?? []), ...(usage.incomplete_turn ? [usage.incomplete_turn] : [])].map(turn => {
      const seconds = (Date.parse(turn.observed_through) - Date.parse(turn.start)) / 1000;
      return { ...turn, partial: true, seconds: count(seconds) ? seconds : null };
    })].sort((a, b) => a.first_line - b.first_line);
  return rows.map((row, index) => ({ id: row.turn_id, ordinal: index + 1, start: row.start, partial: row.partial,
    seconds: row.seconds, usage: row.usage ?? null }));
}
export function orderTurns(rows: Turn[], sort: 'input' | 'elapsed' | 'time') {
  const value = (row: Turn) => sort === 'input' ? row.usage?.input_tokens ?? -1 : sort === 'elapsed' ? row.seconds ?? -1 : -row.ordinal;
  return [...rows].sort((a, b) => value(b) - value(a) || a.ordinal - b.ordinal);
}
async function read(token: string | undefined, goal: string, params: Record<string, string>, signal: AbortSignal, hostId: string | null, turn = false) {
  if (getLoopxHostId() !== hostId) throw new Error('Selected machine changed. Reopen the detail.');
  const query = new URLSearchParams({ goal_id: goal, ...params });
  const response = await fetch(loopxApiPath(`/api/loopx/api/chat/research-analysis${turn ? '/usage-turn' : ''}?${query}`, hostId), {
    signal, headers: token ? { Authorization: `Bearer ${token}` } : undefined,
  });
  const body = await response.json();
  if (signal.aborted || getLoopxHostId() !== hostId) throw new Error('Selected machine changed. Reopen the detail.');
  if (!response.ok || body.ok === false) throw new ActionError(response.status, body.error_code ?? 'research_unavailable', body.error ?? 'Research unavailable');
  return body;
}
export async function readCaptures(token: string | undefined, goal: string, pack: string | null, signal: AbortSignal, hostId: string | null = getLoopxHostId()): Promise<Captures> {
  const body = await read(token, goal, pack ? { pack_id: pack } : {}, signal, hostId);
  const ownerOf = (p: Capture) => p.owner_goal_id ?? p.scope?.goal_id;
  if (!Array.isArray(body.catalog?.packs) || body.catalog.packs.some((p: Capture) => ownerOf(p) !== goal) ||
      (body.pack && (ownerOf(body.pack) !== goal || (pack && body.pack.pack_id !== pack)))) throw new Error('Capture scope mismatch');
  return body;
}
export async function readTurn(token: string | undefined, goal: string, pack: Capture, turn: string, signal: AbortSignal, hostId: string | null = getLoopxHostId()): Promise<string> {
  const body = await read(token, goal, { pack_id: pack.pack_id, analysis_key: pack.analysis_key, turn_id: turn }, signal, hostId, true);
  const value = JSON.parse(body.text);
  if (body.evidence_kind !== 'usage_counters' || body.applicability !== 'current' || value.turn_id !== turn ||
      value.artifact_sha256 !== pack.solver_usage?.artifact_sha256 || !Array.isArray(value.events)) throw new Error('Counter evidence mismatch');
  // Only the Core's bounded counter facts are displayed, never captured message/tool text.
  const keys = ['input_tokens', 'cached_input_tokens', 'output_tokens', 'reasoning_output_tokens', 'total_tokens'];
  const counters = (v: Record<string, unknown> | undefined) => v && Object.fromEntries(keys.filter(k => count(v[k])).map(k => [k, v[k]]));
  const events = value.events.map((event: { line: number; timestamp?: string; payload?: { type?: string; turn_id?: string; info?: { total_token_usage?: Record<string, unknown>; last_token_usage?: Record<string, unknown> } } }) => {
    const p = event.payload;
    if (!p || !['task_started', 'task_complete', 'turn_aborted', 'token_count'].includes(p.type ?? '')) throw new Error('Unexpected counter event');
    return { line: event.line, timestamp: event.timestamp, type: p.type, turn_id: p.turn_id,
      total_token_usage: counters(p.info?.total_token_usage), last_token_usage: counters(p.info?.last_token_usage) };
  });
  return JSON.stringify({ turn_id: turn, artifact_sha256: value.artifact_sha256, events }, null, 2);
}

type CaptureSource = Pick<Capture, 'pack_id'> & { solver_usage?: Pick<NonNullable<Capture['solver_usage']>, 'artifact_sha256'> };

/** Read the existing typed owner's comparison, never recompute attribution in the UI. */
export async function readCaptureComparison(token: string | undefined, goal: string, left: CaptureSource, right: CaptureSource,
  signal: AbortSignal, hostId: string | null): Promise<import('../../../../../../loopx/control_plane/capabilities/trajectory_usage_comparison').TrajectoryUsageComparison> {
  const body = await read(token, goal, { pack_id: left.pack_id, compare_pack_id: right.pack_id }, signal, hostId);
  const value = body.comparison;
  if (value?.method !== 'trajectory_usage_comparison_v1') throw new Error('Invalid capture comparison');
  if (value.status === 'unavailable' && typeof value.reason === 'string') return value;
  if (value.status !== 'observed' || value.qualification !== 'descriptive_only' || !value.delta) throw new Error('Invalid capture comparison');
  for (const [side, expected] of [[value.left, left], [value.right, right]] as const) {
    if (!side || side.pack_id !== expected.pack_id || side.source?.scope?.goal_id !== goal
      || !expected.solver_usage || side.source.sha256 !== expected.solver_usage.artifact_sha256
      || !side.total || !side.input || !side.commands) throw new Error('Comparison source changed. Reload the captures.');
  }
  return value;
}
