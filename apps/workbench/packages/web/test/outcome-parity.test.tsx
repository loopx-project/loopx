import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { renderToStaticMarkup } from 'react-dom/server';
import { GoalAcceptance } from '../src/components/GoalAcceptance';
import { GoalOutcomesTree } from '../src/components/GoalOutcomesTree';
import { GoalSurfaceOverview } from '../src/components/GoalSurfaceOverview';
import { GoalItemActions } from '../src/components/GoalItemActions';
import { t } from '../src/i18n';
import {
  type ProjectedGate, createAcceptanceTreeReadArbiter, mergeAcceptanceReadback, parseObservation, prioritizeOutcomes, resolveAcceptanceTreeView, summarizeOutcomeRequirements,
} from '../src/loopx/acceptance';
import { parseGoalDetail } from '../src/loopx/goal-detail';
import { goalHome, type RequirementTarget } from '../src/loopx/goal-home';
import { deriveGoalDistance } from '../src/loopx/goal-progress';
import type { LoopxGoal } from '../src/loopx/status';

Object.assign(globalThis, { React });
const goalId = 'guide';
const detail = parseGoalDetail({ goal_filter: goalId, attention_queue: { items: [{ goal_id: goalId }] } }, goalId)!;

function example({ reverse = false, sameText = true, owner = 'web', revision = 7, status = 'accepted',
  digest = 'current', lifetime = true, covered = true, missing = false, coverage = 'partial', todo = null, oracle = 'current', scoped = true,
}: { reverse?: boolean; sameText?: boolean; owner?: string; status?: string; revision?: number; missing?: boolean;
  digest?: string; lifetime?: boolean | string | null; covered?: boolean; coverage?: string; todo?: string | null; oracle?: string; scoped?: boolean } = {}) {
  const outcomes = ['web', 'print'].map(id => ({
    id, owner_agent_id: id + '-editor', objective: 'Review ' + id,
    requirements: [{ id: 'export', description: id === owner || sameText ? 'Open export' : 'Read appendix',
      status: id === owner && covered ? 'accepted' : 'unverified' }],
    work: [{ todo_id: 'prepare-' + id, status: 'done' }],
  }));
  const acceptance = parseObservation({
    schema_version: 'goal_acceptance_observation_projection_v0', goal_id: goalId, coverage,
    missing_sources: ['history'], truncated: true,
    goal_acceptance_contract: {
      outcome_id: scoped ? owner : undefined, revision: 7, digest: 'current', status, scope: { kind: 'goal' },
      criteria: [{ id: 'export', description: 'Open export', oracle: { state: oracle } }],
      verification: missing ? null : { operation_id: 'run', contract_revision: revision, contract_digest: digest,
        todo_id: todo, results: [{ criterion_id: 'export', passed: true }] },
      outcome_requirements: { current_lifetime: lifetime, outcomes: reverse ? outcomes.reverse() : outcomes },
    },
  })!;
  const goal: LoopxGoal = { goalId, title: 'Guide', objective: 'Ship both editions', agents: [], parentId: null,
    status: 'active', activationState: 'active', updatedAt: null, lifecyclePhase: null, acceptance };
  const reader = { goal, tree: resolveAcceptanceTreeView(acceptance.contract), agents: [], onOpen() {}, onSelectConversation() {}, onNewConversation() {} };
  const overview = () => renderToStaticMarkup(
    <GoalItemActions.Provider value={null}>
      <GoalSurfaceOverview reader={reader} detail={detail} data={{ goal: { id: goalId, title: goal.title } }}>
        {null}
      </GoalSurfaceOverview>
    </GoalItemActions.Provider>,
  );
  const contract = acceptance.contract!;
  const tree = resolveAcceptanceTreeView(contract)!;
  const gates: ProjectedGate[] = tree?.gates ?? [];
  const home = goalHome(detail, goal, tree);
  const distance = deriveGoalDistance({ detail, goal, tree });
  const render = (gateId: string) => renderToStaticMarkup(
    <GoalAcceptance token={undefined} goal={goal} readOnly focus={gates.find(g => g.id === gateId)?.requirement ?? { gateId }} />,
  );
  return { goal, home, distance, tree, contract, render, overview };
}

