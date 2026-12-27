import { test } from 'node:test';
import assert from 'node:assert/strict';
import { DRAFTS_KEY, hasDraftContent, MAX_DRAFTS, readDrafts, storedDraftKeys, threadDraftKey, writeDraft } from '../src/drafts.js';

const memory = (initial: Record<string, string> = {}) => {
  const data = new Map(Object.entries(initial));
  return { getItem: (k: string) => data.get(k) ?? null, setItem: (k: string, v: string) => void data.set(k, v), data };
};

test('a draft is kept per thread and forgotten once emptied', () => {
  const s = memory();
  writeDraft(s, 't1', { text: 'half a thought', notes: [] }, 1);
  writeDraft(s, 't2', { text: '', notes: [{ quote: 'quoted', comment: '' }, { quote: 'two', comment: 'why?' }] }, 2);
  assert.deepEqual(readDrafts(s), {
    t1: { text: 'half a thought', notes: [], at: 1 },
    t2: { text: '', notes: [{ quote: 'quoted', comment: '' }, { quote: 'two', comment: 'why?' }], at: 2 },
  });
  writeDraft(s, 't1', { text: '   ', notes: [] });
  writeDraft(s, 't2', null);
  assert.deepEqual(readDrafts(s), {});
});

test('only the most recent drafts are kept', () => {
  const s = memory();
  for (let i = 0; i < MAX_DRAFTS + 5; i++) writeDraft(s, `t${i}`, { text: 'x', notes: [] }, i);
  const kept = readDrafts(s);
  assert.equal(Object.keys(kept).length, MAX_DRAFTS);
  assert.ok(!('t0' in kept) && `t${MAX_DRAFTS + 4}` in kept, 'the oldest make room');
});

test('a broken or foreign value reads as no drafts', () => {
  assert.deepEqual(readDrafts(memory({ [DRAFTS_KEY]: 'not json' })), {});
  assert.deepEqual(readDrafts(memory({ [DRAFTS_KEY]: '[1,2]' })), {});
  assert.deepEqual(readDrafts(memory({ [DRAFTS_KEY]: '{"a":{"text":3},"b":{"text":"ok"}}' })), { b: { text: 'ok', notes: [], at: 0 } });
});

test('a draft saved with the older single quote comes back as one note', () => {
  const s = memory({ [DRAFTS_KEY]: JSON.stringify({ t: { text: 'and?', quote: 'passage', at: 3 }, u: { text: '', quote: null, at: 4 } }) });
  assert.deepEqual(readDrafts(s), {
    t: { text: 'and?', notes: [{ quote: 'passage', comment: '' }], at: 3 },
    u: { text: '', notes: [], at: 4 },
  });
});

test('a draft on its way out says so, and stops saying so once it is saved as a plain draft again', () => {
  const storage = memory();
  const notes = [{ quote: 'the passage', comment: 'why' }];
  const sending = { text: '[注释 1]\n> the passage\n评论：why\n\nbody', after: 'turn-7' };
  writeDraft(storage, 't1', { text: 'body', notes, sending }, 1);
  assert.deepEqual(readDrafts(storage).t1.sending, sending);
  writeDraft(storage, 't1', { text: 'body, edited', notes }, 2);
  assert.equal('sending' in readDrafts(storage).t1, false);
  // A thread with no turn of the user's yet; and a mark that is not one.
  storage.setItem(DRAFTS_KEY, JSON.stringify({ t2: { text: 'x', notes: [], at: 1, sending: { text: 'x' } }, t3: { text: 'y', notes: [], at: 1, sending: 'y' } }));
  assert.deepEqual(readDrafts(storage).t2.sending, { text: 'x', after: null });
  assert.equal('sending' in readDrafts(storage).t3, false);
});

test('a pending send keeps its original operation and scope when the draft is restored', () => {
  const storage = memory();
  const delivery = { scope: JSON.stringify(['session', 'turn', 1]), id: 'a'.repeat(32) };
  const sending = { text: 'Keep revision 3', after: null, delivery };
  writeDraft(storage, 'controller', { text: sending.text, notes: [], sending }, 1);
  const restored = memory({ [DRAFTS_KEY]: storage.getItem(DRAFTS_KEY)! });
  assert.deepEqual(readDrafts(restored).controller.sending, sending);
  writeDraft(restored, 'controller', { text: 'Keep revision 4', notes: [] }, 2);
  assert.equal(readDrafts(restored).controller.sending, undefined);
});

