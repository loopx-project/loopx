import { test } from 'node:test';
import assert from 'node:assert/strict';
import { formatSpanDuration } from '../src/components/GoalResearchTimeline';

const span = (ms: number) => formatSpanDuration(0, ms);

test('a research span that rounds up carries into the next unit', () => {
  assert.equal(span(59_600), '1m');
  assert.equal(span(59.6 * 60_000), '1.0h');
  assert.equal(span(47.97 * 3_600_000), '2.0d');
});

test('research spans clear of a unit boundary read as before', () => {
  assert.equal(span(0), '0s');
  assert.equal(span(-5), '0s');
  assert.equal(span(42_400), '42s');
  assert.equal(span(60_000), '1m');
  assert.equal(span(25 * 60_000), '25m');
  assert.equal(span(3_600_000), '1.0h');
  assert.equal(span(2.25 * 3_600_000), '2.3h');
  assert.equal(span(48 * 3_600_000), '2.0d');
  assert.equal(span(80 * 3_600_000), '3.3d');
});
