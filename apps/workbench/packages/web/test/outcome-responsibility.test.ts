import assert from 'node:assert/strict';
import test from 'node:test';
import { mergeAcceptanceReadback, parseAcceptanceReadback, readAcceptance, type Readback } from '../src/loopx/acceptance.js';

function reply() {
  const shared = { work: [{ todo_id: 'shared', status: 'done' }], requirements: [{ id: 'scope', status: 'unverified' }] };
  return {
    ok: true, goal_id: 'g', provider_revision: 'same',
    goal_acceptance_contract: { outcome_requirements: { current_lifetime: true, outcomes: [
      { ...shared, id: 'first', owner_agent_id: 'receiver', declaration_owner_agent_id: 'origin' },
      { ...shared, id: 'second', owner_agent_id: 'origin', owner_registration_missing: true },
    ] } },
    outcome_responsibility: [
      { agent_id: 'origin', registered_owner_of: [] as string[], missing_owner_of: ['second'], handoff_origin_of: ['first'] },
      { agent_id: 'receiver', registered_owner_of: ['first'], missing_owner_of: [] as string[], handoff_origin_of: [] as string[] },
    ],
  };
}

async function read(body: unknown) {
  const original = globalThis.fetch;
  globalThis.fetch = async url => {
    assert.equal(url, '/api/loopx/api/chat/goal-acceptance?goal_id=g');
    return Response.json(body);
  };
  try { return await readAcceptance(undefined, 'g'); } finally { globalThis.fetch = original; }
}

test('full GET keeps handoff origin and missing owner distinct even with a shared completed task', async () => {
  const first = await read(reply());
  assert.deepEqual(first.outcomeResponsibility?.byAgent.get('origin'), {
    registeredOwnerOf: [], missingOwnerOf: ['second'], handoffOriginOf: ['first'],
  });
  assert.deepEqual(first.outcomeResponsibility?.byOutcome.get('first'), {
    agentId: 'receiver', registrationMissing: false, handoffOrigin: 'origin',
  });
  assert.deepEqual(first.outcomeResponsibility?.byOutcome.get('second'), {
    agentId: 'origin', registrationMissing: true, handoffOrigin: null,
  });
  const changed = reply();
  const receiver = changed.outcome_responsibility[1];
  receiver.missing_owner_of = receiver.registered_owner_of;
  receiver.registered_owner_of = [];
  const outcomes = changed.goal_acceptance_contract.outcome_requirements.outcomes;
  Object.assign(outcomes[0], { owner_registration_missing: true });
  const next = await read(changed);
  assert.equal(mergeAcceptanceReadback(first, next).outcomeResponsibility?.byOutcome.get('first')?.registrationMissing, true);
  const current = { ...first, contract: { ...first.contract, acceptanceTree: { revision: 3 } } } as Readback;
  assert.equal(mergeAcceptanceReadback(current, next).outcomeResponsibility, undefined, 'no join across mixed tree reads');
  assert.equal(mergeAcceptanceReadback(current, next, { discardStaleRead: true }), current);
});

test('unknown or inconsistent responsibility never fabricates ownership or hides outcomes', async () => {
  const base = reply();
  const [source, receiver] = base.outcome_responsibility;
  for (const index of [
    undefined, null, [], [source], [source, receiver, receiver],
    [source, { ...receiver, registered_owner_of: ['first', 'first'] }],
    [source, { ...receiver, registered_owner_of: ['first', 'unknown'] }],
    [{ ...source, handoff_origin_of: [] }, receiver],
    [{ ...source, missing_owner_of: [], registered_owner_of: ['second'] }, receiver],
    [{ ...source, handoff_origin_of: 'first' }, receiver],
    [{ ...source, agent_id: 'elsewhere' }, receiver],
  ]) {
    const result = await read({ ...base, outcome_responsibility: index });
    assert.equal(result.outcomeResponsibility, undefined);
    assert.equal(result.contract?.outcomes.length, 2);
  }
  base.goal_acceptance_contract.outcome_requirements.current_lifetime = false;
  assert.equal((await read(base)).outcomeResponsibility, undefined);
  await assert.rejects(read({ ...base, goal_id: 'other' }), /another Goal/);
});

test('readback accepts observed empty sets and rejects malformed forward edges without a second fetch', () => {
  const empty = reply();
  empty.outcome_responsibility = [];
  empty.goal_acceptance_contract.outcome_requirements.outcomes = [];
  assert.equal(parseAcceptanceReadback('g', empty).outcomeResponsibility?.byAgent.size, 0);
  for (const change of [{ owner_agent_id: undefined }, { owner_registration_missing: null }, { id: 'second' }]) {
    const raw = reply();
    Object.assign(raw.goal_acceptance_contract.outcome_requirements.outcomes[0], change);
    assert.equal(parseAcceptanceReadback('g', raw).outcomeResponsibility, undefined);
  }
});

function transferred(claims: unknown) {
  const raw = reply();
  Object.assign(raw.goal_acceptance_contract.outcome_requirements.outcomes[0], {
    todo_ids: ['export', 'draft', 'shared'],
    work: [{ todo_id: 'export', status: 'open' }, { todo_id: 'draft', status: 'open' }, { todo_id: 'shared', status: 'done' }],
    handoff_claims: claims,
  });
  return raw;
}

