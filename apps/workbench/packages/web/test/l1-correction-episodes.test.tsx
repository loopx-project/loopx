import assert from 'node:assert/strict';
import test from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { GoalItemActions } from '../src/components/GoalItemActions';
import { ManagedHandoffOwner } from '../src/components/ManagedExecutorHandoff';
import { OriginalCorrectionEpisodes } from '../src/components/OriginalCorrectionEpisodes';
import { TaskReturns } from '../src/components/TaskReturns';
import { t } from '../src/i18n';
import { setLoopxHostId } from '../src/loopx/host-url';
import type { OriginalConversation } from '../src/loopx/original-conversations';
import type { TodoDetail } from '../src/loopx/tasks';

Object.assign(globalThis, { React });

const fixtureToken = 'owner-token';
const reqId = '1111111122222222'.repeat(4);
const digest = 'a'.repeat(64);
const reviewBasis = {
  schema_version: 'loopx_chat_canonical_update_basis_v0',
  source_identity: 'src-1',
  source_authority: 'sqlite_v0',
  provider_revision: 'r1',
  registry_sha256: 'reg-1',
};

const todoDetail: TodoDetail = {
  id: 'todo_12345678',
  todoId: 'todo_12345678',
  goalId: 'demo-goal',
  role: 'agent',
  title: 'Verify L1 correction pipeline',
  text: 'Verify L1 correction pipeline',
  state: 'open',
  archiveState: 'active',
  priority: 'P1',
  owner: 'builder',
  dependsOn: [],
  blocks: [],
  reviewBasis,
} as unknown as TodoDetail;

const originalTarget: OriginalConversation = {
  sessionId: 'sess-original-1',
  goalId: 'demo-goal',
  agentId: 'lead',
  instance: 'inst-1',
  updatedAt: '2026-12-25T08:00:00Z',
  status: 'ready',
};

function makeControlView(revision: number, revisionDigest: string) {
  return {
    schema_version: 'collaboration_request_control_v0',
    request_id: reqId,
    goal_ref: { goal_id: 'demo-goal', goal_instance_id: 'inst-1' },
    receiver_agent_id: 'builder',
    revision,
    control_version: revision,
    revision_digest: revisionDigest,
    brief: {
      schema_version: 'collaboration_brief_v0',
      purpose: `Fix schema validation v${revision}`,
      context: 'Check exact output hash before adopting',
      constraints: ['Keep API backward compatible'],
      inputs: [],
      acceptance: ['Exact version check passes'],
      return_requirement: 'Return verified artifact digest',
    },
    reason: 'Revised in original conversation',
    read_at: '2026-12-25T08:01:00Z',
    read_readback: 'recorded',
    assessment: { decision: 'adopt', reason: 'Working on revision', assessed_at: '2026-12-25T08:02:00Z' },
    assessment_readback: 'recorded',
    control_state: 'open',
    cancellation: null,
    active_reservation: null,
    terminal_effects: [],
    execution_authority_granted: false,
  };
}

