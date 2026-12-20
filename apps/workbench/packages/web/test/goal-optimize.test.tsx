import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import {
  GoalOptimizeButton,
  GoalOptimizeNotice,
  GoalOptimizeStrip,
  formatOptimizedGoal,
  useGoalOptimize,
  type GoalOptimizeApi,
} from '../src/components/GoalOptimizeStrip';
import { t } from '../src/i18n';
import type { GoalDraftResult } from '../src/loopx/goal-draft';

const request = '帮我每周检查仓库里的失效文档链接并整理修复清单';
const result: GoalDraftResult = {
  title: '每周失效链接巡检',
  objective: '每周检查仓库文档链接，找出失效项并整理修复清单。',
  completion: '产出失效链接清单与逐项验证状态。',
  boundary: '只读检查；发布或删除前先确认。',
  generatedBy: 'model',
};

const nodeText = (node: any): string => {
  if (node == null || typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(nodeText).join('');
  return (node.children ?? []).map(nodeText).join('');
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

interface HarnessProps {
  api: GoalOptimizeApi;
  initial?: string;
  scope?: string;
  onLaunch?: (text: string) => void;
  focusSpy?: () => void;
}

function Harness(props: HarnessProps) {
  const [text, setText] = React.useState(props.initial ?? '');
  const ctrl = useGoalOptimize({
    api: props.api,
    cwd: null,
    text,
    scope: props.scope ?? 's1',
    replaceText: setText,
    focusTextarea: props.focusSpy,
    launch: (value) => { props.onLaunch?.(value); setText(''); },
  });
  return (
    <div>
      <textarea aria-label="box" value={text} onChange={(e) => setText(e.target.value)} />
      <GoalOptimizeButton controller={ctrl} />
      {ctrl.phase === 'ready' && ctrl.result && (
        <GoalOptimizeStrip result={ctrl.result} onAccept={ctrl.accept} onFill={ctrl.fill} onUndo={ctrl.undo} />
      )}
      {ctrl.phase === 'error' && ctrl.error && (
        <GoalOptimizeNotice error={ctrl.error} onRetry={ctrl.retry} onClose={ctrl.dismiss} />
      )}
      <span className="phase">{ctrl.phase}</span>
    </div>
  );
}

function mount(props: HarnessProps) {
  let renderer!: ReactTestRenderer;
  act(() => { renderer = create(<Harness {...props} />); });
  const root = () => renderer.root;
  const box = () => root().findByType('textarea');
  const buttons = () => root().findAll(n => n.type === 'button');
  const buttonByText = (label: string) => buttons().find(b => nodeText(b).includes(label));
  const optimizeButton = () => root().findAll(n => n.type === 'button' && n.props.className?.includes('goal-optimize-btn'))[0];
  const type = async (value: string) => {
    await act(async () => { box().props.onChange({ target: { value } }); });
  };
  const click = async (node: any) => { await act(async () => { node.props.onClick(); }); };
  const phase = () => nodeText(root().findByProps({ className: 'phase' }));
  return { renderer, root, box, buttons, buttonByText, optimizeButton, type, click, phase };
}

test('optimize trigger: hidden under 6 trimmed chars, appears at 6 with the localized label', async () => {
  const calls: any[] = [];
  const api: GoalOptimizeApi = { goalDraft: async (input) => { calls.push(input); return result; } };
  const h = mount({ api, initial: '12345' });
  try {
    assert.equal(h.optimizeButton(), undefined, '5 chars: no button');
    await h.type('  ' + request + '  ');
    const btn = h.optimizeButton();
    assert.ok(btn, '>=6 chars: button renders');
    assert.equal(nodeText(btn).includes(t('goalOptimize.button')), true);
    assert.equal(btn.props['aria-busy'], false);
  } finally { await act(async () => h.renderer.unmount()); }
});

test('optimize flow: starts freeform request, busy aria state, second click aborts and unlocks', async () => {
  const d = deferred<GoalDraftResult>();
  const signals: AbortSignal[] = [];
  const api: GoalOptimizeApi = {
    goalDraft: (input, signal) => {
      assert.equal(input.source.freeform, true);
      assert.equal(input.draft.objective, request);
      if (signal) signals.push(signal);
      return d.promise;
    },
  };
  const h = mount({ api, initial: request });
  try {
    const btn = h.optimizeButton();
    await h.click(btn);
    assert.equal(h.phase(), 'loading');
    const busy = h.optimizeButton();
    assert.equal(busy.props['aria-busy'], true);
    assert.ok(nodeText(busy).includes(t('goalOptimize.busy')));
    assert.equal(signals.length, 1);
    assert.equal(signals[0].aborted, false);
    // Clicking again while busy cancels immediately.
    await h.click(h.optimizeButton());
    assert.equal(signals[0].aborted, true);
    assert.equal(h.phase(), 'idle', 'button unlocks after abort');
    assert.equal(h.optimizeButton().props['aria-busy'], false);
    await act(async () => d.reject(new DOMException('Aborted', 'AbortError')));
    assert.equal(h.phase(), 'idle');
  } finally { await act(async () => h.renderer.unmount()); }
});

test('optimize flow: unmount and host/scope switch invalidate a stale reply', async () => {
  const d1 = deferred<GoalDraftResult>();
  const d2 = deferred<GoalDraftResult>();
  let n = 0;
  const api: GoalOptimizeApi = { goalDraft: () => (++n === 1 ? d1.promise : d2.promise) };
  const h = mount({ api, initial: request, scope: 'host-a:new:main' });
  try {
    await h.click(h.optimizeButton());
    assert.equal(h.phase(), 'loading');
    // Switch host/view scope: the old request is aborted and state reset.
    await act(async () => { h.renderer.update(<Harness api={api} initial={request} scope="host-b:new:main" />); });
    assert.equal(h.phase(), 'idle');
    await act(async () => d1.resolve(result));
    assert.equal(h.root().findAll(n => n.props.className === 'goal-optimize-strip').length, 0, 'stale reply never renders');
    // Unmount mid-flight likewise must not throw or render.
    await h.click(h.optimizeButton());
    await act(async () => h.renderer.unmount());
    await act(async () => d2.resolve(result));
  } catch (error) {
    assert.fail(`stale reply after unmount/scope must be swallowed: ${String(error)}`);
  }
});

test('optimize flow: success shows the structured strip and accept launches formatted text', async () => {
  const api: GoalOptimizeApi = { goalDraft: async () => result };
  const launches: string[] = [];
  const h = mount({ api, initial: request, onLaunch: (text) => launches.push(text) });
  try {
    await h.click(h.optimizeButton());
    assert.equal(h.phase(), 'ready');
    const strip = h.root().findByProps({ className: 'goal-optimize-strip' });
    assert.equal(strip.props['data-generated-by'], 'model');
    const text = nodeText(strip);
    assert.match(text, /目标/);
    assert.match(text, /完成标准/);
    assert.match(text, /安全边界/);
    assert.ok(text.includes(result.objective));
    assert.ok(text.includes(result.completion));
    assert.ok(text.includes(result.boundary));
    assert.ok(text.includes(t('goalOptimize.aiTag')));
    await h.click(h.buttonByText(t('goalOptimize.accept')));
    assert.equal(launches.length, 1);
    const formatted = launches[0];
    for (const part of [result.objective, result.completion, result.boundary]) assert.ok(formatted.includes(part), 'launch preserves ' + part.slice(0, 12));
    assert.match(formatted, /目标/);
    assert.match(formatted, /完成标准/);
    assert.match(formatted, /安全边界/);
    assert.equal(h.root().findAll(n => n.props.className === 'goal-optimize-strip').length, 0, 'strip dismisses after accept');
  } finally { await act(async () => h.renderer.unmount()); }
});

test('optimize flow: fill writes structured text, focuses and dismisses; undo restores verbatim', async () => {
  const api: GoalOptimizeApi = { goalDraft: async () => result };
  let focused = 0;
  const h = mount({ api, initial: request, focusSpy: () => { focused += 1; } });
  try {
    await h.click(h.optimizeButton());
    await h.click(h.buttonByText(t('goalOptimize.fill')));
    const filled = h.box().props.value as string;
    assert.ok(filled.includes(result.objective));
    assert.ok(filled.includes(result.completion));
    assert.ok(filled.includes(result.boundary));
    assert.equal(h.root().findAll(n => n.props.className === 'goal-optimize-strip').length, 0);
    assert.ok(focused >= 1, 'textarea is focused after fill');
    assert.equal(h.box().props.value, filled);

    // Re-run and undo restores the exact pre-optimization text.
    await h.type(request);
    await h.click(h.optimizeButton());
    await h.click(h.buttonByText(t('goalOptimize.undo')));
    assert.equal(h.box().props.value, request, 'undo restores the exact original verbatim');
    assert.ok(focused >= 2);
    assert.equal(h.root().findAll(n => n.props.className === 'goal-optimize-strip').length, 0);
  } finally { await act(async () => h.renderer.unmount()); }
});

test('optimize flow: HTTP failure shows a retry notice, keeps the original text and retries', async () => {
  let calls = 0;
  const api: GoalOptimizeApi = {
    goalDraft: async () => {
      calls += 1;
      if (calls <= 2) throw new Error('502 bad gateway');
      return result;
    },
  };
  const h = mount({ api, initial: request });
  try {
    await h.click(h.optimizeButton());
    assert.equal(h.phase(), 'error');
    const notice = h.root().findByProps({ className: 'goal-optimize-notice' });
    assert.ok(nodeText(notice).includes(t('goalOptimize.failed')));
    assert.equal(h.box().props.value, request, 'original text survives failure');
    // Close dismisses the notice without losing text.
    const closeBtn = h.root().findAll(n => n.type === 'button' && n.props.className === 'goal-optimize-close')[0];
    await h.click(closeBtn);
    assert.equal(h.root().findAll(n => n.props.className === 'goal-optimize-notice').length, 0);
    assert.equal(h.box().props.value, request);
    // Retry path from a fresh failure.
    await h.click(h.optimizeButton());
    assert.equal(h.phase(), 'error');
    await h.click(h.buttonByText(t('goalOptimize.retry')));
    assert.equal(h.phase(), 'ready');
    assert.equal(calls, 3, 'initial + retry after close + retry on the second failure path');
    assert.equal(h.box().props.value, request);
  } finally { await act(async () => h.renderer.unmount()); }
});

test('GoalOptimizeStrip: rules result carries the rules meta tag; formatter keeps all fields', () => {
  const rules: GoalDraftResult = { ...result, generatedBy: 'rules' };
  let renderer: ReactTestRenderer | undefined;
  try {
    act(() => { renderer = create(<GoalOptimizeStrip result={rules} onAccept={() => {}} onFill={() => {}} onUndo={() => {}} />); });
    const strip = renderer!.root.findByProps({ className: 'goal-optimize-strip' });
    assert.equal(strip.props['data-generated-by'], 'rules');
    assert.ok(nodeText(strip).includes(t('goalOptimize.rulesTag')));
    const formatted = formatOptimizedGoal(rules);
    assert.equal(formatted.split('\n').length, 3);
    assert.ok(formatted.startsWith(`${t('goalOptimize.objective')}：`));
  } finally {
    act(() => renderer?.unmount());
  }
});

test('GoalOptimizeNotice: close and retry wire through', async () => {
  let retried = false;
  let closed = false;
  let renderer: ReactTestRenderer | undefined;
  try {
    act(() => {
      renderer = create(<GoalOptimizeNotice error="x" onRetry={() => { retried = true; }} onClose={() => { closed = true; }} />);
    });
    const retry = renderer!.root.findAll(n => n.type === 'button' && nodeText(n).includes(t('goalOptimize.retry')))[0];
    await act(async () => retry.props.onClick());
    const close = renderer!.root.findByProps({ className: 'goal-optimize-close' });
    await act(async () => close.props.onClick());
    assert.equal(retried, true);
    assert.equal(closed, true);
  } finally {
    act(() => renderer?.unmount());
  }
});
