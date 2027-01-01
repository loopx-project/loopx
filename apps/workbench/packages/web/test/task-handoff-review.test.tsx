import assert from 'node:assert/strict';
import test from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { GoalTodoInspector } from '../src/components/GoalTodoInspector';
import { ManagedHandoffOwner } from '../src/components/ManagedExecutorHandoff';
import { HandoffChoice } from '../src/components/HandoffPicker';
import { formatDateTime, t } from '../src/i18n';
import { setLoopxHostId } from '../src/loopx/host-url';

Object.assign(globalThis, { React, document: { addEventListener() {}, removeEventListener() {} } });
const fixtureToken = 'test';
const basis = { schema_version: 'loopx_chat_canonical_update_basis_v0', source_identity: 'one+two',
  source_authority: 'sqlite_v0', provider_revision: 'r1', registry_sha256: 'registered' };
const task = { ok: true, goal_id: 'book', todo_id: 'chapter', role: 'agent', claimed_by: 'writer',
  text: 'Verify citations', note: 'Prior work', review_basis: { ...basis, extra: 'Do not forward' } };
const identity = { goal_id: 'book', goal_instance_id: 'first', managed_agent_id: 'writer' };
const original = { ...identity, agent_id: 'codex', session_id: 'source+one', channel_id: 'agent.writer',
  session_mode: 'managed_runtime', updated_at: '2026-01-02T01:02:03Z', status: 'ready' };
const directory = { ...identity, ok: true, schema_version: 'loopx_chat_session_list_v1',
  sessions: [original, { ...original, session_id: 'busy', active_turn_id: 'working' }] };
const source = { goal_id: 'book', agent_id: 'writer', provider_revision: 'r1' };
const preview = { ...source, todo_id: 'chapter', claimed_by: 'writer', note_state: 'current',
  failed_attempt_count: 1, can_adopt: false, execution_authority: { allowed: false },
  next_action: 'inspect_with_proof', source_session_matches: true };
const reply = { ok: true, ...source, goal_instance_id: 'first', target_agent_id: 'editor', preview };
function view({ owner = true, registered = true, agents = ['writer', 'editor', 'reviewer'],
  todoId = 'chapter', onMutated = assert.fail as () => void, readOnly = false, refreshKey = 0 } = {}) {
  return <ManagedHandoffOwner.Provider value={owner}>
    <GoalTodoInspector token={fixtureToken} goalId="book" todoId={todoId} availableAgents={agents}
      role="agent" readOnly={readOnly} refreshKey={refreshKey} hasExplicitRegisteredAgents={registered}
      knownTaskIds={['chapter', 'appendix']} onClose={assert.fail} onMutated={onMutated} />
  </ManagedHandoffOwner.Provider>;
}
function controls(ui: ReactTestRenderer) {
  const has = (text: string) => JSON.stringify(ui.toJSON()).includes(text);
  const click = (label: string) => act(async () => {
    ui.root.findAllByType('button').find(node => node.children.includes(label))!.props.onClick();
  });
  const choose = (id: string, index = 0) => act(async () => {
    ui.root.findAllByType(HandoffChoice)[index].props.onChange(id);
  });
  return { has, choose, click, open: () => click(t('loopx.handoff.reviewTask')) };
}