test('TaskReturns renders 4-stage L1 episode, enforces stale-version adoption block, and supports in-place follow-up', async ctx => {
  const discussed: string[] = [];
  let checkState: 'current' | 'stale' = 'current';
  ctx.mock.method(globalThis, 'fetch', async () => Response.json({
    ok: true,
    goal_id: 'demo-goal',
    todo_id: 'todo_12345678',
    offset: 0,
    matched: 1,
    observed_at: '2026-12-25T08:10:00Z',
    review_basis: reviewBasis,
    coverage: { scan_complete: true, legacy_audience_scan_complete: true, unreadable: 0 },
    rows: [{
      request_id: reqId,
      agent_id: 'builder',
      source_agent_id: 'lead',
      request_revision: 2,
      delivery: { status: 'delivered', at: '2026-12-25T08:00:00Z' },
      read: { status: 'supplied_to_receiver', at: '2026-12-25T08:01:00Z' },
      decision: { status: 'adopt', at: '2026-12-25T08:02:00Z' },
      evidence_count: 1,
      has_warnings: false,
      return_count: 1,
      return_replies: [{
        phase: 'conclusion',
        result_key: 'conclusion-00000001',
        request_revision: 2,
        status: 'delivered',
        created_at: '2026-12-25T08:05:00Z',
        requester_disposition: 'accepted',
        checked_output: {
          ref: 'out/report.json',
          criterion_id: 'exact-check',
          sha256: digest,
          checked_at: '2026-12-25T08:04:00Z',
          state: checkState,
        },
      }],
    }],
  }));

  const renderTree = (readOnly: boolean) => (
    <ManagedHandoffOwner.Provider value={true}>
      <GoalItemActions.Provider value={{ discuss: draft => discussed.push(draft) }}>
        <TaskReturns task={todoDetail} token={fixtureToken} readOnly={readOnly} onRefresh={() => {}} />
      </GoalItemActions.Provider>
    </ManagedHandoffOwner.Provider>
  );

  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(renderTree(false)); });
  ctx.after(() => act(() => ui.unmount()));

  // Open returns section
  await act(async () => {
    ui.root.findAllByType('button').find(btn => btn.children.includes(t('loopx.returns.title')))!.props.onClick();
  });
  const text = JSON.stringify(ui.toJSON());
  assert.ok(text.includes(t('loopx.correction.stage.verifiedCurrent')));
  assert.ok(text.includes(t('loopx.correction.stage.adopted')));
  assert.ok(!text.includes(t('loopx.correction.staleBlocksAdoption')));

  // Trigger in-place challenge intervention
  await act(async () => {
    ui.root.findAllByType('button').find(btn => btn.children.includes(t('loopx.correction.challengeAction')))!.props.onClick();
  });
  assert.equal(discussed.length, 1);
  assert.match(discussed[0]!, /\[L1 Challenge \/ Revision\]/);
  assert.match(discussed[0]!, /verification=verified_current/);

  // Stale check state must block adoption cleanly
  checkState = 'stale';
  await act(async () => {
    ui.root.findAllByType('button').find(btn => btn.children.includes(t('loopx.returns.reload')))!.props.onClick();
  });
  const staleText = JSON.stringify(ui.toJSON());
  assert.ok(staleText.includes(t('loopx.correction.stage.staleVersion')));
  assert.ok(staleText.includes(t('loopx.correction.stage.blockedStale')));
  assert.ok(staleText.includes(t('loopx.correction.staleBlocksAdoption')));
  assert.ok(staleText.includes(t('loopx.correction.reverifyAction')));

  // Read-only mode hides all intervention buttons
  await act(async () => ui.update(renderTree(true)));
  const readOnlyText = JSON.stringify(ui.toJSON());
  assert.ok(!readOnlyText.includes(t('loopx.correction.challengeAction')));
  assert.ok(!readOnlyText.includes(t('loopx.correction.reverifyAction')));
});

