import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import {
  qualifyTrajectoryCaseStudy,
  type TrajectoryCaseStudy,
} from '../../../../../loopx/control_plane/capabilities/trajectory_case_study';
import type { TrajectoryInput } from '../../../../../loopx/control_plane/capabilities/trajectory_assessment_types';
import { GoalResearch } from '../src/components/GoalResearch.js';
import { ResearchCaseStudyArticle } from '../src/components/ResearchCaseStudy.js';
import { t } from '../src/i18n/index.js';
import {
  computeCaseSeriesLayout,
  readCaseStudyCatalog,
  readCaseStudyCitation,
  type CaseStudyPackDetail,
  type CaseStudyPackSummary,
} from '../src/loopx/research-case-study.js';
import { readCaptures } from '../src/loopx/research-turn-costs.js';
import type { LoopxGoal } from '../src/loopx/status.js';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));

const here = dirname(fileURLToPath(import.meta.url));
const codecFixtureRaw = JSON.parse(
  readFileSync(resolve(here, 'fixtures/codec-case-study.fixture.json'), 'utf8'),
) as {
  owner_goal_id: string;
  pack_id: string;
  prior_pack_id: string;
  analysis_key: string;
  applicability: 'current' | 'historical';
  input: TrajectoryInput;
  case_study: TrajectoryCaseStudy;
};

test('Codec 81.38% gap & cap-aware fixture passes qualifyTrajectoryCaseStudy and fails closed on out-of-range citations', () => {
  const qualified = qualifyTrajectoryCaseStudy(codecFixtureRaw.case_study, codecFixtureRaw.input);
  assert.equal(qualified.language, 'zh');
  assert.match(qualified.title, /Codec/);
  assert.match(qualified.summary, /81\.38%/);
  assert.match(qualified.summary, /cap-aware/);
  assert.equal(qualified.sections.length, 5);
  assert.equal(qualified.limitations.length, 3);

  // Verify public-safety of committed fixture (zero local machine paths or private tokens)
  const serialized = JSON.stringify(codecFixtureRaw);
  assert.doesNotMatch(serialized, /\/Users\/|\/home\/|\.local\/|file:\/\/|127\.0\.0\.1/);

  // Negative check: out-of-range line citation must be rejected by the TypeScript capability owner
  const outOfRange = structuredClone(codecFixtureRaw.case_study);
  outOfRange.sections[0]!.citations[0] = { source_id: 'codec-scores', first_line: 1, last_line: 99 };
  assert.throws(
    () => qualifyTrajectoryCaseStudy(outOfRange, codecFixtureRaw.input),
    /invalid case study citation range/,
  );
});

test('computeCaseSeriesLayout keeps zero baseline and preserves null unrecorded points without interpolation', () => {
  const series = codecFixtureRaw.case_study.sections.find(s => s.id === 'after-unblock')!.series!;
  const layout = computeCaseSeriesLayout(series, 'zh-CN');
  assert.equal(layout.zeroPct, 0);
  assert.equal(layout.points.length, 5);

  const gapPoint = layout.points[2]!;
  assert.equal(gapPoint.label, '代理门阻断期原型');
  assert.equal(gapPoint.value, null);
  assert.equal(gapPoint.formattedValue, null);
  assert.equal(gapPoint.barStartPct, null);
  assert.equal(gapPoint.barWidthPct, null);
  assert.equal(gapPoint.markPct, null);

  const bestPoint = layout.points[4]!;
  assert.equal(bestPoint.value, 68.88844);
  assert.equal(bestPoint.markPct, 100);
});

