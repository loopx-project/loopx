import { test } from 'node:test';
import assert from 'node:assert/strict';
import { tokenLabel } from '../src/components/TracePanel.js';
import { usageSummary } from '../src/timeline.js';

test('trace token counts read as before for values clear of a unit boundary', () => {
  assert.equal(tokenLabel(850), '850');
  assert.equal(tokenLabel(1_234), '1.2K');
  assert.equal(tokenLabel(34_000), '34K');
  assert.equal(tokenLabel(1_100_000), '1.1M');
});

test('trace token counts carry a rounded-up value into the next unit', () => {
  // Rounding inside the smaller unit left "1000K" next to "1.0M".
  assert.equal(tokenLabel(999_600), '1.0M');
  assert.equal(tokenLabel(9_960), '10K');
});

test('the context meter carries a rounded-up count into millions', () => {
  assert.equal(usageSummary({ used: 999_600, size: 1_000_000 }).detail, '上下文已用 1.0M / 1.0M');
  assert.equal(usageSummary({ used: 999_400, size: 1_000_000 }).detail, '上下文已用 999k / 1.0M');
});
