import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  EMPTY_NOTE_EDIT,
  applyNoteComment,
  beginNoteEdit,
  cancelNoteEditSession,
  classifyNoteEditKey,
  commitNoteEditSession,
  type DraftNote,
} from '../src/components/draft-notes.js';
import { withNotes } from '../src/timeline.js';

const keyEvent = (key: string, isComposing = false, keyCode = 0) => ({
  key,
  nativeEvent: { isComposing, keyCode },
}) as Parameters<typeof classifyNoteEditKey>[0];

const sampleNotes = (): DraftNote[] => [
  { id: 'n-text-empty', quote: '第一段划词文本', comment: '' },
  { id: 'n-file', quote: 'const x = 1;', file: 'src/index.ts', comment: '旧文件说明' },
  { id: 'n-image', quote: '', comment: '旧图片说明', image: { kind: 'file', path: 'shots/a.png' } },
];

test('all note types (text, file, image, including empty comment) can begin editing', () => {
  for (const target of sampleNotes()) {
    const res = beginNoteEdit(sampleNotes(), EMPTY_NOTE_EDIT, target.id);
    assert.equal(res.changed, false);
    assert.deepEqual(res.session, {
      id: target.id,
      comment: target.comment,
      canceled: false,
      composing: false,
    });
  }
});

test('applyNoteComment fills empty comments, trims whitespace, clears to empty, and ignores no-op edits', () => {
  const initial = sampleNotes();

  const added = applyNoteComment(initial, 'n-text-empty', '  补写说明  ');
  assert.equal(added.changed, true);
  assert.equal(added.notes[0]!.comment, '补写说明');

  const unchanged = applyNoteComment(added.notes, 'n-text-empty', '补写说明');
  assert.equal(unchanged.changed, false);

  const cleared = applyNoteComment(added.notes, 'n-file', '   ');
  assert.equal(cleared.changed, true);
  assert.equal(cleared.notes[1]!.comment, '');

  const missing = applyNoteComment(cleared.notes, 'does-not-exist', 'hello');
  assert.equal(missing.changed, false);
});

test('Escape cancels editing without persisting on the subsequent blur event', () => {
  const initial = sampleNotes();
  const started = beginNoteEdit(initial, EMPTY_NOTE_EDIT, 'n-text-empty');
  const dirty = { ...started.session, comment: '应该被放弃的草稿' };

  const canceled = cancelNoteEditSession(dirty);
  assert.deepEqual(canceled, { id: null, comment: '', canceled: true, composing: false });

  const afterBlur = commitNoteEditSession(initial, canceled, 'n-text-empty');
  assert.equal(afterBlur.changed, false);
  assert.equal(afterBlur.notes[0]!.comment, '');
  assert.deepEqual(afterBlur.session, { id: null, comment: '', canceled: true, composing: false });

  const forcedCancel = commitNoteEditSession(initial, { ...dirty, canceled: true });
  assert.equal(forcedCancel.changed, false);
  assert.equal(forcedCancel.notes[0]!.comment, '');
  assert.deepEqual(forcedCancel.session, EMPTY_NOTE_EDIT);

  const next = beginNoteEdit(initial, canceled, 'n-file');
  assert.equal(next.session.canceled, false);
  assert.equal(next.session.id, 'n-file');
});

test('switching directly from note A to note B commits A before opening B', () => {
  const initial = sampleNotes();
  const startedA = beginNoteEdit(initial, EMPTY_NOTE_EDIT, 'n-text-empty');
  const editedA = { ...startedA.session, comment: 'A 的最新说明' };

  const switchedToB = beginNoteEdit(initial, editedA, 'n-file');
  assert.equal(switchedToB.changed, true);
  assert.equal(switchedToB.notes[0]!.comment, 'A 的最新说明');
  assert.deepEqual(switchedToB.session, {
    id: 'n-file',
    comment: '旧文件说明',
    canceled: false,
    composing: false,
  });

  const staleBlurA = commitNoteEditSession(switchedToB.notes, switchedToB.session, 'n-text-empty');
  assert.equal(staleBlurA.changed, false);
  assert.equal(staleBlurA.session, switchedToB.session);
});

test('committing on direct Send flushes active edit into outgoing [注释 N] message', () => {
  const initial = sampleNotes();
  const started = beginNoteEdit(initial, EMPTY_NOTE_EDIT, 'n-text-empty');
  const dirty = { ...started.session, comment: '发送前刚改完' };

  const flushed = commitNoteEditSession(initial, dirty);
  assert.equal(flushed.changed, true);
  assert.deepEqual(flushed.session, EMPTY_NOTE_EDIT);
  const outgoing = withNotes(flushed.notes, '正文');
  assert.match(outgoing, /\[注释 1\]\n> 第一段划词文本\n评论：发送前刚改完/);
});

test('Enter commits and blur saves when not composing, while IME blocks Enter and Escape', () => {
  assert.equal(classifyNoteEditKey(keyEvent('Enter', false, 13), false), 'commit');
  assert.equal(classifyNoteEditKey(keyEvent('Escape', false, 27), false), 'cancel');
  assert.equal(classifyNoteEditKey(keyEvent('Enter', true, 13), false), 'ignore');
  assert.equal(classifyNoteEditKey(keyEvent('Enter', false, 229), false), 'ignore');
  assert.equal(classifyNoteEditKey(keyEvent('Enter', false, 13), true), 'ignore');
  assert.equal(classifyNoteEditKey(keyEvent('Escape', true, 27), false), 'ignore');
  assert.equal(classifyNoteEditKey(keyEvent('Escape', false, 229), false), 'ignore');
  assert.equal(classifyNoteEditKey(keyEvent('Escape', false, 27), true), 'ignore');
  assert.equal(classifyNoteEditKey(keyEvent('a', false, 65), false), 'ignore');
});

test('editing a note deleted mid-edit resets cleanly to EMPTY_NOTE_EDIT', () => {
  const initial = sampleNotes();
  const started = beginNoteEdit(initial, EMPTY_NOTE_EDIT, 'n-file');
  const withoutFile = initial.filter((n) => n.id !== 'n-file');
  const res = beginNoteEdit(withoutFile, started.session, 'n-file');
  assert.deepEqual(res.session, EMPTY_NOTE_EDIT);
  assert.equal(res.changed, false);
});
