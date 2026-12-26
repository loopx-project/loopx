import { test, type TestContext } from 'node:test';
import assert from 'node:assert/strict';
import { appendFileSync, mkdtempSync, readFileSync, realpathSync, renameSync, rmSync, statSync, symlinkSync, writeFileSync } from 'node:fs';
import { basename, join } from 'node:path';
import { tmpdir } from 'node:os';
import { nativeSource, pinSession, prepareSession, readSession, sessionCommand, type SessionOrigin } from '../src/adapters/loopx/session-reader.js';

const origin: SessionOrigin = { host: 'agy', agentId: 'writer', goalId: 'book', goalInstanceId: null, sessionId: 'chapter' };
const jsonl = (...rows: object[]) => rows.map(row => JSON.stringify(row) + '\n').join('');
function setup(t: TestContext) {
  const dir = mkdtempSync(join(tmpdir(), 'session-reader-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const path = join(dir, 'source.jsonl');
  const text = jsonl(
    { type: 'USER_INPUT', content: '<USER_REQUEST>Revise chapter 3</USER_REQUEST><ADDITIONAL_METADATA>omit metadata' },
    { type: 'PLANNER_RESPONSE', thinking: 'omit reasoning', tool_calls: [{ name: 'omit invocation' }] },
    { type: 'TOOL_RESULT', content: 'omit output' },
    { type: 'PLANNER_RESPONSE', content: 'Chapter ready ' + '📖'.repeat(8000) + ' done', thinking: 'omit reasoning' },
    { type: 'USER_INPUT', content: 'password=placeholder' },
  );
  writeFileSync(path, text);
  return { path, dir, text };
}

test('same-member handoffs expose the live managed journal through the native reader without copying it', async t => {
  const dir = realpathSync(setup(t).dir);
  const file = join(dir, 'messages.jsonl');
  const meta = join(dir, 'session.json');
  const row = { schema_version: 'loopx_chat_session_state_v1', session_id: basename(dir),
    session_mode: 'managed_runtime', managed_agent_id: 'writer', goal_id: 'book', goal_instance_id: 'edition' };
  const message = (role: string, text: string) => ({ schema_version: 'loopx_chat_message_v1', role, text });
  writeFileSync(meta, JSON.stringify(row));
  writeFileSync(file, jsonl(message('user', 'Continue chapter 2'), message('error', 'internal trace'),
    { ...message('agent', 'Finished 📖. password=placeholder'), thinking: 'private reasoning' }));
  const read = (...args: string[]) => sessionCommand([file, ...args]);
  const locate = await read('locate');
  assert.equal(locate.operation, 'locate');
  assert.equal(locate.host, 'managed');
  assert.equal(locate.events, 2);
  assert.equal(locate.receiver, row.session_id);
  assert.equal(locate.goal_instance_id, 'edition');
  const timeline = await read('timeline');
  assert.equal(timeline.operation, 'timeline');
  assert.deepEqual(timeline.hits.map(hit => hit.role), ['agent', 'user']);
  assert.doesNotMatch(JSON.stringify(timeline), /placeholder|internal trace|private reasoning/);
  const search = await read('search', 'chapter');
  assert.equal(search.operation, 'search');
  assert.deepEqual(search.hits.map(hit => hit.event), [1]);
  appendFileSync(file, jsonl(message('user', 'New request')));
  const answer = await read('read_slice', '2');
  assert.equal(answer.operation, 'read_slice');
  assert.equal(answer.events, 3);
  assert.match(answer.text, /Finished 📖/);
  assert.doesNotMatch(answer.text, /placeholder/);
  await assert.rejects(read('read_slice', '9'));
  for (const change of [{ session_id: 'other' }, { session_mode: 'attached' }, { managed_agent_id: null },
    { steward_context: {} }, { project_context: {} }]) {
    writeFileSync(meta, JSON.stringify({ ...row, ...change }));
    await assert.rejects(read('timeline'));
  }
  writeFileSync(meta, JSON.stringify(row));
  renameSync(file, file + '.old');
  symlinkSync(file + '.old', file);
  await assert.rejects(read('timeline'));
});

test('one receiver reads the original by digest, with bounded Unicode cursors and no copied transcript', async t => {
  const { path, dir } = setup(t);
  const index = await pinSession(dir, await prepareSession(await nativeSource(origin, path)), 'receiver');
  assert.equal(index.latest, 2);
  assert.equal(index.events, 3);
  assert.equal(statSync(index.ref).mode & 0o777, 0o600);
  assert.doesNotMatch(readFileSync(index.ref, 'utf8'), /chapter 3|omit |placeholder|ready/);
  const locate = await sessionCommand([index.ref, 'locate']);
  assert.equal(locate.receiver, 'receiver');
  assert.equal(locate.operation, 'locate');
  assert.equal(locate.turns, 2);
  assert.equal(locate.latest_answer, 2);
  const timeline = await sessionCommand([index.ref, 'timeline']);
  assert.equal(timeline.operation, 'timeline');
  assert.deepEqual(timeline.hits.map(row => row.event), [3, 2, 1]);
  assert.equal(timeline.hits[2].preview, 'Revise chapter 3');
  assert.equal([...timeline.hits[1].preview].length, 420);
  assert.doesNotMatch(JSON.stringify(timeline), /omit |placeholder|read_ref/);
  const first = await sessionCommand([index.ref, 'read_slice', '2']);
  assert.equal(first.operation, 'read_slice');
  assert.equal(first.nextOffset, 8000);
  const last = await sessionCommand([index.ref, 'read_slice', '2', '8000']);
  assert.equal(last.operation, 'read_slice');
  assert.equal(last.nextOffset, null);
  assert.equal(first.text + last.text, 'Chapter ready ' + '📖'.repeat(8000) + ' done');
  assert.notEqual(first.read_ref, last.read_ref);
  const another = await pinSession(dir, await prepareSession(await nativeSource(origin, path)), 'different');
  const second = await sessionCommand([another.ref, 'read_slice', '2']);
  assert.equal(second.operation, 'read_slice');
  assert.notEqual(second.read_ref, first.read_ref);
  for (const args of [['read_slice', '0'], ['read_slice', '1', '-3'], ['timeline', '8'], ['search', ''], ['unknown']]) {
    await assert.rejects(sessionCommand([index.ref, ...args]));
  }
});

test('a pin excludes later appends, the live head sees them and edits or replacements fail closed', async t => {
  const { path, dir, text } = setup(t);
  const source = await nativeSource(origin, path);
  const index = await pinSession(dir, await prepareSession(source), 'a');
  appendFileSync(path, jsonl(...Array.from({ length: 11 }, () => ({ type: 'PLANNER_RESPONSE', content: 'additional result' }))));
  await assert.rejects(prepareSession(source));
  const fresh = await pinSession(dir, await prepareSession(await nativeSource(origin, path)), 'b');
  const old = await readSession(index.ref, { operation: 'search', text: 'additional' });
  assert.equal(old.operation, 'search');
  assert.deepEqual(old.hits, []);
  const recent = await sessionCommand([fresh.ref, 'search', 'ADDITIONAL']);
  assert.equal(recent.operation, 'search');
  assert.equal(recent.hits.length, 8);
  const earlier = await sessionCommand([fresh.ref, 'search', 'additional', String(recent.nextBefore)]);
  assert.equal(earlier.operation, 'search');
  assert.deepEqual(earlier.hits.map(hit => hit.event), [6, 5, 4]);
  assert.equal(earlier.nextBefore, null);
  writeFileSync(path, text.replace('Revise', 'Remove'));
  await assert.rejects(readSession(index.ref, { operation: 'read_slice', event: 1 }), /changed/);
  renameSync(path, path + '.old');
  writeFileSync(path, text);
  await assert.rejects(readSession(index.ref, { operation: 'timeline' }), /changed/);
  appendFileSync(index.ref, ' ');
  await assert.rejects(readSession(index.ref, { operation: 'locate' }), /reference/);
});

test('Codex identity is checked and only public chat messages are indexed', async t => {
  const { path, dir } = setup(t);
  const who: SessionOrigin = { ...origin, host: 'codex-app' };
  const record = jsonl(
    { type: 'session_meta', payload: { id: who.sessionId } },
    { type: 'event_msg', payload: { type: 'user_message', message: 'edit' } },
    { type: 'response_item', payload: { type: 'reasoning', content: 'ignore' } },
    { type: 'event_msg', payload: { type: 'agent_message', message: 'edited' } },
  );
  const pin = async () => pinSession(dir, await prepareSession(await nativeSource(who, path)), 'receiver');
  for (const bad of [record.replace('chapter', 'other'), record.slice(0, -1), record + 'not json\n']) {
    writeFileSync(path, bad);
    await assert.rejects(pin());
  }
  writeFileSync(path, record);
  const page = await sessionCommand([(await pin()).ref, 'timeline']);
  assert.equal(page.operation, 'timeline');
  assert.deepEqual(page.hits.map(h => h.preview), ['edited', 'edit']);
});

test('Codex completed messages retain their turn and expose only visible text in a mixed history', async t => {
  const { path, dir } = setup(t);
  const who: SessionOrigin = { ...origin, host: 'codex-app' };
  const item = (type: string, content: unknown, thread_id = who.sessionId) => ({
    type: 'event_msg', payload: { type: 'item_completed', thread_id, item: { type, content } },
  });
  const text = { type: 'Text', text: 'hidden' };
  const header = { type: 'session_meta', payload: { id: who.sessionId } };
  const hidden = [
    ...['Reasoning', 'CommandExecution', 'McpToolCall'].map(kind => item(kind, [text])),
    item('AgentMessage', null), item('AgentMessage', [{ type: 'Image', text: 'hidden' }]),
    { type: 'response_item', payload: { type: 'message', role: 'assistant', content: [text] } },
  ];
  const pin = async () => pinSession(dir, await prepareSession(await nativeSource(who, path)), 'receiver');
  writeFileSync(path, jsonl(header, ...hidden));
  await assert.rejects(pin(), /No readable answer/);
  for (const legacy of [[], [
    { type: 'event_msg', payload: { type: 'user_message', message: 'earlier' } },
    { type: 'event_msg', payload: { type: 'agent_message', message: 'done' } },
  ]]) {
    writeFileSync(path, jsonl(header, ...legacy, ...hidden,
      item('UserMessage', [{ type: 'text', text: 'check' }, { type: 'image', text: 'hidden' }]),
      item('AgentMessage', [{ type: 'Text', text: 'result ' }, { type: 'Text', text: '📖 password=placeholder' }])));
    const index = await pin();
    assert.equal(index.latest, legacy.length + 2);
    const page = await sessionCommand([index.ref, 'timeline']);
    assert.equal(page.operation, 'timeline');
    assert.deepEqual(page.hits.slice(0, 2).map(h => [h.role, h.turn]), [['agent', index.turns], ['user', index.turns]]);
    assert.equal(index.turns, legacy.length ? 2 : 1);
    assert.equal(page.hits[1].preview, 'check');
    assert.match(page.hits[0].preview, /^result 📖/);
    assert.doesNotMatch(JSON.stringify(page), /hidden|placeholder/);
    const slice = await sessionCommand([index.ref, 'read_slice', String(index.latest)]);
    assert.equal(slice.operation, 'read_slice');
    assert.equal(slice.text, page.hits[0].preview);
    assert.doesNotMatch(readFileSync(index.ref, 'utf8'), /result|hidden|placeholder/);
  }
  appendFileSync(path, jsonl(item('AgentMessage', [text], 'other')));
  await assert.rejects(pin(), /Wrong session/);
});

test('Codex replays do not invent turns or replace a verified answer with partial text', async t => {
  const { path, dir } = setup(t);
  const who: SessionOrigin = { ...origin, host: 'codex-app' };
  const completed = (turn_id: string, id: string, user: boolean, ...parts: unknown[]) => ({
    type: 'event_msg', payload: { type: 'item_completed', thread_id: who.sessionId, turn_id,
      item: { id, type: user ? 'UserMessage' : 'AgentMessage',
        content: parts.map(text => ({ type: user ? 'text' : 'Text', text })) } },
  });
  const pair = [completed('one', 'u', true, 'ask'), completed('one', 'a', false, 'ok')];
  const pin = async () => pinSession(dir, await prepareSession(await nativeSource(who, path)), 'receiver');
  writeFileSync(path, jsonl({ type: 'session_meta', payload: { id: who.sessionId } }, ...pair, ...pair,
    completed('one', 'empty', true, ' '), completed('one', 'b', false, 'ok'),
    completed('two', 'u', true, 'ask'), completed('two', 'a', false, 'ok')));
  const index = await pin();
  assert.equal(index.events, 5);
  assert.equal(index.turns, 2);
  const hits = await sessionCommand([index.ref, 'search', 'ok']);
  assert.equal(hits.operation, 'search');
  assert.deepEqual(hits.hits.map(hit => hit.turn), [2, 1, 1]);
  const valid = readFileSync(path, 'utf8');
  for (const damaged of [completed('one', 'a', false, 'different'), completed('two', 'b', false, 'partial', 123)]) {
    writeFileSync(path, valid + jsonl(damaged));
    await assert.rejects(pin(), /Invalid conversation record/);
    const last = await sessionCommand([index.ref, 'read_slice', String(index.latest)]);
    assert.equal(last.operation, 'read_slice');
    assert.equal(last.text, 'ok');
  }
});

test('modern Codex item_completed UserMessage and AgentMessage records are indexed cleanly', async t => {
  const { path, dir } = setup(t);
  const who: SessionOrigin = { ...origin, host: 'codex-app' };
  const record = jsonl(
    { type: 'session_meta', payload: { id: who.sessionId } },
    { type: 'event_msg', payload: { type: 'item_completed', thread_id: who.sessionId, item: { type: 'UserMessage', content: [
      { type: 'image', url: 'data:image/png;base64,AA==' },
      { type: 'text', text: 'Review the two changes' },
    ] } } },
    { type: 'event_msg', payload: { type: 'item_completed', thread_id: who.sessionId, item: { type: 'CommandExecution', command: ['git', 'status'] } } },
    { type: 'event_msg', payload: { type: 'item_completed', thread_id: who.sessionId, item: { type: 'Reasoning', summary_text: ['private'] } } },
    { type: 'event_msg', payload: { type: 'item_completed', thread_id: who.sessionId, item: { type: 'AgentMessage', phase: 'final_answer', content: [
      { type: 'Text', text: 'Reviewed both items' },
    ] } } },
  );
  writeFileSync(path, record);
  const source = await nativeSource(who, path);
  const first = await prepareSession(source);
  const second = await prepareSession(source);
  assert.equal(first.index, second.index);
  assert.equal(first.latest, 2);
  const pinned = await pinSession(dir, first, 'receiver');
  const timeline = await sessionCommand([pinned.ref, 'timeline']);
  assert.equal(timeline.operation, 'timeline');
  assert.deepEqual(timeline.hits.map(h => ({ role: h.role, preview: h.preview })), [
    { role: 'agent', preview: 'Reviewed both items' },
    { role: 'user', preview: 'Review the two changes' },
  ]);
});

test('CodexAppServerAdapter.sessionLocation discovers sibling .codex-* homes while preserving explicit CODEX_HOME isolation', async t => {
  const { mkdirSync } = await import('node:fs');
  const { delimiter } = await import('node:path');
  const { CodexAppServerAdapter } = await import('../src/adapters/codex.js');
  const root = mkdtempSync(join(tmpdir(), 'codex-multi-home-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const defaultHome = join(root, '.codex');
  const siblingHome = join(root, '.codex-secondary');
  const isolatedHome = join(root, '.codex-isolated');
  mkdirSync(join(defaultHome, 'sessions', '2026', '12', '18'), { recursive: true });
  mkdirSync(join(siblingHome, 'sessions', '2026', '10', '04'), { recursive: true });
  mkdirSync(join(isolatedHome, 'sessions'), { recursive: true });
  const sid = '01a10599-5598-7bc3-9f4b-cd5cc7178c9a';
  const rollout = join(siblingHome, 'sessions', '2026', '10', '04', `rollout-2026-10-04T14-28-17-${sid}.jsonl`);
  writeFileSync(rollout, jsonl({ type: 'session_meta', payload: { id: sid } }));

  const prevCodexHome = process.env.CODEX_HOME;
  const prevCodexHomes = process.env.LOOPX_CODEX_HOMES;
  delete process.env.CODEX_HOME;
  delete process.env.LOOPX_CODEX_HOMES;
  t.after(() => {
    if (prevCodexHome === undefined) delete process.env.CODEX_HOME;
    else process.env.CODEX_HOME = prevCodexHome;
    if (prevCodexHomes === undefined) delete process.env.LOOPX_CODEX_HOMES;
    else process.env.LOOPX_CODEX_HOMES = prevCodexHomes;
  });

  const multi = new CodexAppServerAdapter(['codex'], { HOME: root });
  const found = await multi.sessionLocation(sid, root);
  assert.equal(found.configDir, siblingHome);
  assert.equal(found.sessionPath, rollout);
  assert.match(found.resumeCommand ?? '', /\.codex-secondary/);

  // Explicit CODEX_HOME on a named adapter must never leak into sibling homes.
  const pinned = new CodexAppServerAdapter(['codex'], { HOME: root, CODEX_HOME: isolatedHome });
  const isolated = await pinned.sessionLocation(sid, root);
  assert.equal(isolated.configDir, isolatedHome);
  assert.equal(isolated.sessionPath, null);

  // LOOPX_CODEX_HOMES overrides discovery order explicitly.
  const explicitList = new CodexAppServerAdapter(['codex'], { HOME: root, LOOPX_CODEX_HOMES: [isolatedHome, siblingHome].join(delimiter) });
  const listed = await explicitList.sessionLocation(sid, root);
  assert.equal(listed.configDir, siblingHome);
  assert.equal(listed.sessionPath, rollout);
});
