import assert from 'node:assert/strict';
import test from 'node:test';

import {
  applyManagerEvent, applyOlderManagerHistoryPage, buildManagerTurnEventsPath,
  DEFAULT_MANAGER_HISTORY_LIMIT, hasPendingGoalReturns, loadOlderManagerHistory, managerCardMessages,
  matchesTurnSteerMarker, mergeManagerMessages,
  openGoalStewardSession, openManagerSession, parseManagerActiveTurn, parseManagerHistory, parseManagerHistoryPage,
  parseSseFrame, prependOlderManagerMessages, proxyPathOfCorePath, readManagerSessionSnapshot, readManagerWork,
  reconcileManagerSnapshot, streamManagerEvents, switchManagerAgent,
  type ManagerMessage, type ManagerTurn,
} from '../src/loopx/manager.js';

test('the Steward requests terminal recovery only when resuming and stops at the first terminal', async t => {
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  t.after(() => {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
    else Reflect.deleteProperty(globalThis, 'location');
  });
  const queries: string[] = [];
  t.mock.method(globalThis, 'fetch', async (input: URL) => {
    queries.push(input.search);
    const after = input.searchParams.get('after');
    const end = { payload: { response: { message: 'original' } }, ...(after ? { replay_after: after } : {}) };
    const stale = after ? 'id: 15\nevent: turn.completed\ndata: {"replay_after":"7","payload":{}}\n\n' : '';
    return new Response(stale + `id: 8\nevent: turn.completed\ndata: ${JSON.stringify(end)}\n\nid: 10\nevent: agent.phase\ndata: {}\n\n`);
  });
  for (const after of [undefined, '9']) {
    const ids: string[] = [];
    let state = { ...idle, answer: 'partial' };
    await streamManagerEvents(undefined, '/api/loopx/api/chat/sessions/s/turns/t/events', {
      signal: new AbortController().signal, after, onEvent: event => { ids.push(event.id); state = applyManagerEvent(state, event); },
    });
    assert.deepEqual(ids, ['8']);
    assert.equal(state.answer, 'original');
    assert.equal(state.state, 'idle');
  }
  assert.deepEqual(queries, ['', '?after=9&recover=terminal']);
});

test('the manager history keeps user and agent text and drops blank rows', () => {
  const messages = parseManagerHistory([
    { message_id: 'm1', role: 'user', text: '现在有几个 Goal？', created_at: '2026-11-15T10:00:00Z', turn_id: 't1' },
    { message_id: 'm2', role: 'agent', text: '4 个。', created_at: '2026-11-15T10:00:05Z', turn_id: 't1' },
    { message_id: 'm3', role: 'system', text: 'not a conversation row' },
    { message_id: 'm4', role: 'user', text: '   ' },
  ]);
  assert.equal(messages.length, 2);
  assert.equal(messages[0]!.role, 'user');
  assert.equal(messages[0]!.text, '现在有几个 Goal？');
  assert.equal(messages[1]!.turnId, 't1');
});

test('native task authorship comes from the stored origin even when two prompts match', () => {
  const prompt = { role: 'user', text: 'Run the next task.' };
  const rows = parseManagerHistory([
    { ...prompt, message_id: 'spoken' },
    { ...prompt, message_id: 'scheduled', origin: 'native_loopx' },
  ]);
  assert.deepEqual(rows.map(row => row.origin), [undefined, 'native_loopx']);
});

test('preserves a failed turn between its request and the next turn', () => {
  const rows = parseManagerHistory([
    { message_id: 'ask', turn_id: 'first', role: 'user', text: 'Check' },
    { message_id: 'failed', turn_id: 'first', role: 'error', text: 'Interrupted', created_at: '2026-01-02T03:04:05Z' },
    { message_id: 'next', turn_id: 'second', role: 'agent', text: 'Ready' },
  ]);
  assert.deepEqual(rows.map(row => row.role), ['user', 'error', 'agent']);
  assert.equal(rows[1]?.turnId, 'first');
  assert.equal(rows[1]?.createdAt, '2026-01-02T03:04:05Z');
});

test('the history of an unknown shape is empty, not a crash', () => {
  assert.deepEqual(parseManagerHistory(undefined), []);
  assert.deepEqual(parseManagerHistory({}), []);
});

test('one SSE frame becomes one event; heartbeats stay null', () => {
  const event = parseSseFrame('id: 12\nevent: answer.delta\ndata: {"schema_version":"loopx_chat_event_v1","kind":"answer.delta","payload":{"text":"你好"}}');
  assert.ok(event);
  assert.equal(event.id, '12');
  assert.equal(event.kind, 'answer.delta');
  assert.equal((event.payload as { text: string }).text, '你好');
  assert.equal(parseSseFrame('id: 3\nevent: heartbeat\ndata: {"kind":"heartbeat"}'), null);
  assert.equal(parseSseFrame(''), null);
});

test('a frame without an event field but with a payload kind is still only what the frame said', () => {
  const event = parseSseFrame('id: 5\ndata: {"kind":"agent.phase","payload":{"label":"思考"}}');
  assert.equal(event, null, 'no event field is not a conversation event');
});

const idle: ManagerTurn = { turnId: 't', eventsPath: '/api/loopx/api/chat/sessions/x/turns/t/events', state: 'streaming', steps: [], answer: '', error: null };

test('activity events append one step per label, folding repeats', () => {
  let turn = idle;
  turn = applyManagerEvent(turn, { id: '1', kind: 'agent.phase', payload: { label: 'Agent 已开始处理' } });
  turn = applyManagerEvent(turn, { id: '2', kind: 'agent.phase', payload: { label: 'Agent 已开始处理' } });
  turn = applyManagerEvent(turn, { id: '3', kind: 'agent.phase', payload: { label: 'Agent 正在思考' } });
  assert.deepEqual(turn.steps, ['Agent 已开始处理', 'Agent 正在思考']);
});

test('deltas accumulate and the final answer replaces the stream text', () => {
  let turn = idle;
  turn = applyManagerEvent(turn, { id: '1', kind: 'answer.delta', payload: { text: 'LoopX ' } });
  turn = applyManagerEvent(turn, { id: '2', kind: 'answer.delta', payload: { text: '管家管着 4 个。' } });
  assert.equal(turn.answer, 'LoopX 管家管着 4 个。');
  turn = applyManagerEvent(turn, { id: '3', kind: 'answer.final', payload: { response: { message: 'LoopX 管家目前管着 4 个 Goal。' } } });
  assert.equal(turn.answer, 'LoopX 管家目前管着 4 个 Goal。');
});

test('completion rests the turn; failure keeps the partial answer and says why', () => {
  let done = applyManagerEvent(idle, { id: '1', kind: 'answer.delta', payload: { text: '部分回答' } });
  done = applyManagerEvent(done, { id: '2', kind: 'turn.completed', payload: {} });
  assert.equal(done.state, 'idle');
  assert.deepEqual(done.steps, []);
  let failed = applyManagerEvent(idle, { id: '1', kind: 'turn.failed', payload: { error: 'executor closed' } });
  assert.equal(failed.state, 'idle');
  assert.equal(failed.error, 'executor closed');
});

