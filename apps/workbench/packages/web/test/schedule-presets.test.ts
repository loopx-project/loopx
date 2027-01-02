import { test } from 'node:test';
import assert from 'node:assert/strict';
import { cronFromPreset, presetFromCron } from '../src/components/SchedulesPage';

test('schedules: every preset opens again as the preset it was saved from', () => {
  const opts = { time: '08:15', weekday: 3, day: '20', interval: '10' };
  for (const preset of ['minutes', 'hourly', 'daily', 'weekdays', 'weekly', 'monthly'] as const) {
    const cron = cronFromPreset(preset, opts);
    assert.ok(cron, preset);
    const shape = presetFromCron(cron);
    assert.equal(shape.preset, preset, cron);
    assert.equal(cronFromPreset(shape.preset, shape), cron);
  }
});

test('schedules: a shape no preset writes still opens as custom', () => {
  for (const cron of ['5,35 * * * *', '0 9 1,15 * *', '0 9 1 * 1', '0 9 1 3 *', '0 * * * 1-5', '0 9 32 * *']) {
    assert.equal(presetFromCron(cron).preset, 'custom', cron);
  }
});