test('child-Goal owner_goal_id resolves nested case packs cleanly while mismatched owner_goal_id fails closed', async () => {
  const savedFetch = globalThis.fetch;
  const v1Summary: CaseStudyPackSummary = {
    pack_id: codecFixtureRaw.prior_pack_id,
    owner_goal_id: codecFixtureRaw.owner_goal_id,
    analysis_key: 'analysis_codec_baseline_v1',
    title: 'Codec Baseline Capture (no reading)',
    scope: codecFixtureRaw.input.scope,
    availability: 'available',
    reason_code: null,
  };
  const v2Summary: CaseStudyPackSummary = {
    pack_id: codecFixtureRaw.pack_id,
    owner_goal_id: codecFixtureRaw.owner_goal_id,
    analysis_key: codecFixtureRaw.analysis_key,
    title: 'Codec Cap-Aware Study v2',
    scope: codecFixtureRaw.input.scope,
    availability: 'available',
    reason_code: null,
    case_study_summary: {
      title: codecFixtureRaw.case_study.title,
      language: 'zh',
    },
  };
  const v1Detail: CaseStudyPackDetail = {
    ...v1Summary,
    objective: codecFixtureRaw.input.objective,
    applicability: 'current',
  };
  const v2Detail: CaseStudyPackDetail = {
    ...v2Summary,
    objective: codecFixtureRaw.input.objective,
    applicability: 'current',
    case_study: codecFixtureRaw.case_study,
  };

  const requestedUrls: string[] = [];
  globalThis.fetch = async input => {
    const url = String(input);
    requestedUrls.push(url);
    if (url.includes(`pack_id=${codecFixtureRaw.pack_id}`)) {
      return Response.json({
        ok: true,
        catalog: { default_pack_id: v1Summary.pack_id, packs: [v1Summary, v2Summary] },
        pack: v2Detail,
      });
    }
    return Response.json({
      ok: true,
      catalog: { default_pack_id: v1Summary.pack_id, packs: [v1Summary, v2Summary] },
      pack: v1Detail,
    });
  };

  try {
    // 1. Default pack has no case_study -> automatically follows up to load v2 carrying case_study_summary
    const catalogRead = await readCaseStudyCatalog(
      'tok-case',
      codecFixtureRaw.owner_goal_id,
      null,
      new AbortController().signal,
      null,
    );
    assert.equal(requestedUrls.length, 2);
    assert.equal(catalogRead.pack?.pack_id, codecFixtureRaw.pack_id);
    assert.equal(catalogRead.pack?.scope.goal_id, 'edgebench-research-20261004');
    assert.ok(catalogRead.pack?.case_study);

    // 2. Turn-cost / usage capture reader also honors owner_goal_id over solver scope.goal_id
    const capturesRead = await readCaptures(
      'tok-case',
      codecFixtureRaw.owner_goal_id,
      codecFixtureRaw.pack_id,
      new AbortController().signal,
      null,
    );
    assert.equal(capturesRead.pack?.pack_id, codecFixtureRaw.pack_id);

    // 3. Mismatched child Goal ID still fails closed in both readers
    await assert.rejects(
      () => readCaseStudyCatalog('tok-case', 'edgebench-case-ann', null, new AbortController().signal, null),
      /Case study scope mismatch/,
    );
    await assert.rejects(
      () => readCaptures('tok-case', 'edgebench-case-ann', codecFixtureRaw.pack_id, new AbortController().signal, null),
      /Capture scope mismatch/,
    );
  } finally {
    globalThis.fetch = savedFetch;
  }
});

