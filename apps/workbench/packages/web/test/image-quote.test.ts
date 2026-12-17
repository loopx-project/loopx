import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readDrafts, writeDraft } from '../src/drafts';
import { parseReferenceDraft, referenceDraftPreview } from '../src/reference-drafts';
import { formatNoteImage, noteImageKey, noteImageLabel, parseNoteImage, splitNotes, withNotes, type Note } from '../src/timeline';

function memoryStorage() {
  const map = new Map<string, string>();
  return {
    getItem: (k: string) => map.get(k) ?? null,
    setItem: (k: string, v: string) => { map.set(k, v); },
  };
}

test('withNotes and splitNotes round-trip file, attachment, URL, and mixed text/image notes', () => {
  const attId = '11111111-2222-3333-4444-555555555555';
  const notes: Note[] = [
    { quote: '', comment: '等待时长口径需要核对', image: { kind: 'file', path: 'docs/metrics/overview-q4.png' } },
    { quote: '共计六项指标不变', comment: '' },
    { quote: '', comment: '', image: { kind: 'attachment', id: attId } },
    { quote: '', comment: '参考配色', image: { kind: 'url', url: 'https://example.com/shots/chart.png' } },
  ];

  const wire = withNotes(notes, '请结合这几处一起核对');
  assert.ok(wire.includes('[注释 1]\n图片：docs/metrics/overview-q4.png\n评论：等待时长口径需要核对'));
  assert.ok(wire.includes(`[注释 3]\n图片：attachment:${attId}`));
  assert.ok(!wire.includes('[注释 1]\n>'), 'image-only notes do not emit empty blockquote lines');

  const parsed = splitNotes(wire);
  assert.equal(parsed.body, '请结合这几处一起核对');
  assert.deepEqual(parsed.notes, notes);
});

test('image note helpers classify, key, and label image refs consistently', () => {
  const attId = '11111111-2222-3333-4444-555555555555';
  assert.deepEqual(parseNoteImage('docs/a.png'), { kind: 'file', path: 'docs/a.png' });
  assert.deepEqual(parseNoteImage(`attachment:${attId}`), { kind: 'attachment', id: attId });
  assert.deepEqual(parseNoteImage('https://example.com/dir/pic%201.png'), { kind: 'url', url: 'https://example.com/dir/pic%201.png' });
  assert.equal(parseNoteImage('   '), undefined);

  assert.equal(formatNoteImage({ kind: 'attachment', id: attId }), `attachment:${attId}`);
  assert.equal(noteImageKey({ kind: 'file', path: 'a.png' }), 'file:a.png');
  assert.equal(noteImageLabel({ kind: 'file', path: 'docs/metrics/overview.png' }, '图片'), 'overview.png');
  assert.equal(noteImageLabel({ kind: 'attachment', id: attId }, '图片'), '图片');
  assert.equal(noteImageLabel({ kind: 'url', url: 'https://example.com/dir/pic%201.png' }, '图片'), 'pic 1.png');
});

test('draft storage persists quoted image notes across reload and drops malformed image payloads', () => {
  const storage = memoryStorage();
  const attId = '11111111-2222-3333-4444-555555555555';
  writeDraft(storage, 'thread-1', {
    text: '帮我看一下',
    notes: [
      { quote: '', comment: '左下角按钮', image: { kind: 'file', path: 'docs/a.png' } },
      { quote: '', comment: '', image: { kind: 'attachment', id: attId } },
    ],
  }, 1000);

  const loaded = readDrafts(storage);
  assert.deepEqual(loaded['thread-1']?.notes, [
    { quote: '', comment: '左下角按钮', image: { kind: 'file', path: 'docs/a.png' } },
    { quote: '', comment: '', image: { kind: 'attachment', id: attId } },
  ]);

  // Malformed URL scheme is stripped on read
  storage.setItem('calli.drafts', JSON.stringify({
    'thread-2': { text: '', at: 2000, notes: [{ quote: '', comment: '', image: { kind: 'url', url: 'javascript:alert(1)' } }] },
  }));
  assert.deepEqual(readDrafts(storage)['thread-2']?.notes, [{ quote: '', comment: '' }]);
});

test('parseReferenceDraft and referenceDraftPreview preserve and summarize image notes', () => {
  const wire = withNotes(
    [{ quote: '', comment: '看这里', image: { kind: 'file', path: 'docs/overview.png' } }],
    '麻烦核对',
  );
  const parsed = parseReferenceDraft(wire);
  assert.equal(parsed.notes.length, 1);
  assert.deepEqual(parsed.notes[0].image, { kind: 'file', path: 'docs/overview.png' });
  assert.equal(referenceDraftPreview(wire), 'overview.png · 看这里 · 麻烦核对');
});