test('an unknown event kind passes through unchanged', () => {
  const before = idle;
  const after = applyManagerEvent(before, { id: '9', kind: 'some.future.kind', payload: { anything: true } });
  assert.equal(after, before);
});

test('the core event URL becomes the proxy path', () => {
  assert.equal(proxyPathOfCorePath('/api/chat/sessions/x/turns/t/events'), '/api/loopx/api/chat/sessions/x/turns/t/events');
  assert.equal(proxyPathOfCorePath('/status.json'), '/status.json');
});

test('live Core steps retain details, update by identity and reject malformed details', () => {
  const step = { id: 'read-1', kind: 'command', state: 'running', title: 'Read fixture', detail: 'Synthetic details' };
  const event = (value: unknown, label = '') => ({ id: '1', kind: 'agent.phase', payload: { label, step: value } });
  let turn = applyManagerEvent(idle, event(step, 'Reading'));
  assert.deepEqual(turn.workSteps, [step]);
  turn = applyManagerEvent(turn, event({ ...step, state: 'failed', detail: '', exit_code: 1 }, 'Reading'));
  assert.equal(turn.workSteps?.length, 1);
  assert.equal(turn.workSteps?.[0].detail, step.detail);
  assert.equal(turn.workSteps?.[0].exit_code, 1);
  const before = JSON.stringify(turn);
  for (const invalid of [step, { ...step, kind: 'reasoning', reasoning_summary: true },
    { ...step, id: 'new', detail: 'x'.repeat(4201) }, { ...step, kind: 'unknown' }, { ...step, kind: ['command'] },
    { ...step, id: '' }, { ...step, state: 'unknown' }, { ...step, title: 'x'.repeat(201) }]) {
    assert.equal(JSON.stringify(applyManagerEvent(turn, event(invalid))), before);
  }
  assert.deepEqual(idle.steps, [], 'folding cannot mutate the previous turn');
});

test('live details are bounded and terminal events hand back to stored history', () => {
  let turn = idle;
  for (let n = 0; n < 90; n++) turn = applyManagerEvent(turn, { id: String(n), kind: 'agent.phase',
    payload: { step: { id: String(n), kind: 'tool', state: 'completed', title: 'Tool', detail: 'Public synthetic result' } } });
  assert.equal(turn.workSteps?.length, 80);
  assert.equal(turn.workSteps?.[0].id, '10');
  for (const kind of ['turn.completed', 'turn.failed', 'turn.interrupted']) {
    assert.deepEqual(applyManagerEvent(turn, { id: 'end', kind, payload: {} }).workSteps, []);
  }
  assert.equal('workSteps' in parseManagerHistory([{ role: 'agent', text: 'Stored answer' }])[0], false);
});

test('parseManagerActiveTurn parses active_turn and session.active_turn_id while excluding terminal statuses', () => {
  const running = parseManagerActiveTurn('sess-1', {
    session: { session_id: 'sess-1', status: 'busy', active_turn_id: 'turn-live' },
    active_turn: {
      turn_id: 'turn-live',
      status: 'running',
      started_at: '2026-12-08T01:00:00Z',
      created_at: '2026-12-08T00:59:55Z',
    },
  });
  assert.deepEqual(running, {
    turnId: 'turn-live',
    status: 'running',
    eventsPath: buildManagerTurnEventsPath('sess-1', 'turn-live'),
    startedAt: '2026-12-08T01:00:00.000Z',
  });

  // Custom events_path / events_url are proxied and created_at is used when started_at is null.
  const queued = parseManagerActiveTurn('sess-1', {
    active_turn: {
      turn_id: 'turn-queued',
      status: 'queued',
      events_path: '/api/chat/sessions/sess-1/turns/turn-queued/events',
      started_at: null,
      created_at: '2026-12-08T01:02:00Z',
    },
  });
  assert.deepEqual(queued, {
    turnId: 'turn-queued',
    status: 'queued',
    eventsPath: '/api/loopx/api/chat/sessions/sess-1/turns/turn-queued/events',
    startedAt: '2026-12-08T01:02:00.000Z',
  });

  // Numeric epoch ms timestamps normalize cleanly to ISO strings.
  const numericStartedAt = Date.parse('2026-12-08T01:03:00Z');
  const fromNumeric = parseManagerActiveTurn('sess-1', {
    active_turn: { turn_id: 'turn-num', status: 'running', started_at: numericStartedAt },
  });
  assert.equal(fromNumeric?.startedAt, '2026-12-08T01:03:00.000Z');

  // Falls back to session.active_turn_id when active_turn object is absent.
  const fromSessionOnly = parseManagerActiveTurn('sess-1', {
    session: { session_id: 'sess-1', status: 'busy', active_turn_id: 'turn-sess' },
    active_turn: null,
  });
  assert.deepEqual(fromSessionOnly, {
    turnId: 'turn-sess',
    status: 'running',
    eventsPath: buildManagerTurnEventsPath('sess-1', 'turn-sess'),
    startedAt: null,
  });

  // Excludes all terminal turn statuses and does NOT fall back to a stale session.active_turn_id.
  for (const terminal of ['completed', 'failed', 'cancelled', 'interrupted', 'timed_out']) {
    assert.equal(
      parseManagerActiveTurn('sess-1', {
        session: { session_id: 'sess-1', status: 'busy', active_turn_id: 'turn-done' },
        active_turn: { turn_id: 'turn-done', status: terminal },
      }),
      null,
      `terminal active_turn status ${terminal} must be excluded`,
    );
  }
  assert.equal(parseManagerActiveTurn('sess-1', { session: { status: 'ready', active_turn_id: null }, active_turn: null }), null);
  assert.equal(parseManagerActiveTurn('sess-1', null), null);
});

test('readManagerSessionSnapshot, openManagerSession and switchManagerAgent surface activeTurn alongside messages', async t => {
  t.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path.endsWith('/api/chat/app-steward')) return Response.json({ ok: true, binding_id: null, session_id: null });
    if (path.endsWith('/api/chat/sessions')) {
      return new Response(JSON.stringify({ session_id: 'mgr-1' }));
    }
    if (path.endsWith('/api/chat/sessions/mgr-1')) {
      return new Response(JSON.stringify({
        session: { session_id: 'mgr-1', status: 'busy', active_turn_id: 't-active' },
        messages: [{ message_id: 'm1', role: 'user', text: '报告所有 goal 进度', turn_id: 't-active' }],
        active_turn: { turn_id: 't-active', status: 'running', started_at: '2026-12-08T01:10:00Z' },
      }));
    }
    throw new Error(`unexpected fetch: ${path}`);
  });
  const snap = await readManagerSessionSnapshot('tok', 'mgr-1');
  assert.equal(snap.messages.length, 1);
  assert.equal(snap.historyPage, null, 'an unpaged snapshot always exposes a null page');
  assert.equal(snap.activeTurn?.turnId, 't-active');
  assert.equal(snap.activeTurn?.startedAt, '2026-12-08T01:10:00.000Z');

  const opened = await openManagerSession('tok');
  assert.equal(opened.sessionId, 'mgr-1');
  assert.equal(opened.messages.length, 1);
  assert.equal(opened.activeTurn?.turnId, 't-active');

  const switched = await switchManagerAgent('tok', 'codex', null);
  assert.equal(switched.sessionId, 'mgr-1');
  assert.equal(switched.activeTurn?.turnId, 't-active');
});