test('only explicit, local owner review selects one task and recipient, then drops late answers', async ctx => {
  const paths: URL[] = [];
  const authorizations: (string | null)[] = [];
  const pending: { respond: (value: Response) => void; signal: AbortSignal }[] = [];
  ctx.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    const url = new URL(path, 'https://example.invalid');
    assert.equal(init.method ?? 'GET', 'GET');
    if (url.pathname.endsWith('/detail')) return Response.json({ ...task, todo_id: url.searchParams.get('todo_id') });
    authorizations.push(new Headers(init.headers).get('Authorization'));
    paths.push(url);
    if (url.pathname.endsWith('/sessions')) return Response.json(directory);
    return new Promise<Response>(respond => pending.push({ respond, signal: init.signal! }));
  });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(view({ owner: false })); });
  ctx.after(() => { setLoopxHostId(null); act(() => ui.unmount()); });
  const { has, choose, click, open } = controls(ui);
  for (const variant of [{ owner: false }, { readOnly: true }, { registered: false }, { agents: ['writer'] },
    { agents: ['editor', 'reviewer'] }]) {
    await act(async () => ui.update(view(variant)));
    assert.equal(has(t('loopx.handoff.reviewTask')), false);
  }
  setLoopxHostId('remote');
  await act(async () => ui.update(view()));
  assert.equal(has(t('loopx.handoff.reviewTask')), false);
  setLoopxHostId(null);
  await act(async () => ui.update(view()));
  assert.equal(paths.length, 0);
  await open();
  assert.equal(paths.length, 1);
  assert.equal(paths[0].search, '?goal_id=book&managed_agent_id=writer');
  assert.deepEqual(ui.root.findByType(HandoffChoice).props.items.map((row: { id: string }) => row.id), ['editor', 'reviewer']);
  await choose('editor');
  assert.equal(paths[1].pathname, '/api/loopx/api/chat/todo/handoff');
  assert.deepEqual(Object.fromEntries(paths[1].searchParams), { ...basis,
    goal_id: 'book', goal_instance_id: 'first', agent_id: 'writer', session_id: 'source+one',
    if_session_updated_at: original.updated_at, todo_id: 'chapter', target_agent_id: 'editor' });
  await choose('reviewer');
  assert.ok(pending[0].signal.aborted);
  await act(async () => pending[0].respond(Response.json(reply)));
  assert.ok(!has(t('loopx.handoff.attempts', 1)));
  await act(async () => pending[1].respond(Response.json(reply)));
  assert.ok(has(t('loopx.handoff.tasksUnavailable')));
  await choose('editor');
  await act(async () => pending[2].respond(Response.json(reply)));
  assert.ok(has(t('loopx.handoff.proofNeeded')) && has(t('loopx.handoff.attempts', 1)));
  await choose('reviewer');
  await click(t('common.cancel'));
  assert.ok(pending[3].signal.aborted);
  await open();
  assert.equal(ui.root.findByType(HandoffChoice).props.value, '');
  await choose('editor');
  await act(async () => ui.update(view({ todoId: 'appendix' })));
  assert.ok(pending[4].signal.aborted);
  await act(async () => pending[4].respond(Response.json(reply)));
  assert.ok(!has(t('loopx.handoff.proofNeeded')) && has('Prior work'));
  assert.equal(pending.length, 5);
  assert.deepEqual(authorizations, paths.map(() => `Bearer ${fixtureToken}`));
});

test('multiple originals need a choice, changing it clears the recipient and stale reads require new detail', async ctx => {
  const reads: URLSearchParams[] = [];
  let revision = 1;
  ctx.mock.method(globalThis, 'fetch', async (path: string) => {
    const url = new URL(path, 'https://example.invalid');
    if (url.pathname.endsWith('/detail')) return Response.json({ ...task,
      review_basis: { ...basis, provider_revision: 'r' + revision } });
    if (url.pathname.endsWith('/sessions')) return Response.json({ ...directory,
      sessions: [original, { ...original, session_id: 'another' }] });
    reads.push(url.searchParams);
    return reads.length === 1 ? Response.json({ error: 'internal' }, { status: 409 }) : Response.json(reply);
  });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(view()); });
  ctx.after(() => act(() => ui.unmount()));
  const { has, choose, open, click } = controls(ui);
  await open();
  assert.equal(ui.root.findByType(HandoffChoice).props.value, '');
  await choose('another');
  assert.equal(reads.length, 0);
  await choose('editor', 1);
  assert.equal(reads[0].get('session_id'), 'another');
  assert.ok(has(t('loopx.handoff.tasksUnavailable')) && !has('internal'));
  await choose(original.session_id);
  assert.equal(ui.root.findAllByType(HandoffChoice)[1].props.value, '');
  assert.ok(!has(t('loopx.handoff.tasksUnavailable')));
  await choose('editor', 1);
  assert.ok(has(t('loopx.handoff.attempts', 1)));
  await choose('reviewer', 1);
  revision++;
  await click(t('loopx.handoff.refreshTask'));
  assert.equal(ui.root.findAllByType(HandoffChoice).length, 0);
  await open();
  await choose(original.session_id);
  await choose('editor', 1);
  assert.equal(reads.at(-1)?.get('provider_revision'), 'r2');
  assert.ok(!has(t('loopx.handoff.attempts', 1)) && has(t('loopx.handoff.tasksUnavailable')));
});