test('same local id never transfers a receipt, including identical text and reordered outcomes', () => {
  for (const reverse of [true, false]) for (const sameText of [true, false]) for (const owner of ['web', 'print']) {
    const { contract, tree, home, render, distance, overview } = example({ reverse, sameText, owner });
    const other = owner === 'web' ? 'print' : 'web';
    const pending = tree.gates.find(g => g.verdict === 'unverified')!;
    assert.equal(pending.id, other + '/export');
    const link = home.directions.find(d => d.title === 'Review ' + other)?.acceptance;
    assert.deepEqual(link, { outcomeId: other, requirementId: 'export' });
    const screen = overview();
    assert.ok(screen.includes(t('loopx.progress.dim.outcomesSummary', 1, 2)));
    // A passing gate is not acceptance of both editions, including in the details card.
    assert.ok(screen.includes('检查通过 1/1'), 'show the gate count as checks');
    assert.ok(!screen.includes('验收 1/1 已通过'));
    assert.match(screen, /data-dimension="technical"[^>]*>.*?<strong[^>]*>1\/1<\/strong>/);
    assert.ok(screen.includes(t('loopx.home.partialAcceptance')));
    assert.equal(distance.reached, false);
    assert.equal(prioritizeOutcomes(contract.outcomes)[0].id, other);
    const html = render(pending.id);
    assert.ok(html.includes(t('loopx.outcomes.countAccepted', 1, 2)));
    assert.ok(!html.includes(t('loopx.outcomes.countAccepted', 2, 2)));
    assert.equal(html.match(/data-layer="accepted"/g)?.length, 1);
    assert.equal(html.match(/data-layer="unverified"/g)?.length, 1);
    assert.match(html, new RegExp('data-testid="goal-outcome-' + other + '"[^>]*open='));
    assert.equal(html.match(/tabindex="-1" class="goal-outcome-req"|class="goal-outcome-req"[^>]*tabindex="-1"/g)?.length, 1);
    assert.ok(!html.includes(t('loopx.accept.gaps', 0)));
    assert.ok(html.includes(other + '-editor'));
    assert.ok(!html.includes('bootstrap-acceptance-tree-btn'));
  }
});

test('stale, missing and task-only checks cannot upgrade either outcome', () => {
  for (const options of [{ revision: 6 }, { digest: 'old' }, { lifetime: false }, { covered: false }, { missing: true }, { todo: 'prepare-web' }, { oracle: 'stale' }]) {
    const { contract, render, distance } = example(options);
    assert.equal(summarizeOutcomeRequirements(contract.outcomes).accepted, 0);
    assert.doesNotMatch(render('print/export'), /data-layer="accepted"/);
    assert.equal(distance.reached, false);
  }
});

test('previous Goal requirements remain readable without steering the current Goal', () => {
  for (const lifetime of [false, 'false', null]) for (const reverse of [false, true]) {
    const { contract, home, render, distance, tree, goal } = example({ lifetime, reverse });
    const rows = contract.historicalOutcomes!;
    assert.deepEqual(contract.outcomes, []);
    assert.deepEqual(prioritizeOutcomes(rows).map(row => row.id), reverse ? ['print', 'web'] : ['web', 'print']);
    assert.equal(rows.find(row => row.id === 'web')?.requirements[0].status, 'stale');
    assert.equal(summarizeOutcomeRequirements(contract.outcomes).accepted, 0);
    assert.equal(distance.reached, false);
    assert.equal(home.directions.some(d => d.acceptance && 'outcomeId' in d.acceptance), false);
    const native = { ...tree, gates: [{ ...tree.gates[0], id: 'native', verdict: 'failed' as const, requirement: undefined }] };
    assert.deepEqual(goalHome(detail, goal, native).directions[0].acceptance, { gateId: 'native' });
    assert.match(render('print/export'), /data-testid="historical-outcomes"/);
  }
});

