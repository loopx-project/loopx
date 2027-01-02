import assert from 'node:assert/strict';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { test } from 'node:test';
import {
  bind,
  safeVisualImageUrl,
  synthesizeLocalGoalSurface,
  validateGoalSurfaceDataModel,
  type A2UISurfaceSpec,
  type GoalSurfaceDataModel,
  type GoalSurfaceVisual,
} from '../src/a2ui/goal-surface';
import type { LoopxGoalDetail } from '../src/loopx/goal-detail';
import { GoalSurfaceCanvas, type SurfaceContext } from '../src/components/GoalSurfaceCatalog';

Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

function visualModel(visual: GoalSurfaceVisual): GoalSurfaceDataModel {
  return {
    goal: { id: 'g-vis', title: 'Visual Goal', stage: 'review' },
    metric: { label: 'Accessibility score', current: 96, unit: '/100', target: 95, direction: 'higher_is_better', freshness: 'fresh', history: [80, 96] },
    solutions: [{ id: 's1', title: 'Fix labels', summary: 'Add aria-label', risk: 'low', scope: '1 file', tradeoffs: [] }],
    visual,
    loop: { id: 'loop-1', template: 'accessibility', autonomyMode: 'pr', state: 'optimizing', cycleId: 'cyc-1', cycleStage: 'pr_open' },
  };
}

function renderVisual(visual: GoalSurfaceVisual, token?: string): ReactTestRenderer {
  const data = visualModel(visual);
  const surface: A2UISurfaceSpec = {
    version: 'a2ui/0.9',
    surfaceId: 'vis-test',
    catalogId: 'loopx-workbench-v0',
    rootId: 'root',
    components: [
      { id: 'root', type: 'Stack', children: ['vis'] },
      { id: 'vis', type: 'VisualBeforeAfter', title: 'Visual verification', data: bind('/visual') },
    ],
  };
  const ctx: SurfaceContext = {
    data,
    token,
    writable: true,
    busy: false,
    busyAction: null,
    run: () => {},
  };
  let view!: ReactTestRenderer;
  act(() => {
    view = create(createElement(GoalSurfaceCanvas, { surface, ctx, fallback: createElement('div', { 'data-fallback': 'true' }) }));
  });
  return view;
}

test('safeVisualImageUrl allows only verified Stitch PNG artifacts, HTTPS, and loopback HTTP; rejects untrusted schemes and paths', () => {
  assert.equal(
    safeVisualImageUrl('/api/loopx/stitch-loops/loop-123/artifacts/before-1280x800-light.png'),
    '/api/loopx/stitch-loops/loop-123/artifacts/before-1280x800-light.png',
  );
  assert.equal(safeVisualImageUrl('https://github.com/user-attachments/assets/abc.png'), 'https://github.com/user-attachments/assets/abc.png');
  assert.equal(safeVisualImageUrl('http://127.0.0.1:4173/shot.png'), 'http://127.0.0.1:4173/shot.png');

  // Negative security cases
  assert.equal(safeVisualImageUrl('/api/loopx/stitch-loops/loop-123/artifacts/../secret.png'), null);
  assert.equal(safeVisualImageUrl('/api/loopx/stitch-loops/loop-123/artifacts/page.html'), null);
  assert.equal(safeVisualImageUrl('/settings'), null);
  assert.equal(safeVisualImageUrl('javascript:alert(1)'), null);
  assert.equal(safeVisualImageUrl('file:///Users/alice/secret.png'), null);
  assert.equal(safeVisualImageUrl('data:image/png;base64,AAAA'), null);
  assert.equal(safeVisualImageUrl('https://user:pass@example.com/a.png'), null);
  assert.equal(safeVisualImageUrl('http://untrusted.example.com/a.png'), null);
});