test('inconsistent snapshots and execution grants never appear as a reviewed handoff', async ctx => {
  let patch: Record<string, unknown> = {};
  ctx.mock.method(globalThis, 'fetch', async (path: string) => {
    const url = new URL(path, 'https://example.invalid');
    if (url.pathname.endsWith('/detail')) return Response.json(task);
    if (url.pathname.endsWith('/sessions')) return Response.json(directory);
    return Response.json({ ...reply, preview: { ...preview, ...patch } });
  });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(view()); });
  ctx.after(() => act(() => ui.unmount()));
  const { has, open, choose, click } = controls(ui);
  for (patch of [{ todo_id: 'appendix' }, { claimed_by: 'editor' }, { provider_revision: 'r0' },
    { execution_authority: { allowed: true } }, { can_adopt: true }, { next_action: 'review_adoption' },
    { next_action: 'review_transfer', source_session_matches: false },
    { next_action: 'restore_inputs' },
    { next_action: 'restore_inputs', recorded_outputs: { ready: true, count: 1 } },
    { next_action: 'restore_inputs', source_session_matches: false, recorded_outputs: { ready: false, count: 1 } },
    { next_action: 'review_transfer', note_state: 'stale', source_session_matches: null },
    { note_state: 'stale', source_session_matches: null, failed_attempt_count: 0 }]) {
    await open();
    await choose('editor');
    assert.ok(has(t('loopx.handoff.tasksUnavailable')) && !has(t('loopx.handoff.proofNeeded')));
    await click(t('common.cancel'));
  }
  patch = { next_action: 'restore_inputs', recorded_outputs: { ready: false, count: 1 } };
  await open();
  await choose('editor');
  assert.ok(has(t('loopx.handoff.restoreFiles')) && !has(t('loopx.handoff.tasksUnavailable')));
  await click(t('common.cancel'));
  patch = { source_session_matches: false };
  await open();
  await choose('editor');
  assert.ok(has(t('loopx.handoff.differentSession')));
});

for (const action of ['resolve_execution', 'review_transfer']) test(`a reviewed idle transfer binds the verified receiver and retries the same request (${action})`, async ctx => {
  const id = 'a'.repeat(64);
  let owner = 'writer', changes = 0;
  const posts: string[] = [];
  let release!: (value: Response) => void;
  let reviewed = '';
  ctx.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    if (path.includes('/detail?')) return Response.json({ ...task, claimed_by: owner,
      note: JSON.stringify({ kind: 'loopx-explicit-continuation', work_summary: 'Check the print edition' }) });
    if (path.includes('/sessions?')) return Response.json(directory);
    if (init.method === 'POST') {
      assert.equal(path, reviewed);
      assert.deepEqual(JSON.parse(String(init.body)), { confirm_transfer: true, review_id: id });
      posts.push(path);
      if (posts.length === 1) return new Promise<Response>(resolve => { release = resolve; });
      owner = 'editor';
      return Response.json({ ok: true, goal_id: 'book', todo_id: 'chapter', claimed_by: owner, review_id: id });
    }
    reviewed = path;
    return Response.json({ ...reply, review_id: id, preview: { ...preview, next_action: action,
      recorded_outputs: { ready: true, count: 1 } } });
  });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(view({ onMutated: () => { changes++; } })); });
  ctx.after(() => act(() => ui.unmount()));
  const { has, choose, click, open } = controls(ui);
  await open();
  await choose('editor');
  assert.ok(has(t('loopx.handoff.checkedFiles', 1)));
  assert.ok(ui.root.findAllByType('summary').some(item => item.children.includes('Check the print edition')));
  await click(t('common.cancel'));
  assert.equal(posts.length, 0);
  await open();
  await choose('editor');
  await click(t('loopx.handoff.transferTask', 'editor'));
  assert.equal(ui.root.findByType(HandoffChoice).props.locked, true);
  await act(async () => release(Response.json({ ok: true, goal_id: 'book', todo_id: 'other', claimed_by: owner, review_id: id })));
  assert.equal(changes, 0);
  assert.ok(has(t('loopx.handoff.verifyOwner')));
  await click(t('loopx.handoff.retryTransfer', 'editor'));
  assert.equal(posts.length, 2);
  assert.equal(changes, 1);
  assert.ok(has(t('loopx.handoff.sentTask', 'editor')));
  assert.ok(!has(t('loopx.handoff.retryTransfer', 'editor')));
});

