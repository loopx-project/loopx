import { test } from 'node:test';
import assert from 'node:assert/strict';
import { takeoverMention } from '../src/components/Composer';

test('one local instance brought in with @ takes over only while the thread is out of plan', () => {
  const agent = { id: 'claude2', label: 'Claude Code 2', kind: 'agent' } as const;
  assert.equal(takeoverMention([agent], true, 'claude3'), agent);
  assert.equal(takeoverMention([agent], false, 'claude3'), null, 'a working lead is sent work as before');
  assert.equal(takeoverMention([agent, { id: 'pi', label: 'pi', kind: 'agent' }], true, 'claude3'), null);
  assert.equal(takeoverMention([{ id: 'm', label: 'worker', kind: 'member' }], true, 'claude3'), null);
  assert.equal(takeoverMention([{ ...agent, host: 'box' }], true, 'claude3'), null);
  assert.equal(takeoverMention([agent], true, 'claude2'), null, 'not the stranded instance itself');
  assert.equal(takeoverMention([], true), null);
});
