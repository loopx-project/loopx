import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { act, create } from 'react-test-renderer';
import { Api } from '../src/api';
import { OarSessionStatus } from '../src/components/OarSessionStatus';
import { parseOarObservation } from '../src/loopx/original-conversations';
import { t } from '../src/i18n';

test('status reads only the expanded session on the selected transport, including remote Workbench machines', async ctx => {
  Object.assign(globalThis, { React });
  const api = new Api('test-token', '', 'host/b');
  const reads: string[] = [];
  ctx.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    reads.push(url);
    assert.equal(new Headers(init.headers).get('authorization'), 'Bearer test-token');
    const response = url.includes('/hosts/')
      ? { thread_id: 'workbench-thread', observation: { kind: 'running', phase: 'tool', context_percent: 0, model: 'native-reported', effort: 'high', persistence_degraded: true, failed_record_count: 2 } }
      : { session_id: 'core-session', goal_id: 'goal', managed_agent_id: 'agent', goal_instance_id: null, observation: null };
    return Response.json({ ok: true, ...response });
  });
  const local = create(React.createElement(OarSessionStatus, { source: 'thread', id: 'workbench-thread', api }));
  const core = create(React.createElement(OarSessionStatus, { source: 'core', target: { sessionId: 'core-session', goalId: 'goal', agentId: 'agent', instance: null, updatedAt: null }, token: 'test-token' }));
  ctx.after(() => { local.unmount(); core.unmount(); });
  assert.deepEqual(reads, []);
  await act(async () => { local.root.findByType('details').props.onToggle({ currentTarget: { open: true } }); });
  assert.deepEqual(reads, ['/api/hosts/host%2Fb/proxy/threads/workbench-thread/oar-status']);
  assert.equal(local.root.findByProps({ role: 'status' }).children.join(''), t('oarStatus.tool') + ' · ' + t('oarStatus.context', 0));
  const fields = local.root.findAllByType('p').map(row => row.children.join(''));
  assert.ok(fields.includes(t('oarStatus.reportedModel', 'native-reported')));
  assert.ok(fields.includes(t('oarStatus.reportedEffort', 'high')));
  assert.ok(fields.includes(t('oarStatus.failedRecords', 2)));
  await act(async () => { core.root.findByType('details').props.onToggle({ currentTarget: { open: true } }); });
  assert.equal(reads[1], '/api/loopx/api/chat/sessions/core-session/oar-status');
  assert.equal(core.root.findByProps({ role: 'status' }).children.join(''), t('oarStatus.unbound'));
});

test('siblings, cross-scope IDs and unverified status values cannot appear as a live reading', () => {
  const observation = { kind: 'idle', last_outcome: 'completed' };
  assert.throws(() => parseOarObservation({ ok: true, session_id: 'other', observation }, 'core', 'a'));
  assert.throws(() => parseOarObservation({ ok: true, thread_id: 'a', observation }, 'core', 'a'));
  assert.throws(() => parseOarObservation({ ok: true, session_id: 'a', observation: { ...observation, context_percent: 101 } }, 'core', 'a'));
  assert.deepEqual(parseOarObservation({ ok: true, session_id: 'a', observation: { ...observation, native: 'private', model: 'x'.repeat(161), effort: 'high\nprivate' } }, 'core', 'a'), { kind: 'idle', lastOutcome: 'completed' });
});