test('prepare one idle note without a receiver, then reload before a separate transfer', async ctx => {
  const review_id = 'b'.repeat(64), draft_id = 'a'.repeat(64);
  const posts: unknown[] = [];
  let revision = 'r1', changes = 0, note: string | null = task.note;
  let wrongSummary = true;
  ctx.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    if (path.includes('/detail?')) return Response.json({ ...task, note,
      review_basis: { ...basis, provider_revision: revision } });
    if (path.includes('/sessions?')) return Response.json(directory);
    if (init.method !== 'POST') return Response.json({ ...reply, provider_revision: revision, preview: {
      ...preview, provider_revision: revision, failed_attempt_count: null, note_state: 'missing', source_session_matches: null,
    } });
    const body = JSON.parse(String(init.body));
    posts.push({ query: Object.fromEntries(new URL(path, 'https://example.invalid').searchParams), body });
    if (body.preview_draft) return Response.json({
      ok: true, ...source, goal_instance_id: 'first', todo_id: 'chapter', draft_id, review_id, failed_attempt_count: null,
      work_summary: wrongSummary ? 'Replacement' : task.note, recorded_outputs: { ready: true, count: 0 },
    });
    revision = 'r2';
    note = null;
    if (posts.length === 4) throw new Error('Lost response');
    return Response.json({ ok: true, goal_id: 'book', todo_id: 'chapter', prepared: true, claimed_by: 'writer', review_id });
  });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(view({ onMutated: () => { changes++; } })); });
  ctx.after(() => act(() => ui.unmount()));
  const { has, choose, click, open } = controls(ui);
  const review = () => click(t('loopx.handoff.previewNote'));
  await open();
  await choose('editor');
  assert.ok(has(t('loopx.handoff.keepOriginal')) && !has(t('loopx.handoff.saveNote')));
  assert.equal(posts.length, 0);
  await review();
  assert.ok(has(t('loopx.handoff.checkDraft')) && !has(t('loopx.handoff.saveNote')));
  wrongSummary = false;
  await review();
  assert.ok(has(t('loopx.handoff.unrecorded')));
  await click(t('common.cancel'));
  assert.equal(changes, 0);
  await open();
  await choose('editor');
  await review();
  const query = { ...basis, goal_id: 'book', agent_id: 'writer', session_id: original.session_id,
    if_session_updated_at: original.updated_at, goal_instance_id: 'first', todo_id: 'chapter' };
  assert.deepEqual(posts, Array(3).fill({ query, body: { preview_draft: true, context: {} } }));
  await click(t('loopx.handoff.saveNote'));
  assert.ok(has(t('loopx.handoff.saveUnknown')) && changes === 0);
  await click(t('common.retry'));
  assert.deepEqual(posts.slice(3), Array(2).fill({ query, body: { confirm_prepare: true, context: {}, draft_id, review_id } }));
  assert.equal(changes, 1);
  assert.ok(has(t('loopx.handoff.noteSaved', 'writer')) && !has(t('loopx.handoff.sentTask', 'editor')));
  await open();
  assert.equal(ui.root.findByType(HandoffChoice).props.value, '');
  await choose('editor');
  assert.ok(has(t('loopx.handoff.workSummary')));
  assert.ok(ui.root.findAllByType('button').find(item => item.children.includes(t('loopx.handoff.previewNote')))?.props.disabled);
});

