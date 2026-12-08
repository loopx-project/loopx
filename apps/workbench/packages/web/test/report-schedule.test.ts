import { test } from 'node:test';
import assert from 'node:assert/strict';
import { applyReportSchedule, changeReportSchedule, previewReportSchedule, readReportSchedule, scheduleFields, ReportScheduleError } from '../src/loopx/report-schedule';
const config = { enabled: false, review_required: true, profile_preset: 'weekly-progress', route_ref: 'managed-session:fixture', timezone: 'UTC',
  schedule: { schema_version: 'periodic_report_schedule_v0', schedule_id: 'keep-id', timezone: 'UTC', rrule: 'FREQ=WEEKLY;BYDAY=FR;BYHOUR=9;BYMINUTE=30', start_date: '2099-01-01' } };
const inspection = (current: unknown = config) => ({ ok: true, goal_id: 'g', revision: 'original', capability_catalog: { capabilities: [{ capability_id: 'periodic_report', current, configuration_editor: { writable_scopes: ['goal'] } }] } });
test('editing the calendar preserves profile, destination, disabled state, review and calendar identity', () => {
  const before = structuredClone(config);
  const fields = scheduleFields(config)!;
  const next = changeReportSchedule(config, { ...fields, frequency: 'DAILY', time: '07:05', startDate: '' });
  assert.deepEqual(next, { ...config, schedule: { schema_version: 'periodic_report_schedule_v0', schedule_id: 'keep-id', timezone: 'UTC', rrule: 'FREQ=DAILY;BYHOUR=7;BYMINUTE=5' } });
  assert.deepEqual(config, before);
});
test('unsupported calendars and task calendars are not silently rewritten', () => {
  for (const rrule of ['FREQ=MONTHLY;BYHOUR=9', 'FREQ=WEEKLY;BYDAY=MO,TU;BYHOUR=9', 'FREQ=DAILY;BYHOUR=24', 'FREQ=DAILY;BYHOUR=9;COUNT=5', 'FREQ=DAILY;BYHOUR=9;BYHOUR=10', 'FREQ=DAILY;BYHOUR=9;INTERVAL=2']) {
    assert.equal(scheduleFields({ ...config, schedule: { ...config.schedule, rrule } }), null);
  }
  assert.equal(scheduleFields({ ...config, profile_preset: 'session-task', task: { source_todo_id: 'todo' } }), null);
  assert.equal(scheduleFields({ ...config, schedule: { ...config.schedule, timezone: 'Asia/Shanghai' } }), null);
  assert.throws(() => changeReportSchedule(config, { ...scheduleFields(config)!, time: '25:00' }));
  assert.throws(() => changeReportSchedule(config, { ...scheduleFields(config)!, startDate: '2026-02-30' }));
  assert.equal(scheduleFields({ ...config, unknown: true }), null);
  assert.equal(scheduleFields({ ...config, schedule: { ...config.schedule, start_date: '2026-02-30' } }), null);
});
test('reads distinguish inherited, absent, unset and unsupported without writes', async () => {
  const original = globalThis.fetch;
  try {
    for (const [value, reason] of [[undefined, 'absent'], [{ ...config, schedule: undefined }, 'unscheduled'], [{ ...config, profile_preset: 'session-task' }, 'unsupported'], [config, 'editable']] as const) {
      globalThis.fetch = async (_url, init) => { assert.equal(init?.method, 'GET'); return Response.json(inspection(value === undefined ? null : value)); };
      assert.equal((await readReportSchedule(undefined, 'g')).reason, reason);
    }
    const inherited = inspection(null); Object.assign(inherited.capability_catalog.capabilities[0], { machine_current: config });
    globalThis.fetch = async () => Response.json(inherited);
    assert.equal((await readReportSchedule(undefined, 'g')).reason, 'inherited');
  } finally { globalThis.fetch = original; }
});
test('preview rejects a configuration that changed after inspect and apply requires verified matching receipt', async () => {
  const original = globalThis.fetch;
  try {
    globalThis.fetch = async () => Response.json(inspection());
    const read = await readReportSchedule(undefined, 'g');
    globalThis.fetch = async () => Response.json({ ok: true, goal_id: 'g', capability_id: 'periodic_report', base_revision: 'new', status: 'preview', plan_revision: 'p' });
    await assert.rejects(previewReportSchedule(undefined, 'g', read, config), /changed/);
    const plan = { revision: 'p', configuration: config };
    for (const [status, body] of [[207, { ok: false, status: 'partial_write', source_written: true, error: 'sync incomplete' }], [409, { ok: false, error: 'stale plan' }], [200, { ok: true, goal_id: 'wrong', readback_verified: true }]] as const) {
      globalThis.fetch = async (_url, init) => { assert.equal(JSON.parse(String(init?.body)).expected_plan_revision, 'p'); return Response.json(body, { status }); };
      await assert.rejects(applyReportSchedule(undefined, 'g', plan), (error: unknown) => error instanceof ReportScheduleError && error.sourceWritten === (status === 207));
    }
  } finally { globalThis.fetch = original; }
});
