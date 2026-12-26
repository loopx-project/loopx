import assert from 'node:assert/strict';
import test from 'node:test';
import { suggestedLesson } from '../src/loopx/squad.js';

test('lesson suggestions only import an explicit bounded artifact, never arbitrary output or a sibling field', () => {
  const take = (ref: string, text: string) => suggestedLesson([{ref, text}]);
  assert.equal(take('results.json', JSON.stringify({finding:'private',lesson:' check edges '})), 'check edges');
  assert.equal(take('proof/lesson.md', ' check both sides '), 'check both sides');
  assert.equal(take('lesson.txt', 'x'.repeat(601)), '');
  assert.equal(take('report.json', '{bad'), '');
  assert.equal(take('result.json', '{"lesson":["no"]}'), '');
  assert.equal(take('report.md', 'unrelated text'), '');
  assert.equal(take('report.json', '{"finding":"no lesson here"}'), '');
});
