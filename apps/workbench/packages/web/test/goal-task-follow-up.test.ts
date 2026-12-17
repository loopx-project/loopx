import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createFollowUpTurnIds } from '../src/components/GoalTaskConversation';

test('follow-up retries reuse a client turn id only for identical unresolved text', () => {
  let seq = 0;
  const ids = createFollowUpTurnIds(() => `turn-${++seq}`);
  const original = ids.forText('Same follow-up');
  assert.equal(ids.forText('Same follow-up'), original, 'same-text retry is idempotent');
  assert.notEqual(ids.forText('Edited follow-up'), original, 'edited text cannot be swallowed by the old dedup key');
  assert.equal(ids.forText('Same follow-up'), original, 'returning to unresolved text still reuses its id');
  ids.accepted('Same follow-up');
  assert.notEqual(ids.forText('Same follow-up'), original, 'an accepted message starts a new Turn on the next send');
});
