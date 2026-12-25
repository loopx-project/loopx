import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  addNoteWithImages,
  applyNoteComment,
  removeDraftImage,
  removeDraftNote,
  resolveDraftNotesForSend,
  type DraftNote,
} from '../src/components/draft-notes.js';
import {
  MAX_NOTE_IMAGES,
  classifyNoteFiles,
  estimateCommentHeight,
  extractClipboardFiles,
  noteAllowsImages,
} from '../src/components/SelectionMenu.js';
import type { PreparedImage } from '../src/images.js';
import { parseReferenceDraft } from '../src/reference-drafts.js';
import {
  formatNoteAttachedImages,
  parseNoteAttachedImages,
  splitNotes,
  withNotes,
  type Note,
} from '../src/timeline.js';

const img = (id: string, name = `${id}.png`): PreparedImage => ({
  id,
  name,
  data: `data-${id}`,
  mimeType: 'image/png',
  previewUrl: `blob:mock/${id}`,
});

const file = (name: string, type: string) => new File(['x'], name, { type });

test('withNotes and splitNotes round-trip attachedImages losslessly with all other note fields', () => {
  const notes: Note[] = [
    {
      quote: '第一处问题',
      comment: '对齐错位',
      file: 'packages/web/src/App.tsx',
      attachedImages: [1, 2],
      source: { threadId: 'T-old', turnId: 'U-1', elsewhere: true },
    },
    {
      quote: '第二处问题',
      comment: '',
      attachedImages: [3],
    },
    {
      quote: '',
      comment: '只附图不引文字',
      image: { kind: 'file', path: 'shots/base.png' },
      attachedImages: [4],
    },
    {
      quote: '无附图注释',
      comment: '保持原样',
    },
  ];

  const wire = withNotes(notes, '请逐条核对');
  assert.ok(wire.includes('[注释 1]\n文件：packages/web/src/App.tsx\n附图：图片 1、图片 2\n来源：'));
  assert.ok(wire.includes('[注释 2]\n附图：图片 3\n> 第二处问题'));
  assert.ok(wire.includes('[注释 3]\n图片：shots/base.png\n附图：图片 4\n评论：只附图不引文字'));
  assert.ok(!wire.includes('[注释 4]\n附图：'));

  const parsed = splitNotes(wire);
  assert.equal(parsed.body, '请逐条核对');
  assert.deepEqual(parsed.notes, notes);

  const refParsed = parseReferenceDraft(wire);
  assert.equal(refParsed.text, '请逐条核对');
  assert.deepEqual(refParsed.notes[0]!.attachedImages, [1, 2]);
  assert.deepEqual(refParsed.notes[1]!.attachedImages, [3]);
});

test('formatNoteAttachedImages and parseNoteAttachedImages fail closed on malformed, duplicate, or out-of-range lines', () => {
  assert.equal(formatNoteAttachedImages([1]), '图片 1');
  assert.equal(formatNoteAttachedImages([1, 2, 3]), '图片 1、图片 2、图片 3');

  // Strict whole-line fail-closed: any invalid token, duplicate, 0, leading zero, empty part, or > 9999 returns undefined.
  assert.equal(parseNoteAttachedImages('图片 3、图片 1、图片 1、无效、图片 0'), undefined);
  assert.equal(parseNoteAttachedImages('图片 1、图片 1'), undefined);
  assert.equal(parseNoteAttachedImages('图片 0'), undefined);
  assert.equal(parseNoteAttachedImages('图片 01'), undefined);
  assert.equal(parseNoteAttachedImages('图片 10000'), undefined);
  assert.equal(parseNoteAttachedImages('图片 1、'), undefined);
  assert.equal(parseNoteAttachedImages('   '), undefined);
  assert.equal(parseNoteAttachedImages('abc'), undefined);

  // Valid unsorted lines normalize cleanly to sorted ascending order.
  assert.deepEqual(parseNoteAttachedImages('图片 3、图片 1'), [1, 3]);
  assert.deepEqual(parseNoteAttachedImages('图片2, 图片 4'), [2, 4]);
  assert.deepEqual(parseNoteAttachedImages('图片 9999'), [9999]);

  // Malformed protocol line must fail closed and not leak into message body.
  const parsed = splitNotes('[注释 1]\n附图：invalid\n> 引用\n\n正文');
  assert.deepEqual(parsed.notes, [{ quote: '引用', comment: '' }]);
  assert.equal(parsed.body, '正文');

  // Unsorted / duplicate / out-of-range attachedImages are normalized on serialization.
  const wire = withNotes([{ quote: 'q', comment: '', attachedImages: [3, 1, 1, 0, -2, 10000] }], '');
  assert.equal(wire, '[注释 1]\n附图：图片 1、图片 3\n> q');
});