test('unavailable reading keeps its warning and does not direct work from cached outcomes', () => {
  const { home, distance, goal, render, overview } = example({ coverage: 'unavailable' });
  assert.equal(distance.reached, false);
  assert.equal(goal.acceptance?.truncated, true);
  for (const view of [overview(), render('export')]) {
    assert.ok(view.includes(t('loopx.accept.unavailable')));
    assert.doesNotMatch(view, /data-layer="accepted"/);
  }
  assert.equal(home.directions.some(d => d.title === 'Review print'), false);
});

test('progress keeps outcome rows with the winning tree across revisions', () => {
  const { goal, contract, tree } = example();
  const acceptanceTree = { ...tree, revision: 7, gates: [] };
  const observation = { ...goal.acceptance!, truncated: false, missingSources: [],
    contract: { ...contract, acceptanceTree } };
  const accepted = contract.outcomes.filter(row => row.id === 'web');
  for (const revision of [6, 7, 8]) {
    const selected = { ...acceptanceTree, revision };
    const value = deriveGoalDistance({ detail, observation, tree: selected,
      treeContract: { ...contract, acceptanceTree: selected, outcomes: accepted } });
    assert.equal(value.basis, 'acceptance_outcomes');
    assert.equal(value.completed, 1);
    assert.equal(value.total, revision < 7 ? 2 : 1);
    assert.equal(value.reached, revision >= 7);
  }
});

test('native checks and linked task completion do not certify an unmet outcome', () => {
  const { goal, tree } = example();
  const native = { ...tree, gates: [tree.gates[0]] };
  const acceptance = { ...goal.acceptance!, truncated: false, missingSources: [] };
  const technical = deriveGoalDistance({ detail, observation: acceptance, tree: native });
  assert.equal(technical.completed, technical.total);
  assert.equal(technical.reached, false);
  assert.ok(technical.barPercent! < 100);
  const outcomes = deriveGoalDistance({ detail, observation: acceptance });
  assert.equal(outcomes.basis, 'acceptance_outcomes');
  assert.equal(outcomes.completed, 1);
  assert.equal(outcomes.total, 2);
  const focus = { outcomeId: 'print', requirementId: 'export' };
  for (const owner of ['web', 'print']) {
    const fresh = example({ owner }).goal;
    const contract = { ...fresh.acceptance!.contract!, acceptanceTree: native };
    const updated = { ...fresh, acceptance: { ...fresh.acceptance!, contract } };
    const html = renderToStaticMarkup(<GoalAcceptance token={undefined} goal={updated} readOnly focus={focus} />);
    assert.match(html, /data-testid="goal-outcome-print"[^>]*open=/);
    assert.doesNotMatch(html, /data-testid="goal-outcome-web"[^>]*open=/);
  }
});

test('held, partial and stale checks stay distinct from missing evidence even in collapsed summaries', () => {
  for (const status of ['held', 'partial', 'stale'] as const) {
    const { overview, render, contract } = example({ status });
    const counts = summarizeOutcomeRequirements(contract.outcomes);
    assert.equal(counts[status], 1);
    assert.equal(counts.unverified, 1);
    for (const html of [overview(), render('export')]) {
      const pills = html.split('class="goal-outcomes-pills">')[1].split('</div>')[0];
      const row = html.split('data-testid="goal-outcome-web"')[1].split('</summary>')[0];
      assert.ok(pills.includes(t('loopx.outcomes.countUnverified', 1)));
      assert.ok(pills.includes(t('loopx.outcomes.countAccepted', 0, 2)));
      for (const part of [pills, row]) assert.ok(part.includes(t(`loopx.accept.status.${status}`)));
      assert.ok(!row.includes(t('loopx.outcomes.countUnverified', 1)));
    }
  }
});

