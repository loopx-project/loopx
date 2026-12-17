import test from 'node:test';
import assert from 'node:assert/strict';
import { parseReviewPolicy, reviewPolicyChange, previewReviewPolicy, applyReviewPolicy } from '../src/loopx/review-policy';
import { setLoopxHostId } from '../src/loopx/host-url';
import { scopedWritePending, runScopedWrite, observeScopedWrite } from '../src/loopx/scoped-write';
const inspection = (current: unknown = null) => ({ ok: true, goal_id: 'g', revision: 'r', capability_catalog: { capabilities: [{
  capability_id: 'pull_request_review', current, configuration_editor: { writable_scopes: ['goal'] },
  effective_configuration: { configuration: { wait_for_ci: false, review_order: 'reverse' } },
}] } });
test('Core effective values are used; restoring inheritance never clears unrelated policy', () => {
  const extra = { agent_orders: { worker: 'reverse' }, owner_logins: ['synthetic-owner'], repositories: ['sample/project'], review_priority: 7 };
  const read = parseReviewPolicy(inspection(extra), 'g', null);
  assert.equal(read.override, false); assert.equal(read.waitForCi, false); assert.equal(read.order, 'reverse');
  const next = reviewPolicyChange(read, true, true, read.order);
  assert.deepEqual(next, { ...extra, wait_for_ci: true, review_order: 'reverse' });
  assert.throws(() => reviewPolicyChange(parseReviewPolicy(inspection(next), 'g', null), false, true, 'forward'), /preserved/);
  assert.deepEqual(read.current, extra);
  assert.equal(reviewPolicyChange(parseReviewPolicy(inspection({ wait_for_ci: false }), 'g', null), false, false, 'reverse'), null);
});
test('unknown, malformed and duplicate Core entries never become a default or editable form', () => {
  for (const mutate of [(d: any) => { d.goal_id = 'other'; }, (d: any) => { d.capability_catalog.capabilities.push(d.capability_catalog.capabilities[0]); },
    (d: any) => { d.capability_catalog.capabilities[0].effective_configuration.configuration.wait_for_ci = null; },
    (d: any) => { d.capability_catalog.capabilities[0].current = []; }]) {
    const d = inspection(); mutate(d); assert.throws(() => parseReviewPolicy(d, 'g', null));
  }
  const d = inspection(); d.capability_catalog.capabilities[0].configuration_editor.writable_scopes = [];
  assert.throws(() => reviewPolicyChange(parseReviewPolicy(d, 'g', null), true, false, 'forward'));
});
test('preview and apply retain exact Goal/host and revision; partial writes and unverified receipts stop', async () => {
  const original = globalThis.fetch; setLoopxHostId('node');
  try {
    const read = parseReviewPolicy(inspection(), 'g', 'node');
    globalThis.fetch = async (url, init) => {
      assert.match(String(url), /hosts\/node\/proxy\/loopx\/api\/chat\/goal-configuration\/preview/);
      assert.equal(JSON.parse(String(init?.body)).goal_id, 'g');
      return Response.json({ ok: true, goal_id: 'g', capability_id: 'pull_request_review', base_revision: 'r', status: 'preview', plan_revision: 'p' });
    };
    const plan = await previewReviewPolicy('synthetic', read, { wait_for_ci: true, review_order: 'reverse' });
    for (const [status, data] of [[409, { ok: false, error: 'changed' }], [207, { ok: false, status: 'partial_write', source_written: true }],
      [200, { ok: true, goal_id: 'other', capability_id: 'pull_request_review', readback_verified: true }]] as const) {
      globalThis.fetch = async () => Response.json(data, { status });
      await assert.rejects(applyReviewPolicy('synthetic', plan));
    }
    let calls = 0;
    globalThis.fetch = async (_url, init) => { calls++; assert.equal(init?.method, calls === 1 ? 'POST' : 'GET');
      if (calls === 1) { assert.equal(JSON.parse(String(init?.body)).expected_plan_revision, 'p'); return Response.json({ ok: true, goal_id: 'g', capability_id: 'pull_request_review', plan_revision: 'p', status: 'applied', applied_revision: 'r', readback_verified: true }); }
      return Response.json(inspection(plan.configuration));
    };
    await applyReviewPolicy('synthetic', plan); assert.equal(calls, 2);
    globalThis.fetch = async (_url, init) => Response.json(init?.method === 'POST'
      ? { ok: true, goal_id: 'g', capability_id: 'pull_request_review', plan_revision: 'p', status: 'applied', applied_revision: 'newer', readback_verified: true }
      : inspection(plan.configuration));
    await assert.rejects(applyReviewPolicy('synthetic', plan), /changed during readback/);
    setLoopxHostId(null); await assert.rejects(applyReviewPolicy('synthetic', plan), /machine changed/); assert.equal(calls, 2);
  } finally { globalThis.fetch = original; setLoopxHostId(null); }
});
test('a superseded host response is rejected, without a local retry', async () => {
  const original = globalThis.fetch; setLoopxHostId('node');
  try {
    globalThis.fetch = async () => { setLoopxHostId(null); return Response.json(inspection()); };
    const read = parseReviewPolicy(inspection(), 'g', 'node');
    await assert.rejects(previewReviewPolicy(undefined, read, null), /machine changed/);
  } finally { globalThis.fetch = original; setLoopxHostId(null); }
});
test('opaque operation occupancy survives observers, rejects duplicates and isolates scopes', async () => {
  let release!: () => void; const events: unknown[] = [];
  const unsubscribe = observeScopedWrite('one', value => events.push(value));
  const operation = runScopedWrite('one', Symbol(), () => new Promise<void>(resolve => { release = resolve; }));
  unsubscribe(); assert.ok(scopedWritePending('one')); assert.equal(scopedWritePending('other'), false);
  await assert.rejects(runScopedWrite('one', Symbol(), async () => {}));
  await runScopedWrite('other', Symbol(), async () => {});
  const dispose = observeScopedWrite('one', value => events.push(value)); release(); await operation; dispose();
  assert.equal(events.at(-1), null); assert.equal(scopedWritePending('one'), false);
});