test('SelectionMenu helpers enforce image-only filter, MAX_NOTE_IMAGES=4 cap, clipboard fallback, dynamic height, and imagesEnabled gate', () => {
  assert.equal(MAX_NOTE_IMAGES, 4);

  const onlyText = classifyNoteFiles([file('a.txt', 'text/plain')], 0);
  assert.equal(onlyText.accepted.length, 0);
  assert.ok(onlyText.error);

  const mixed = classifyNoteFiles([file('a.png', 'image/png'), file('b.pdf', 'application/pdf')], 0);
  assert.equal(mixed.accepted.length, 1);
  assert.equal(mixed.accepted[0]!.name, 'a.png');
  assert.ok(mixed.error);

  const overflow = classifyNoteFiles(
    [file('1.png', 'image/png'), file('2.png', 'image/png'), file('3.png', 'image/png')],
    2,
    0,
  );
  assert.equal(overflow.accepted.length, 2);
  assert.deepEqual(overflow.accepted.map((f) => f.name), ['1.png', '2.png']);
  assert.ok(overflow.error);

  const full = classifyNoteFiles([file('x.png', 'image/png')], 3, 1);
  assert.equal(full.accepted.length, 0);
  assert.ok(full.error);

  // Clipboard helper: falls back to items, ignores non-file text pastes.
  const png = file('clip.png', 'image/png');
  assert.deepEqual(extractClipboardFiles({ files: [png] as unknown as FileList, items: [] as unknown as DataTransferItemList }), [png]);
  assert.deepEqual(
    extractClipboardFiles({
      files: [] as unknown as FileList,
      items: [
        { kind: 'string', getAsFile: () => null },
        { kind: 'file', getAsFile: () => png },
      ] as unknown as DataTransferItemList,
    }),
    [png],
  );
  assert.deepEqual(
    extractClipboardFiles({
      files: [] as unknown as FileList,
      items: [{ kind: 'string', getAsFile: () => null }] as unknown as DataTransferItemList,
    }),
    [],
  );

  const baseH = estimateCommentHeight(0, false);
  assert.ok(estimateCommentHeight(1, false) > baseH);
  assert.ok(estimateCommentHeight(1, true) > estimateCommentHeight(1, false));

  // Gate checks: explicit prop false or ancestor data-note-images="false" hides image upload UI.
  const disabledEl = {
    closest: (selector: string) => selector === '[data-note-images]'
      ? { getAttribute: (attr: string) => attr === 'data-note-images' ? 'false' : null }
      : null,
  } as unknown as Element;
  const enabledEl = {
    closest: (selector: string) => selector === '[data-note-images]'
      ? { getAttribute: (attr: string) => attr === 'data-note-images' ? 'true' : null }
      : null,
  } as unknown as Element;
  assert.equal(noteAllowsImages(disabledEl, true), false);
  assert.equal(noteAllowsImages(enabledEl, true), true);
  assert.equal(noteAllowsImages(enabledEl, false), false);
  assert.equal(noteAllowsImages(null, true), true);
});