test('readManagerSessionSnapshot requests tail-paged history, parses prevCursor, and falls back on HTTP 400', async t => {
  const seenUrls: string[] = [];
  let rejectTail = false;
  t.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL) => {
    const raw = String(input);
    seenUrls.push(raw);
    const u = new URL(raw, 'http://localhost');
    if (rejectTail && u.searchParams.get('message_order') === 'tail') {
      return new Response(JSON.stringify({ ok: false, error: 'invalid history page arguments' }), { status: 400 });
    }
    if (u.searchParams.get('message_cursor') === 'cur-older') {
      return new Response(JSON.stringify({
        messages: [
          { message_id: 'm1', role: 'user', text: 'earlier q', turn_id: 't1' },
          { message_id: 'm2', role: 'agent', text: 'earlier a', turn_id: 't1' },
        ],
        message_page: { offset: 0, total: 4, prev_cursor: null, next_cursor: null, order: 'tail' },
      }));
    }
    return new Response(JSON.stringify({
      messages: [
        { message_id: 'm3', role: 'user', text: 'latest q', turn_id: 't2' },
        { message_id: 'm4', role: 'agent', text: 'latest a', turn_id: 't2' },
      ],
      message_page: { offset: 2, total: 4, prev_cursor: 'cur-older', next_cursor: null, order: 'tail' },
    }));
  });

  const latest = await readManagerSessionSnapshot('tok', 'mgr-tail');
  assert.equal(seenUrls[0], `/api/loopx/api/chat/sessions/mgr-tail?message_limit=${DEFAULT_MANAGER_HISTORY_LIMIT}&message_order=tail`);
  assert.deepEqual(latest.messages.map(m => m.id), ['m3', 'm4']);
  assert.deepEqual(latest.historyPage, { total: 4, offset: 2, prevCursor: 'cur-older', nextCursor: null, order: 'tail' });

  const older = await loadOlderManagerHistory('tok', 'mgr-tail', 'cur-older');
  assert.match(seenUrls[1]!, /message_cursor=cur-older/);
  assert.deepEqual(older.messages.map(m => m.id), ['m1', 'm2']);
  assert.equal(older.historyPage?.prevCursor, null);

  const combined = prependOlderManagerMessages(older.messages, latest.messages);
  assert.deepEqual(combined.map(m => m.id), ['m1', 'm2', 'm3', 'm4']);

  const merged = mergeManagerMessages(combined, [
    { id: 'm3', role: 'user', text: 'latest q', createdAt: null, turnId: 't2' },
    { id: 'm4', role: 'agent', text: 'latest a', createdAt: null, turnId: 't2' },
    { id: 'm5', role: 'user', text: 'new q', createdAt: null, turnId: 't3' },
  ]);
  assert.deepEqual(merged.map(m => m.id), ['m1', 'm2', 'm3', 'm4', 'm5']);

  // Older Core that rejects message_order=tail with 400 falls back once to unparameterized snapshot.
  rejectTail = true;
  const fallback = await readManagerSessionSnapshot('tok', 'mgr-legacy');
  assert.deepEqual(fallback.messages.map(m => m.id), ['m3', 'm4']);
  assert.equal(seenUrls.at(-1), '/api/loopx/api/chat/sessions/mgr-legacy');
  assert.equal(parseManagerHistoryPage(null), null);
});

test('reconcileManagerSnapshot and applyOlderManagerHistoryPage bridge disjoint foreground jumps without losing expanded history', () => {
  const makeRange = (start: number, end: number): ManagerMessage[] =>
    Array.from({ length: end - start + 1 }, (_, idx) => {
      const n = start + idx;
      return { id: `m${n}`, role: n % 2 === 1 ? 'user' : 'agent', text: `msg-${n}`, createdAt: null, turnId: `t${n}` };
    });

  // Start with fully expanded messages #1-#45 (prevCursor null).
  const expanded = makeRange(1, 45);
  const exhaustedPage = { total: 45, offset: 0, prevCursor: null, nextCursor: null, order: 'tail' as const };

  // Overlapping refresh (+18 messages -> #34-#63): contiguous #1-#63, no gap, prevCursor stays null.
  const overlapping = reconcileManagerSnapshot({
    existing: expanded,
    currentHistoryPage: exhaustedPage,
    gap: null,
    expandedOlder: true,
    snapshotMessages: makeRange(34, 63),
    snapshotHistoryPage: { total: 63, offset: 33, prevCursor: 'cur-33', nextCursor: null, order: 'tail' },
  });
  assert.deepEqual(overlapping.messages.map(m => m.id), makeRange(1, 63).map(m => m.id));
  assert.equal(overlapping.gap, null);
  assert.equal(overlapping.historyPage?.prevCursor, null);

  // Disjoint refresh (+31 messages -> #47-#76, missing #46): preserves #1-#45 AND exposes prevCursor 'cur-46'.
  const disjoint = reconcileManagerSnapshot({
    existing: expanded,
    currentHistoryPage: exhaustedPage,
    gap: null,
    expandedOlder: true,
    snapshotMessages: makeRange(47, 76),
    snapshotHistoryPage: { total: 76, offset: 46, prevCursor: 'cur-46', nextCursor: null, order: 'tail' },
  });
  assert.deepEqual(
    disjoint.messages.map(m => m.id),
    [...makeRange(1, 45), ...makeRange(47, 76)].map(m => m.id),
  );
  assert.notEqual(disjoint.gap, null);
  assert.equal(disjoint.historyPage?.prevCursor, 'cur-46');

  // Loading older page from 'cur-46' (#17-#46) bridges into #1-#45, fills #46 in order, and restores exhaustedPage.
  const bridged = applyOlderManagerHistoryPage({
    current: disjoint.messages,
    gap: disjoint.gap,
    olderMessages: makeRange(17, 46),
    olderHistoryPage: { total: 76, offset: 16, prevCursor: 'cur-16', nextCursor: null, order: 'tail' },
  });
  assert.deepEqual(bridged.messages.map(m => m.id), makeRange(1, 76).map(m => m.id));
  assert.equal(bridged.gap, null);
  assert.equal(bridged.historyPage?.prevCursor, null);

  // Multi-page disjoint jump (+70 messages -> #86-#115): first older load (#56-#85) keeps gap & button active,
  // second older load (#26-#55) closes the gap cleanly into contiguous #1-#115.
  const multiDisjoint = reconcileManagerSnapshot({
    existing: expanded,
    currentHistoryPage: exhaustedPage,
    gap: null,
    expandedOlder: true,
    snapshotMessages: makeRange(86, 115),
    snapshotHistoryPage: { total: 115, offset: 85, prevCursor: 'cur-85', nextCursor: null, order: 'tail' },
  });
  const step1 = applyOlderManagerHistoryPage({
    current: multiDisjoint.messages,
    gap: multiDisjoint.gap,
    olderMessages: makeRange(56, 85),
    olderHistoryPage: { total: 115, offset: 55, prevCursor: 'cur-55', nextCursor: null, order: 'tail' },
  });
  assert.notEqual(step1.gap, null);
  assert.equal(step1.historyPage?.prevCursor, 'cur-55');
  assert.deepEqual(
    step1.messages.map(m => m.id),
    [...makeRange(1, 45), ...makeRange(56, 115)].map(m => m.id),
  );
  const step2 = applyOlderManagerHistoryPage({
    current: step1.messages,
    gap: step1.gap,
    olderMessages: makeRange(26, 55),
    olderHistoryPage: { total: 115, offset: 25, prevCursor: 'cur-25', nextCursor: null, order: 'tail' },
  });
  assert.equal(step2.gap, null);
  assert.equal(step2.historyPage?.prevCursor, null);
  assert.deepEqual(step2.messages.map(m => m.id), makeRange(1, 115).map(m => m.id));
});