const completed = { ...task, status: 'done', claimed_by: 'editor', evidence: 'Reviewed pages' };
const first = { phase: 'conclusion', status: 'delivered', requester_disposition: 'accepted', request_revision: 1 };
const second = { ...first, result_key: 'conclusion-00000001', requester_disposition: 'rejected', request_revision: 2 };
const linked = { request_id: 'request1', source_agent_id: 'writer', agent_id: 'editor', request_revision: 2,
  decision: { status: 'adopt' }, delivery: { status: 'delivered' }, evidence_count: 2, has_warnings: false,
  return_count: 2, return_replies: [first, second] };
const history = { ok: true, goal_id: 'book', todo_id: 'chapter', review_basis: basis, offset: 0,
  coverage: { scan_complete: true, legacy_audience_scan_complete: true, unreadable: 0 }, matched: 1, rows: [linked] };

test('request history is private, lazy and scoped to the exact result, even after task completion', async ctx => {
  const calls: URL[] = [];
  let input: unknown = completed;
  ctx.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    const url = new URL(path, 'https://example.invalid');
    if (url.pathname.endsWith('/detail')) return Response.json(input);
    calls.push(url);
    assert.equal(init.method ?? 'GET', 'GET');
    assert.equal(init.cache, 'no-store');
    return Response.json(history);
  });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(view({ owner: false })); });
  const { has, click } = controls(ui);
  const toggle = t('loopx.returns.title');
  assert.ok(has(completed.evidence) && !has(toggle));
  setLoopxHostId('peer');
  try {
    await act(async () => ui.update(view()));
    assert.ok(!has(toggle));
  } finally { setLoopxHostId(null); }
  for (const [index, invalid] of [{ role: 'user' }, { review_basis: {} }, { goal_id: 'another' }, { todo_id: 'appendix' }].entries()) {
    input = { ...completed, ...invalid };
    await act(async () => ui.update(view({ refreshKey: index + 1 })));
    assert.ok(!has(toggle));
  }
  input = completed;
  await act(async () => ui.update(view({ refreshKey: 20 })));
  assert.equal(calls.length, 0);
  assert.ok(has(toggle));
  await click(toggle);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].pathname, '/api/loopx/api/chat/todo/returns');
  assert.deepEqual(Object.fromEntries(calls[0].searchParams), { ...basis, goal_id: 'book', todo_id: 'chapter', offset: '0' });
  const replies = ui.root.findAllByProps({ className: 'task-return' }).map(node =>
    node.findAllByType('span').flatMap(span => span.children.map(c => typeof c === 'string' ? c : c.children.join(''))).join(' '));
  assert.equal(replies.length, 2);
  assert.ok(replies[0].includes(t('loopx.returns.accepted')) && replies[0].includes(t('loopx.returns.revision', 1)));
  assert.ok(replies[1].includes(t('loopx.returns.rejected')) && replies[1].includes(t('loopx.returns.revision', 2)));
  assert.ok(has(t('loopx.returns.adopt')) && has(t('loopx.returns.references', 2)));
  await act(async () => ui.update(view({ owner: false, refreshKey: 20 })));
  assert.ok(!has(toggle) && !has(linked.request_id));
  act(() => ui.unmount());
});

