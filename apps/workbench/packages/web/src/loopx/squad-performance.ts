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
  started: string;
  version: string;
  basis: string;
  seconds: number;
  lead: UsageReading | null;
  budget_used: number | null;
  members: MemberReading[];
}
export interface SquadReport {name: string; skipped: number; truncated: boolean; runs: SquadRun[]}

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
function run(r: SquadRun) {
  return r && text(r.id) && text(r.basis) && text(r.version) && text(r.goal)
    && text(r.started) && Number.isFinite(Date.parse(r.started)) && Number.isFinite(r.seconds) && r.seconds >= 0
    && usage(r.lead) && (r.budget_used === null || count(r.budget_used))
    && Array.isArray(r.members) && r.members.length > 0 && r.members.every(member)
    && new Set(r.members.map(m => m.agent)).size === r.members.length;
}
export function isSquadReport(value: unknown, session: string, name: string): value is SquadReport {
  const v = value as SquadReport & {ok: boolean; session_id: string};
  return !!v && v.ok === true && v.session_id === session && v.name === name && count(v.skipped)
    && typeof v.truncated === 'boolean' && Array.isArray(v.runs) && v.runs.length <= 12
    && v.runs.every(run) && new Set(v.runs.map(r => r.id)).size === v.runs.length;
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
    if (!coverage(r) || r.members.some(m => m.lesson && m.forwarded !== true)) continue;
    const basis = r.members.map(m => [m.agent, m.coverage!.basis, m.coverage!.possible]).sort();
    const key = JSON.stringify([r.basis,basis]);
    const bucket = buckets.get(key) ?? {on:[], off:[]};
    if (!buckets.has(key)) buckets.set(key,bucket);
    const target: SquadRun[] = r.members.some(m => m.lesson) ? bucket.on : bucket.off;
    target.push(r);
  }
  return [...buckets.values()].flatMap(({on,off}) =>
    on.slice(0,off.length).map((withLessons,i) => ({withLessons,baseline:off[i]})));
}

export function lessonResults(pairs: RunPair[], field: keyof UsageReading) {
  const lessons = new Map<string, {agent:string; id:string; role:string; on:number; off:number; measured:number; better:number; same:number; worse:number}>();
  for (const {withLessons,baseline} of pairs) {
    for (const m of withLessons.members) {
      if (!m.lesson || !m.forwarded || !m.coverage) continue;
      const other = baseline.members.find(b => b.agent === m.agent)?.coverage;
      if (!other || other.basis !== m.coverage.basis) continue;
      const key = JSON.stringify([m.agent,m.role,m.lesson]);
      const item = lessons.get(key) ?? {agent:m.agent, id:m.lesson, role:m.role, on:0, off:0, measured:0, better:0, same:0, worse:0};
      const baseUsage = baseline.members.find(b => b.agent === m.agent)?.usage;
      if (m.usage && baseUsage) {
        item.on += m.usage[field];
        item.off += baseUsage[field];
        item.measured++;
      }
      const diff = m.coverage.covered - other.covered;
      if (diff > 0) item.better++;
      else if (diff < 0) item.worse++;
      else item.same++;
      lessons.set(key,item);
    }
  }
  return [...lessons.values()];
}