test('a read started before reassignment cannot restore the previous outcome after a write', () => {
  const read = (owner: string) => ({ goalId, providerRevision: owner, contract: example({ owner }).contract });
  const old = read('web'), current = read('print');
  assert.equal(mergeAcceptanceReadback(current, old, { discardStaleRead: true }), current);
  assert.equal(mergeAcceptanceReadback(old, current), current);
});

test('a late read cannot undo reassignment or a return to the same owner with equal totals', async () => {
  const read = (owner: string, providerRevision: string) => ({
    goalId, providerRevision, contract: example({ owner, sameText: true }).contract,
  });
  for (const back of [false, true]) {
    const arbiter = createAcceptanceTreeReadArbiter();
    const old = read('web', 'initial');
    let current: ReturnType<typeof mergeAcceptanceReadback> = old;
    const attempt = arbiter.beginRead();
    let release!: () => void;
    const late = new Promise<void>(resolve => { release = resolve; }).then(() => {
      current = mergeAcceptanceReadback(current, old, { discardStaleRead: arbiter.actionChanged(attempt) });
    });
    for (const owner of back ? ['print', 'web'] : ['print']) {
      arbiter.beginAction();
      current = mergeAcceptanceReadback(current, read(owner, owner + '-new'));
      arbiter.endAction();
    }
    release();
    await late;
    const expected = back ? 'web' : 'print';
    assert.equal(current.providerRevision, expected + '-new');
    assert.equal(current.contract?.checks?.outcomeId, expected);
    const gates = resolveAcceptanceTreeView(current.contract)!.gates;
    assert.deepEqual(gates.filter(g => g.verdict === 'unverified').map(g => g.id),
      [(back ? 'print' : 'web') + '/export']);
    const fresh = arbiter.beginRead();
    const next = read('print', 'refresh');
    assert.equal(mergeAcceptanceReadback(current, next, { discardStaleRead: arbiter.actionChanged(fresh) }), next);
  }
});

test('a check without an outcome stays separate even when its id and text match both requirements', () => {
  for (const reverse of [false, true]) {
    const { tree, render, overview } = example({ scoped: false, covered: false, reverse });
    assert.deepEqual(tree.gates.map(g => [g.id, g.verdict]).sort(), [
      ['export', 'passed'], ['print/export', 'unverified'], ['web/export', 'unverified'],
    ]);
    assert.ok(overview().includes(t('loopx.progress.dim.outcomesSummary', 0, 2)));
    assert.doesNotMatch(render('export'), /data-testid="goal-outcome-(?:web|print)"[^>]*open=/);
    assert.match(render('print/export'), /data-testid="goal-outcome-print"[^>]*open=/);
  }
});

test('only the task opened from the focused outcome carries its requirement back across a change of owner', async () => {
  const original = globalThis.fetch;
  const { goal } = example();
  const calls: [string, string, RequirementTarget?][] = [];
  const contract = { outcome_requirements: { outcomes: ['web', 'print'].map(id => ({
    id, objective: id, todo_ids: ['prepare-' + id],
    requirements: [{ id: 'export', description: 'Open export', status: 'unverified' }],
  })) } };
  globalThis.fetch = async () => Response.json({ ok: true, goal_id: goalId,
    provider_revision: 'current', goal_acceptance_contract: contract });
  let view!: ReactTestRenderer;
  const target = { outcomeId: 'print', requirementId: 'export' };
  try {
    await act(async () => {
      view = create(<GoalAcceptance goal={goal} token={undefined} readOnly focus={target}
        onOpenTask={(...args) => calls.push(args)} />);
    });
    for (const id of ['print', 'web']) {
      const row = view.root.findByProps({ 'data-testid': 'goal-outcome-' + id });
      const link = row.findByProps({ className: 'goal-outcome-task-chip' });
      assert.equal(link.type, 'button');
      await act(async () => { link.props.onClick(); });
    }
    assert.deepEqual(calls, [['prepare-print', 'print', target], ['prepare-web', 'web', undefined]]);
    const updated = example({ owner: 'print', reverse: true });
    const html = renderToStaticMarkup(<GoalAcceptance goal={updated.goal} token={undefined} readOnly
      focus={calls[0][2]} />);
    assert.match(html, /data-testid="goal-outcome-print"[^>]*open=/);
    assert.doesNotMatch(html, /data-testid="goal-outcome-web"[^>]*open=/);
  } finally {
    globalThis.fetch = original;
    await act(async () => view?.unmount());
  }
});

