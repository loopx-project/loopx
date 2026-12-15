import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { Thread } from '../src/api';
import type { AuthKind } from '../src/link-auth';
import { reloadForUpdate, takeUpdateLocation } from '../src/appHistory';
import { originalLocation, threadLocation } from '../src/update-conversation';

const owner: AuthKind = { kind: 'permanent' };
const link: AuthKind = { kind: 'link', linkId: 'visit', expiresAt: '2099-01-01' };
const source = { goalId: 'book', goalInstanceId: 'edition', agentId: 'editor' };
const binding = { ...source, managedAgentId: null, goalAgentId: 'agy', source: 'agy', workspace: 'project',
  permission: 'workspace_auto' as const, nativeHistory: true };
const managed: Thread = { id: 'draft', title: 'Private title', createdAt: 'first', preview: 'Private message',
  cwd: 'project', cwdReal: 'project', archivedAt: null, updatedAt: 'yesterday', unread: false,
  sectionId: null, pinned: false, forkedFrom: null, model: null, effort: null, status: 'idle',
  resumeCommand: null, terminalActivity: false, waiting: false, queued: [], permissionMode: 'default',
  agentSessionId: 'native', agent: 'agy', loopx: { ...binding, handoff: { source,
    phase: 'completed', sessionId: 'received', model: 'example', effort: 'high' } } };
const row = { ...source, instance: source.goalInstanceId, sessionId: 'target', updatedAt: null };

test('only the same live conversation and reader match after an update', () => {
  const received = threadLocation(managed, null, owner)!;
  const original = threadLocation(managed, null, owner, true)!;
  assert.notEqual(original.key, received.key);
  assert.doesNotMatch(JSON.stringify(original), /Private|workspace_auto|example/);
  assert.deepEqual(threadLocation({ ...managed, updatedAt: 'later', title: 'Rename' }, null, owner), received);
  assert.equal(threadLocation(managed, null, null), undefined);
  assert.equal(threadLocation(managed, null, link, true), undefined);
  assert.equal(threadLocation({ ...managed, agentSessionId: null }, null, owner, true), undefined);
  const launched = { ...managed, loopx: { ...binding, managedAgentId: 'editor', managedLaunch: { sessionId: 'received' } } };
  assert.ok(threadLocation(launched, null, link));
  assert.equal(threadLocation(launched, null, owner, true), undefined);
  assert.notEqual(threadLocation(managed, null, link)?.key, received.key);
  assert.notEqual(threadLocation(managed, null, link)?.key, threadLocation(managed, null, { ...link, linkId: 'next' })?.key);
  assert.notEqual(threadLocation(managed, 'other', owner)?.key, received.key);
  assert.notEqual(threadLocation({ ...managed, agentSessionId: 'changed' }, null, owner, true)?.key, original.key);
  const handoff = managed.loopx!.handoff!;
  for (const change of [{ archivedAt: 'today' }, { id: 'other' }, { createdAt: 'later' },
    { loopx: { ...binding, handoff: { ...handoff, sessionId: 'replaced' } } },
    { loopx: { ...binding, goalInstanceId: 'reopened', handoff } },
    { loopx: { ...binding, handoff: { ...handoff, phase: 'reading' as const } } },
    { loopx: { ...binding, managedLaunch: { sessionId: 'received' }, managedAgentId: 'editor' } },
  ]) assert.notEqual(threadLocation({ ...managed, ...change }, null, owner)?.key, received.key);
  for (const change of [{ goalId: 'other' }, { instance: 'next' }, { agentId: 'peer' }, { sessionId: 'sibling' }]) {
    assert.notDeepEqual(originalLocation({ ...row, ...change }), originalLocation(row));
  }
});

test('the update hint belongs only to the immediate reload of this history entry', t => {
  const location = { hash: '', reload: t.mock.fn() };
  const history = { state: { rahApp: true } as Record<string, unknown>,
    replaceState(state: Record<string, unknown>, ...args: unknown[]) {
      assert.deepEqual(args, [''], 'must not rewrite the URL');
      history.state = state;
    } };
  let type = 'reload';
  for (const [key, value] of Object.entries({ location, history, performance: { getEntriesByType: () => [{ type }] } })) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { configurable: true, value });
    t.after(() => previous ? Object.defineProperty(globalThis, key, previous) : Reflect.deleteProperty(globalThis, key));
  }
  const target = threadLocation(managed, null, owner)!;
  reloadForUpdate(target);
  assert.equal(location.reload.mock.callCount(), 1);
  const entry = history.state;
  assert.deepEqual(takeUpdateLocation(), target);
  assert.deepEqual(history.state, { rahApp: true });
  assert.equal(takeUpdateLocation(), undefined);
  for (type of ['navigate', 'back_forward']) {
    history.state = entry;
    assert.equal(takeUpdateLocation(), undefined);
    assert.deepEqual(history.state, { rahApp: true });
  }
  type = 'reload';
  for (const at of [Date.now() - 70_000, Date.now() + 5_000, null]) {
    history.state = { loopxUpdate: { ...target, at } };
    assert.equal(takeUpdateLocation(), undefined);
  }
  location.hash = '#/settings';
  history.state = entry;
  assert.equal(takeUpdateLocation(), undefined);
  const original = originalLocation(row);
  for (const hash of ['', '#/goals/book/files', '#/goals/other/conversations', '#/goals/book/conversations']) {
    location.hash = hash;
    reloadForUpdate(original);
    assert.deepEqual(takeUpdateLocation(), hash === '#/goals/book/conversations' ? original : undefined);
  }
  t.mock.method(history, 'replaceState', () => { throw new Error('Unavailable'); });
  reloadForUpdate(original);
  assert.equal(location.reload.mock.callCount(), 6);
});
