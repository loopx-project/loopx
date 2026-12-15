import { test } from 'node:test';
import assert from 'node:assert/strict';
import { editMemberMention, memberMentions, mentionAt } from '../src/mentions.js';

test('mentions follow the caret in an existing draft and preserve surrounding text', () => {
  for (const [text, caret, expected] of [
    ['@ 另外，请审查方案', 1, ' 另外，请审查方案'],
    ['前文 @cl 后文', 6, '前文  后文'],
    ['前文\n@cl 后文', 6, '前文\n 后文'],
    ['@请审查方案', 1, '请审查方案'],
    ['前文 @claude', 10, '前文 '],
  ] as const) {
    const match = mentionAt(text, caret);
    assert.ok(match, text);
    assert.equal(text.slice(0, match.start) + text.slice(match.end), expected);
  }
  assert.deepEqual(mentionAt('@claude 后文', 3), { start: 0, end: 3, query: 'cl' });
});

test('email addresses, selected text and a caret outside the mention do not open suggestions', () => {
  assert.equal(mentionAt('mail a@b', 8), null);
  assert.equal(mentionAt('@claude 后文', 10), null);
  assert.equal(mentionAt('@claude', 1, 7), null);
  assert.equal(mentionAt('@', 0), null);
});

test('Goal member edits preserve unselected text and never activate a quoted address', () => {
  const quote = '> Ask @review\n> @layout\n\n';
  const body = quote + 'Ask @re for evidence';
  assert.deepEqual([...memberMentions(quote)], []);
  const edit = editMemberMention(body, 'review', mentionAt(body, quote.length + 7));
  assert.equal(edit.text, quote + 'Ask @review for evidence');
  assert.deepEqual([...memberMentions(edit.text).keys()], ['review']);
  assert.equal(edit.text.slice(edit.caret), ' for evidence');
  const both = editMemberMention(edit.text, 'layout', null);
  assert.deepEqual([...memberMentions(both.text).keys()], ['review', 'layout']);
  const one = editMemberMention(both.text, 'review', null);
  assert.equal(one.text, quote + 'Ask for evidence @layout ');
  const same = editMemberMention(one.text + '@l', 'layout', mentionAt(one.text + '@l', one.text.length + 2));
  assert.equal(same.text, one.text);
});