test('the Goal steward resumes only its own coordinator and never falls back to a worker or portfolio', async t => {
  const coordinator = { session_id: 'a', goal_id: 'preview', channel_id: 'goal.preview' };
  let current: Record<string, unknown> = coordinator;
  let snapshot: Record<string, unknown> = coordinator;
  let opens = 0;
  t.mock.method(globalThis, 'fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path === '/api/loopx/api/chat/sessions') {
      assert.equal(init?.method, 'POST');
      assert.deepEqual(JSON.parse(String(init?.body)), { context_kind: 'goal', goal_id: 'preview' });
      opens++;
      return Response.json({ ...coordinator, context_kind: 'goal', session: current });
    }
    assert.equal(path, '/api/loopx/api/chat/sessions/a');
    return Response.json({ session: snapshot, messages: [] });
  });
  assert.equal((await openGoalStewardSession('tok', 'preview')).sessionId, 'a');
  for (const changed of [{ channel_id: 'manager' }, { session_id: 'b' }, { goal_id: 'another' }, { managed_agent_id: 'worker' }]) {
    current = { ...coordinator, ...changed };
    await assert.rejects(openGoalStewardSession('tok', 'preview'));
    snapshot = current;
    current = coordinator;
    await assert.rejects(openGoalStewardSession('tok', 'preview'));
    snapshot = coordinator;
  }
  assert.equal(opens, 9);
});

test('each delegation is scoped to a Goal, recipient, original request and current revision', () => {
  const a = { schema_version: 'collaboration_request_readback_v0', request_id: 'a', goal_id: 'preview',
    agent_id: 'writer', request_revision: 2, read_status: 'supplied', decision: 'adopt',
    returns: [{ phase: 'conclusion', status: 'delivered', request_revision: 1 }] };
  const b = { ...a, request_id: 'b', agent_id: 'checker', returns: [{ phase: 'conclusion', status: 'delivered', request_revision: 2 }] };
  const packet = [{ message_id: 'm1', role: 'user', text: 'Review', collaborations: [a, b, b,
    { ...b, request_id: 'sibling', goal_id: 'another' }, { ...a, request_id: 'unknown', schema_version: 'unknown' }] }];
  const rows = parseManagerHistory(packet, { goalId: 'preview' })[0]!.delegations!;
  assert.deepEqual(rows.map(row => [row.agentId, row.decision, row.returnStatus]), [
    ['writer', 'adopt', null], ['checker', 'adopt', 'delivered'],
  ]);
  assert.deepEqual(rows.map(row => row.returnedRevision), [undefined, 2]);
  assert.equal(parseManagerHistory(packet)[0]!.delegations?.length, 3);
  assert.equal(parseManagerHistory([{ role: 'agent', collaboration: b }], { goalId: 'preview' })[0]!.delegations?.length, 1);
});

test('only a current final delivery can anchor a request for evidence', () => {
  const receipt = {schema_version: 'collaboration_request_readback_v0', goal_id: 'g', agent_id: 'design',
    request_id: 'mobile', request_revision: 3, decision: 'adopt'};
  const control = {request_id: 'mobile', revision: 3, control_state: 'open'};
  const read = (request = {}, result = {}) => parseManagerHistory([{role: 'agent', collaboration: {
    ...receipt, request_control: control, ...request, returns: [
      {phase: 'conclusion', status: 'delivered', request_revision: 3, ...result},
    ],
  }}], {goalId: 'g'})[0]!.delegations![0]!.returnedRevision;
  assert.equal(read(), 3);
  const control_route = {available: true, agent_id: 'design', goal_id: 'g', request_id: 'mobile'};
  assert.equal(read({control_route}), 3);
  for (const mismatch of [{available: false}, {agent_id: 'other'}, {goal_id: 'other'}, {request_id: 'other'}]) {
    assert.equal(read({control_route: {...control_route, ...mismatch}}), undefined);
  }
  for (const result of [{has_remaining_work: true}, {request_revision: 2}, {error: 'unavailable'},
    {status: 'queued'}, {phase: 'progress'}]) assert.equal(read({}, result), undefined);
  for (const patch of [{control_state: 'cancelled'}, {control_state: 'cancellation_pending'},
    {revision: 4}, {request_id: 'other'}]) {
    assert.equal(read({request_control: {...control, ...patch}}), undefined);
  }
});

test('returned status updates the original card across pages without duplicating it', () => {
  const card = { schema_version: 'collaboration_request_readback_v0', request_id: 'a', goal_id: 'preview',
    agent_id: 'writer', read_status: 'supplied', decision: 'adopt', returns: [] };
  const source = parseManagerHistory([{ role: 'agent', collaborations: [card, { ...card, request_id: 'b' }] }]);
  const reply = { role: 'agent', origin: 'manager_followup', text: 'Done', return_delivery: {
    schema_version: 'manager_return_delivery_status_v0',
    collaboration: { ...card, returns: [{ phase: 'conclusion', status: 'delivered' }] },
  } };
  const tail = parseManagerHistory([reply], { goalId: 'preview' });
  assert.equal(tail[0]?.delegations?.[0]?.returnStatus, 'delivered');
  assert.equal(hasPendingGoalReturns(tail, 'preview'), false);
  assert.deepEqual(managerCardMessages([...source, ...tail]).map(m => m.delegations?.map(d => d.returnStatus)),
    [['delivered', null], []]);
  assert.equal(source[0]?.delegations?.[0]?.returnStatus, null);
  assert.equal(parseManagerHistory([reply], { goalId: 'other' })[0]?.delegations, undefined);
  assert.equal(parseManagerHistory([{ ...reply, origin: 'native_loopx' }])[0]?.delegations, undefined);
});

