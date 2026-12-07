import { formatDate, locale, t } from '../i18n';
import type { LoopDiscoveryCandidate, LoopSuggestedSchedule } from './discovery';
import type { GoalPermission } from './launch';

export interface GoalPrefill {
  text: string;
  initialTitle?: string;
  initialCompletion?: string;
  initialBoundary?: string;
  initialPermission?: GoalPermission;
  initialCwd?: string;
  suggestedSchedule?: LoopSuggestedSchedule | null;
}

/**
 * Cadence defaults by the nature of the work. Each one is bounded so a loop never runs
 * unattended forever; the owner decides whether to continue when the cap is reached, and
 * everything here can be changed afterwards in the Goal thread.
 *  - feedback (monitor product feedback online) -> weekdays at 10:00, up to 20 runs: feedback
 *    arrives during the workday and a morning read catches the previous day; 20 runs is about a
 *    month of workdays.
 *  - ui (keep improving the product UI) -> Mondays at 10:00, up to 8 runs: every round changes the
 *    UI, so a week between rounds lets the change settle before the next one; 8 rounds is about
 *    two months.
 *  - launch (track shipped feature outcomes) -> weekdays at 10:00, up to 20 runs: an effect claim
 *    needs daily samples over a window of about a month before it can be made or dropped.
 * The Chinese wording of each default is asserted in test/loop-one-click.test.ts.
 */
export function starterTemplates() {
  return [
    { id: 'feedback', title: t('loopStarter.feedback.title'), summary: t('loopStarter.feedback.summary'),
      objective: t('loopStarter.feedback.objective'), completion: t('loopStarter.feedback.completion'), boundary: t('loopStarter.feedback.boundary'),
      suggestedPermission: 'read_only', schedule: { cron: '0 10 * * 1-5', prompt: t('loopStarter.feedback.prompt'), maxRuns: 20, endAt: null } },
    { id: 'ui', title: t('loopStarter.ui.title'), summary: t('loopStarter.ui.summary'),
      objective: t('loopStarter.ui.objective'), completion: t('loopStarter.ui.completion'), boundary: t('loopStarter.ui.boundary'),
      suggestedPermission: 'workspace_auto', schedule: { cron: '0 10 * * 1', prompt: t('loopStarter.ui.prompt'), maxRuns: 8, endAt: null } },
    { id: 'launch', title: t('loopStarter.launch.title'), summary: t('loopStarter.launch.summary'),
      objective: t('loopStarter.launch.objective'), completion: t('loopStarter.launch.completion'), boundary: t('loopStarter.launch.boundary'),
      suggestedPermission: 'read_only', schedule: { cron: '0 10 * * 1-5', prompt: t('loopStarter.launch.prompt'), maxRuns: 20, endAt: null } },
  ] satisfies Array<Pick<LoopDiscoveryCandidate, 'title' | 'summary' | 'objective' | 'completion' | 'boundary' | 'suggestedPermission' | 'schedule'> & { id: 'feedback' | 'ui' | 'launch' }>;
}

const DAY_NAMES: Record<string, number> = { sun: 0, mon: 1, tue: 2, wed: 3, thu: 4, fri: 5, sat: 6 };
const pad = (n: number) => String(n).padStart(2, '0');
// Chinese names a day shortly where English and Japanese spell it out in full.
const weekdayName = (day: number) => formatDate(new Date(2023, 0, 1 + day), { weekday: locale() === 'zh' ? 'short' : 'long' });

/** The cron shapes starters and candidates use, in words: daily, weekdays or named days at one time. Null for anything else (show the raw expression). */
export function cronLabel(cron: string): string | null {
  const fields = cron.trim().split(/\s+/);
  if (fields.length !== 5 || !/^\d{1,2}$/.test(fields[0]) || !/^\d{1,2}$/.test(fields[1]) || fields[3] !== '*') return null;
  const [minute, hour, , , dow] = fields;
  if (Number(minute) > 59 || Number(hour) > 23) return null;
  const time = `${pad(Number(hour))}:${pad(Number(minute))}`;
  if (dow === '*' && fields[2] === '*') return t('loopStarter.cron.daily', time);
  if (fields[2] !== '*') return null;
  if (dow === '1-5' || dow === 'mon-fri') return t('loopStarter.cron.weekdays', time);
  if (!/^(\d{1,2}|[a-z]{3})([-,](\d{1,2}|[a-z]{3}))*$/.test(dow)) return null;
  const day = (token: string) => DAY_NAMES[token] ?? Number(token);
  const parts = dow.split(',').map(part => part.split('-').map(day));
  if (parts.flat().some(value => value > 7)) return null;
  const days = parts.flatMap(([start, end]) => (end === undefined ? [start] : Array.from({ length: (end - start + 7) % 7 + 1 }, (_, i) => start + i))).map(value => value % 7);
  if (new Set(days).size !== days.length) return null;
  if (days.length === 7) return t('loopStarter.cron.daily', time);
  if (days.length === 5 && [1, 2, 3, 4, 5].every((day, i) => [...days].sort().indexOf(day) === i)) return t('loopStarter.cron.weekdays', time);
  return t('loopStarter.cron.weekly', days.map(weekdayName), time);
}

/** Runs granted to a cadence that arrives without any stop condition: 20 for daily or weekday work, 8 for weekly. */
export function defaultMaxRuns(cron: string): number {
  const dow = cron.trim().split(/\s+/)[4] ?? '';
  return dow === '*' || dow === '1-5' || dow === 'mon-fri' ? 20 : 8;
}

/** A cadence that always has a stop condition; a suggested one without any gets the default run cap. */
export function boundedSchedule(schedule: LoopSuggestedSchedule | null | undefined): LoopSuggestedSchedule | null {
  if (!schedule) return null;
  if (schedule.maxRuns != null || schedule.endAt != null) return schedule;
  return { ...schedule, maxRuns: defaultMaxRuns(schedule.cron) };
}

/**
 * The cadence in words (daily or weekdays at a time, then the stop condition), for cards and for the notice after
 * creation. It always says how the loop stops, and says so when it does not: one without a run cap or an end time
 * keeps running until it is stopped by hand.
 */
export function cadenceLabel(schedule: Pick<LoopSuggestedSchedule, 'cron' | 'maxRuns' | 'endAt'>): string {
  const stop = schedule.maxRuns != null
    ? t('loopStarter.cadence.maxRuns', schedule.maxRuns)
    : schedule.endAt ? t('loopStarter.cadence.until', formatDate(schedule.endAt, { year: 'numeric', month: 'numeric', day: 'numeric' })) : t('loopStarter.cadence.unbounded');
  return [cronLabel(schedule.cron) ?? schedule.cron, stop].filter(Boolean).join(' · ');
}

export function goalPrefill(candidate: Pick<LoopDiscoveryCandidate, 'title' | 'objective' | 'completion' | 'boundary' | 'suggestedPermission' | 'schedule' | 'cwd'>, cwd: string): GoalPrefill {
  return { text: candidate.objective, initialTitle: candidate.title, initialCompletion: candidate.completion,
    initialBoundary: candidate.boundary, initialPermission: candidate.suggestedPermission,
    initialCwd: candidate.cwd ?? cwd, suggestedSchedule: boundedSchedule(candidate.schedule) };
}
