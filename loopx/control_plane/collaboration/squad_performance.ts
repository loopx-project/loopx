/** Performance read model. Both token views use the same one-to-one task pairs. */
import type {JsonObject} from "../runtime_decode.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";

export interface UsageReading {total: number; uncached: number}
export interface MemberReading {
  agent: string;
  role: string;
  operations: number;
  accepted: boolean;
  lesson: string | null;
  forwarded: boolean | null;
  coverage: {basis: string; covered: number; possible: number} | null;
  usage: UsageReading | null;
}
export interface SquadRun {
  id: string;
  goal: string;
  task?: string;
  started: string;
  version: string;
  basis: string | null;
  seconds: number;
  lead: UsageReading | null;
  budget_used: number | null;
  members: MemberReading[];
}
export interface SquadHistory {name: string; skipped: number; truncated: boolean; runs: SquadRun[]}

const count = (n: unknown): n is number => typeof n === 'number' && Number.isSafeInteger(n) && n >= 0;
const text = (s: unknown): s is string => typeof s === 'string' && !!s;
function usage(u: UsageReading | null) {
  return u === null || (u && count(u.total) && count(u.uncached) && u.uncached <= u.total);
}
function member(m: MemberReading) {
  return m && text(m.agent) && typeof m.role === 'string' && count(m.operations) && typeof m.accepted === 'boolean'
    && (m.lesson === null || text(m.lesson)) && (m.forwarded === null || typeof m.forwarded === 'boolean')
    && usage(m.usage) && (m.coverage === null || (m.coverage && m.accepted && text(m.coverage.basis)
      && count(m.coverage.possible) && m.coverage.possible > 0 && count(m.coverage.covered)
      && m.coverage.covered <= m.coverage.possible));
}
export function isSquadRun(value: unknown): value is SquadRun {
  const r = value as SquadRun;
  return r && text(r.id) && (r.basis === null || text(r.basis)) && text(r.version) && text(r.goal) && (r.task === undefined || text(r.task))
    && text(r.started) && Number.isFinite(Date.parse(r.started)) && Number.isFinite(r.seconds) && r.seconds >= 0
    && usage(r.lead) && (r.budget_used === null || count(r.budget_used))
    && Array.isArray(r.members) && r.members.length > 0 && r.members.every(member)
    && new Set(r.members.map(m => m.agent)).size === r.members.length;
}
export function isSquadHistory(value: unknown, session: string, name: string): value is SquadHistory {
  const v = value as SquadHistory & {ok: boolean; session_id: string};
  return !!v && v.ok === true && v.session_id === session && v.name === name && count(v.skipped)
    && typeof v.truncated === 'boolean' && Array.isArray(v.runs) && v.runs.length <= 12
    && v.runs.every(isSquadRun) && new Set(v.runs.map(r => r.id)).size === v.runs.length;
}

export function teamUsage(r: SquadRun, field: keyof UsageReading) {
  if (!r.lead || r.members.some(m => !m.usage || m.operations !== 1)) return null;
  const sum = r.members.reduce((n, m) => n + m.usage![field], r.lead[field]);
  return count(sum) ? sum : null;
}

export function coverage(r: SquadRun) {
  if (!r.members.every(m => m.accepted && m.operations === 1 && m.coverage)) return null;
  return r.members.reduce((sum, m) => ({
    covered: sum.covered + m.coverage!.covered, possible: sum.possible + m.coverage!.possible,
  }), {covered:0, possible:0});
}

export type RunPair = {withLessons: SquadRun; baseline: SquadRun};

// Pair newest first within the same launch brief, roster and evaluation keys.
// Never reuse a baseline or count a configured but unconfirmed lesson as sent.
export function pairRuns(runs: SquadRun[]): RunPair[] {
  const buckets = new Map<string, {on: SquadRun[]; off: SquadRun[]}>();
  for (const r of [...runs].sort((a,b) => Date.parse(b.started) - Date.parse(a.started))) {
    if (!r.basis || !coverage(r) || r.members.some(m => m.lesson && m.forwarded !== true)) continue;
    const basis = r.members.map(m => [m.agent, m.coverage!.basis, m.coverage!.possible] as const)
      .sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0);
    const key = JSON.stringify([r.basis,basis]);
    const bucket = buckets.get(key) ?? {on:[], off:[]};
    if (!buckets.has(key)) buckets.set(key,bucket);
    const target: SquadRun[] = r.members.some(m => m.lesson) ? bucket.on : bucket.off;
    target.push(r);
  }
  return [...buckets.values()].flatMap(({on,off}) =>
    on.slice(0,off.length).map((withLessons,i) => ({withLessons,baseline:off[i]})));
}