test('expanding history keeps newer request controls across a cached partial return', () => {
  const card = { schema_version: 'collaboration_request_readback_v0', request_id: 'a', goal_id: 'preview',
    agent_id: 'writer', read_status: 'supplied', decision: 'adopt', request_revision: 2,
    returns: [{ phase: 'conclusion', status: 'delivered', request_revision: 2, has_remaining_work: true }] };
  const cancelled = { ...card, request_control: { request_id: 'a', revision: 2, control_state: 'cancelled' } };
  const original = (collaboration: object, turn_id = 't') => parseManagerHistory([
    { role: 'agent', message_id: 'source', turn_id, collaboration },
  ]);
  const tail = (collaboration: object) => parseManagerHistory([
    { role: 'agent', message_id: 'reply', turn_id: 't', origin: 'manager_followup', text: 'Started',
      return_delivery: { schema_version: 'manager_return_delivery_status_v0', collaboration } },
  ]);
  const cached = tail(card);
  const joined = prependOlderManagerMessages(original(cancelled), cached);
  assert.equal(managerCardMessages(joined)[0]?.delegations?.[0]?.requestCancelled, true);
  assert.equal(hasPendingGoalReturns(joined, 'preview'), false);
  assert.equal(hasPendingGoalReturns(cached, 'preview'), true);
  assert.equal(hasPendingGoalReturns(prependOlderManagerMessages(original(cancelled, 'other'), cached), 'preview'), true);
  assert.equal(hasPendingGoalReturns(prependOlderManagerMessages(original(card), tail(cancelled)), 'preview'), false);
  const delivered = tail({ ...card, returns: [{phase:'conclusion', status:'delivered', request_revision:2}] });
  assert.equal(delivered[0]?.delegations?.[0]?.returnedRevision, 2);
  const withdrawn = managerCardMessages(prependOlderManagerMessages(original(cancelled), delivered));
  assert.equal(withdrawn[0]?.delegations?.[0]?.returnedRevision, undefined);
  assert.equal(withdrawn[0]?.delegations?.[0]?.resultKey, undefined);
  const revised = { ...card, request_revision: 3, decision: 'pending', returns: [] };
  for (const messages of [prependOlderManagerMessages(original(revised), cached),
    prependOlderManagerMessages(original(card), tail(revised))]) {
    assert.equal(managerCardMessages(messages)[0]?.delegations?.[0]?.decision, 'pending');
    assert.equal(hasPendingGoalReturns(messages, 'preview'), true);
  }

  // A foreground read started before the operator expanded the original page.
  // Its older follow-up can arrive after the cancellation was already observed.
  const refresh = (existing: ReturnType<typeof original>, snapshotMessages: ReturnType<typeof tail>) =>
    reconcileManagerSnapshot({ existing, expandedOlder: true, snapshotMessages,
      gap: null, currentHistoryPage: null, snapshotHistoryPage: null }).messages;
  const late = refresh(joined, cached);
  assert.equal(managerCardMessages(late)[0]?.delegations?.[0]?.requestCancelled, true);
  assert.equal(hasPendingGoalReturns(late, 'preview'), false);
  assert.equal(hasPendingGoalReturns(refresh(joined, tail(revised)), 'preview'), true);
  assert.equal(hasPendingGoalReturns(refresh(original(cancelled, 'other'), cached), 'preview'), true);
  const queued = { ...card, returns: [{ phase: 'conclusion', status: 'queued', request_revision: 2 }] };
  const inFlight = refresh(joined, tail(queued));
  assert.equal(managerCardMessages(inFlight)[0]?.delegations?.[0]?.requestCancelled, true);
  assert.equal(hasPendingGoalReturns(inFlight, 'preview'), true);
  assert.equal(hasPendingGoalReturns(refresh(inFlight, tail(cancelled)), 'preview'), false);
});

test('only outstanding receipts in the same Goal and current history page need refreshing', () => {
  const receipt = { schema_version: 'collaboration_request_readback_v0', request_id: 'r1',
    agent_id: 'layout', goal_id: 'preview', read_status: 'supplied', decision: 'adopt' };
  const messages = (patch: Record<string, unknown> = {}) => parseManagerHistory([
    { role: 'agent', text: 'Preview', collaboration: {...receipt, ...patch} },
  ]);
  assert.equal(hasPendingGoalReturns(null, 'preview'), false);
  assert.equal(hasPendingGoalReturns(messages(), 'other'), false);
  assert.equal(hasPendingGoalReturns(messages(), 'preview'), true);
  assert.equal(hasPendingGoalReturns(messages({decision: 'reject'}), 'preview'), false);
  assert.equal(hasPendingGoalReturns(messages({decision: 'unavailable'}), 'preview'), false);
  const done = messages({returns: [{phase: 'conclusion', status: 'delivered'}]});
  const queued = messages({returns: [{phase: 'conclusion', status: 'queued'}]});
  const partial = {phase: 'conclusion', status: 'delivered', has_remaining_work: true};
  assert.equal(hasPendingGoalReturns(messages({returns: [partial]}), 'preview'), true);
  const control = {request_id: 'r1', revision: 2, control_state: 'cancelled'};
  const cancelled = messages({request_revision: 2, request_control: control});
  assert.equal(hasPendingGoalReturns(cancelled, 'preview'), false);
  const inTransit = (status: string, revision = 2) => messages({request_revision: 2, request_control: control,
    returns: [{...partial, status, request_revision: revision}]});
  assert.equal(hasPendingGoalReturns(inTransit('queued'), 'preview'), true);
  assert.equal(hasPendingGoalReturns(inTransit('queued', 1), 'preview'), false);
  assert.equal(hasPendingGoalReturns(inTransit('delivered'), 'preview'), false);
  for (const status of ['admitted', 'retry_pending', 'verification_required']) {
    assert.equal(hasPendingGoalReturns(inTransit(status), 'preview'), true);
    assert.equal(hasPendingGoalReturns(inTransit(status, 1), 'preview'), false);
    const blocked = messages({returns: [{phase: 'conclusion', status, error: 'return_transport_unavailable'}]});
    assert.equal(blocked[0]?.delegations?.[0]?.returnStatus, 'unavailable');
    assert.equal(hasPendingGoalReturns(blocked, 'preview'), true);
  }
  for (const status of ['explicit_unverified', 'superseded', 'unknown']) {
    assert.equal(hasPendingGoalReturns(inTransit(status), 'preview'), false);
  }
  assert.equal(hasPendingGoalReturns([...cancelled, ...queued], 'preview'), true);
  for (const patch of [{revision: 1}, {request_id: 'another'}, {control_state: 'cancellation_pending'}]) {
    assert.equal(hasPendingGoalReturns(messages({request_revision: 2, request_control: {...control, ...patch}}), 'preview'), true);
  }
  assert.equal(hasPendingGoalReturns(messages({returns: [{...partial, has_remaining_work: 'true'}]}), 'preview'), false);
  assert.equal(hasPendingGoalReturns(messages({request_revision: 2, returns: [
    {...partial, request_revision: 1}, {phase: 'conclusion', status: 'delivered', request_revision: 2},
  ]}), 'preview'), false);
  assert.equal(hasPendingGoalReturns(done, 'preview'), false);
  assert.equal(hasPendingGoalReturns([...queued, ...done], 'preview'), true);
  assert.equal(hasPendingGoalReturns([...queued, ...Array(DEFAULT_MANAGER_HISTORY_LIMIT).fill(done[0])], 'preview'), false);
});

