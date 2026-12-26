import { test } from 'node:test';
import assert from 'node:assert/strict';
import { durationMsLabel } from '../src/components/SessionStats';

test('session stats: durations round before they are split into units', () => {
  assert.equal(durationMsLabel(4_250), '4.3 秒');
  assert.equal(durationMsLabel(1_407_594), '23 分 28 秒');
  assert.equal(durationMsLabel(59_700), '1 分 0 秒');
  assert.equal(durationMsLabel(119_700), '2 分 0 秒');
  assert.equal(durationMsLabel(3_599_700), '1 小时 0 分 0 秒');
  assert.equal(durationMsLabel(3_659_700), '1 小时 1 分 0 秒');
});
