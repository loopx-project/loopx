import { getLoopxHostId, loopxApiPath } from './host-url';
/** Goal-owned report scheduling: Core remains the validator, transaction and delivery authority. */
export type Configuration = Record<string, unknown>;
export interface ScheduleFields { frequency: 'DAILY' | 'WEEKLY'; day: string; time: string; startDate: string }
export interface ReportScheduleRead {
  hostId: string | null; revision: string; configuration: Configuration | null; fields: ScheduleFields | null;
  reason: 'editable' | 'inherited' | 'absent' | 'unscheduled' | 'unsupported';
}
export interface ReportSchedulePlan { hostId: string | null; revision: string; configuration: Configuration }
export class ReportScheduleError extends Error {
  constructor(message: string, public readonly sourceWritten = false) { super(message); }
}
const object = (v: unknown): Configuration | null => v !== null && typeof v === 'object' && !Array.isArray(v) ? v as Configuration : null;
const validDate = (s: string) => /^\d{4}-\d{2}-\d{2}$/.test(s) && Number(s.slice(0, 4)) > 0
  && Number.isFinite(Date.parse(`${s}T00:00:00Z`)) && new Date(`${s}T00:00:00Z`).toISOString().slice(0, 10) === s;
export const reportWeekdays = ['MO', 'TU', 'WE', 'TH', 'FR', 'SA', 'SU'];
function canonicalDays(value: string): string | null {
  const selected = value.split(',');
  if (!selected.length || new Set(selected).size !== selected.length || selected.some(day => !reportWeekdays.includes(day))) return null;
  return reportWeekdays.filter(day => selected.includes(day)).join(',');
}
export function scheduleFields(config: Configuration): ScheduleFields | null {
  const s = object(config.schedule);
  if (Object.keys(config).some(k => !['enabled', 'profile_preset', 'route_ref', 'timezone', 'schedule', 'review_required'].includes(k))
    || config.profile_preset !== 'weekly-progress' || 'task' in config || typeof config.enabled !== 'boolean'
    || typeof config.route_ref !== 'string' || !config.route_ref || typeof config.timezone !== 'string' || !config.timezone || !s
    || s.schema_version !== 'periodic_report_schedule_v0' || s.timezone !== config.timezone
    || typeof s.schedule_id !== 'string' || typeof s.rrule !== 'string'
    || Object.keys(s).some(k => !['schema_version', 'schedule_id', 'timezone', 'rrule', 'start_date'].includes(k))) return null;
  const pairs = s.rrule.split(';').map(p => p.split('='));
  if (pairs.some(p => p.length !== 2 || !['FREQ', 'BYDAY', 'BYHOUR', 'BYMINUTE', 'INTERVAL'].includes(p[0]))
    || new Set(pairs.map(p => p[0])).size !== pairs.length) return null;
  const r = Object.fromEntries(pairs);
  if (!['DAILY', 'WEEKLY'].includes(r.FREQ) || (r.INTERVAL !== undefined && r.INTERVAL !== '1')
    || !/^\d{1,2}$/.test(r.BYHOUR ?? '') || Number(r.BYHOUR) > 23
    || !/^\d{1,2}$/.test(r.BYMINUTE ?? '0') || Number(r.BYMINUTE ?? 0) > 59
    || (r.FREQ === 'DAILY' ? r.BYDAY !== undefined : !canonicalDays(r.BYDAY ?? ''))
    || (s.start_date !== undefined && (typeof s.start_date !== 'string' || !validDate(s.start_date)))) return null;
  return { frequency: r.FREQ as ScheduleFields['frequency'], day: r.BYDAY ? canonicalDays(r.BYDAY)! : 'MO',
    time: `${r.BYHOUR.padStart(2, '0')}:${(r.BYMINUTE ?? '0').padStart(2, '0')}`, startDate: String(s.start_date ?? '') };
}
export function changeReportSchedule(config: Configuration, fields: ScheduleFields): Configuration {
  if (!scheduleFields(config) || !['DAILY', 'WEEKLY'].includes(fields.frequency) || (fields.frequency === 'WEEKLY' && !canonicalDays(fields.day))
    || !/^([01]\d|2[0-3]):[0-5]\d$/.test(fields.time)
    || (fields.startDate && !validDate(fields.startDate))) throw new Error('Invalid report schedule');
  const [hour, minute] = fields.time.split(':').map(Number);
  const schedule = { ...object(config.schedule)! };
  schedule.rrule = `FREQ=${fields.frequency}${fields.frequency === 'WEEKLY' ? `;BYDAY=${canonicalDays(fields.day)}` : ''};BYHOUR=${hour};BYMINUTE=${minute}`;
  if (fields.startDate) schedule.start_date = fields.startDate; else delete schedule.start_date;
  return { ...config, schedule };
}
async function request(token: string | undefined, hostId: string | null, path: string, body?: Configuration): Promise<Configuration> {
  if (getLoopxHostId() !== hostId) throw new ReportScheduleError('Selected machine changed. Reload before editing.');
  const res = await fetch(loopxApiPath(`/api/loopx/api/chat/goal-configuration${path}`, hostId), {
    method: body ? 'POST' : 'GET', headers: { ...(token ? { Authorization: `Bearer ${token}` } : {}), ...(body ? { 'Content-Type': 'application/json' } : {}) },
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  const data = object(await res.json()) ?? {};
  if (getLoopxHostId() !== hostId) throw new ReportScheduleError('Selected machine changed. Read the original target before retrying.', data.source_written === true);
  if (!res.ok || res.status === 207 || data.ok !== true) throw new ReportScheduleError(
    typeof data.error === 'string' ? data.error : `HTTP ${res.status}`, data.source_written === true || data.status === 'partial_write');
  return data;
}
export async function readReportSchedule(token: string | undefined, goalId: string, hostId: string | null = getLoopxHostId()): Promise<ReportScheduleRead> {
  const data = await request(token, hostId, `?goal_id=${encodeURIComponent(goalId)}`);
  if (data.goal_id !== goalId || typeof data.revision !== 'string') throw new Error('Invalid Goal configuration readback');
  const entries = object(data.capability_catalog)?.capabilities;
  const matches = Array.isArray(entries) ? entries.map(object).filter(e => e?.capability_id === 'periodic_report') : [];
  const e = matches.length === 1 ? matches[0]! : {};
  const config = object(e.current);
  const fields = config ? scheduleFields(config) : null;
  const writable = object(e.configuration_editor)?.writable_scopes;
  const reason = matches.length !== 1 ? 'unsupported' : !config ? (object(e.machine_current) ? 'inherited' : 'absent')
    : config.schedule == null ? 'unscheduled' : fields && Array.isArray(writable) && writable.includes('goal') ? 'editable' : 'unsupported';
  return { hostId, revision: data.revision, configuration: config, fields, reason };
}
export async function previewReportSchedule(token: string | undefined, goalId: string, read: ReportScheduleRead, configuration: Configuration): Promise<ReportSchedulePlan> {
  const data = await request(token, read.hostId, '/preview', { goal_id: goalId, capability_id: 'periodic_report', configuration });
  if (data.goal_id !== goalId || data.capability_id !== 'periodic_report' || data.base_revision !== read.revision
    || typeof data.plan_revision !== 'string' || data.status !== 'preview') throw new Error('The Goal configuration changed. Reload before editing.');
  return { hostId: read.hostId, revision: data.plan_revision, configuration };
}
export async function applyReportSchedule(token: string | undefined, goalId: string, plan: ReportSchedulePlan): Promise<void> {
  const data = await request(token, plan.hostId, '/apply', { goal_id: goalId, capability_id: 'periodic_report', configuration: plan.configuration, expected_plan_revision: plan.revision });
  if (data.goal_id !== goalId || data.capability_id !== 'periodic_report' || data.plan_revision !== plan.revision
    || data.readback_verified !== true || !['applied', 'unchanged'].includes(String(data.status))) throw new ReportScheduleError('Configuration response did not verify. Reload before editing.', data.source_written === true);
}