test('only original managed replies can carry a known pause reason', () => {
  const row = { role: 'agent', text: 'summary', message_id: 'managed.a.completed', turn_id: 'a',
    wait_reason: 'missing_host_execution_evidence' };
  const messages = parseManagerHistory([row, { ...row, turn_id: 'b' }, { ...row, role: 'user' },
    { ...row, origin: 'native_loopx' }, { ...row, wait_reason: 'other' },
    { ...row, wait_reason: undefined, text: '本轮等待后续执行条件。' }]);
  assert.deepEqual(messages.map(m => m.waitReason),
    ['missing_host_execution_evidence', undefined, undefined, undefined, undefined, undefined]);
});

test('turn.steered seals pre-steer work/answer into priorSegments, is idempotent on replay, supports multiple steers, and clears on terminal', () => {
  const stepA = { id: 'cmd-a', kind: 'command', state: 'completed', title: 'Read config', verb: 'read', detail: 'cat config.json' };
  const stepB = { id: 'cmd-b', kind: 'command', state: 'completed', title: 'Check dark mode', verb: 'run', detail: 'npm test' };
  const stepC = { id: 'cmd-c', kind: 'command', state: 'running', title: 'Verify fix', verb: 'run', detail: 'ls' };

  let turn: ManagerTurn = {
    turnId: 't-steer',
    eventsPath: '/api/loopx/api/chat/sessions/x/turns/t-steer/events',
    state: 'streaming',
    startedAt: '2026-12-26T01:00:00Z',
    steps: [],
    workSteps: [],
    answer: '',
    error: null,
  };

  // Pre-steer work + text
  turn = applyManagerEvent(turn, { id: '1', kind: 'agent.phase', createdAt: '2026-12-26T01:00:05Z', payload: { label: 'Reading', step: stepA } });
  turn = applyManagerEvent(turn, { id: '2', kind: 'answer.delta', createdAt: '2026-12-26T01:00:10Z', payload: { text: 'Initial findings.' } });

  // First steer seals segment 0 and resets active segment while preserving turn.startedAt
  const steer1 = {
    id: '3',
    kind: 'turn.steered',
    createdAt: '2026-12-26T01:00:20Z',
    payload: { client_ingress_id: 'cid-1', message_id: 'steer-1', queued_turn_id: 'q-1', message: 'Also check dark mode' },
  };
  turn = applyManagerEvent(turn, steer1);
  assert.equal(turn.startedAt, '2026-12-26T01:00:00Z');
  assert.equal(turn.segmentStartedAt, '2026-12-26T01:00:20Z');
  assert.deepEqual(turn.steps, []);
  assert.deepEqual(turn.workSteps, []);
  assert.equal(turn.answer, '');
  assert.equal(turn.earlierSteps, false);
  assert.equal(turn.priorSegments?.length, 1);
  assert.equal(turn.priorSegments![0]!.answer, 'Initial findings.');
  assert.deepEqual(turn.priorSegments![0]!.workSteps.map(s => s.id), ['cmd-a']);
  assert.deepEqual(turn.priorSegments![0]!.steer, {
    id: 'cid-1',
    eventId: '3',
    clientIngressId: 'cid-1',
    messageId: 'steer-1',
    queuedTurnId: 'q-1',
    message: 'Also check dark mode',
    createdAt: '2026-12-26T01:00:20Z',
  });
  assert.equal(turn.priorSegments![0]!.startedAt, '2026-12-26T01:00:00Z');
  assert.equal(turn.priorSegments![0]!.endedAt, '2026-12-26T01:00:20Z');

  // Replaying same client_ingress_id or same message_id is idempotent
  assert.equal(applyManagerEvent(turn, { ...steer1, id: '3-replay', payload: { client_ingress_id: 'cid-1' } }), turn);
  assert.equal(applyManagerEvent(turn, { ...steer1, id: '3-msg', payload: { message_id: 'steer-1' } }), turn);

  // Post-steer-1 work + answer
  turn = applyManagerEvent(turn, { id: '4', kind: 'agent.phase', createdAt: '2026-12-26T01:00:25Z', payload: { label: 'Testing', step: stepB } });
  turn = applyManagerEvent(turn, { id: '5', kind: 'answer.delta', createdAt: '2026-12-26T01:00:30Z', payload: { text: 'Checked dark mode.' } });

  // Second consecutive steer seals segment 1
  turn = applyManagerEvent(turn, {
    id: '6',
    kind: 'turn.steered',
    createdAt: '2026-12-26T01:00:40Z',
    payload: { client_ingress_id: 'cid-2', message_id: 'steer-2', message: 'Summarize briefly' },
  });
  assert.equal(turn.priorSegments?.length, 2);
  assert.equal(turn.priorSegments![1]!.answer, 'Checked dark mode.');
  assert.deepEqual(turn.priorSegments![1]!.workSteps.map(s => s.id), ['cmd-b']);
  assert.equal(turn.priorSegments![1]!.startedAt, '2026-12-26T01:00:20Z');
  assert.equal(turn.priorSegments![1]!.endedAt, '2026-12-26T01:00:40Z');

  // Post-steer-2 active segment
  turn = applyManagerEvent(turn, { id: '7', kind: 'agent.phase', createdAt: '2026-12-26T01:00:45Z', payload: { label: 'Finishing', step: stepC } });
  turn = applyManagerEvent(turn, { id: '8', kind: 'answer.delta', createdAt: '2026-12-26T01:00:50Z', payload: { text: 'Done.' } });
  assert.deepEqual(turn.workSteps?.map(s => s.id), ['cmd-c']);
  assert.equal(turn.answer, 'Done.');

  // Terminal events clear priorSegments and segmentStartedAt
  for (const kind of ['turn.completed', 'turn.interrupted', 'turn.failed'] as const) {
    const ended = applyManagerEvent(turn, { id: 'end-' + kind, kind, payload: {} });
    assert.equal(ended.priorSegments, undefined);
    assert.equal(ended.segmentStartedAt, undefined);
  }
});

