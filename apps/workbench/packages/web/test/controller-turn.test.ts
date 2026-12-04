import assert from 'node:assert/strict';
import { test } from 'node:test';
import { suppressOrdinaryActionSheet } from '../src/loopx/controller-turn.js';
import type { ControllerTurn } from '../src/loopx/launch.js';

const sampleTurn: ControllerTurn = {
  goalId: 'goal-1',
  agentId: 'codex-1',
  turnKey: 'turn-1',
  status: 'in_progress',
  inputEnabled: true,
  calls: [{ sequence: 1, role: 'worker', returned: false }],
};

test('ordinary ActionSheet is suppressed while discovering, attached to C1 Controller, or unavailable', () => {
  assert.equal(suppressOrdinaryActionSheet({ discovering: false, turn: null, unavailable: false }), false);
  assert.equal(suppressOrdinaryActionSheet({ discovering: true, turn: null, unavailable: false }), true);
  assert.equal(suppressOrdinaryActionSheet({ discovering: false, turn: sampleTurn, unavailable: false }), true);
  assert.equal(suppressOrdinaryActionSheet({ discovering: false, turn: null, unavailable: true }), true);
  assert.equal(suppressOrdinaryActionSheet({ discovering: false, turn: sampleTurn, unavailable: true }), true);
});
