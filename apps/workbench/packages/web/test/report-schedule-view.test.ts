import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { ReportSchedule } from '../src/components/ReportSchedule';
(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>(r => setImmediate(r));
const payload = (hour: number) => ({ ok: true, goal_id: 'g', revision: 'r', capability_catalog: { capabilities: [{ capability_id: 'periodic_report', configuration_editor: { writable_scopes: ['goal'] }, current: {
  enabled: true, profile_preset: 'weekly-progress', route_ref: 'original', timezone: 'UTC', schedule: { schema_version: 'periodic_report_schedule_v0', schedule_id: 'id', timezone: 'UTC', rrule: `FREQ=DAILY;BYHOUR=${hour};BYMINUTE=0` },
} }] } });
test('cold editor stays passive; a closed request cannot replace the reopened readback', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let resolveFirst!: (r: Response) => void;
  const requests: string[] = [];
  globalThis.fetch = async (_url, init) => {
    requests.push(init?.method ?? 'GET');
    return requests.length === 1 ? new Promise<Response>(resolve => { resolveFirst = resolve; }) : Response.json(payload(11));
  };
  try {
    await act(async () => { renderer = create(React.createElement(ReportSchedule, { token: undefined, goalId: 'g', readOnly: false })); });
    assert.deepEqual(requests, []);
    const toggle = async (open: boolean) => { await act(async () => { renderer!.root.findByType('details').props.onToggle({ currentTarget: { open } }); await tick(); }); };
    await toggle(true); await toggle(false); await toggle(true);
    await act(async () => { resolveFirst(Response.json(payload(9))); await tick(); });
    assert.equal(renderer!.root.findAllByType('input').find(i => i.props.type === 'time')!.props.value, '11:00');
    assert.deepEqual(requests, ['GET', 'GET']);
    await act(async () => renderer!.unmount());
  } finally { globalThis.fetch = saved; }
});