interface LessonDelta {
  agent: string;
  id: string;
  role: string;
  on: number;
  off: number;
  measured: number;
  better: number;
  same: number;
  worse: number;
  comparisons: {
    id: string; basis: string; version: string; withGoal: string; baseline: string;
    before: number; after: number; possible: number;
  }[];
}

// Repeated pairs for one task are useful context but cannot create more votes.
// A reversal anywhere is grounds for review, even if a majority points one way.
function assess(item: LessonDelta) {
  const bases = new Set(item.comparisons.map(c => c.basis));
  const improved = new Set(item.comparisons.filter(c => c.after > c.before).map(c => c.basis));
  const declined = new Set(item.comparisons.filter(c => c.after < c.before).map(c => c.basis));
  const advice: 'insufficient' | 'keep' | 'retire' | 'watch' = bases.has('legacy') || bases.size < 3 ? 'insufficient'
    : improved.size >= 2 && !declined.size ? 'keep'
    : declined.size >= 2 && !improved.size ? 'retire' : 'watch';
  const delta = item.measured === item.comparisons.length && item.off > 0 ? (item.on / item.off - 1) * 100 : null;
  return {...item, distinct:bases.size, advice, delta};
}

export type LessonResult = ReturnType<typeof assess>;

export function lessonResults(pairs: RunPair[], field: keyof UsageReading) {
  const lessons = new Map<string, LessonDelta>();
  for (const {withLessons,baseline} of pairs) {
    for (const m of withLessons.members) {
      if (!m.lesson || !m.forwarded || !m.coverage) continue;
      const other = baseline.members.find(b => b.agent === m.agent);
      if (!other?.coverage || other.coverage.basis !== m.coverage.basis) continue;
      const key = JSON.stringify([m.agent,m.role,m.lesson]);
      const item: LessonDelta = lessons.get(key) ?? {
        agent:m.agent, id:m.lesson, role:m.role, on:0, off:0, measured:0,
        better:0, same:0, worse:0, comparisons:[],
      };
      if (m.usage && other.usage) {
        item.on += m.usage[field];
        item.off += other.usage[field];
        item.measured++;
      }
      const diff = m.coverage.covered - other.coverage.covered;
      if (diff > 0) item.better++;
      else if (diff < 0) item.worse++;
      else item.same++;
      item.comparisons.push({
        id:withLessons.id, basis: withLessons.task ?? "legacy",
        version:withLessons.version, withGoal:withLessons.goal, baseline:baseline.goal,
        before:other.coverage.covered, after:m.coverage.covered, possible:m.coverage.possible,
      });
      lessons.set(key,item);
    }
  }
  return [...lessons.values()].map(assess);
}

function analyse(runs: SquadRun[]) {
  const pairs = pairRuns(runs);
  const rows = runs.map(run => {
    const pair = pairs.find(p => p.withLessons === run || p.baseline === run);
    return {id: run.id, coverage: coverage(run), total: teamUsage(run, 'total'), uncached: teamUsage(run, 'uncached'),
      reference: pair ? (pair.baseline === run ? pair.withLessons : pair.baseline).goal : null};
  });

  function averages(metric: (run: SquadRun) => number | null) {
    return (['withLessons','baseline'] as const).map(key => {
      const values = pairs.map(pair => metric(pair[key]));
      return values.length && values.every((v): v is number => v !== null)
        ? values.reduce((sum, n) => sum + n, 0) / values.length : null;
    });
  }

  function costs(field: keyof UsageReading) {
    return {average: averages(r => teamUsage(r, field)), lessons: lessonResults(pairs, field)};
  }
  return {pairs: pairs.length, rows, seconds: averages(r => r.seconds),
    coverage: averages(r => {
      const c = coverage(r);
      return c ? 100 * c.covered / c.possible : null;
    }), total: costs('total'), uncached: costs('uncached')};
}

export type SquadReport = SquadHistory & {analysis: ReturnType<typeof analyse>};

export function projectSquadReport(data: JsonObject) {
  if (typeof data.session_id !== 'string' || typeof data.name !== 'string' || !isSquadHistory(data, data.session_id, data.name))
    throw new EffectRuntimeRequestError("invalid squad history");
  return {analysis: analyse(data.runs)};
}