test('the home shortcut keeps its requirement through a delayed reassignment, without guessing a replacement', async () => {
  const original = globalThis.fetch;
  const focusedRows = (view: ReactTestRenderer) => view.root.findAllByProps({ className: 'goal-outcome-row' })
    .filter(row => row.findAllByProps({ className: 'goal-outcome-req', tabIndex: -1 }).length)
    .map(row => row.props['data-testid']);
  try {
    for (const oracle of ['failed', 'stale']) for (const owner of ['print', 'web', null]) {
      const { home, goal } = example({ owner: 'web', oracle });
      const title = t(oracle === 'failed' ? 'loopx.home.failed' : 'loopx.home.verify');
      const target = home.directions.find(d => d.title === title)?.acceptance;
      assert.deepEqual(target, { outcomeId: 'web', requirementId: 'export' });
      const next = { outcome_id: owner ?? 'print', revision: 8, digest: 'new', status: 'failed',
        criteria: [{ id: 'export', description: 'Open export' }],
        verification: { operation_id: 'new', contract_revision: 8, contract_digest: 'new',
          results: [{ criterion_id: 'export', passed: false }] },
        outcome_requirements: { outcomes: (owner ? ['web', 'print'] : ['print']).map(id => ({
          id, objective: id, requirements: [{ id: 'export', description: 'Open export',
            status: id === (owner ?? 'print') ? 'failed' : 'unverified' }],
        })) } };
      let release!: (response: Response) => void;
      const pending = new Promise<Response>(resolve => { release = resolve; });
      globalThis.fetch = () => pending;
      let view!: ReactTestRenderer;
      try {
        await act(async () => {
          view = create(<GoalAcceptance token={undefined} goal={goal} readOnly focus={target} />);
        });
        assert.deepEqual(focusedRows(view), ['goal-outcome-web']);
        await act(async () => {
          release(Response.json({ ok: true, goal_id: goalId, provider_revision: 'new', goal_acceptance_contract: next }));
        });
        assert.deepEqual(focusedRows(view), owner ? ['goal-outcome-web'] : []);
        if (owner) {
          const row = view.root.findByProps({ className: 'goal-outcome-req', tabIndex: -1 });
          assert.equal(row.props['data-layer'], owner === 'web' ? 'failed' : 'unverified');
        }
      } finally { await act(async () => view.unmount()); }
    }
  } finally { globalThis.fetch = original; }
});

test('historical requirements keep both warnings and show a pending decision only once', () => {
  const { goal } = example({ lifetime: false });
  const pending = parseGoalDetail({ goal_filter: goalId, attention_queue: { items: [{
    goal_id: goalId, user_todos: { items: [{ todo_id: 'cover', text: 'Review cover', status: 'open' }] },
  }] } }, goalId)!;
  const reader = { goal, tree: null, agents: [], onOpen() {}, onSelectConversation() {}, onNewConversation() {} };
  const needsYou = t('loopx.goalsPage.filterNeedsYou');
  for (const status of [needsYou, 'Paused']) {
    const markup = renderToStaticMarkup(<GoalItemActions.Provider value={null}>
      <GoalSurfaceOverview reader={reader} detail={pending} data={{ goal: { id: goalId, title: goal.title, status } }}>
        {null}
      </GoalSurfaceOverview>
    </GoalItemActions.Provider>);
    const header = markup.split('</header>')[0];
    assert.equal(header.split(needsYou).length - 1, 1);
    assert.ok(header.includes(status));
    assert.ok(header.includes(t('loopx.home.partialAcceptance')));
    assert.ok(header.includes(t('loopx.outcomes.outsideLifetime')));
  }
});