test('synthesizeGoalSurface places VisualBeforeAfter in both decide (Solutions) and review stages and validates provenance fields', () => {
  const model = visualModel({
    beforeTitle: 'Before · /app', beforeTag: 'Before @ 1111111', beforeTone: 'neutral', beforeRows: [['Route', '/app']], beforeCta: 'Verified baseline',
    afterTitle: 'After · /app', afterTag: 'After @ 2222222', afterTone: 'positive', afterRows: [['Route', '/app']], afterCta: 'Sandbox candidate',
    beforeImageUrl: '/api/loopx/stitch-loops/loop-1/artifacts/before.png',
    afterImageUrl: '/api/loopx/stitch-loops/loop-1/artifacts/after.png',
    status: 'captured',
    route: '/app',
    viewport: '1280x800',
    theme: 'dark',
    beforeRevision: '1111111',
    afterRevision: '2222222',
  });
  assert.deepEqual(validateGoalSurfaceDataModel(model, 'g-vis'), []);

  const detail = {
    goalId: 'g-vis',
    title: 'Visual Goal',
    objective: 'Visual Goal',
    status: 'active',
    userTodos: { items: [], total: 0, done: 0, open: 0, complete: true },
    agentTodos: { items: [], total: 0, done: 0, open: 0, complete: true },
    monitors: [],
  } as unknown as LoopxGoalDetail;
  const loopState = {
    id: 'loop-1',
    template: 'accessibility' as const,
    autonomyMode: 'pr' as const,
    state: 'optimizing' as const,
    cycleId: 'cyc-1',
    cycleStage: 'pr_open' as const,
    visual: model.visual,
  };
  const decideDoc = synthesizeLocalGoalSurface(detail, 'decide', loopState);
  assert.ok(decideDoc.surface.components.some((c) => c.type === 'VisualBeforeAfter'));

  const reviewDoc = synthesizeLocalGoalSurface(detail, 'review', loopState);
  assert.ok(reviewDoc.surface.components.some((c) => c.type === 'VisualBeforeAfter'));
});

test('VisualBeforeAfter renders verified images with provenance, falls back on image error, and degrades honestly on missing/untrusted/readonly', () => {
  // 1. Captured Before + After images with provenance
  const captured = renderVisual({
    beforeTitle: 'Before', beforeTag: 'Before @ aaa', beforeTone: 'neutral', beforeRows: [['Route', '/app']], beforeCta: 'Baseline',
    afterTitle: 'After', afterTag: 'After @ bbb', afterTone: 'positive', afterRows: [['Route', '/app']], afterCta: 'Candidate',
    beforeImageUrl: '/api/loopx/stitch-loops/loop-1/artifacts/before.png',
    afterImageUrl: '/api/loopx/stitch-loops/loop-1/artifacts/after.png',
    status: 'captured',
    route: '/app',
    viewport: '1280x800',
    theme: 'light',
    beforeRevision: 'aaa',
    afterRevision: 'bbb',
  });
  const imgs = captured.root.findAllByType('img');
  assert.equal(imgs.length, 2);
  assert.equal(imgs[0]!.props.src, '/api/loopx/stitch-loops/loop-1/artifacts/before.png');
  assert.match(JSON.stringify(captured.toJSON()), /\/app · 1280x800 · light · aaa → bbb/);

  // Simulate image load error on After pane -> degrades cleanly to fallback frame
  act(() => { imgs[1]!.props.onError(); });
  assert.equal(captured.root.findAllByType('img').length, 1);
  assert.equal(captured.root.findAllByProps({ 'data-visual-mode': 'fallback' }).length, 1);
  act(() => captured.unmount());

  // 2. Untrusted URLs -> zero <img> rendered, status downgraded to unavailable with explicit notice
  const untrusted = renderVisual({
    beforeTitle: 'Before', beforeTag: 'Before', beforeTone: 'neutral', beforeRows: [['Route', '/']], beforeCta: 'Safe',
    afterTitle: 'After', afterTag: 'After', afterTone: 'warn', afterRows: [['Route', '/']], afterCta: 'Blocked',
    beforeImageUrl: 'javascript:alert(1)',
    afterImageUrl: 'file:///tmp/private.png',
    status: 'captured',
  });
  assert.equal(untrusted.root.findAllByType('img').length, 0);
  assert.equal(untrusted.root.findByProps({ 'data-visual-status': 'unavailable' }).props['data-visual-status'], 'unavailable');
  assert.match(JSON.stringify(untrusted.toJSON()), /Untrusted or unsafe visual source blocked/);
  act(() => untrusted.unmount());

  // 3. Read-only / missing after -> shows honest readonly status and fallback pane
  const readonly = renderVisual({
    beforeTitle: 'Before', beforeTag: 'Before', beforeTone: 'neutral', beforeRows: [['Status', 'Captured']], beforeCta: 'Baseline',
    afterTitle: 'Read-only', afterTag: 'Read-only', afterTone: 'warn', afterRows: [['Status', 'No build yet']], afterCta: 'Read-only mode',
    beforeImageUrl: '/api/loopx/stitch-loops/loop-1/artifacts/before.png',
    status: 'readonly',
    degradedReason: 'Observe (read-only) mode: baseline captured.',
  });
  assert.equal(readonly.root.findAllByType('img').length, 1);
  assert.equal(readonly.root.findAllByProps({ 'data-visual-mode': 'fallback' }).length, 1);
  assert.match(JSON.stringify(readonly.toJSON()), /Observe \(read-only\) mode/);
  act(() => readonly.unmount());
});