test('GoalResearch renders Codec deep case study, citation 503 retry & exact readback, pack switcher, and read-only mode toggle', async () => {
  const savedFetch = globalThis.fetch;
  const methods: string[] = [];
  let failCitationOnce = true;
  let renderer: ReactTestRenderer | undefined;

  const childGoal: LoopxGoal = {
    goalId: codecFixtureRaw.owner_goal_id,
    parentId: 'edgebench-research-20261004',
    title: 'Codec Case Study',
    objective: codecFixtureRaw.input.objective,
    status: 'connected_without_run',
    activationState: 'active',
    lifecyclePhase: null,
    updatedAt: null,
    agents: ['analyst'],
  };

  const v1Summary: CaseStudyPackSummary = {
    pack_id: codecFixtureRaw.prior_pack_id,
    owner_goal_id: codecFixtureRaw.owner_goal_id,
    analysis_key: 'analysis_codec_baseline_v1',
    title: 'Codec Baseline v1',
    scope: codecFixtureRaw.input.scope,
    availability: 'available',
    reason_code: null,
  };
  const v2Summary: CaseStudyPackSummary = {
    pack_id: codecFixtureRaw.pack_id,
    owner_goal_id: codecFixtureRaw.owner_goal_id,
    analysis_key: codecFixtureRaw.analysis_key,
    title: 'Codec Cap-Aware v2',
    scope: codecFixtureRaw.input.scope,
    availability: 'available',
    reason_code: null,
    case_study_summary: {
      title: codecFixtureRaw.case_study.title,
      language: 'zh',
    },
  };

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    methods.push(init?.method ?? 'GET');
    if (url.includes('/api/chat/research-analysis/citation')) {
      if (failCitationOnce) {
        failCitationOnce = false;
        return Response.json(
          { ok: false, error: 'Citation store warming up', error_code: 'citation_temporarily_unavailable' },
          { status: 503 },
        );
      }
      const routeSource = codecFixtureRaw.input.sources.find(s => s.id === 'codec-routes')!;
      const lines = routeSource.text.split('\n').slice(1, 5).join('\n');
      return Response.json({
        ok: true,
        source_id: 'codec-routes',
        artifact: routeSource.artifact,
        first_line: 11,
        last_line: 14,
        text: lines,
        applicability: 'current',
      });
    }
    if (url.includes('/api/chat/research-analysis')) {
      if (url.includes(`pack_id=${codecFixtureRaw.prior_pack_id}`)) {
        return Response.json({
          ok: true,
          catalog: { default_pack_id: v2Summary.pack_id, packs: [v2Summary, v1Summary] },
          pack: { ...v1Summary, objective: codecFixtureRaw.input.objective, applicability: 'current' },
        });
      }
      return Response.json({
        ok: true,
        catalog: { default_pack_id: v2Summary.pack_id, packs: [v2Summary, v1Summary] },
        pack: {
          ...v2Summary,
          objective: codecFixtureRaw.input.objective,
          applicability: 'current',
          case_study: codecFixtureRaw.case_study,
        },
      });
    }
    if (url.includes('explore-results')) {
      return Response.json({
        ok: true,
        goal_id: codecFixtureRaw.owner_goal_id,
        items: [],
        total: 0,
        next_cursor: null,
      });
    }
    throw new Error(`Unexpected URL: ${url}`);
  };

  try {
    await act(async () => {
      renderer = create(
        React.createElement(GoalResearch, {
          token: 'tok-live',
          goalId: codecFixtureRaw.owner_goal_id,
          goal: childGoal,
          machineAvailable: true,
        }),
      );
      await tick();
    });

    const rendered = JSON.stringify(renderer!.toJSON());
    assert.match(rendered, /75\.018240/);
    assert.match(rendered, /68\.888436/);
    assert.match(rendered, /81\.38%/);
    assert.match(rendered, /docids/);
    assert.match(rendered, /sparse/);
    assert.match(rendered, /4h 41m 20\.498s/);
    assert.match(rendered, new RegExp(t('loopx.caseStudy.unrecordedPoint')));
    assert.match(rendered, /edgebench-research-20261004/);

    // Click citation codec-routes L11-L14: first attempt hits 503, retry succeeds and renders line numbers 11..14
    let restoredFocus = false;
    const citationButtons = renderer!.root.findAllByProps({ className: 'research-case-citation-btn' });
    const routeCitationBtn = citationButtons.find(btn =>
      btn.findAll(node => node.children.some(child => typeof child === 'string' && child.includes('codec-routes'))).length > 0,
    )!;
    await act(async () => {
      routeCitationBtn.props.onClick({
        currentTarget: {
          focus() {
            restoredFocus = true;
          },
        },
      });
      await tick();
    });
    assert.match(JSON.stringify(renderer!.toJSON()), /Citation store warming up/);

    const retryBtn = renderer!.root.findAll(
      node => node.type === 'button' && node.children.includes(t('common.retry')),
    )[0]!;
    await act(async () => {
      retryBtn.props.onClick();
      await tick();
    });
    const withCitation = JSON.stringify(renderer!.toJSON());
    assert.match(withCitation, /codec-route-timeline\.txt/);
    assert.match(withCitation, /68\.10658 -> 68\.30387/);

    const closeBtn = renderer!.root.findAll(
      node => node.type === 'button' && node.props['aria-label'] === t('common.close'),
    )[0]!;
    await act(async () => {
      closeBtn.props.onClick();
      await tick();
    });
    assert.equal(restoredFocus, true, 'closing citation modal restores focus to originating control');

    // Switch pack version to baseline v1 (which has no case_study) -> keeps mode toggle & shows explicit banner
    const packSelect = renderer!.root.findByType('select');
    await act(async () => {
      packSelect.props.onChange({ target: { value: codecFixtureRaw.prior_pack_id } });
      await tick();
    });
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.caseStudy.noStudyInPack')));

    // Switch top-level mode to "研究记录与对比" -> mounts original ExploreResearch cleanly
    const recordsModeBtn = renderer!.root.findAll(
      node => node.type === 'button' && node.children.includes(t('loopx.caseStudy.modeRecords')),
    )[0]!;
    await act(async () => {
      recordsModeBtn.props.onClick();
      await tick();
    });
    assert.match(JSON.stringify(renderer!.toJSON()), new RegExp(t('loopx.research.empty')));

    // Every single network call across browsing, version switch, citation readback, and mode toggle is read-only GET
    assert.ok(methods.length >= 4);
    assert.ok(methods.every(method => method === 'GET'));
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = savedFetch;
  }
});

