import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { ReportSchedule } from '../src/components/ReportSchedule';
import { scheduleFields } from '../src/loopx/report-schedule';

(globalThis as unknown as { React: typeof React }).React = React;
const configuration = (rrule: string) => ({ enabled: false, review_required: true,
  profile_preset: 'weekly-progress', route_ref: 'managed-session:fixture', timezone: 'UTC',
  schedule: { schema_version: 'periodic_report_schedule_v0', schedule_id: 'fixture', timezone: 'UTC', rrule } });

test('daily selection model starts without a weekday; existing weekly days remain', () => {
  assert.equal(scheduleFields(configuration('FREQ=DAILY;BYHOUR=9;BYMINUTE=30'))!.day, '');
  assert.equal(scheduleFields(configuration('FREQ=WEEKLY;BYDAY=MO,WE;BYHOUR=9;BYMINUTE=30'))!.day, 'MO,WE');
});

for (const source of ['daily', 'weekly'] as const) {
  test(`${source} editor keeps only explicit weekday selections without previewing`, async () => {
    const savedFetch = globalThis.fetch;
    const methods: string[] = [];
    let renderer: ReactTestRenderer | undefined;
    globalThis.fetch = async (_url, init) => {
      methods.push(init?.method ?? 'GET');
      return Response.json({ ok: true, goal_id: 'g', revision: 'fixture', capability_catalog: { capabilities: [{
        capability_id: 'periodic_report', configuration_editor: { writable_scopes: ['goal'] },
        current: configuration(`FREQ=${source === 'daily' ? 'DAILY' : 'WEEKLY;BYDAY=MO,WE'};BYHOUR=9;BYMINUTE=30`),
      }] } });
    };
    try {
      await act(async () => { renderer = create(React.createElement(ReportSchedule, { token: undefined, goalId: 'g', readOnly: false })); });
      await act(async () => { renderer!.root.findByType('details').props.onToggle({ currentTarget: { open: true } }); });
      const frequency = (index: number) => act(() => {
        renderer!.root.findAllByType('input').filter(input => input.props.type === 'radio')[index].props.onChange();
      });
      const days = () => renderer!.root.findAllByType('button').filter(button => typeof button.props['aria-pressed'] === 'boolean');
      const selected = () => days().flatMap((button, index) => button.props['aria-pressed'] ? [index] : []);
      if (source === 'daily') {
        frequency(1);
        assert.deepEqual(selected(), []);
        act(() => { days()[2].props.onClick(); });
        assert.deepEqual(selected(), [2], 'one Wednesday click must not add Monday');
        act(() => { days()[4].props.onClick(); });
        assert.deepEqual(selected(), [2, 4]);
      } else {
        assert.deepEqual(selected(), [0, 2], 'existing Monday and Wednesday remain selected');
      }
      const before = selected();
      frequency(0); frequency(1);
      assert.deepEqual(selected(), before, 'frequency toggling preserves the user draft');
      assert.deepEqual(methods, ['GET']);
    } finally {
      if (renderer) act(() => renderer!.unmount());
      globalThis.fetch = savedFetch;
    }
  });
}