test('turn.steered with empty pre-steer segment still records marker cleanly', () => {
  const base: ManagerTurn = {
    turnId: 't-empty',
    eventsPath: '/api/loopx/api/chat/sessions/x/turns/t-empty/events',
    state: 'streaming',
    startedAt: '2026-12-26T01:00:00Z',
    steps: [],
    workSteps: [],
    answer: '',
    error: null,
  };
  let turn = applyManagerEvent(base, {
    id: '1',
    kind: 'turn.steered',
    createdAt: '2026-12-26T01:00:02Z',
    payload: { client_ingress_id: 'cid-empty', message: 'Focus on perf' },
  });
  assert.equal(turn.priorSegments?.length, 1);
  assert.deepEqual(turn.priorSegments![0]!.steps, []);
  assert.deepEqual(turn.priorSegments![0]!.workSteps, []);
  assert.equal(turn.priorSegments![0]!.answer, '');
  assert.equal(turn.priorSegments![0]!.steer.message, 'Focus on perf');
  turn = applyManagerEvent(turn, { id: '2', kind: 'answer.delta', payload: { text: 'On it.' } });
  assert.equal(turn.answer, 'On it.');
});

test('matchesTurnSteerMarker matches active steer rows and promoted queued_turn_id rows without client_ingress_id', () => {
  const steer = { id: 'cid-1', clientIngressId: 'cid-1', messageId: 'steer-1' };
  assert.equal(matchesTurnSteerMarker({ id: 'steer-1', role: 'user', turnId: 't-1' }, 't-1', steer), true);
  assert.equal(matchesTurnSteerMarker({ id: 'other', role: 'user', turnId: 't-1', clientIngressId: 'cid-1' }, 't-1', steer), true);
  assert.equal(matchesTurnSteerMarker({ id: 'steer-1', role: 'agent', turnId: 't-1' }, 't-1', steer), false);
  assert.equal(matchesTurnSteerMarker({ id: 'steer-1', role: 'user', turnId: 't-2' }, 't-1', steer), false);
  assert.equal(matchesTurnSteerMarker({ id: 'initial', role: 'user', turnId: 't-1' }, 't-1', steer), false);

  const promoted = { id: 'cid-promoted', clientIngressId: 'cid-promoted', queuedTurnId: 'q-99' };
  assert.equal(matchesTurnSteerMarker({ id: 'msg-q99', role: 'user', turnId: 'q-99' }, 't-1', promoted), true);
  assert.equal(matchesTurnSteerMarker({ id: 'msg-q99', role: 'agent', turnId: 'q-99' }, 't-1', promoted), false);
});

test('answer.final with full pre+post concatenated text never duplicates pre-steer segment below steer bubble', () => {
  let turn: ManagerTurn = {
    turnId: 't-final',
    eventsPath: '/api/loopx/api/chat/sessions/x/turns/t-final/events',
    state: 'streaming',
    startedAt: '2026-12-26T01:00:00Z',
    steps: [],
    workSteps: [],
    answer: '',
    error: null,
  };
  turn = applyManagerEvent(turn, { id: '1', kind: 'answer.delta', payload: { text: 'Pre-steer answer.' } });
  turn = applyManagerEvent(turn, {
    id: '2',
    kind: 'turn.steered',
    payload: { client_ingress_id: 'cid-1', queued_turn_id: 'q-1' },
  });
  assert.equal(turn.segmentStartedAt, undefined, 'missing createdAt avoids fabricating a skewed segmentStartedAt');
  assert.equal(turn.priorSegments![0]!.endedAt, undefined);
  assert.equal(turn.priorSegments![0]!.steer.createdAt, undefined);

  turn = applyManagerEvent(turn, { id: '3', kind: 'answer.delta', payload: { text: 'Post-steer reply.' } });
  // Full concatenated response from adapter strips prior segment prefix cleanly.
  const stripped = applyManagerEvent(turn, {
    id: '4',
    kind: 'answer.final',
    payload: { response: { message: 'Pre-steer answer.\n\nPost-steer reply. Final note.' } },
  });
  assert.equal(stripped.answer, 'Post-steer reply. Final note.');

  // Non-prefix combined response must not clobber streamed post-steer answer.
  const kept = applyManagerEvent(turn, {
    id: '5',
    kind: 'answer.final',
    payload: { response: { message: 'Rewritten full summary combining both segments.' } },
  });
  assert.equal(kept.answer, 'Post-steer reply.');

  // Empty response.message on turn.completed merges prior + active answers instead of dropping pre-steer text.
  const completed = applyManagerEvent(turn, { id: '6', kind: 'turn.completed', payload: {} });
  assert.equal(completed.answer, 'Pre-steer answer.\n\nPost-steer reply.');
  assert.equal(completed.priorSegments, undefined);
});

test('turn.steered eventId never collides with client_ingress_id during deduplication', () => {
  let turn: ManagerTurn = {
    turnId: 't-collision',
    eventsPath: '/api/loopx/api/chat/sessions/x/turns/t-collision/events',
    state: 'streaming',
    steps: [],
    workSteps: [],
    answer: '',
    error: null,
  };
  // First steer has client_ingress_id = '1', event id = '10'.
  turn = applyManagerEvent(turn, {
    id: '10',
    kind: 'turn.steered',
    payload: { client_ingress_id: '1' },
  });
  // Second steer has no client_ingress_id and event id = '1' — must NOT collide with steer 1's clientIngressId.
  turn = applyManagerEvent(turn, { id: '1', kind: 'turn.steered', payload: {} });
  assert.equal(turn.priorSegments?.length, 2);
});

