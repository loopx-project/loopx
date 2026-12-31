import { test } from 'node:test';
import assert from 'node:assert/strict';
import { durationLabel } from '../src/components/TracePanel.js';

test('trace durations read as before for values clear of a unit boundary', () => {
  assert.equal(durationLabel(850), '850ms');
  assert.equal(durationLabel(4_200), '4.2s');
  assert.equal(durationLabel(185_000), '3m 05s');
  assert.equal(durationLabel(2 * 3_600_000 + 5 * 60_000), '2h 5m');
});

test('trace durations carry a rounded-up remainder into the next unit', () => {
  // Rounding the remainder on its own left "60" in the smaller unit.
  assert.equal(durationLabel(59_960), '1m 00s');
  assert.equal(durationLabel(119_600), '2m 00s');
  assert.equal(durationLabel(3_599_700), '1h 0m');
});
