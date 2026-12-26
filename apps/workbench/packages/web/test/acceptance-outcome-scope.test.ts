import assert from 'node:assert/strict';
import test from 'node:test';
import { parseContract, resolveAcceptanceTreeView } from '../src/loopx/acceptance.js';

function outcome(id: string, status: string, description = 'Export opens') {
  return { id, requirements: [{ id: 'export', description, status }] };
}
const checked = {
  outcome_id: 'tour', revision: 2, digest: 'current', status: 'accepted',
  criteria: [{ id: 'export', description: 'Export opens' }],
  verification: { operation_id: 'check', contract_revision: 2, contract_digest: 'current',
    todo_id: null, results: [{ criterion_id: 'export', passed: true }] },
};
function view(outcomes: unknown[], checks: object = {}) {
  return resolveAcceptanceTreeView(parseContract({ ...checks, outcome_requirements: { outcomes } }))!;
}

test('one configured check cannot verify an identically named requirement in another outcome', () => {
  const tour = outcome('tour', 'accepted'), book = outcome('book', 'unverified');
  for (const pair of [[tour, book], [book, tour]]) {
    const tree = view(pair, checked);
    assert.equal(tree.milestoneStatus, 'cold_start_ready');
    assert.deepEqual(tree.gates.map(g => g.verdict), ['passed', 'unverified']);
    assert.equal(tree.gates[0].id, 'export');
    assert.match(tree.gates[1].title, /book/);
    assert.equal(new Set(tree.gates.map(g => g.id)).size, 2);
  }
});

test('outcome-only gate identities survive order changes and different verdicts', () => {
  const tour = outcome('tour', 'accepted'), book = outcome('book', 'failed');
  const gates = view([tour, book]).gates;
  assert.deepEqual(gates.map(g => g.verdict), ['passed', 'failed']);
  assert.equal(new Set(gates.map(g => g.id)).size, 2);
  assert.deepEqual(view([book, tour]).gates.reverse(), gates);
  assert.equal(view([tour]).gates[0].id, 'export');
});

test('a missing binding or changed requirement leaves a separate gap', () => {
  const row = outcome('tour', 'unverified');
  for (const checks of [{ ...checked, outcome_id: undefined }, { ...checked, outcome_id: 'other' }]) {
    assert.deepEqual(view([row], checks).gates.map(g => g.verdict), ['passed', 'unverified']);
  }
  assert.deepEqual(view([outcome('tour', 'unverified', 'Export prints')], checked).gates.map(g => g.verdict),
    ['passed', 'unverified']);
});

test('a matching row needs current check evidence and current outcome coverage to pass', () => {
  const gates = (state: string, check: object) => view([outcome('tour', state)], check).gates.map(g => g.verdict);
  assert.deepEqual(gates('accepted', checked), ['passed']);
  assert.deepEqual(gates('unverified', checked), ['unverified']);
  assert.deepEqual(gates('accepted', { ...checked, revision: 3 }), ['unverified']);
  assert.deepEqual(gates('failed', { ...checked, status: 'failed', verification: { ...checked.verification,
    results: [{ criterion_id: 'export', passed: false }] } }), ['failed']);
});

test('native tree takes precedence over fallback requirements', () => {
  const tree = view([outcome('tour', 'accepted')], checked);
  const contract = parseContract({ outcome_requirements: { outcomes: [outcome('book', 'failed')] } })!;
  assert.equal(resolveAcceptanceTreeView({ ...contract, acceptanceTree: tree }), tree);
});