test('OriginalCorrectionEpisodes stays lazy when closed, performs dry-run + CAS revise, recovers stale conflict, and hides writes in readOnly', async ctx => {
  const calls: Array<{ method: string; path: string; body?: Record<string, unknown> }> = [];
  let staleConflictOnce = true;
  let currentRev = 1;
  ctx.mock.method(globalThis, 'fetch', async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET';
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : undefined;
    calls.push({ method, path: url, body });
    if (url.includes('/api/chat/request-inventory')) {
      return Response.json({
        ok: true,
        session_id: originalTarget.sessionId,
        pending_count: 1,
        matched: 1,
        next_offset: null,
        observed_at: '2026-12-25T08:10:00Z',
        coverage: { scan_complete: true, unreadable: 0 },
        rows: [{
          request_id: reqId,
          goal_id: 'demo-goal',
          agent_id: 'builder',
          unfinished: true,
          agenda: { step: 'await_peer_consumption', pending_return_count: 0 },
          control_state: 'open',
          brief: makeControlView(currentRev, digest).brief,
          source_question: 'Verify edge case',
          request_revision: currentRev,
          read_status: 'supplied',
          decision: 'adopt',
          decision_reason: 'Accepted',
          returns: [{ phase: 'conclusion', status: 'delivered', request_revision: currentRev }],
          linked_todos: [{ todo_id: 'todo_12345678', title: 'Fix edge case', status: 'open' }],
          evidence_refs: ['ev-1'],
          warnings: [],
          source_session_id: originalTarget.sessionId,
          source_turn_id: 'turn-1',
          last_event_at: '2026-12-25T08:09:00Z',
        }],
      });
    }
    if (url.includes('/api/chat/request-control') && method === 'GET') {
      return Response.json({ ok: true, view: makeControlView(currentRev, currentRev === 1 ? digest : 'b'.repeat(64)) });
    }
    if (url.includes('/api/chat/request-control') && method === 'POST') {
      if (body?.execute === false && staleConflictOnce) {
        staleConflictOnce = false;
        currentRev = 2;
        return Response.json({ ok: false, error_code: 'request_basis_changed', error: 'stale revision' }, { status: 400 });
      }
      if (body?.execute === false) {
        return Response.json({ ok: true, view: makeControlView(currentRev, 'b'.repeat(64)) });
      }
      currentRev += 1;
      return Response.json({ ok: true, view: makeControlView(currentRev, 'c'.repeat(64)) });
    }
    throw new Error(`Unexpected fetch: ${method} ${url}`);
  });

  const renderEpisodes = (readOnly: boolean, owner = true) => (
    <ManagedHandoffOwner.Provider value={owner}>
      <OriginalCorrectionEpisodes target={originalTarget} token={fixtureToken} readOnly={readOnly} />
    </ManagedHandoffOwner.Provider>
  );

  // Remote host and non-owner hide the surface completely
  setLoopxHostId('remote-host');
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(renderEpisodes(false, true)); });
  ctx.after(() => { setLoopxHostId(null); act(() => ui.unmount()); });
  assert.equal(ui.toJSON(), null);
  setLoopxHostId(null);
  await act(async () => ui.update(renderEpisodes(false, false)));
  assert.equal(ui.toJSON(), null);

  // Local owner: collapsed by default -> 0 network requests
  await act(async () => ui.update(renderEpisodes(false, true)));
  assert.equal(calls.length, 0);

  // Expand top-level disclosure -> loads inventory
  const outer = ui.root.findByProps({ 'data-testid': 'original-correction-episodes' });
  await act(async () => { outer.props.onToggle({ currentTarget: { open: true } }); });
  assert.equal(calls.length, 1);
  assert.ok(calls[0]!.path.includes('/api/loopx/api/chat/request-inventory'));

  // Expand episode detail -> loads request-control
  const inner = ui.root.findByProps({ className: 'l1-episode-details' });
  await act(async () => { inner.props.onToggle({ currentTarget: { open: true } }); });
  assert.ok(calls.some(c => c.method === 'GET' && c.path.includes('/api/chat/request-control')));

  // Click revise, submit -> hits stale 400 conflict -> automatically reloads v2
  await act(async () => {
    ui.root.findAllByType('button').find(btn => btn.children.includes(t('loopx.correction.reviseBrief')))!.props.onClick();
  });
  await act(async () => {
    ui.root.findByProps({ className: 'l1-revise-form' }).props.onSubmit({ preventDefault() {} });
  });
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.correction.staleReloaded')));

  // Re-open revise on fresh v2 -> executes dry-run (execute: false) then CAS apply (execute: true) -> saved v3
  await act(async () => {
    ui.root.findAllByType('button').find(btn => btn.children.includes(t('loopx.correction.reviseBrief')))!.props.onClick();
  });
  await act(async () => {
    ui.root.findByProps({ className: 'l1-revise-form' }).props.onSubmit({ preventDefault() {} });
  });
  const posts = calls.filter(c => c.method === 'POST' && c.path.includes('/api/chat/request-control'));
  assert.equal(posts.length, 3); // 1 stale dry-run + 1 fresh dry-run + 1 CAS apply
  assert.equal(posts[1]!.body?.execute, false);
  assert.equal(posts[2]!.body?.execute, true);
  assert.equal((posts[2]!.body?.parameters as Record<string, unknown>)?.expected_revision, 2);
  assert.ok(JSON.stringify(ui.toJSON()).includes(t('loopx.correction.revisedSaved', 3)));

  // Read-only hides Revise / Cancel buttons
  await act(async () => ui.update(renderEpisodes(true, true)));
  const roText = JSON.stringify(ui.toJSON());
  assert.ok(!roText.includes(t('loopx.correction.reviseBrief')));
  assert.ok(!roText.includes(t('loopx.correction.cancelRequest')));
});