test('a transferred outcome keeps foreign claims separate from owner and origin across roster refreshes', async () => {
  const absent = { todo_id: 'export', claimed_by: 'editor', owner_registration_missing: true };
  const peer = { todo_id: 'draft', claimed_by: 'reviewer' };
  const previous = await read(transferred([absent, peer]));
  const index = previous.outcomeResponsibility!;
  const claim = { outcomeId: 'first', todoId: 'export', claimedBy: 'editor', registrationMissing: true };
  assert.deepEqual(index.byOutcome.get('first')?.handoffClaims, [
    claim, { outcomeId: 'first', todoId: 'draft', claimedBy: 'reviewer' },
  ]);
  assert.deepEqual(index.byAgent.get('editor'), {
    registeredOwnerOf: [], missingOwnerOf: [], handoffOriginOf: [], handoffClaims: [claim],
  });
  assert.equal(index.byAgent.get('origin')?.handoffClaims, undefined);
  assert.equal(index.byOutcome.get('first')?.agentId, 'receiver');
  const returned = await read(transferred([{ todo_id: 'export', claimed_by: 'editor' }, peer]));
  const next = mergeAcceptanceReadback(previous, returned);
  assert.deepEqual(next.outcomeResponsibility?.byAgent.get('editor')?.handoffClaims, [
    { outcomeId: 'first', todoId: 'export', claimedBy: 'editor' },
  ]);
  assert.deepEqual(next.contract, previous.contract, 'roster refresh does not verify or complete work');
  assert.equal(mergeAcceptanceReadback(next, await read(transferred(undefined))).outcomeResponsibility?.byAgent.has('editor'), false);
});

test('invalid handoff evidence cannot create a claimant or erase the independently observed owner', () => {
  const valid = { todo_id: 'export', claimed_by: 'editor', owner_registration_missing: true };
  for (const claims of [
    null, valid, [valid, valid], [valid, { ...valid, claimed_by: 'other' }],
    [{ ...valid, todo_id: 'shared' }], [{ ...valid, todo_id: 'unknown' }],
    [{ ...valid, claimed_by: 'receiver' }], [{ ...valid, claimed_by: ' ' }],
    [{ ...valid, owner_registration_missing: 'true' }],
  ]) {
    const index = parseAcceptanceReadback('g', transferred(claims)).outcomeResponsibility!;
    assert.equal(index.byOutcome.get('first')?.agentId, 'receiver');
    assert.equal(index.byOutcome.get('first')?.handoffClaims, undefined);
    assert.equal(index.byAgent.has('editor'), false);
  }
});

test('shared work links each handoff once and a conflicting claimant wins in neither order', () => {
  const claim = { todo_id: 'export', claimed_by: 'editor', owner_registration_missing: true };
  const raw = transferred([claim]);
  const outcomes = raw.goal_acceptance_contract.outcome_requirements.outcomes;
  outcomes.push({ ...outcomes[0], id: 'third' });
  raw.outcome_responsibility[0].handoff_origin_of.push('third');
  raw.outcome_responsibility[1].registered_owner_of.push('third');
  const readIndex = () => parseAcceptanceReadback('g', raw).outcomeResponsibility!;
  assert.deepEqual(readIndex().byAgent.get('editor')?.handoffClaims?.map(c => c.outcomeId), ['first', 'third']);
  Object.assign(outcomes[2], { handoff_claims: [{ ...claim, claimed_by: 'other' }] });
  for (let i = 0; i < 2; i++) {
    outcomes.reverse();
    const index = readIndex();
    assert.equal(index.byAgent.has('editor'), false);
    assert.equal(index.byAgent.has('other'), false);
    assert.equal(index.byOutcome.get('first')?.handoffClaims, undefined);
    assert.equal(index.byOutcome.get('third')?.handoffClaims, undefined);
  }
});

test('missing ownership is independent of a foreign claim and never travels with a stale tree', () => {
  const raw = transferred([{ todo_id: 'export', claimed_by: 'origin', owner_registration_missing: true }]);
  const readIndex = () => parseAcceptanceReadback('g', raw);
  const current = readIndex();
  const member = current.outcomeResponsibility?.byAgent.get('origin');
  assert.deepEqual(member?.handoffClaims, [
    { outcomeId: 'first', todoId: 'export', claimedBy: 'origin', registrationMissing: true },
  ]);
  assert.deepEqual(member?.missingOwnerOf, ['second']);
  assert.deepEqual(member?.handoffOriginOf, ['first']);
  const newer = { ...current, contract: { ...current.contract, acceptanceTree: { revision: 3 } } } as Readback;
  assert.equal(mergeAcceptanceReadback(newer, current).outcomeResponsibility, undefined);

  const [first] = raw.goal_acceptance_contract.outcome_requirements.outcomes;
  first.work.push({ todo_id: 'export', status: 'done' });
  assert.equal(readIndex().outcomeResponsibility?.byAgent.get('origin')?.handoffClaims, undefined);
  first.work.pop();
  raw.goal_acceptance_contract.outcome_requirements.current_lifetime = false;
  assert.equal(readIndex().outcomeResponsibility, undefined);
});