test('each result keeps its own cited check and disposition across refresh, failure and retry', async ctx => {
  const check = { state: 'current', ref: 'draft/chapter.txt', checked_at: '2026-01-02T02:03:04Z',
    criterion_id: 'citations', sha256: 'a'.repeat(64) };
  const changed = { ...check, state: 'stale', ref: 'proof/page.txt', sha256: 'b'.repeat(64) };
  const page = (...replies: object[]) => Response.json({ ...history,
    rows: [{ ...linked, return_count: replies.length, return_replies: replies }] });
  const reads = [
    page({ ...first, checked_output: changed }, { ...second, checked_output: check }),
    Response.json({}, { status: 503 }),
    page(first, { ...second, checked_output: { ...check, state: 'unavailable' } }),
    page({ ...first, phase: 'decision', checked_output: check }, second),
    ...[{ state: 'new' }, { ref: '../private' }, { checked_at: '' }, { criterion_id: null }, { sha256: 'x' }]
      .map(fields => page({ ...second, checked_output: { ...check, ...fields } })),
  ];
  ctx.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    assert.equal(init.method ?? 'GET', 'GET');
    return path.includes('/detail?') ? Response.json(completed) : reads.shift()!;
  });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(view()); });
  const { click, has } = controls(ui);
  const reload = t('loopx.returns.reload');
  const matches = t('loopx.returns.matches');
  const unavailable = t('loopx.returns.unavailable');
  await click(t('loopx.returns.title'));
  const [old, latest] = ui.root.findAllByProps({ className: 'task-return' });
  assert.ok(old.findByType('button').children.includes(t('loopx.returns.changedOutput')));
  assert.ok(latest.findByType('button').children.includes(matches) && latest.findByType('strong'));
  assert.ok(has('chapter.txt') && !has(check.sha256));
  await click(matches);
  assert.equal(latest.findByType('button').props['aria-expanded'], true);
  assert.ok([check.ref, check.sha256, check.criterion_id, formatDateTime(check.checked_at)].every(has));
  assert.ok(!has(changed.sha256));
  await click(reload);
  assert.ok(has(t('loopx.returns.error')) && !has('chapter.txt') && !has(check.sha256));
  await click(t('common.retry'));
  assert.ok(has(unavailable) && !has(matches) && !has(check.sha256));
  await click(unavailable);
  assert.ok(has(check.sha256) && has(t('loopx.returns.rejected')));
  await click(reload);
  assert.ok(!has(matches) && !has(unavailable) && !has('chapter.txt'));
  while (reads.length) {
    await click(reload);
    assert.ok(has(unavailable) && has(t('loopx.returns.rejected')));
    assert.ok(!has(matches) && !has('private') && !has('chapter.txt'));
    assert.equal(ui.root.findByProps({ className: 'task-return' }).findAllByType('button').length, 0);
  }
  act(() => ui.unmount());
});

test('failed, partial, stale and empty request reads have different recovery paths', async ctx => {
  let details = 0;
  const pages = [{ goal_id: 'other' }, { review_basis: { ...basis, provider_revision: 'r2' } },
    { offset: 8 }, { todo_id: 'other' }, { rows: [] }, { matched: 2, rows: [linked, linked] },
    { rows: [{ ...linked, return_replies: [first, first] }] }];
  const empty = { ...history, rows: [], matched: 0 };
  const reads = [...pages.map(p => Response.json({ ...history, ...p })),
    Response.json({ error: 'raw diagnostic' }, { status: 502 }),
    Response.json({ ...empty, coverage: { ...history.coverage, unreadable: 1 } }),
    Response.json(empty), Response.json({}, { status: 409 })];
  ctx.mock.method(globalThis, 'fetch', async (path: string) => {
    if (path.includes('/detail?')) { details++; return Response.json(completed); }
    return reads.shift()!;
  });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(view()); });
  const { click, has } = controls(ui);
  await click(t('loopx.returns.title'));
  for (let i = 0; i <= pages.length; i++) {
    assert.ok(has(t('loopx.returns.error')) && !has(t('loopx.returns.empty')) && !has('raw diagnostic'));
    await click(t('common.retry'));
  }
  assert.ok(has(t('loopx.returns.partial')) && !has(t('loopx.returns.empty')));
  await click(t('loopx.returns.reload'));
  assert.ok(!has(t('loopx.returns.partial')) && has(t('loopx.returns.empty')));
  await click(t('loopx.returns.reload'));
  assert.ok(has(t('loopx.returns.stale')));
  await click(t('loopx.handoff.refreshTask'));
  assert.equal(details, 2);
  assert.ok(!has(t('loopx.returns.stale')));
  act(() => ui.unmount());
});

