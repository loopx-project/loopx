import { test } from 'node:test';
import assert from 'node:assert/strict';
import { selectEvidence } from '../src/worker-session-evidence.js';

function row(turn_index: number, compact_summary: string) {
  return { turn_index, compact_summary, session_ref: 'session', event_ref: 'event-' + turn_index };
}

const noise = Array.from({ length: 5 }, (_, i) => row(20 + i, 'retry AssertionError: 503'));
const question = 'compile sample 503';
const attempts = ['compile sample', 'failed', 'change flags', 'compile sample ', 'Error']
  .map((text, i) => row(i, text));

test('returns original rows in time order, preserving two failed attempts under ranking pressure', () => {
  const page = Object.freeze([...attempts, ...noise].reverse());
  const selected = selectEvidence(question, page);
  assert.deepEqual(selected, attempts);
  selected.forEach((item, i) => assert.equal(item, attempts[i]));
});

test('requires both failures, contiguous turns, exactly two occurrences and two relevant terms', () => {
  for (const page of [
    attempts.map(item => item.turn_index === 1 ? row(1, 'passed') : item),
    attempts.map(item => item.turn_index === 4 ? row(4, 'passed') : item),
    attempts.filter(item => item.turn_index !== 2),
    [...attempts, row(9, 'compile sample')],
  ]) assert.deepEqual(selectEvidence(question, [...page, ...noise]), noise);
  assert.deepEqual(selectEvidence('compile 503', [...attempts, ...noise]), noise);
});

test('neighbor scores cannot bridge missing turns and ties favor later turns', () => {
  const strong = row(1, 'retry AssertionError:');
  const later = [8, 9, 10, 11, 12].map(i => row(i, ''));
  assert.deepEqual(selectEvidence('', [strong, row(3, ''), ...later]), [strong, ...later.slice(1)]);
  const adjacent = row(2, '');
  assert.deepEqual(selectEvidence('', [strong, adjacent, ...later]), [strong, adjacent, ...later.slice(2)]);
});

test('rejects mixed sessions even when the foreign row would be outside the cap', () => {
  assert.deepEqual(selectEvidence('', []), []);
  assert.throws(() => selectEvidence('', [...noise, { ...row(1, ''), session_ref: 'other' }]), /single authorized/);
});

for (const [query, match, noise] of [
  ['quota ledger receipt', 'quota ledger receipt retained', 'unrelated record'],
  ['配额扣费回执', '配额扣费回执已经留存', '无关记录'],
]) {
  test(`keeps a matching early receipt before a recent tail: ${query}`, () => {
    const first = row(1, match);
    const tail = Array.from({ length: 5 }, (_, i) => row(i + 2, noise));
    const selected = selectEvidence(query, [first, ...tail]);
    assert.equal(selected.length, 5);
    assert.equal(selected[0], first);
    assert.deepEqual(selectEvidence(query, [row(1, noise), ...tail]), tail);
  });
}