test('a recalled draft is stored alongside its pending send until settlement', () => {
  const storage = memory();
  const sending = { text: 'pending', after: 'previous' };
  const followUp = { text: 'recalled', notes: [{ quote: 'quoted', comment: 'keep' }] };
  const pending = { text: sending.text, notes: [], sending };
  const edited = { ...followUp, videos: ['memory only'] };
  writeDraft(storage, 'a', { ...pending, followUp: edited }, 1);
  assert.equal(storage.getItem(DRAFTS_KEY)?.includes('memory only'), false);
  writeDraft(storage, 'b', { text: 'other', notes: [] }, 2);
  assert.deepEqual(readDrafts(storage).a, { ...pending, followUp, at: 1 });
  const unconfirmed = [{ ...pending, images: ['memory only'] }];
  writeDraft(storage, 'a', { text: '', notes: [], unconfirmed }, 3);
  assert.deepEqual(readDrafts(storage).a, { text: '', notes: [], unconfirmed: [pending], at: 3 });
  writeDraft(storage, 'a', followUp, 4);
  assert.deepEqual(readDrafts(storage).a, { ...followUp, at: 4 });
});

test('a recalled message survives saving again after an attachment-only send lost its bytes on reload', () => {
  const storage = memory();
  const followUp = { text: 'recalled', notes: [] };
  const pending = { text: '', notes: [], sending: { text: '', after: null }, images: [{}], followUp };
  writeDraft(storage, 'a', pending, 1);
  const saved = readDrafts(storage).a;
  assert.equal(storedDraftKeys(storage).has('a'), true);
  writeDraft(storage, 'a', saved, 2);
  assert.deepEqual(readDrafts(storage).a.followUp, followUp);
});

test('only a valid pending send can carry a separate recalled draft', () => {
  const body = { text: 'primary', notes: [], at: 1 };
  const sending = { text: body.text, after: null };
  const followUp = { text: 'recalled', notes: [] };
  for (const [fields, expected] of [
    [{}, body],
    [{ sending }, { ...body, sending }],
    [{ followUp }, body],
    [{ unconfirmed: [null, { ...body, sending: 'broken' }] }, body],
    [{ sending: 'broken', followUp }, body],
    [{ sending, followUp: { text: 3 } }, { ...body, sending }],
  ]) {
    const storage = memory({ [DRAFTS_KEY]: JSON.stringify({ a: { ...body, ...fields } }) });
    assert.deepEqual(readDrafts(storage).a, expected);
  }
});

test('a noted passage keeps its file and the conversation it came from', () => {
  const s = memory();
  const note = { quote: 'q', comment: '', file: 'a.md', source: { threadId: 'th', turnId: 'turn' } };
  writeDraft(s, 't1', { text: '', notes: [note] }, 1);
  assert.deepEqual(readDrafts(s).t1.notes, [note]);
});

test('hasDraftContent and storedDraftKeys track non-empty drafts by host key', () => {
  assert.equal(hasDraftContent(null), false);
  assert.equal(hasDraftContent({ text: '   ', notes: [] }), false);
  assert.equal(hasDraftContent({ text: 'hello', notes: [] }), true);
  assert.equal(hasDraftContent({ text: '', notes: [{ quote: 'q', comment: '' }] }), true);
  assert.equal(hasDraftContent({ text: '', notes: [], images: [{}] }), true);
  assert.equal(hasDraftContent({ text: '', notes: [], videos: [{}] }), true);
  assert.equal(hasDraftContent({ text: '', notes: [], mentions: [{}] }), true);
  assert.equal(hasDraftContent({ text: '', notes: [], references: [{}] }), true);

  assert.equal(threadDraftKey('t1'), 't1');
  assert.equal(threadDraftKey('t1', null), 't1');
  assert.equal(threadDraftKey('t1', 'remote'), 'host:remote:t1');

  const s = memory({
    [DRAFTS_KEY]: JSON.stringify({
      empty: { text: '   ', notes: [], at: 1 },
      t1: { text: 'unsent', notes: [], at: 2 },
      'host:remote:t2': { text: '', quote: 'passage', at: 3 },
    }),
  });
  assert.deepEqual([...storedDraftKeys(s)].sort(), ['host:remote:t2', 't1']);
});
