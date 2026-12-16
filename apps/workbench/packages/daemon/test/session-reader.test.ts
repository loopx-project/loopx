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
