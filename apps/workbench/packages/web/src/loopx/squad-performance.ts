import { isSquadHistory, type SquadReport, type LessonResult } from '../../../../../../loopx/control_plane/collaboration/squad_performance.ts';
export type { SquadReport, SquadRun, UsageReading, LessonResult } from '../../../../../../loopx/control_plane/collaboration/squad_performance.ts';

const metric = (value: unknown) => value === null || (typeof value === 'number' && Number.isFinite(value) && value >= 0);
function readings(values: unknown) {
  return Array.isArray(values) && values.length === 2 && values.every(metric);
}

function lesson(item: LessonResult) {
  return item && typeof item.agent === 'string' && typeof item.id === 'string' && typeof item.role === 'string'
    && ['keep','retire','watch','insufficient'].includes(item.advice)
    && [item.distinct,item.better,item.same,item.worse].every(Number.isSafeInteger)
    && (item.delta === null || Number.isFinite(item.delta))
    && Array.isArray(item.comparisons) && item.comparisons.every(c => c && typeof c.id === 'string'
      && typeof c.version === 'string' && typeof c.withGoal === 'string' && typeof c.baseline === 'string'
      && [c.before,c.after,c.possible].every(Number.isSafeInteger));
}

export function isSquadReport(value: unknown, session: string, name: string): value is SquadReport {
  if (!isSquadHistory(value, session, name)) return false;
  const view = (value as SquadReport).analysis;
  return !!view && Number.isSafeInteger(view.pairs) && view.pairs >= 0
    && readings(view.coverage) && readings(view.seconds)
    && Array.isArray(view.rows) && view.rows.length === value.runs.length
    && view.rows.every((r, i) => r && r.id === value.runs[i].id
      && (r.reference === null || typeof r.reference === 'string') && metric(r.total) && metric(r.uncached)
      && (r.coverage === null || (r.coverage && Number.isSafeInteger(r.coverage.covered) && Number.isSafeInteger(r.coverage.possible))))
    && [view.total, view.uncached].every(v => v && readings(v.average) && Array.isArray(v.lessons) && v.lessons.every(lesson));
}