test('owner filters follow the recorded outcome when same-name checks change hands', async () => {
  for (const compact of [true, false]) {
    const surface = (owner: string) => {
      const { contract } = example({ owner, status: 'partial', reverse: owner === 'print' });
      const outcomes = contract.outcomes.map(row => ({
        ...row,
        requirements: row.requirements.map(req => ({
          ...req, review: { conclusion: 'met' as const, note: '', basisCurrent: true, evidenceRefs: ['proof:' + row.id] },
        })),
      }));
      return <GoalOutcomesTree compact={compact} outcomes={outcomes} />;
    };
    let view!: ReactTestRenderer;
    const byId = (id: string) => view.root.findByProps({ 'data-testid': id });
    const select = (id: string) => act(async () => {
      if (compact) view.root.findByProps({ 'data-outcome-owner': id + '-editor' }).props.onClick();
      else byId('goal-outcomes-todo-filter').props.onChange({ target: { value: id ? id + '-editor' : '' } });
    });
    const refs = () => view.root.findAllByProps({ className: 'goal-outcome-review' })
      .flatMap(review => review.findAllByType('code').map(node => node.children.join('')));
    function check(id: string, partial: boolean) {
      const pills = view.root.findByProps({ className: 'goal-outcomes-pills' });
      assert.equal(byId('goal-outcomes-counts').children.join(''), t('loopx.outcomes.summaryLine', 1, 1));
      assert.equal(pills.findAllByProps({ className: 'goal-accept-chip is-partial' }).length, Number(partial));
      assert.equal(pills.findAllByProps({ 'data-testid': 'goal-outcomes-self-review-count' }).length, Number(!partial));
      assert.deepEqual(refs(), ['proof:' + id]);
      assert.equal(byId('goal-outcome-' + id).findByProps({ className: 'goal-outcome-req' }).props['data-layer'], partial ? 'partial' : 'agent_self_review');
    }
    try {
      await act(async () => { view = create(surface('web')); });
      await act(async () => { byId(compact ? 'overview-owners' : 'goal-outcomes-owner-mode').props.onClick(); });
      await select('web');
      check('web', true);
      await select('print');
      check('print', false);
      await act(async () => { view.update(surface('print')); });
      check('print', true);
      await select('web');
      check('web', false);
      await select(compact ? 'web' : '');
      assert.equal(byId('goal-outcomes-counts').children.join(''), t('loopx.outcomes.summaryLine', 2, 2));
      assert.equal(refs().length, 2);
    } finally { await act(async () => view?.unmount()); }
  }
});

test('a refresh moves the same open outcome and its keyboard focus across the verified boundary', () => {
  const model = (owner: string) => example({ owner }).contract.outcomes;
  const panel = (owner: string) => <GoalOutcomesTree outcomes={model(owner)} compact />;
  const doc = { activeElement: null as unknown };
  const group = { open: false };
  const rows = new Map<string, { open: boolean; summary: object }>();
  let verified = 'print';
  const view = create(panel(verified), {
    createNodeMock({ props }) {
      if (props.className !== 'goal-outcome-row') return null;
      const id = props['data-testid'].slice('goal-outcome-'.length);
      const summary = { focus() { doc.activeElement = summary; } };
      const parent = id === verified ? group : null;
      const row = {
        open: false, ownerDocument: doc, summary,
        contains: (node: unknown) => node === summary,
        closest: () => parent, querySelector: () => summary,
      };
      rows.set(id, row);
      return row;
    },
  });
  try {
    const web = rows.get('web') ?? view.root.findByProps({ 'data-testid': 'goal-outcome-web' }).instance;
    web.open = true;
    doc.activeElement = web.summary;
    view.update(panel(verified = 'web'));
    assert.equal(group.open, true);
    assert.notEqual(rows.get('web'), web);
    assert.equal(rows.get('web')!.open, true);
    assert.equal(doc.activeElement, rows.get('web')!.summary);
    assert.equal(rows.get('print')!.open, false);
    const outside = {};
    doc.activeElement = outside;
    view.update(panel(verified = 'print'));
    assert.equal(rows.get('web')!.open, true);
    assert.equal(doc.activeElement, outside);
    view.update(<GoalOutcomesTree outcomes={[]} compact />);
    group.open = false;
    view.update(panel(verified = 'web'));
    assert.equal(rows.get('web')!.open, false);
    assert.equal(group.open, false);
  } finally { view.unmount(); }
});