test('replace pages, mark bounded results and drop a late answer after switching tasks', async ctx => {
  const offsets: string[] = [];
  const many = Array.from({ length: 8 }, (_, i) => ({ ...linked, request_id: 'batch' + i }));
  const tail = Array.from({ length: 16 }, (_, i) => ({ ...first, result_key: 'conclusion-' + String(i + 4).padStart(8, '0'),
    status: 'explicit_unverified' }));
  let finish!: (res: Response) => void;
  let signal!: AbortSignal;
  ctx.mock.method(globalThis, 'fetch', async (path: string, init: RequestInit) => {
    const query = new URL(path, 'https://example.invalid').searchParams;
    if (path.includes('/detail?')) return Response.json({ ...completed, todo_id: query.get('todo_id') });
    offsets.push(query.get('offset')!);
    if (offsets.length === 1) return Response.json({ ...history, rows: many, matched: 9 });
    if (offsets.length === 2) return Response.json({ ...history, offset: 8, matched: 9,
      rows: [{ ...linked, return_count: 20, return_replies: tail, has_warnings: true }] });
    signal = init.signal!;
    return new Promise<Response>(resolve => { finish = resolve; });
  });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(view()); });
  const { click, has } = controls(ui);
  await click(t('loopx.returns.title'));
  assert.ok(has('batch7'));
  await click(t('loopx.turnCosts.next'));
  assert.ok(!has('batch7') && has(t('loopx.returns.warning')) && has(t('loopx.returns.limited', 16, 20)));
  assert.ok(has(t('loopx.returns.unknown')) && !has(t('loopx.returns.accepted')));
  await click(t('loopx.turnCosts.previous'));
  assert.deepEqual(offsets, ['0', '8', '0']);
  await act(async () => ui.update(view({ todoId: 'appendix' })));
  assert.ok(signal.aborted);
  await act(async () => finish(Response.json(history)));
  assert.ok(!has(linked.request_id) && !has(t('loopx.returns.accepted')));
  act(() => ui.unmount());
});

test('task diagnostics show who changed a validation rule without treating it as acceptance', async ctx => {
  const at = '2026-01-02T01:02:03Z';
  const reads: string[] = [];
  ctx.mock.method(globalThis, 'fetch', async (path: string) => {
    reads.push(new URL(path, 'https://example.invalid').pathname);
    return Response.json({
      ...task, status: 'open', completion_validation_required: true,
      completion_validation_revision: 2, completion_validation_sha256: 'b'.repeat(64),
      completion_validation_revision_history: [
        { revision: 1, actor_agent_id: 'editor', revised_at: at, declaration_sha256: 'a'.repeat(64) },
        { revision: 2, actor_agent_id: 'writer', declaration_sha256: 'b'.repeat(64) },
        { outcome: 'accepted', status: 'passed', validation_command_argv: ['private-command'] },
      ],
    });
  });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(view()); });
  ctx.after(() => { act(() => ui.unmount()); });
  const panel = ui.root.findByProps({ 'data-testid': 'todo-protocol-diagnostics' });
  const versions = panel.findAllByType('dt').filter(term => term.children.includes(t('loopx.tasks.inspector.ruleChange')));
  assert.deepEqual(versions.map(term => term.findByType('code').children[0]), ['1', '2', t('common.unknown')]);
  assert.equal(panel.findAllByType('code').filter(el => el.children[0] === 'bbbbbbbbbbbb').length, 1);
  const first = versions[0].parent!;
  assert.deepEqual(first.findAllByType('dd').slice(0, 2).map(cell => cell.children[0]),
    [t('loopx.tasks.inspector.ruleEditedBy', 'editor'), formatDateTime(at)]);
  assert.deepEqual(first.findAllByType('code').map(cell => cell.children[0]), ['1', 'aaaaaaaaaaaa']);
  const { has } = controls(ui);
  assert.ok(!has('private-command') && !has('passed') && !has('accepted'));
  assert.deepEqual(reads, ['/api/loopx/api/chat/todo/detail']);
});