test('pre-steer workSteps finishing after single or multiple steers update in place without duplicating or clearing post-steer answer', () => {
  let turn: ManagerTurn = {
    turnId: 't-cross-steer',
    eventsPath: '/api/loopx/api/chat/sessions/x/turns/t-cross-steer/events',
    state: 'streaming',
    startedAt: '2026-12-26T01:00:00Z',
    steps: [],
    workSteps: [],
    answer: '',
    error: null,
  };

  // Segment 0 starts cmd-a (running) after a progress note.
  turn = applyManagerEvent(turn, { id: '1', kind: 'answer.delta', payload: { text: 'Seg 0 note.' } });
  turn = applyManagerEvent(turn, {
    id: '2',
    kind: 'agent.phase',
    payload: { label: 'Running A', step: { id: 'cmd-a', kind: 'command', state: 'running', title: 'Run A', detail: 'cmd a' } },
  });
  turn = applyManagerEvent(turn, { id: '3', kind: 'answer.delta', payload: { text: 'Waiting on A.' } });

  // Steer 1 seals segment 0 while cmd-a is still running.
  turn = applyManagerEvent(turn, {
    id: '4',
    kind: 'turn.steered',
    createdAt: '2026-12-26T01:00:10Z',
    payload: { client_ingress_id: 'cid-1', message_id: 'steer-1', message: 'Steer 1' },
  });
  turn = applyManagerEvent(turn, { id: '5', kind: 'answer.delta', payload: { text: 'Post steer 1 answer.' } });

  // cmd-a completes after steer-1: updates priorSegments[0] in place, keeps active empty, preserves answer and steps.
  turn = applyManagerEvent(turn, {
    id: '6',
    kind: 'agent.phase',
    payload: { label: 'Finished A', step: { id: 'cmd-a', kind: 'command', state: 'completed', title: 'Run A', exit_code: 0 } },
  });
  assert.deepEqual(turn.priorSegments![0]!.workSteps.map(s => [s.id, s.state, s.note, s.exit_code]), [
    ['cmd-a', 'completed', 'Seg 0 note.', 0],
  ]);
  assert.deepEqual(turn.workSteps, []);
  assert.deepEqual(turn.steps, []);
  assert.equal(turn.answer, 'Post steer 1 answer.');

  // New step started after steer-1 goes into active workSteps and separates the post-steer progress note.
  turn = applyManagerEvent(turn, {
    id: '7',
    kind: 'agent.phase',
    payload: { label: 'Running B', step: { id: 'cmd-b', kind: 'command', state: 'running', title: 'Run B', detail: 'cmd b' } },
  });
  assert.deepEqual(turn.workSteps?.map(s => [s.id, s.state, s.note]), [['cmd-b', 'running', 'Post steer 1 answer.']]);
  assert.equal(turn.answer, '');
  assert.deepEqual(turn.steps, ['Running B']);

  // Steer 2 seals segment 1 while cmd-b is still running.
  turn = applyManagerEvent(turn, {
    id: '8',
    kind: 'turn.steered',
    createdAt: '2026-12-26T01:00:20Z',
    payload: { client_ingress_id: 'cid-2', message_id: 'steer-2', message: 'Steer 2' },
  });
  turn = applyManagerEvent(turn, { id: '9', kind: 'answer.delta', payload: { text: 'Post steer 2 answer.' } });

  // Also allow a fresh step cmd-c in active segment while updating cmd-b (seg 1) and cmd-a (seg 0).
  turn = applyManagerEvent(turn, {
    id: '10',
    kind: 'agent.phase',
    payload: { label: 'Running C', step: { id: 'cmd-c', kind: 'command', state: 'running', title: 'Run C' } },
  });
  turn = applyManagerEvent(turn, { id: '11', kind: 'answer.delta', payload: { text: 'Still answering.' } });
  turn = applyManagerEvent(turn, {
    id: '12',
    kind: 'agent.phase',
    payload: { label: 'Finished B', step: { id: 'cmd-b', kind: 'command', state: 'completed', title: 'Run B', exit_code: 0 } },
  });
  turn = applyManagerEvent(turn, {
    id: '13',
    kind: 'agent.phase',
    payload: { label: 'Updated A', step: { id: 'cmd-a', kind: 'command', state: 'completed', title: 'Run A', detail: 'cmd a final', exit_code: 0 } },
  });

  assert.equal(turn.priorSegments?.length, 2);
  assert.deepEqual(turn.priorSegments![0]!.workSteps.map(s => [s.id, s.state, s.detail, s.note]), [
    ['cmd-a', 'completed', 'cmd a final', 'Seg 0 note.'],
  ]);
  assert.deepEqual(turn.priorSegments![1]!.workSteps.map(s => [s.id, s.state, s.note, s.exit_code]), [
    ['cmd-b', 'completed', 'Post steer 1 answer.', 0],
  ]);
  assert.deepEqual(turn.workSteps?.map(s => [s.id, s.state]), [['cmd-c', 'running']]);
  assert.equal(turn.answer, 'Still answering.');
  assert.deepEqual(turn.steps, ['Running C']);
});

test('turn.steered preserves shared workWindow so evicted pre-steer steps stay suppressed and earlierSteps marks the owning segment', () => {
  let turn: ManagerTurn = {
    turnId: 't-window-steer',
    eventsPath: '/api/loopx/api/chat/sessions/x/turns/t-window-steer/events',
    state: 'streaming',
    startedAt: '2026-12-26T01:00:00Z',
    steps: [],
    workSteps: [],
    answer: '',
    error: null,
  };
  for (let i = 0; i < 50; i++) {
    turn = applyManagerEvent(turn, {
      id: `a-${i}`,
      kind: 'agent.phase',
      payload: { step: { id: `a-${i}`, kind: 'command', state: 'completed', title: `A ${i}` } },
    });
  }
  turn = applyManagerEvent(turn, {
    id: 'steer-1',
    kind: 'turn.steered',
    createdAt: '2026-12-26T01:00:10Z',
    payload: { client_ingress_id: 'cid-win', message_id: 'steer-win' },
  });
  for (let i = 0; i < 40; i++) {
    turn = applyManagerEvent(turn, {
      id: `b-${i}`,
      kind: 'agent.phase',
      payload: { step: { id: `b-${i}`, kind: 'command', state: 'completed', title: `B ${i}` } },
    });
  }
  assert.equal(turn.priorSegments![0]!.workSteps.length, 40);
  assert.equal(turn.priorSegments![0]!.workSteps[0]!.id, 'a-10');
  assert.equal(turn.priorSegments![0]!.earlierSteps, true);
  assert.equal(turn.workSteps!.length, 40);
  assert.equal(turn.earlierSteps, false);

  // Late update to evicted step a-0 must not re-insert into active workSteps or wipe post-steer answer.
  turn = applyManagerEvent(turn, { id: 'ans', kind: 'answer.delta', payload: { text: 'Keep me.' } });
  turn = applyManagerEvent(turn, {
    id: 'late-a0',
    kind: 'agent.phase',
    payload: { label: 'Late A0', step: { id: 'a-0', kind: 'command', state: 'completed', title: 'A 0' } },
  });
  assert.equal(turn.workSteps!.length, 40);
  assert.equal(turn.workSteps!.some(s => s.id === 'a-0'), false);
  assert.equal(turn.answer, 'Keep me.');
});

test('readManagerWork clears unattached pre-steer prose on turn.steered', async t => {
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', { configurable: true, value: { origin: 'http://localhost' } });
  t.after(() => {
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
    else Reflect.deleteProperty(globalThis, 'location');
  });
  const sse = [
    `id: 1\nevent: turn.started\ndata: ${JSON.stringify({ payload: {} })}\n\n`,
    `id: 2\nevent: answer.delta\ndata: ${JSON.stringify({ payload: { text: 'Pre-steer prose' } })}\n\n`,
    `id: 3\nevent: turn.steered\ndata: ${JSON.stringify({ payload: { client_ingress_id: 'cid-1' } })}\n\n`,
    `id: 4\nevent: agent.phase\ndata: ${JSON.stringify({ payload: { step: { id: 'post-1', kind: 'command', state: 'completed', title: 'Post' } } })}\n\n`,
    `id: 5\nevent: turn.completed\ndata: ${JSON.stringify({ payload: {} })}\n\n`,
  ].join('');
  t.mock.method(globalThis, 'fetch', async () => new Response(sse));
  const replay = await readManagerWork(undefined, 'sess', 't-steer-note', new AbortController().signal);
  assert.deepEqual(replay.steps.map(s => [s.id, s.note]), [['post-1', undefined]]);
});
