import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { GoalDetails } from '../src/components/GoalDetails';
import { GoalResearch } from '../src/components/GoalResearch';
import type { LoopxGoal } from '../src/loopx/status';
import { t } from '../src/i18n';
import { EXPLORE_EVENT_SCHEMA_VERSION, type ExploreHistoryEvent } from '../src/loopx/explore';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));

const goal: LoopxGoal = {
  goalId: 'g-res',
  title: 'Research Goal',
  status: 'connected_without_run',
  activationState: 'active',
  objective: 'Compare candidate arms',
  parentId: null,
  agents: ['researcher'],
  lifecyclePhase: null,
  updatedAt: null,
};

function makeFinding(patch: Partial<ExploreHistoryEvent>): ExploreHistoryEvent {
  return {
    schema_version: EXPLORE_EVENT_SCHEMA_VERSION,
    event_id: 'evt-1',
    goal_id: 'g-res',
    event_kind: 'finding',
    result_id: 'res-1',
    recorded_at: '2026-12-05T02:00:00Z',
    title: 'Arm A',
    summary: 'Summary text',
    status: 'completed',
    node_kind: 'experiment',
    blocked_reason: '',
    parent_id: '',
    node_id: 'node-1',
    from_node: '',
    to_node: '',
    edge_type: '',
    agent_id: 'researcher',
    run_id: 'run-1',
    evidence_refs: ['ev://a'],
    supersedes: '',
    confidence: 0.9,
    ...patch,
  };
}