test('WKWebView / Porthole single-case read-only boundary strips executable HTML, iframes, and unsafe URLs while rejecting mismatched citation evidence', async () => {
  const hostileStudy: TrajectoryCaseStudy = {
    ...codecFixtureRaw.case_study,
    summary:
      'Safe summary <script>window.__pwned = true</script><iframe srcdoc="<script>alert(1)</script>"></iframe> [bad](javascript:alert(1)) <img src="https://example.com/chart.png" onerror="alert(2)" />',
  };
  const pack: CaseStudyPackDetail = {
    pack_id: codecFixtureRaw.pack_id,
    owner_goal_id: codecFixtureRaw.owner_goal_id,
    analysis_key: codecFixtureRaw.analysis_key,
    title: 'Hostile Markup Check',
    scope: codecFixtureRaw.input.scope,
    objective: codecFixtureRaw.input.objective,
    applicability: 'historical',
    availability: 'available',
    reason_code: 'source_changed',
    case_study_summary: { title: hostileStudy.title, language: 'zh' },
    case_study: hostileStudy,
  };

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(
        React.createElement(ResearchCaseStudyArticle, {
          goalId: codecFixtureRaw.owner_goal_id,
          parentGoalId: 'edgebench-research-20261004',
          packs: [pack],
          pack,
          unreadablePacks: true,
          onSelectPack() {},
        }),
      );
      await tick();
    });
    const treeText = JSON.stringify(renderer!.toJSON());
    assert.match(treeText, /Safe summary/);
    assert.match(treeText, new RegExp(t('loopx.caseStudy.historicalNotice')));
    assert.match(treeText, new RegExp(t('loopx.caseStudy.unreadablePacks')));
    assert.doesNotMatch(treeText, /__pwned/);
    assert.doesNotMatch(treeText, /"type":"script"/);
    assert.doesNotMatch(treeText, /"type":"iframe"/);
    assert.doesNotMatch(treeText, /onerror/);
    assert.doesNotMatch(treeText, /javascript:/);
  } finally {
    await act(async () => renderer?.unmount());
  }

  // Citation response tampering fails closed if returned range or source_id differs from requested citation
  const savedFetch = globalThis.fetch;
  globalThis.fetch = async () =>
    Response.json({
      ok: true,
      source_id: 'codec-routes',
      artifact: 'codec-route-timeline.txt',
      first_line: 10,
      last_line: 14,
      text: 'tampered range',
      applicability: 'current',
    });
  try {
    await assert.rejects(
      () =>
        readCaseStudyCitation(
          'tok-case',
          codecFixtureRaw.owner_goal_id,
          pack,
          { source_id: 'codec-routes', first_line: 11, last_line: 14 },
          new AbortController().signal,
          null,
        ),
      /Citation evidence mismatch/,
    );
  } finally {
    globalThis.fetch = savedFetch;
  }
});