test('a blank provider revision cannot replace observed outcomes or enable writes, and retry can recover', async () => {
  const original = globalThis.fetch;
  const { goal } = example();
  let reads = 0;
  let view: ReactTestRenderer | undefined;
  globalThis.fetch = async (input, init) => {
    assert.equal(init?.method ?? 'GET', 'GET');
    if (!String(input).includes('goal-acceptance')) return Response.json({ ok: true, actions: [] });
    return Response.json({
      ok: true, goal_id: goalId, provider_revision: ++reads === 1 ? '  ' : 'sqlite:current',
      goal_acceptance_contract: { outcome_requirements: { outcomes: [
        { id: 'print', objective: 'Print', requirements: [{ id: 'export', description: 'Open export', status: 'accepted' }] },
      ] } },
    });
  };
  try {
    await act(async () => { view = create(<GoalAcceptance token={undefined} goal={goal} />); });
    const rows = (id: string) => view!.root.findAllByProps({ 'data-testid': id });
    assert.equal(rows('bootstrap-acceptance-tree-btn').length, 0);
    assert.equal(rows('goal-outcome-web').length, 1);
    const alert = view!.root.findByProps({ role: 'alert' });
    await act(async () => alert.findByType('button').props.onClick());
    assert.equal(reads, 2);
    assert.equal(rows('goal-outcome-web').length, 0);
    assert.equal(rows('goal-outcome-print').length, 1);
    assert.equal(rows('bootstrap-acceptance-tree-btn').length, 1);
    assert.equal(view!.root.findAllByProps({ role: 'alert' }).length, 0);
  } finally {
    await act(async () => view?.unmount());
    globalThis.fetch = original;
  }
});

test('ambiguous outcome or requirement IDs cannot focus an arbitrary copy', () => {
  const [web, print] = example().contract.outcomes;
  const focus = { outcomeId: web.id, requirementId: web.requirements[0].id };
  const render = (outcomes: typeof web[]) => renderToStaticMarkup(
    <GoalOutcomesTree outcomes={outcomes} focusRequirement={focus} />,
  );
  const marked = /class="goal-outcome-req"[^>]*tabindex="-1"/i;
  assert.match(render([print, web]), marked);
  assert.doesNotMatch(render([print, web, { ...web }]), marked);
  assert.doesNotMatch(render([print, { ...web, requirements: [...web.requirements, { ...web.requirements[0] }] }]), marked);
});

test('a delayed older native tree cannot swap the accepted edition under a newer provider revision', () => {
  const read = (revision: number, owner: string, status = 'accepted') => {
    const { contract, tree } = example({ owner, status, covered: status === 'accepted' });
    return { goalId, providerRevision: 'read-' + revision, contract: {
      ...contract, acceptanceTree: { ...tree, revision },
    } };
  };
  const old = read(7, 'print');
  const current = read(8, 'web', 'failed');
  const recovered = read(8, 'web');
  const next = read(9, 'print');
  for (const retained of [current, recovered]) {
    const late = mergeAcceptanceReadback(retained, old, { allowEmptyTree: true });
    assert.equal(late.providerRevision, retained.providerRevision);
    assert.equal(late.contract?.checks?.outcomeId, 'web');
    assert.equal(late.contract?.checks?.status, retained.contract.checks?.status);
    assert.deepEqual(late.contract?.outcomes, retained.contract.outcomes);
    assert.equal(mergeAcceptanceReadback(late, next), next);
  }
  assert.equal(mergeAcceptanceReadback(current, recovered), recovered);
});