test('note-image binding merges images, handles multiple notes, overflow, and StrictMode idempotency', () => {
  const a = img('a');
  const b = img('b');
  const c = img('c');
  const standalone = img('s');

  // Note 1 brings [a, b] on top of an existing standalone image [s].
  const step1 = addNoteWithImages([], [standalone], {
    id: 'n1',
    quote: '第一段',
    comment: '看这两张',
    pendingImages: [a, b],
  });
  assert.equal(step1.addedNote, true);
  assert.equal(step1.droppedCount, 0);
  assert.deepEqual(step1.images.map((i) => i.id), ['s', 'a', 'b']);
  assert.deepEqual(step1.notes[0]!.attachedImageIds, ['a', 'b']);
  assert.equal('pendingImages' in step1.notes[0]!, false);

  // Duplicate delivery (StrictMode double effect) is ignored cleanly.
  const dup = addNoteWithImages(step1.notes, step1.images, {
    id: 'n1',
    quote: '第一段',
    comment: '看这两张',
    pendingImages: [a, b],
  });
  assert.equal(dup.addedNote, false);
  assert.equal(dup.images.length, 3);
  assert.equal(dup.rejectedUrls.length, 0);

  // Note 2 brings [c] (image-only comment allowed).
  const step2 = addNoteWithImages(step1.notes, step1.images, {
    id: 'n2',
    quote: '第二段',
    comment: '',
    pendingImages: [c],
  });
  assert.deepEqual(step2.images.map((i) => i.id), ['s', 'a', 'b', 'c']);
  assert.deepEqual(step2.notes[1]!.attachedImageIds, ['c']);

  // Serialized wire format maps exact 1-based positions against final image order.
  const outgoing = withNotes(resolveDraftNotesForSend(step2.notes, step2.images), '请查看');
  assert.equal(
    outgoing,
    '[注释 1]\n附图：图片 2、图片 3\n> 第一段\n评论：看这两张\n\n[注释 2]\n附图：图片 4\n> 第二段\n\n请查看',
  );

  // Overflow beyond maxImages keeps the note itself and reports rejected URLs.
  const overflowNote = addNoteWithImages(step2.notes, step2.images, {
    id: 'n3',
    quote: '第三段',
    comment: '超限测试',
    pendingImages: [img('d'), img('e')],
  }, 5);
  assert.equal(overflowNote.addedNote, true);
  assert.equal(overflowNote.droppedCount, 1);
  assert.deepEqual(overflowNote.rejectedUrls, ['blob:mock/e']);
  assert.deepEqual(overflowNote.notes[2]!.attachedImageIds, ['d']);
});

test('deleting images/notes syncs bindings and editing comment preserves attached images', () => {
  const i1 = img('i1');
  const i2 = img('i2');
  const i3 = img('i3');
  const standalone = img('free');

  const notes: DraftNote[] = [
    { id: 'n1', quote: 'A', comment: '旧评论', attachedImageIds: ['i1', 'i2'] },
    { id: 'n2', quote: 'B', comment: '', attachedImageIds: ['i2', 'i3'] },
  ];
  const images = [i1, i2, i3, standalone];

  // Editing note 1 comment preserves attachedImageIds.
  const edited = applyNoteComment(notes, 'n1', '新评论');
  assert.equal(edited.changed, true);
  assert.deepEqual(edited.notes[0]!.attachedImageIds, ['i1', 'i2']);

  // Removing image i1 from bottom strip strips only i1 from note 1.
  const afterRemoveImg = removeDraftImage(edited.notes, images, 'i1');
  assert.equal(afterRemoveImg.removed?.id, 'i1');
  assert.deepEqual(afterRemoveImg.images.map((x) => x.id), ['i2', 'i3', 'free']);
  assert.deepEqual(afterRemoveImg.notes[0]!.attachedImageIds, ['i2']);
  assert.deepEqual(afterRemoveImg.notes[1]!.attachedImageIds, ['i2', 'i3']);

  // Removing note 2 deletes only i3 (exclusively bound); i2 stays because note 1 still references it, free stays.
  const afterRemoveNote = removeDraftNote(afterRemoveImg.notes, afterRemoveImg.images, 'n2');
  assert.deepEqual(afterRemoveNote.removedImages.map((x) => x.id), ['i3']);
  assert.deepEqual(afterRemoveNote.images.map((x) => x.id), ['i2', 'free']);
  assert.deepEqual(afterRemoveNote.notes.map((n) => n.id), ['n1']);

  // Outgoing numbers re-index to [1] for the remaining image.
  const resolved = resolveDraftNotesForSend(afterRemoveNote.notes, afterRemoveNote.images);
  assert.deepEqual(resolved[0]!.attachedImages, [1]);

  // Removing the last note removes its exclusively bound image i2, leaving standalone image untouched.
  const afterRemoveLast = removeDraftNote(afterRemoveNote.notes, afterRemoveNote.images, 'n1');
  assert.deepEqual(afterRemoveLast.removedImages.map((x) => x.id), ['i2']);
  assert.deepEqual(afterRemoveLast.images.map((x) => x.id), ['free']);
});