test('GoalDetails deep-link section=research opens and reads only Explore history', async () => {
  const saved = globalThis.fetch;
  const requests: { url: string; method: string }[] = [];
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async (input, init) => {
    requests.push({ url: String(input), method: init?.method ?? 'GET' });
    return Response.json({ ok: true, goal_id: 'g-res', items: [], total: 0, next_cursor: null });
  };
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        goalId: 'g-res',
        goal,
        threads: [],
        section: 'research',
        onBrowseFiles() {},
      }));
      await tick();
    });
    const toggles = renderer!.root.findAllByProps({ className: 'goal-detail-toggle' });
    assert.deepEqual(toggles.map(button => button.props['aria-expanded']), [false, false, false, false, false, true, false, false]);
    assert.equal(requests.length, 1);
    assert.equal(requests[0].method, 'GET');
    assert.ok(requests[0].url.includes('explore-results?goal_id=g-res&view=history'));
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.research.empty')));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch renders multi-arm comparison, ties, unmeasured vs zero, candidate filter, load more, and subview switch', async () => {
  const saved = globalThis.fetch;
  const calls: string[] = [];
  let renderer: ReactTestRenderer | undefined;

  const page1Items: ExploreHistoryEvent[] = [
    makeFinding({
      event_id: 'e1',
      result_id: 'r1',
      title: 'Arm Alpha',
      measurements: [{
        metric: 'accuracy',
        value: 0.92,
        unit: 'ratio',
        higher_is_better: true,
        comparison_scope: 'benchmark-a',
        input_revision: 'rev-1',
        evaluation_ref: 'eval://main',
        candidate_ref: 'arm-alpha',
        evidence_ref: 'ev://alpha',
      }],
    }),
    makeFinding({
      event_id: 'e2',
      result_id: 'r2',
      title: 'Arm Beta (tied)',
      measurements: [{
        metric: 'accuracy',
        value: 0.92,
        unit: 'ratio',
        higher_is_better: true,
        comparison_scope: 'benchmark-a',
        input_revision: 'rev-1',
        evaluation_ref: 'eval://main',
        candidate_ref: 'arm-beta',
        evidence_ref: 'ev://beta',
      }],
    }),
    makeFinding({
      event_id: 'e3',
      result_id: 'r3',
      title: 'Arm Gamma (zero)',
      status: 'blocked',
      blocked_reason: 'Timeout on verifier',
      measurements: [{
        metric: 'accuracy',
        value: 0,
        unit: 'ratio',
        higher_is_better: true,
        comparison_scope: 'benchmark-a',
        input_revision: 'rev-1',
        evaluation_ref: 'eval://main',
        candidate_ref: 'arm-gamma',
        evidence_ref: 'ev://gamma',
      }],
    }),
  ];

  const page2Items: ExploreHistoryEvent[] = [
    makeFinding({
      event_id: 'e4',
      result_id: 'r4',
      title: 'Arm Delta (unmeasured)',
      measurements: [{
        metric: 'accuracy',
        value: null,
        unit: 'ratio',
        higher_is_better: true,
        comparison_scope: 'benchmark-a',
        input_revision: 'rev-1',
        evaluation_ref: 'eval://main',
        candidate_ref: 'arm-delta',
        evidence_ref: 'ev://delta',
      }],
    }),
    makeFinding({
      event_id: 'e5',
      result_id: 'r5',
      title: 'Different scope arm',
      measurements: [{
        metric: 'accuracy',
        value: 0.99,
        unit: 'ratio',
        higher_is_better: true,
        comparison_scope: 'benchmark-b',
        input_revision: 'rev-1',
        evaluation_ref: 'eval://main',
        candidate_ref: 'arm-alpha',
        evidence_ref: 'ev://alpha-b',
      }],
    }),
  ];

  globalThis.fetch = async input => {
    const url = String(input);
    calls.push(url);
    if (url.includes('cursor=c2')) {
      return Response.json({ ok: true, goal_id: 'g-res', items: page2Items, total: 5, next_cursor: null });
    }
    return Response.json({ ok: true, goal_id: 'g-res', items: page1Items, total: 5, next_cursor: 'c2' });
  };

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });

    const html1 = JSON.stringify(renderer!.toJSON());
    assert.match(html1, /arm-alpha/);
    assert.match(html1, /arm-beta/);
    assert.match(html1, /arm-gamma/);
    assert.match(html1, new RegExp(t('loopx.research.tiedLeader')));
    assert.match(html1, new RegExp(t('loopx.research.comparisonFootnote')));
    assert.equal(renderer!.root.findAllByProps({ className: 'goal-research-banner' }).length, 1);

    const loadMore = renderer!.root.findAll(node => node.type === 'button' && node.children.includes(t('loopx.research.loadMore')))[0];
    await act(async () => {
      loadMore.props.onClick();
      await tick();
    });

    assert.equal(calls.length, 2);
    assert.equal(renderer!.root.findAllByProps({ className: 'goal-research-banner' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ className: 'goal-research-group' }).length, 2, 'incompatible scopes keep separate groups');

    const html2 = JSON.stringify(renderer!.toJSON());
    assert.match(html2, new RegExp(t('loopx.research.unmeasured')));
    assert.match(html2, /0 ratio/);

    const filterGamma = renderer!.root.findAll(node => node.type === 'button' && node.children.includes('arm-gamma'))[0];
    await act(async () => {
      filterGamma.props.onClick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ className: 'goal-research-group' }).length, 1, 'benchmark-b group has no arm-gamma so hides cleanly');

    const findingsTab = renderer!.root.findAll(node => node.type === 'button' && node.children.includes(t('loopx.research.subviewFindings')))[0];
    await act(async () => {
      findingsTab.props.onClick();
      await tick();
    });
    assert.match(JSON.stringify(renderer!.toJSON()), /Timeout on verifier/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch surfaces 409/503 failures honestly with retry recovery', async () => {
  const saved = globalThis.fetch;
  let mode: 'conflict' | 'unavailable' | 'ok' = 'conflict';
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async () => {
    if (mode === 'conflict') return Response.json({ error: 'cursor expired', error_code: 'cursor_expired' }, { status: 409 });
    if (mode === 'unavailable') return Response.json({ error: 'backend down', error_code: 'service_unavailable' }, { status: 503 });
    return Response.json({
      ok: true,
      goal_id: 'g-res',
      items: [makeFinding({ event_id: 'node-1', event_kind: 'node', title: 'Exploration Node 1', summary: 'First step' })],
      total: 1,
      next_cursor: null,
    });
  };
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.research.errorConflict')));
    assert.doesNotMatch(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.research.empty')));

    mode = 'unavailable';
    const retry1 = renderer!.root.findAll(node => node.type === 'button' && node.children.includes(t('common.retry')))[0];
    await act(async () => {
      retry1.props.onClick();
      await tick();
    });
    assert.match(JSON.stringify(renderer!.toJSON()), /backend down/);

    mode = 'ok';
    const retry2 = renderer!.root.findAll(node => node.type === 'button' && node.children.includes(t('common.retry')))[0];
    await act(async () => {
      retry2.props.onClick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
    assert.match(JSON.stringify(renderer!.toJSON()), /Exploration Node 1/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch loadMore conflicting replay retains page 1, surfaces 409 alert without crashing, and recovers on retry', async () => {
  const saved = globalThis.fetch;
  let page2Corrupt = true;
  let renderer: ReactTestRenderer | undefined;

  const page1Item = makeFinding({
    event_id: 'e1',
    result_id: 'r1',
    title: 'Arm Page 1',
    measurements: [{
      metric: 'accuracy',
      value: 0.88,
      unit: 'ratio',
      higher_is_better: true,
      comparison_scope: 'benchmark-a',
      input_revision: 'rev-1',
      evaluation_ref: 'eval://main',
      candidate_ref: 'arm-page-1',
      evidence_ref: 'ev://p1',
    }],
  });
  const page2Conflict = makeFinding({
    event_id: 'e1',
    result_id: 'r1',
    title: 'Mutated conflicting Arm Page 1',
    measurements: [{
      metric: 'accuracy',
      value: 0.99,
      unit: 'ratio',
      higher_is_better: true,
      comparison_scope: 'benchmark-a',
      input_revision: 'rev-1',
      evaluation_ref: 'eval://main',
      candidate_ref: 'arm-page-1',
      evidence_ref: 'ev://p1',
    }],
  });
  const page2Valid = makeFinding({
    event_id: 'e2',
    result_id: 'r2',
    title: 'Arm Page 2',
    measurements: [{
      metric: 'accuracy',
      value: 0.95,
      unit: 'ratio',
      higher_is_better: true,
      comparison_scope: 'benchmark-a',
      input_revision: 'rev-1',
      evaluation_ref: 'eval://main',
      candidate_ref: 'arm-page-2',
      evidence_ref: 'ev://p2',
    }],
  });

  globalThis.fetch = async input => {
    const url = String(input);
    if (url.includes('cursor=c2')) {
      return Response.json({
        ok: true,
        goal_id: 'g-res',
        items: [page2Corrupt ? page2Conflict : page2Valid],
        total: 2,
        next_cursor: null,
      });
    }
    return Response.json({ ok: true, goal_id: 'g-res', items: [page1Item], total: 2, next_cursor: 'c2' });
  };

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    assert.match(JSON.stringify(renderer!.toJSON()), /arm-page-1/);

    const loadMoreBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.research.loadMore')))[0];
    await act(async () => {
      loadMoreBtn.props.onClick();
      await tick();
    });

    assert.notEqual(renderer!.toJSON(), null, 'component must remain mounted after page-2 merge conflict');
    assert.match(JSON.stringify(renderer!.toJSON()), /arm-page-1/, 'page 1 arms stay visible');
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.research.errorConflict')));

    // Correct page 2 and retry in place
    page2Corrupt = false;
    const retryBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('common.retry')))[0];
    await act(async () => {
      retryBtn.props.onClick();
      await tick();
    });

    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
    const recoveredHtml = JSON.stringify(renderer!.toJSON());
    assert.match(recoveredHtml, /arm-page-1/);
    assert.match(recoveredHtml, /arm-page-2/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch keeps loadMore & retry visible on edge-only page 1 with next_cursor and shows empty only when cursor exhausted', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let mode: 'paged-retry' | 'empty' = 'paged-retry';
  let failPage2 = true;

  const edgePage1 = makeFinding({
    event_id: 'edge-1',
    event_kind: 'edge',
    result_id: 'edge-1',
    title: 'q-1 -supports-> h-1',
    summary: '',
    status: '',
    node_kind: '',
    node_id: '',
    from_node: 'q-1',
    to_node: 'h-1',
    edge_type: 'supports',
    evidence_refs: [],
    confidence: null,
  });
  const findingPage2 = makeFinding({
    event_id: 'f-2',
    result_id: 'r-2',
    title: 'Page 2 Finding Behind Edge Page',
    summary: 'Discovered after loading beyond edge-only page 1.',
  });

  globalThis.fetch = async input => {
    const url = String(input);
    if (mode === 'empty') {
      return Response.json({ ok: true, goal_id: 'g-res', items: [], total: 0, next_cursor: null });
    }
    if (url.includes('cursor=c2')) {
      if (failPage2) {
        return new Response(JSON.stringify({ error: 'temporary unavailable' }), { status: 503 });
      }
      return Response.json({ ok: true, goal_id: 'g-res', items: [findingPage2], total: 2, next_cursor: null });
    }
    return Response.json({ ok: true, goal_id: 'g-res', items: [edgePage1], total: 2, next_cursor: 'c2' });
  };

  try {
    // 1. Edge-only page 1 with non-null next_cursor: must NOT show terminal empty state; must expose loadMore.
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const page1Json = JSON.stringify(renderer!.toJSON());
    assert.doesNotMatch(page1Json, new RegExp(t('loopx.research.empty')));
    const loadMoreBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.research.loadMore')))[0];
    assert.ok(loadMoreBtn, 'loadMore button must remain reachable on edge-only page 1 with next_cursor');

    // 2. Page 2 failure surfaces inline retry and keeps loadMore reachable; retry reveals page 2 finding.
    await act(async () => {
      loadMoreBtn.props.onClick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.ok(
      renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.research.loadMore'))).length === 1,
      'loadMore must stay visible after page 2 error',
    );
    const retryBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('common.retry')))[0];
    assert.ok(retryBtn, 'inline retry button must be rendered on page 2 failure');

    failPage2 = false;
    await act(async () => {
      retryBtn.props.onClick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
    assert.match(JSON.stringify(renderer!.toJSON()), /Page 2 Finding Behind Edge Page/);
    await act(async () => renderer!.unmount());

    // 3. Truly empty history (next_cursor: null) displays terminal empty state without loadMore.
    mode = 'empty';
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const emptyJson = JSON.stringify(renderer!.toJSON());
    assert.match(emptyJson, new RegExp(t('loopx.research.empty')));
    assert.equal(renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.research.loadMore'))).length, 0);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch renders sole leader instead of tied leader when same candidate wins twice (A/A/C vs A/B/C)', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let scenario: 'aac' | 'abc' = 'aac';

  const makeArmEvent = (eventId: string, resultId: string, title: string, candidateRef: string, value: number, evidenceRef: string) => makeFinding({
    event_id: eventId,
    result_id: resultId,
    title,
    measurements: [{
      metric: 'score',
      value,
      unit: 'pts',
      higher_is_better: true,
      comparison_scope: 'bench:dedup',
      input_revision: 'rev-1',
      evaluation_ref: 'eval://tie-check',
      candidate_ref: candidateRef,
      evidence_ref: evidenceRef,
    }],
  });

  globalThis.fetch = async () => {
    const items = scenario === 'aac'
      ? [
        makeArmEvent('e-a1', 'r-a1', 'Obs A-1', 'cand-A', 9, 'ev://a1'),
        makeArmEvent('e-a2', 'r-a2', 'Obs A-2', 'cand-A', 9, 'ev://a2'),
        makeArmEvent('e-c', 'r-c', 'Obs C', 'cand-C', 7, 'ev://c'),
      ]
      : [
        makeArmEvent('e-a1', 'r-a1', 'Obs A-1', 'cand-A', 9, 'ev://a1'),
        makeArmEvent('e-b', 'r-b', 'Obs B', 'cand-B', 9, 'ev://b'),
        makeArmEvent('e-c', 'r-c', 'Obs C', 'cand-C', 7, 'ev://c'),
      ];
    return Response.json({ ok: true, goal_id: 'g-res', items, total: 3, next_cursor: null });
  };

  try {
    // 1. A/A/C: both A observations visible with their titles/evidence, marked sole leader, NOT tied.
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const aacRows = renderer!.root.findAll(n => n.type === 'tr').slice(1);
    assert.equal(aacRows.length, 3);
    const aacText = JSON.stringify(renderer!.toJSON());
    assert.match(aacText, /Obs A-1/);
    assert.match(aacText, /Obs A-2/);
    assert.match(aacText, /ev:\/\/a1/);
    assert.match(aacText, /ev:\/\/a2/);
    assert.match(aacText, new RegExp(t('loopx.research.leader')));
    assert.doesNotMatch(aacText, new RegExp(t('loopx.research.tiedLeader')));
    assert.doesNotMatch(aacText, new RegExp(t('loopx.research.tieBadge')));
    await act(async () => renderer!.unmount());

    // 2. A/B/C: two distinct candidates tie at 9 -> tiedLeader & tieBadge shown.
    scenario = 'abc';
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const abcText = JSON.stringify(renderer!.toJSON());
    assert.match(abcText, new RegExp(t('loopx.research.tiedLeader')));
    assert.match(abcText, new RegExp(t('loopx.research.tieBadge')));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch accepts candidate:a and fails closed without showing malformed candidate a as leader', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let candidateRef = 'candidate:a';

  globalThis.fetch = async () => Response.json({
    ok: true,
    goal_id: 'g-res',
    items: [makeFinding({
      event_id: 'e-ref',
      result_id: 'r-ref',
      title: 'Ref validation arm',
      measurements: [{
        metric: 'score',
        value: 9,
        unit: 'pts',
        higher_is_better: true,
        comparison_scope: 'bench:ref',
        input_revision: 'rev-1',
        evaluation_ref: 'eval://ref',
        candidate_ref: candidateRef,
        evidence_ref: 'ev://ref',
      }],
    })],
    total: 1,
    next_cursor: null,
  });

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const okJson = JSON.stringify(renderer!.toJSON());
    assert.match(okJson, /candidate:a/);
    assert.match(okJson, new RegExp(t('loopx.research.leader')));
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
    await act(async () => renderer!.unmount());

    candidateRef = 'candidate a';
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const badJson = JSON.stringify(renderer!.toJSON());
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.match(badJson, /requires an opaque reference/);
    assert.doesNotMatch(badJson, /candidate a/);
    assert.equal(renderer!.root.findAll(n => n.type === 'tr').length, 0);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch rejects duplicate in-finding batch measurements while keeping repeated cross-finding observations readable', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let mode: 'single' | 'in-finding-dup' | 'cross-finding' = 'single';

  const makeM = (value: number, evidenceRef: string) => ({
    metric: 'score',
    value,
    unit: 'pts',
    higher_is_better: true,
    comparison_scope: 'bench:batch',
    input_revision: 'rev-1',
    evaluation_ref: 'eval://batch',
    candidate_ref: 'cand-A',
    evidence_ref: evidenceRef,
  });

  globalThis.fetch = async () => {
    const items = mode === 'single'
      ? [makeFinding({ event_id: 'e-1', result_id: 'r-1', title: 'Single Obs', measurements: [makeM(2, 'ev://1')] })]
      : mode === 'in-finding-dup'
        ? [makeFinding({
          event_id: 'e-dup',
          result_id: 'r-dup',
          title: 'Conflicting Dup Batch',
          measurements: [makeM(2, 'ev://1'), makeM(99, 'ev://99')],
        })]
        : [
          makeFinding({ event_id: 'e-1', result_id: 'r-1', title: 'Finding 1', measurements: [makeM(2, 'ev://1')] }),
          makeFinding({ event_id: 'e-2', result_id: 'r-2', title: 'Finding 2', measurements: [makeM(9, 'ev://2')] }),
        ];
    return Response.json({ ok: true, goal_id: 'g-res', items, total: items.length, next_cursor: null });
  };

  try {
    // 1. Single valid observation renders cleanly with score 2
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const singleJson = JSON.stringify(renderer!.toJSON());
    assert.match(singleJson, /2 pts/);
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
    await act(async () => renderer!.unmount());

    // 2. Appending duplicate candidate/metric/scope declaration (score 99) inside the same finding fails closed
    mode = 'in-finding-dup';
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const dupJson = JSON.stringify(renderer!.toJSON());
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.match(dupJson, /duplicated/);
    assert.doesNotMatch(dupJson, /99 pts/);
    assert.equal(renderer!.root.findAll(n => n.type === 'tr').length, 0);
    await act(async () => renderer!.unmount());

    // 3. Repeated candidate measurements across separate findings stay visible with 1 unique leader
    mode = 'cross-finding';
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const crossJson = JSON.stringify(renderer!.toJSON());
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
    assert.equal(renderer!.root.findAll(n => n.type === 'tr').slice(1).length, 2);
    assert.match(crossJson, /Finding 1/);
    assert.match(crossJson, /Finding 2/);
    assert.match(crossJson, new RegExp(t('loopx.research.leader')));
    assert.doesNotMatch(crossJson, new RegExp(t('loopx.research.tiedLeader')));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch rejects mismatched execution_observation candidate SHA, deduplicates reordered replay keys, and rejects elapsed_seconds conflicts', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let scenario: 'mismatch-sha' | 'reordered-replay' | 'elapsed-conflict' = 'mismatch-sha';

  const shaA = '1'.repeat(64);
  const shaB = '2'.repeat(64);
  const obsBase = {
    schema_version: 'explore_execution_observation_v0',
    candidate_sha256: shaA,
    input_revision: 'rev-1',
    planned_method_id: 'bench_eval',
    executed_method_id: 'bench_eval',
    change_reason: null,
    elapsed_seconds: 3.2,
    limit_seconds: 30,
    search_iterations: 1,
    stop_reason: 'process_exit:0',
    evidence_refs: ['ev://ok'],
    result_ref: 'ev://ok',
    result_candidate_sha256: shaA,
  };
  const obsReordered = {
    result_candidate_sha256: shaA,
    result_ref: 'ev://ok',
    evidence_refs: ['ev://ok'],
    stop_reason: 'process_exit:0',
    search_iterations: 1,
    limit_seconds: 30,
    elapsed_seconds: 3.2,
    change_reason: null,
    executed_method_id: 'bench_eval',
    planned_method_id: 'bench_eval',
    input_revision: 'rev-1',
    candidate_sha256: shaA,
    schema_version: 'explore_execution_observation_v0',
  };

  const makeArmMeasurement = (candidateRef: string, value: number) => ({
    metric: 'score',
    value,
    unit: 'pts',
    higher_is_better: true,
    comparison_scope: 'bench:exec-obs',
    input_revision: 'rev-1',
    evaluation_ref: 'eval://exec',
    candidate_ref: candidateRef,
    evidence_ref: 'ev://ok',
  });

  globalThis.fetch = async input => {
    const url = String(input);
    if (scenario === 'mismatch-sha') {
      return Response.json({
        ok: true,
        goal_id: 'g-res',
        items: [makeFinding({
          event_id: 'e-bad',
          result_id: 'r-bad',
          title: 'Mismatched Candidate SHA',
          execution_observation: { ...obsBase, result_candidate_sha256: shaB },
          measurements: [makeArmMeasurement('cand-A', 2)],
        })],
        total: 1,
        next_cursor: null,
      });
    }
    if (url.includes('cursor=c2')) {
      const replayObs = scenario === 'elapsed-conflict'
        ? { ...obsReordered, elapsed_seconds: 8.8 }
        : obsReordered;
      return Response.json({
        ok: true,
        goal_id: 'g-res',
        items: [
          makeFinding({
            event_id: 'e-1',
            result_id: 'r-1',
            title: 'Arm A Obs',
            execution_observation: replayObs,
            measurements: [makeArmMeasurement('cand-A', 2)],
          }),
          makeFinding({
            event_id: 'e-2',
            result_id: 'r-2',
            title: 'Arm B Obs',
            measurements: [makeArmMeasurement('cand-B', 5)],
          }),
        ],
        total: 2,
        next_cursor: null,
      });
    }
    return Response.json({
      ok: true,
      goal_id: 'g-res',
      items: [makeFinding({
        event_id: 'e-1',
        result_id: 'r-1',
        title: 'Arm A Obs',
        execution_observation: obsBase,
        measurements: [makeArmMeasurement('cand-A', 2)],
      })],
      total: 2,
      next_cursor: 'c2',
    });
  };

  try {
    // 1. Mismatched result_candidate_sha256 fails closed without rendering score 2 as leader
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const badJson = JSON.stringify(renderer!.toJSON());
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.match(badJson, /executed candidate/);
    assert.equal(renderer!.root.findAll(n => n.type === 'tr').length, 0);
    await act(async () => renderer!.unmount());

    // 2. Key-order permutation on replayed event_id deduplicates cleanly during Load more
    scenario = 'reordered-replay';
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const loadMoreBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.research.loadMore')))[0];
    await act(async () => {
      loadMoreBtn.props.onClick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
    const reorderedJson = JSON.stringify(renderer!.toJSON());
    assert.match(reorderedJson, /cand-A/);
    assert.match(reorderedJson, /cand-B/);
    await act(async () => renderer!.unmount());

    // 3. Changing elapsed_seconds on same event_id still triggers conflicting_replay alert
    scenario = 'elapsed-conflict';
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    const loadMoreConflictBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.research.loadMore')))[0];
    await act(async () => {
      loadMoreConflictBtn.props.onClick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.research.errorConflict')));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch rejects mismatched work_yardstick binding goal/agent and missing result_id without ranking', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let scenario: 'match' | 'wrong-goal' | 'wrong-agent' | 'missing-result-id' = 'match';

  const makeYardstick = (bindingPatch: Record<string, unknown> = {}) => ({
    decision: {
      schema_version: 'work_yardstick_decision_v0',
      target: { summary: 'Improve eval score', scope: 'smoke-suite', acceptance_ref: 'eval://v1' },
      authoritative: {
        metric: 'score',
        unit: 'pts',
        higher_is_better: true,
        comparison_scope: 'smoke-suite',
        input_revision: 'rev-1',
        evaluation_ref: 'eval://v1',
      },
      proxy: null,
      counterevidence_refs: [],
      next_action: { method_id: 'bench_eval', reason: 'Run baseline', cost_bound: '120s' },
      prior_finding_id: null,
    },
    binding: {
      goal_id: 'g-res',
      agent_id: 'researcher',
      todo_id: 'todo_1',
      turn_instance_id: 'turn_1',
      ...bindingPatch,
    },
  });

  globalThis.fetch = async () => {
    const baseItem = makeFinding({
      event_id: 'e-ys',
      result_id: 'r-ys',
      title: 'Yardstick Arm',
      agent_id: 'researcher',
      measurements: [{
        metric: 'score',
        value: 2,
        unit: 'pts',
        higher_is_better: true,
        comparison_scope: 'smoke-suite',
        input_revision: 'rev-1',
        evaluation_ref: 'eval://v1',
        candidate_ref: 'cand-A',
        evidence_ref: 'ev://1',
      }],
    });
    let item: Record<string, unknown> = { ...baseItem, work_yardstick: makeYardstick() };
    if (scenario === 'wrong-goal') {
      item = { ...baseItem, work_yardstick: makeYardstick({ goal_id: 'g-other' }) };
    } else if (scenario === 'wrong-agent') {
      item = { ...baseItem, work_yardstick: makeYardstick({ agent_id: 'other-agent' }) };
    } else if (scenario === 'missing-result-id') {
      const { result_id: _omitted, ...withoutResultId } = baseItem;
      item = withoutResultId;
    }
    return Response.json({
      ok: true,
      goal_id: 'g-res',
      items: [item],
      total: 1,
      next_cursor: null,
    });
  };

  try {
    // 1. Matching yardstick binding renders candidate score 2 as leader
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 0);
    assert.match(JSON.stringify(renderer!.toJSON()), /cand-A/);
    await act(async () => renderer!.unmount());

    // 2. Wrong binding.goal_id, wrong binding.agent_id, and missing result_id all fail closed with 0 ranked rows
    for (const nextScenario of ['wrong-goal', 'wrong-agent', 'missing-result-id'] as const) {
      scenario = nextScenario;
      await act(async () => {
        renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
        await tick();
      });
      assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1, `${nextScenario} must surface alert`);
      assert.equal(renderer!.root.findAll(n => n.type === 'tr').length, 0, `${nextScenario} must not rank rows`);
      await act(async () => renderer!.unmount());
    }
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch supports search, status filter, UTC date range, invalid-range guard, and portable JSON export', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  const exports: Array<{ filename: string; content: string; recordCount: number }> = [];

  const items: ExploreHistoryEvent[] = [
    makeFinding({
      event_id: 'e-dec05',
      result_id: 'r-dec05',
      recorded_at: '2026-12-06T01:00:00+08:00', // 2026-12-05T17:00:00Z
      title: 'Cache Warmup Strategy',
      summary: 'Improved throughput by 22%',
      status: 'confirmed',
      evidence_refs: ['ev://cache-warmup'],
    }),
    makeFinding({
      event_id: 'e-dec07',
      result_id: 'r-dec07',
      recorded_at: '2026-12-07T03:00:00Z',
      title: 'Sparse Index Fallback',
      summary: 'Pending hardware runner',
      status: 'blocked',
      blocked_reason: 'runner offline',
      evidence_refs: ['ev://sparse-index'],
    }),
  ];

  globalThis.fetch = async () => Response.json({
    ok: true,
    goal_id: 'g-res',
    items,
    total: 3, // partial history to verify coverage.history_complete=false
    next_cursor: 'cur-2',
  });

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, {
        goalId: 'g-res',
        onExportSnapshot: payload => exports.push(payload),
      }));
      await tick();
    });

    // Search + status + UTC date filter
    const searchInput = renderer!.root.findByProps({ className: 'goal-research-search' });
    const statusSelect = renderer!.root.findByProps({ className: 'goal-research-select' });
    const dateInputs = renderer!.root.findAllByProps({ className: 'goal-research-date' });
    assert.equal(dateInputs.length, 2);

    await act(async () => {
      searchInput.props.onChange({ target: { value: 'warmup' } });
      statusSelect.props.onChange({ target: { value: 'confirmed' } });
      dateInputs[0]!.props.onChange({ target: { value: '2026-12-05' } });
      dateInputs[1]!.props.onChange({ target: { value: '2026-12-05' } });
    });

    const filteredJson = JSON.stringify(renderer!.toJSON());
    assert.match(filteredJson, /Cache Warmup Strategy/);
    assert.doesNotMatch(filteredJson, /Sparse Index Fallback/);

    // Portable JSON snapshot export reflects active filters and partial history honestly
    const exportBtn = renderer!.root.find(
      node => node.type === 'button' && node.props.children === t('loopx.research.exportJson'),
    );
    assert.equal(exportBtn.props.disabled, false);
    await act(async () => {
      exportBtn.props.onClick();
    });
    assert.equal(exports.length, 1);
    assert.match(exports[0]!.filename, /^loopx-research-g-res-\d{4}-\d{2}-\d{2}\.json$/);
    assert.equal(exports[0]!.recordCount, 1);
    const parsed = JSON.parse(exports[0]!.content);
    assert.equal(parsed.goal_id, 'g-res');
    assert.deepEqual(parsed.filters, {
      query: 'warmup',
      status: 'confirmed',
      from: '2026-12-05',
      to: '2026-12-05',
    });
    assert.deepEqual(parsed.coverage, {
      loaded_records: 2,
      exported_records: 1,
      history_complete: false,
      refresh_failed: false,
    });
    assert.deepEqual(parsed.records.map((r: ExploreHistoryEvent) => r.event_id), ['e-dec05']);

    // Invalid UTC range (from > to) surfaces alert and disables export
    await act(async () => {
      dateInputs[0]!.props.onChange({ target: { value: '2026-12-09' } });
      dateInputs[1]!.props.onChange({ target: { value: '2026-12-05' } });
    });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.research.invalidDateRange')));
    const disabledExportBtn = renderer!.root.find(
      node => node.type === 'button' && node.props.children === t('loopx.research.exportJson'),
    );
    assert.equal(disabledExportBtn.props.disabled, true);

    // Clear filters restores all loaded records cleanly
    const clearBtn = renderer!.root.find(
      node => node.type === 'button' && node.props.children === t('loopx.research.clearFilters'),
    );
    await act(async () => {
      clearBtn.props.onClick();
    });
    const restoredJson = JSON.stringify(renderer!.toJSON());
    assert.match(restoredJson, /Cache Warmup Strategy/);
    assert.match(restoredJson, /Sparse Index Fallback/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch search keeps superseded marker on earlier finding when correcting revision is filtered out and exports only matched items', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  const exports: Array<{ filename: string; content: string; recordCount: number }> = [];

  const items: ExploreHistoryEvent[] = [
    makeFinding({
      event_id: 'evt-early',
      result_id: 'res-early',
      recorded_at: '2026-12-06T09:00:00Z',
      title: 'Early Flawed Estimate',
      summary: 'Initial estimate before data fix',
      status: 'completed',
      measurements: [{
        metric: 'accuracy',
        value: 0.96,
        unit: 'ratio',
        higher_is_better: true,
        comparison_scope: 'bench-supersede',
        input_revision: 'rev-1',
        evaluation_ref: 'eval://main',
        candidate_ref: 'arm-early',
        evidence_ref: 'ev://early',
      }],
    }),
    makeFinding({
      event_id: 'evt-corrected',
      result_id: 'res-corrected',
      supersedes: 'evt-early',
      recorded_at: '2026-12-07T09:00:00Z',
      title: 'Corrected Verified Result',
      summary: 'Supersedes earlier estimate after fixing label leak',
      status: 'completed',
      measurements: [{
        metric: 'accuracy',
        value: 0.84,
        unit: 'ratio',
        higher_is_better: true,
        comparison_scope: 'bench-supersede',
        input_revision: 'rev-1',
        evaluation_ref: 'eval://main',
        candidate_ref: 'arm-corrected',
        evidence_ref: 'ev://corrected',
      }],
    }),
  ];

  globalThis.fetch = async () => Response.json({
    ok: true,
    goal_id: 'g-res',
    items,
    total: 2,
    next_cursor: null,
  });

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, {
        goalId: 'g-res',
        onExportSnapshot: payload => exports.push(payload),
      }));
      await tick();
    });

    // Search only for the earlier superseded title so the correcting revision is filtered out
    const searchInput = renderer!.root.findByProps({ className: 'goal-research-search' });
    await act(async () => {
      searchInput.props.onChange({ target: { value: 'Early Flawed Estimate' } });
    });

    // Comparison view: earlier arm stays visible with superseded marker and is NOT promoted to leader
    const comparisonRows = renderer!.root.findAll(n => n.type === 'tr').slice(1);
    assert.equal(comparisonRows.length, 1);
    assert.match(String(comparisonRows[0]!.props.className ?? ''), /is-superseded/);
    const comparisonJson = JSON.stringify(renderer!.toJSON());
    assert.match(comparisonJson, /Early Flawed Estimate/);
    assert.doesNotMatch(comparisonJson, /Corrected Verified Result/);
    assert.match(comparisonJson, new RegExp(t('loopx.research.superseded')));
    assert.doesNotMatch(comparisonJson, new RegExp(`"${t('loopx.research.leader')}"`));

    // Findings view: earlier finding stays visible AND retains its superseded marker (not presented as current conclusion)
    const findingsTab = renderer!.root.find(
      node => node.type === 'button' && node.children.includes(t('loopx.research.subviewFindings')),
    );
    await act(async () => {
      findingsTab.props.onClick();
    });
    const findingCards = renderer!.root.findAll(
      node => node.type === 'article' && String(node.props.className ?? '').includes('goal-research-card'),
    );
    assert.equal(findingCards.length, 1);
    assert.match(String(findingCards[0]!.props.className ?? ''), /is-superseded/);
    const findingsJson = JSON.stringify(renderer!.toJSON());
    assert.match(findingsJson, /Early Flawed Estimate/);
    assert.doesNotMatch(findingsJson, /Corrected Verified Result/);
    assert.match(findingsJson, new RegExp(t('loopx.research.superseded')));

    // Filtered JSON export still exports ONLY the matched earlier item
    const exportBtn = renderer!.root.find(
      node => node.type === 'button' && node.props.children === t('loopx.research.exportJson'),
    );
    await act(async () => {
      exportBtn.props.onClick();
    });
    assert.equal(exports.length, 1);
    assert.equal(exports[0]!.recordCount, 1);
    const parsed = JSON.parse(exports[0]!.content);
    assert.deepEqual(parsed.coverage, {
      loaded_records: 2,
      exported_records: 1,
      history_complete: true,
      refresh_failed: false,
    });
    assert.deepEqual(parsed.records.map((r: ExploreHistoryEvent) => r.event_id), ['evt-early']);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearch renders default 18h full-history route & decision map, honest partial coverage, 1-click Selecting Computations drilldown, superseded negatives, and focus-restoring return', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let openerFocused = 0;

  const shaSimd = 'a'.repeat(64);
  const page1: ExploreHistoryEvent[] = [
    makeFinding({
      event_id: 'ev-n1',
      event_kind: 'node',
      result_id: 'n-hnsw-root',
      node_id: '',
      title: 'HNSW Recall-Latency Frontier',
      summary: 'Root research question across 18h campaign',
      status: 'exploring',
      node_kind: 'question',
      recorded_at: '2026-12-10T00:00:00Z',
    }),
    makeFinding({
      event_id: 'ev-n2',
      event_kind: 'node',
      result_id: 'n-hnsw-pq',
      node_id: '',
      parent_id: 'n-hnsw-root',
      title: 'PQ-8 Quantized Neighbor Table',
      summary: 'Early quantization attempt hit recall cliff',
      status: 'dead_end',
      blocked_reason: 'Recall@10 dropped below 0.94 invariant gate',
      node_kind: 'experiment',
      recorded_at: '2026-12-10T03:00:00Z',
    }),
    makeFinding({
      event_id: 'ev-f2-old',
      event_kind: 'finding',
      result_id: 'f-simd',
      node_id: 'n-hnsw-simd',
      title: 'AVX2 Distance Kernel (v1 unaligned)',
      summary: 'Input revision: rev-v1 Applicability: x86_64 AVX2 Observation: Misaligned loads faulted on tail batch Interpretation: Outcome: replan changed: - switch to 32B aligned arena stopped: - unaligned pointer cast retained: - int8 residual layout',
      status: 'refuted',
      recorded_at: '2026-12-10T17:45:00Z',
      evidence_refs: ['artifact:crash-v1'],
    }),
    makeFinding({
      event_id: 'ev-n3',
      event_kind: 'node',
      result_id: 'n-hnsw-simd',
      node_id: '',
      parent_id: 'n-hnsw-root',
      title: 'AVX2 Aligned Int8 Residual Kernel',
      summary: 'Aligned kernel passed recall gate',
      status: 'completed',
      node_kind: 'experiment',
      recorded_at: '2026-12-10T17:50:00Z',
    }),
    makeFinding({
      event_id: 'ev-n4',
      event_kind: 'node',
      result_id: 'n-hnsw-prefetch',
      node_id: '',
      parent_id: 'n-hnsw-simd',
      title: 'L1 Software Prefetch Stride=2',
      summary: 'Adjacent follow-up within 10m clusters cleanly at 44px',
      status: 'completed',
      node_kind: 'experiment',
      recorded_at: '2026-12-10T18:00:00Z',
    }),
    makeFinding({
      event_id: 'ev-edge-refute',
      event_kind: 'edge',
      result_id: 'edge-1',
      node_id: '',
      from_node: 'n-hnsw-simd',
      to_node: 'n-hnsw-pq',
      edge_type: 'refutes',
      title: 'Int8 residual supersedes PQ-8 cliff',
      summary: 'Preserves >=0.985 recall at lower latency',
      recorded_at: '2026-12-10T17:55:00Z',
    }),
  ];

  const page2: ExploreHistoryEvent[] = [
    makeFinding({
      event_id: 'ev-f2-new',
      event_kind: 'finding',
      result_id: 'f-simd',
      node_id: 'n-hnsw-simd',
      supersedes: 'ev-f2-old',
      title: 'AVX2 Aligned Int8 Residual Kernel (v2)',
      summary: 'Input revision: rev-v2 Applicability: x86_64 + NEON fallback Observation: P99 dropped from 18.4ms to 9.2ms at Recall@10=0.988 Interpretation: Outcome: continue changed: - enable software prefetch retained: - 32B aligned arena',
      status: 'confirmed',
      recorded_at: '2026-12-10T17:58:00Z',
      evidence_refs: ['artifact:bench-v2', 'artifact:crash-v1'],
      execution_observation: {
        schema_version: 'explore_execution_observation_v0',
        candidate_sha256: shaSimd,
        input_revision: 'rev-v2',
        planned_method_id: 'simd_int8_v2',
        executed_method_id: 'simd_int8_v2',
        change_reason: 'Aligned arena buffer',
        elapsed_seconds: 45,
        limit_seconds: 60,
        search_iterations: 12,
        stop_reason: 'converged',
        evidence_refs: ['artifact:bench-v2'],
      },
      measurements: [{
        metric: 'proxy_microbench_ms',
        value: 2.1,
        unit: 'ms',
        higher_is_better: false,
        comparison_scope: 'kernel-micro',
        input_revision: 'rev-v2',
        evaluation_ref: 'eval://micro',
        candidate_ref: `sha256:${shaSimd}`,
        evidence_ref: 'artifact:bench-v2',
      }],
      yardstick_measurements: [{
        metric: 'end_to_end_p99_ms',
        value: 9.2,
        unit: 'ms',
        higher_is_better: false,
        comparison_scope: 'full-1m-vectors',
        input_revision: 'rev-v2',
        evaluation_ref: 'eval://holdout',
        candidate_ref: `sha256:${shaSimd}`,
        evidence_ref: 'artifact:bench-v2',
      }],
      work_yardstick: {
        decision: {
          schema_version: 'work_yardstick_decision_v0',
          target: { summary: 'P99 < 10ms at Recall >= 0.985', scope: 'ann-1m', acceptance_ref: 'gate:recall' },
          authoritative: {
            metric: 'end_to_end_p99_ms',
            unit: 'ms',
            higher_is_better: false,
            comparison_scope: 'full-1m-vectors',
            input_revision: 'rev-v2',
            evaluation_ref: 'eval://holdout',
          },
          proxy: {
            metric: 'proxy_microbench_ms',
            unit: 'ms',
            higher_is_better: false,
            comparison_scope: 'kernel-micro',
            input_revision: 'rev-v2',
            evaluation_ref: 'eval://micro',
          },
          counterevidence_refs: ['artifact:crash-v1'],
          prior_finding_id: null,
          next_action: { method_id: 'prefetch_stride_sweep', reason: 'Memory bandwidth bound after SIMD speedup', cost_bound: '15m_cpu' },
        },
        binding: { goal_id: 'g-res', agent_id: 'researcher', todo_id: 'todo_1', turn_instance_id: '2026-12-10T17:58:00Z' },
      },
    }),
    makeFinding({
      event_id: 'ev-unlinked',
      event_kind: 'node',
      result_id: 'n-unlinked-probe',
      node_id: '',
      title: 'Standalone Disk-Page Compression Probe',
      summary: 'Independent question; time adjacency must not attach it to HNSW route',
      status: 'open',
      node_kind: 'question',
      recorded_at: '2026-12-10T03:05:00Z',
    }),
  ];

  globalThis.fetch = async input => {
    if (String(input).includes('cursor=c-full')) {
      return Response.json({ ok: true, goal_id: 'g-res', items: page2, total: 8, next_cursor: null });
    }
    return Response.json({ ok: true, goal_id: 'g-res', items: page1, total: 8, next_cursor: 'c-full' });
  };

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });

    // 1. Default first screen renders full-history map AND marks partial pagination honestly (suppressing equal-third phase cards until complete)
    const map1 = renderer!.root.findByProps({ 'data-testid': 'goal-research-full-history-map' });
    assert.ok(map1);
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-research-timeline-partial' }).length, 1);
    assert.equal(renderer!.root.findAll(n => String(n.props?.className ?? '').includes('goal-research-tl-phases')).length, 0);

    // Load page 2 -> full 18h span complete!
    const loadMoreBtn = renderer!.root.find(n => n.type === 'button' && n.children.includes(t('loopx.research.loadMore')));
    await act(async () => {
      loadMoreBtn.props.onClick();
      await tick();
    });

    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-research-timeline-partial' }).length, 0);
    const phaseBtns = renderer!.root.findAll(n => n.type === 'button' && String(n.props?.className ?? '').includes('goal-research-tl-phase'));
    assert.equal(phaseBtns.length, 3, '18h complete history renders Early / Middle / Late reading periods');

    // Only 1 linked route exists (4 HNSW nodes); unlinked probe stays in unlinked swarm (time adjacency creates zero false route edges)
    const routes = renderer!.root.findAll(n => String(n.props?.['data-testid'] ?? '').startsWith('research-route-'));
    assert.equal(routes.length, 1);

    // Nearby 17:50 and 18:00 nodes cluster into a single >=44px touch target containing both node IDs
    const clusterBtn = renderer!.root.find(
      n => n.type === 'button' && String(n.props?.['data-research-nodes'] ?? '').includes('n-hnsw-simd n-hnsw-prefetch'),
    );

    // 2. Single-click cluster opens Selecting Computations branch inspector with Proxy vs Native Yardstick, 75% budget share, next_action, and inline superseded negative v1!
    await act(async () => {
      clusterBtn.props.onClick({
        currentTarget: {
          focus() {
            openerFocused += 1;
          },
        },
      });
      await tick();
    });

    const focusPanel = renderer!.root.findByProps({ 'data-testid': 'goal-research-branch-focus' });
    assert.ok(focusPanel);
    const focusJson = JSON.stringify(renderer!.toJSON());
    assert.match(focusJson, /proxy_microbench_ms: 2\.1 ms/);
    assert.match(focusJson, /end_to_end_p99_ms: 9\.2 ms/);
    assert.match(focusJson, /45s \/ 60s/);
    assert.match(focusJson, /75%/);
    assert.match(focusJson, /prefetch_stride_sweep/);
    assert.match(focusJson, /15m_cpu/);
    assert.match(focusJson, /artifact:crash-v1/, 'superseded negative finding remains inline with original evidence_ref');

    // 3. Return to whole map closes inspector and restores keyboard focus to the exact opener button
    const returnBtn = renderer!.root.findByProps({ 'data-testid': 'goal-research-return-map' });
    await act(async () => {
      returnBtn.props.onClick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-research-branch-focus' }).length, 0);
    assert.equal(openerFocused, 1);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalResearchTimeline separates cross-result_id superseded findings from current branch evidence and drills into historical & unlinked Goal decisions', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let decisionOpenerFocused = 0;

  const items: ExploreHistoryEvent[] = [
    makeFinding({
      event_id: 'ev-node',
      event_kind: 'node',
      result_id: 'n-kernel',
      node_id: '',
      title: 'Kernel Vectorization Route',
      summary: 'Active experiment node',
      status: 'resolved',
      node_kind: 'experiment',
      recorded_at: '2026-12-10T01:00:00Z',
    }),
    // 1. Cross-result_id superseded failure (`result_id: 'f-cross-v1'`, later superseded by `'f-cross-v2'` via `supersedes: 'ev-cross-v1'`)
    makeFinding({
      event_id: 'ev-cross-v1',
      event_kind: 'finding',
      result_id: 'f-cross-v1',
      node_id: 'n-kernel',
      title: 'Cross-ID Refuted Attempt v1',
      summary: 'Input revision: rev-c1 Applicability: AVX2 Observation: NaN overflow on denormals Interpretation: Outcome: replan changed: - clamp denormal flush',
      status: 'refuted',
      recorded_at: '2026-12-10T02:00:00Z',
      evidence_refs: ['artifact:cross-fail-v1'],
    }),
    makeFinding({
      event_id: 'ev-cross-v2',
      event_kind: 'finding',
      result_id: 'f-cross-v2',
      node_id: 'n-kernel',
      supersedes: 'ev-cross-v1',
      title: 'Cross-ID Confirmed Attempt v2',
      summary: 'Input revision: rev-c2 Applicability: AVX2 Observation: Zero NaN across 1M vectors Interpretation: Outcome: continue retained: - FTZ guard',
      status: 'confirmed',
      recorded_at: '2026-12-10T03:00:00Z',
      evidence_refs: ['artifact:cross-pass-v2'],
    }),
    // 2. Same-result_id revision pair (`result_id: 'f-same-id'`)
    makeFinding({
      event_id: 'ev-same-old',
      event_kind: 'finding',
      result_id: 'f-same-id',
      node_id: 'n-kernel',
      title: 'Same-ID Early Decision (v1)',
      summary: 'Input revision: rev-s1 Applicability: batch=64 Observation: Thread contention at 16 cores Interpretation: Outcome: replan stopped: - global mutex queue',
      status: 'refuted',
      recorded_at: '2026-12-10T04:00:00Z',
      evidence_refs: ['artifact:same-id-old-ref'],
      execution_observation: {
        schema_version: 'explore_execution_observation_v0',
        candidate_sha256: 'b'.repeat(64),
        input_revision: 'rev-s1',
        planned_method_id: 'global_lock',
        executed_method_id: 'sharded_queue',
        change_reason: 'Contention on shared queue',
        elapsed_seconds: 0,
        limit_seconds: null,
        search_iterations: 0,
        stop_reason: null,
        evidence_refs: ['artifact:same-id-old-ref'],
        result_ref: 'artifact:same-id-old-ref',
        result_candidate_sha256: 'b'.repeat(64),
      },
    }),
    makeFinding({
      event_id: 'ev-same-new',
      event_kind: 'finding',
      result_id: 'f-same-id',
      node_id: 'n-kernel',
      title: 'Same-ID Current Decision (v2)',
      summary: 'Input revision: rev-s2 Applicability: batch=64 Observation: Per-thread ring eliminated lock wait Interpretation: Outcome: continue retained: - lock-free ring',
      status: 'confirmed',
      recorded_at: '2026-12-10T05:00:00Z',
      evidence_refs: ['artifact:same-id-new-ref'],
    }),
    // 3. Unlinked Goal-level decision without any node_id
    makeFinding({
      event_id: 'ev-goal-level-decision',
      event_kind: 'finding',
      result_id: 'f-goal-budget',
      node_id: '',
      title: 'Goal-Level Evaluation Budget Reallocation',
      summary: 'Input revision: rev-goal-1 Applicability: whole-goal Observation: Holdout noise < 0.2% Interpretation: Outcome: continue changed: - cap microbench at 60s',
      status: 'confirmed',
      recorded_at: '2026-12-10T06:00:00Z',
      evidence_refs: ['artifact:goal-level-budget-ref'],
      execution_observation: {
        schema_version: 'explore_execution_observation_v0',
        candidate_sha256: 'c'.repeat(64),
        input_revision: 'rev-goal-1',
        planned_method_id: 'holdout_check',
        executed_method_id: 'holdout_check',
        change_reason: null,
        elapsed_seconds: null,
        limit_seconds: 60,
        search_iterations: null,
        stop_reason: 'budget',
        evidence_refs: ['artifact:goal-level-budget-ref'],
      },
    }),
  ];

  globalThis.fetch = async () =>
    Response.json({ ok: true, goal_id: 'g-res', items, total: items.length, next_cursor: null });

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' }));
      await tick();
    });

    const observationText = (scope: ReactTestInstance) =>
      scope.findAllByType('dd').flatMap(dd => dd.children.filter(child => typeof child === 'string')).join(' ');
    const savedFindings = renderer!.root.findByProps({ className: 'goal-research-findings' });
    const revisions = savedFindings.findAllByProps({ className: 'goal-research-revisions' });
    const sameId = revisions.find(group => group.findAllByType('strong').some(title =>
      title.children.includes('Same-ID Early Decision (v1)')));
    assert.ok(sameId);
    assert.match(observationText(sameId), /sharded_queue/);
    assert.match(observationText(savedFindings), /holdout_check/);
    assert.equal(observationText(savedFindings).match(/sharded_queue/g)?.length, 1);

    // A. Clicking the node marker shows ONLY the 2 current active findings (`Cross-ID Confirmed Attempt v2` & `Same-ID Current Decision (v2)`) in active `.goal-research-focus-finding`, while `Cross-ID Refuted Attempt v1` is moved into `goal-research-superseded-lineage`!
    const nodeMarker = renderer!.root.find(
      n => n.type === 'button' && n.props?.['data-research-nodes'] === 'n-kernel',
    );
    await act(async () => {
      nodeMarker.props.onClick({ currentTarget: { focus() {} } });
      await tick();
    });

    const activeFindingBlocks = renderer!.root.findAll(
      n => n.type === 'div' && String(n.props?.className ?? '').split(' ').includes('goal-research-focus-finding'),
    );
    assert.equal(activeFindingBlocks.length, 2, 'explicitly superseded cross-ID v1 must not appear as a current active finding');
    const textOf = (inst: unknown): string => {
      if (typeof inst === 'string' || typeof inst === 'number') return String(inst);
      if (!inst || typeof inst !== 'object') return '';
      const children = (inst as { children?: unknown[] }).children;
      return Array.isArray(children) ? children.map(textOf).join(' ') : '';
    };
    const activeText = activeFindingBlocks.map(textOf).join(' | ');
    assert.doesNotMatch(activeText, /Cross-ID Refuted Attempt v1/);
    assert.match(activeText, /Cross-ID Confirmed Attempt v2/);
    assert.match(activeText, /Same-ID Current Decision \(v2\)/);

    const lineageDetails = renderer!.root.findByProps({ 'data-testid': 'goal-research-superseded-lineage' });
    assert.equal(Boolean(lineageDetails.props.open), false);
    const fullPanelJson = JSON.stringify(renderer!.toJSON());
    assert.match(fullPanelJson, /Cross-ID Refuted Attempt v1/);
    assert.match(fullPanelJson, /artifact:cross-fail-v1/);

    // B. Clicking the same-ID historical decision row (`ev-same-old`) directly surfaces that selected historical decision + its original `artifact:same-id-old-ref` evidence (badged Superseded) and opens superseded lineage!
    const oldDecisionBtn = renderer!.root.find(
      n => n.type === 'button' && n.props?.['data-decision-event'] === 'ev-same-old',
    );
    await act(async () => {
      oldDecisionBtn.props.onClick({ currentTarget: { focus() {} } });
      await tick();
    });
    const selectedHist = renderer!.root.findByProps({ 'data-testid': 'goal-research-selected-decision' });
    assert.equal(selectedHist.props['data-focused-event'], 'ev-same-old');
    assert.equal(
      Boolean(renderer!.root.findByProps({ 'data-testid': 'goal-research-superseded-lineage' }).props.open),
      true,
    );
    const histFocusJson = JSON.stringify(renderer!.toJSON());
    assert.match(histFocusJson, /artifact:same-id-old-ref/);
    const detail = observationText(selectedHist);
    assert.match(detail, /sharded_queue/);
    assert.ok(detail.includes('0s / ' + t('loopx.research.unmeasured')));
    assert.doesNotMatch(detail, /0%/);
    assert.match(histFocusJson, /global_lock/);
    assert.match(histFocusJson, /Contention on shared queue/);
    assert.ok(histFocusJson.includes('b'.repeat(64)));
    assert.match(histFocusJson, new RegExp(t('loopx.research.timeline.selectedDecisionBadge')));

    // C. Clicking the unlinked Goal-level decision row (`ev-goal-level-decision`, `node_id: ''`) opens the focus panel and shows its source decision & `artifact:goal-level-budget-ref`, and `[Return to whole map]` restores focus to that decision button!
    const goalDecisionBtn = renderer!.root.find(
      n => n.type === 'button' && n.props?.['data-decision-event'] === 'ev-goal-level-decision',
    );
    await act(async () => {
      goalDecisionBtn.props.onClick({
        currentTarget: {
          focus() {
            decisionOpenerFocused += 1;
          },
        },
      });
      await tick();
    });
    const selectedGoalDec = renderer!.root.findByProps({ 'data-testid': 'goal-research-selected-decision' });
    assert.equal(selectedGoalDec.props['data-focused-event'], 'ev-goal-level-decision');
    const goalDecJson = JSON.stringify(renderer!.toJSON());
    assert.match(goalDecJson, /Goal-Level Evaluation Budget Reallocation/);
    assert.match(goalDecJson, /artifact:goal-level-budget-ref/);
    assert.ok(goalDecJson.includes(t('loopx.research.unmeasured') + ' / 60s'));
    assert.match(goalDecJson, /holdout_check/);
    assert.ok(goalDecJson.includes(t('loopx.research.timeline.iterations', t('loopx.research.unmeasured'))));
    assert.doesNotMatch(observationText(selectedGoalDec), /sharded_queue/);
    assert.match(observationText(selectedGoalDec), /holdout_check/);

    const returnBtn = renderer!.root.findByProps({ 'data-testid': 'goal-research-return-map' });
    await act(async () => {
      returnBtn.props.onClick();
      await tick();
    });
    assert.equal(renderer!.root.findAllByProps({ 'data-testid': 'goal-research-branch-focus' }).length, 0);
    assert.equal(decisionOpenerFocused, 1);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

for (const higher of [true, false]) test(`recorded comparison reference preserves ranking, missing values and selection identity (${higher})`, async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  const calls: string[] = [];
  const records = [5, 9, 0, null, 3, 0.500049, 0.500051, 1e-12, 2e-12, 1.2345e-8].map((value, index) => makeFinding({
    event_id: `record-${index}`, result_id: `finding-${index}`, title: `Measurement-${index}`,
    measurements: [{ metric: 'quality', value, unit: 'points', higher_is_better: higher,
      comparison_scope: 'fixed', input_revision: 'input', evaluation_ref: 'method',
      candidate_ref: index === 4 ? 'candidate-0' : `candidate-${index}`, evidence_ref: 'result:synthetic' }],
  }));
  globalThis.fetch = async (input, init) => {
    calls.push(String(input)); assert.equal(init?.method ?? 'GET', 'GET');
    return Response.json({ ok: true, goal_id: 'g-res', items: records, total: records.length, next_cursor: null });
  };
  const text = (node: ReactTestInstance | string): string => typeof node === 'string' ? node : node.children.map(text).join('');
  try {
    await act(async () => { renderer = create(React.createElement(GoalResearch, { goalId: 'g-res' })); await tick(); });
    const group = () => renderer!.root.findByProps({ className: 'goal-research-group' });
    const row = (title: string) => group().findAllByType('tr').find(r => text(r).includes(title))!;
    const delta = (title: string) => text(row(title).findAllByType('td')[2]);
    const leaders = () => group().findAllByType('tr').filter(r => r.props.className === 'is-leader').map(text);
    const beforeLeaders = leaders().map(s => s.split('Measurement')[1]);
    const choose = async (title: string) => {
      await act(async () => group().find(n => n.type === 'button' && n.props['aria-haspopup'] === 'menu').props.onClick());
      const option = group().find(n => n.type === 'button' && n.props.className === 'pop-item' && text(n).includes(title));
      await act(async () => option.props.onClick());
    };
    await choose('Measurement-0');
    assert.equal(delta('Measurement-1'), `${higher ? '+4' : '-4'} points`);
    assert.equal(delta('Measurement-0'), '0 points');
    assert.equal(delta('Measurement-3'), '—');
    assert.deepEqual(leaders().map(s => s.split('Measurement')[1]), beforeLeaders);
    await choose('Measurement-4'); // Same candidate ref, distinct immutable measurement.
    assert.equal(delta('Measurement-1'), `${higher ? '+6' : '-6'} points`);
    await choose('Measurement-2');
    assert.equal(delta('Measurement-1'), `${higher ? '+9' : '-9'} points`);
    await choose('Measurement-0');
    const search = renderer!.root.find(n => n.type === 'input' && n.props.type === 'search');
    await act(async () => search.props.onChange({ target: { value: 'Measurement-1' } }));
    assert.equal(delta('Measurement-1'), '—');
    assert.match(text(group()), new RegExp(t('loopx.research.referenceMissingHint')));
    await act(async () => search.props.onChange({ target: { value: '' } }));
    assert.equal(delta('Measurement-1'), `${higher ? '+4' : '-4'} points`);
    await act(async () => group().find(n => n.type === 'button' && n.props['aria-haspopup'] === 'menu').props.onClick());
    const unknown = group().find(n => n.type === 'button' && n.props.className === 'pop-item' && text(n).includes('Measurement-3'));
    assert.equal(unknown.props.disabled, true);
    await act(async () => group().find(n => n.type === 'button' && n.props['aria-haspopup'] === 'menu').props.onClick());
    await choose('Measurement-5');
    assert.equal(delta('Measurement-6'), `${higher ? '+' : '-'}2e-6 points`);
    assert.equal(delta('Measurement-5'), '0 points');
    assert.equal(delta('Measurement-3'), '—');
    await choose('Measurement-6');
    assert.equal(delta('Measurement-5'), `${higher ? '-' : '+'}2e-6 points`);
    await choose('Measurement-7');
    assert.equal(delta('Measurement-8'), `${higher ? '+' : '-'}1e-12 points`);
    await choose('Measurement-2');
    assert.equal(delta('Measurement-9'), `${higher ? '+' : '-'}1.23e-8 points`);
    assert.equal(calls.length, 1, 'reference and filters never fetch or write');
  } finally { await act(async () => renderer?.unmount()); globalThis.fetch = saved; }
});


test('GoalResearch hydrates live Core AcceptanceTree by monotonic revision and isolates Goal switches', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  const makeWireTree = (goalId: string, revision: number, bestValue: number, ref: string) => ({
    ok: true,
    goal_id: goalId,
    provider_revision: `sqlite:abc:${revision}`,
    goal_acceptance_contract: {
      lifecycle_state: 'active',
      outcomes: [],
      checks: null,
      acceptance_tree: {
        schema_version: 'loopx_goal_acceptance_tree_v0',
        goal_id: goalId,
        revision,
        objective: 'Lower retrieval P95 <= 150ms',
        capability_profile: { first_screen_mode: 'climbing_curve', active_tier: 'default_on', paired_abba_active: false, out_of_tree_seal_active: false, l4_stall_branching_active: false },
        milestone_status: 'ratchet_promoted',
        gates: [{ id: 'gate.recall', title: 'Zero recall loss', tier: 'default_on', verdict: 'passed', added_by: 'cold_start' }],
        metrics: [{
          id: 'metric.p95', title: 'Retrieval P95', metric: 'retrieval_p95_ms', unit: 'ms',
          higher_is_better: false, primary: true, runner_strategy: 'single_shot',
          ratchet: { baseline_value: 210, best_value: bestValue, best_candidate_ref: ref, l4_counterfactual_escalated: false },
          history: [
            { turn_index: 1, candidate_ref: 'baseline', value: 210, status: 'promoted', runner_strategy: 'single_shot', recorded_at: '2026-12-25T00:00:00Z', failing_gate_ids: [] },
            { turn_index: 2, candidate_ref: ref, value: bestValue, status: 'promoted', runner_strategy: 'single_shot', recorded_at: '2026-12-25T00:05:00Z', failing_gate_ids: [] },
          ],
        }],
        pending_owner_gate: null,
      },
    },
  });

  globalThis.fetch = async (input) => {
    const url = String(input);
    if (url.includes('/api/chat/goal-acceptance?goal_id=g-res')) {
      return Response.json(makeWireTree('g-res', 5, 118, 'pr#12374'));
    }
    if (url.includes('/api/chat/goal-acceptance?goal_id=g-other')) {
      return Response.json({ ok: true, goal_id: 'g-other', provider_revision: 'sqlite:abc:1', goal_acceptance_contract: {} });
    }
    if (url.includes('explore-results')) {
      return Response.json({ ok: true, goal_id: url.includes('g-other') ? 'g-other' : 'g-res', items: [], total: 0, next_cursor: null });
    }
    return Response.json({ ok: false }, { status: 404 });
  };

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalResearch, {
        token: 'tok-live',
        goalId: 'g-res',
        goal,
        machineAvailable: true,
      }));
      await tick();
      await tick();
    });
    const text1 = JSON.stringify(renderer!.toJSON());
    assert.ok(text1.includes('118'), 'live AcceptanceTree metric value should render on direct Research mount');
    assert.ok(text1.includes('pr#12374'), 'live best candidate ref should render in YardstickFidelity');

    const newerPropGoal: LoopxGoal = {
      ...goal,
      acceptance: {
        goalId: 'g-res',
        coverage: 'partial',
        missingSources: [],
        truncated: false,
        gaps: [],
        guards: [],
        nextAction: null,
        historicalCount: 0,
        contract: {
          lifecycleState: 'active',
          outcomes: [],
          checks: null,
          acceptanceTree: {
            revision: 7,
            objective: 'Lower retrieval P95 <= 150ms',
            firstScreenMode: 'climbing_curve',
            activeTier: 'default_on',
            pairedAbbaActive: false,
            outOfTreeSealActive: false,
            l4BranchingActive: false,
            milestoneStatus: 'ratchet_promoted',
            gates: [{ id: 'gate.recall', title: 'Zero recall loss', tier: 'default_on', verdict: 'passed', thresholdLabel: null, counterexampleRef: null, sealedHoldout: false, externalPackId: null, addedBy: 'cold_start' }],
            metrics: [{
              id: 'metric.p95', title: 'Retrieval P95', metric: 'retrieval_p95_ms', unit: 'ms',
              higherIsBetter: false, primary: true, runnerStrategy: 'single_shot', sealedHoldout: false,
              baselineValue: 210, bestValue: 94, bestCandidateRef: 'pr#12399', l4Escalated: false,
              history: [{ turnIndex: 3, candidateRef: 'pr#12399', value: 94, status: 'promoted', runnerStrategy: 'single_shot', recordedAt: '2026-12-25T00:10:00Z', failingGateIds: [] }],
            }],
            pendingOwnerGate: null,
          },
        },
      },
    };
    await act(async () => {
      renderer!.update(React.createElement(GoalResearch, {
        token: 'tok-live',
        goalId: 'g-res',
        goal: newerPropGoal,
        machineAvailable: true,
      }));
      await tick();
    });
    const text2 = JSON.stringify(renderer!.toJSON());
    assert.ok(text2.includes('94') && text2.includes('pr#12399'), 'newer prop tree rev 7 must win over older live rev 5');

    await act(async () => {
      renderer!.update(React.createElement(GoalResearch, {
        token: 'tok-live',
        goalId: 'g-other',
        goal: { ...goal, goalId: 'g-other', title: 'Other Goal' },
        machineAvailable: true,
      }));
      await tick();
      await tick();
    });
    const text3 = JSON.stringify(renderer!.toJSON());
    assert.ok(!text3.includes('118') && !text3.includes('pr#12374') && !text3.includes('pr#12399'), 'Goal A tree must not leak into Goal B');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});
