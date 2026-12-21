import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { AuthError } from '../src/api';
import {
  GoalOptimizeButton,
  GoalOptimizeFillUndo,
  GoalOptimizeNotice,
  GoalOptimizeStrip,
  OPTIMIZE_MAX_CHARS,
  goalOptimizeAvailable,
  formatOptimizedGoal,
  useGoalOptimize,
  type GoalOptimizeApi,
  type GoalOptimizeController,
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
  cwd?: string | null;
  agent?: string | null;
  model?: string | null;
  acceptEnabled?: boolean;
  onLaunch?: (text: string) => void;
  focusSpy?: () => void;
}

function Harness(props: HarnessProps) {
  const [text, setText] = React.useState(props.initial ?? '');
  const ctrl = useGoalOptimize({
    api: props.api,
    cwd: props.cwd ?? null,
    agent: props.agent ?? null,
    model: props.model ?? null,
    text,
    scope: props.scope ?? 's1',
    acceptEnabled: props.acceptEnabled ?? true,
    replaceText: setText,
    focusTextarea: props.focusSpy,
    launch: (value) => { props.onLaunch?.(value); setText(''); },
  });
  return (
    <div>
      <textarea aria-label="box" value={text} onChange={(e) => setText(e.target.value)} />
      <GoalOptimizeButton controller={ctrl} />
      {ctrl.phase === 'ready' && ctrl.result && (
        <GoalOptimizeStrip
          result={ctrl.result}
          acceptDisabled={!ctrl.canAccept}
          onAccept={ctrl.accept}
          onFill={ctrl.fill}
          onDismiss={ctrl.dismiss}
        />
      )}
      {ctrl.phase === 'error' && ctrl.error && (
        <GoalOptimizeNotice error={ctrl.error} retryable={ctrl.errorRetryable} onRetry={ctrl.retry} onClose={ctrl.dismiss} />
      )}
      {ctrl.fillUndo && (
        <GoalOptimizeFillUndo onUndo={ctrl.undoFill} onDismiss={ctrl.dismissFillUndo} />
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

test('optimize flow: fill writes structured text, closes the strip and shows an undo-fill chip that restores verbatim', async () => {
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
    assert.equal(h.root().findAll(n => n.props.className === 'goal-optimize-strip').length, 0, 'strip closes after fill');
    assert.ok(focused >= 1, 'textarea is focused after fill');
    assert.equal(h.box().props.value, filled);
    const chip = h.root().findByProps({ className: 'goal-fill-undo' });
    assert.ok(chip, 'a compact undo-fill chip appears above the composer');
    assert.ok(nodeText(chip).includes(t('goalOptimize.undoFill')));

    // Clicking the chip undo restores the exact text that was in the box before fill.
    await h.click(h.buttonByText(t('goalOptimize.undoFill')));
    assert.equal(h.box().props.value, request, 'undo fill restores the exact original verbatim');
    assert.ok(focused >= 2);
    assert.equal(h.root().findAll(n => n.props.className === 'goal-fill-undo').length, 0, 'chip clears after undo');
  } finally { await act(async () => h.renderer.unmount()); }
});

test('optimize flow: the strip dismiss action is pure and never erases edits typed while open', async () => {
  const api: GoalOptimizeApi = { goalDraft: async () => result };
  const h = mount({ api, initial: request });
  try {
    await h.click(h.optimizeButton());
    assert.equal(h.phase(), 'ready');
    // The user edits the box while the preview is open.
    await h.type(`${request}\n补充了一行新的手动修改`);
    const edited = h.box().props.value as string;
    const dismiss = h.buttonByText(t('goalOptimize.dismiss'));
    assert.ok(dismiss, 'the strip exposes the localized dismiss action');
    await h.click(dismiss);
    assert.equal(h.root().findAll(n => n.props.className === 'goal-optimize-strip').length, 0);
    assert.equal(h.box().props.value, edited, 'dismiss must not replace or erase user edits');
  } finally { await act(async () => h.renderer.unmount()); }
});

test('optimize flow: accept is a no-op while the host launch gate is closed (no close, no overwrite)', async () => {
  const api: GoalOptimizeApi = { goalDraft: async () => result };
  const launches: string[] = [];
  const h = mount({ api, initial: request, acceptEnabled: false, onLaunch: (text) => launches.push(text) });
  try {
    await h.click(h.optimizeButton());
    assert.equal(h.phase(), 'ready');
    const accept = h.buttonByText(t('goalOptimize.accept'));
    assert.ok(accept, 'accept button renders');
    assert.equal(accept.props.disabled, true, 'accept button is disabled when launch is unavailable');
    // Invoke the handler directly too: the hook guard must still no-op a stale callback.
    await h.click(accept);
    assert.equal(launches.length, 0, 'nothing launches');
    assert.equal(h.phase(), 'ready', 'strip stays open');
    assert.equal(h.box().props.value, request, 'draft is not overwritten');
    assert.ok(h.root().findByProps({ className: 'goal-optimize-strip' }), 'strip remains mounted');
  } finally { await act(async () => h.renderer.unmount()); }
});

test('optimize flow: over-long request shows a non-retryable tooLong notice and never calls the API', async () => {
  let calls = 0;
  const api: GoalOptimizeApi = { goalDraft: async () => { calls += 1; return result; } };
  const h = mount({ api, initial: '字'.repeat(OPTIMIZE_MAX_CHARS + 1) });
  try {
    await h.click(h.optimizeButton());
    assert.equal(calls, 0, 'the API is not called for an over-long request');
    assert.equal(h.phase(), 'error');
    const notice = h.root().findByProps({ className: 'goal-optimize-notice' });
    assert.ok(nodeText(notice).includes(t('goalOptimize.tooLong')));
    assert.equal(h.root().findAll(n => n.type === 'button' && nodeText(n).includes(t('goalOptimize.retry'))).length, 0, 'retry hidden for too-long');
    assert.equal(h.box().props.value.length, OPTIMIZE_MAX_CHARS + 1, 'the draft is untouched');
  } finally { await act(async () => h.renderer.unmount()); }
});

test('optimize flow: a deterministic 4xx response is non-retryable; 5xx stays retryable', async () => {
  const api400: GoalOptimizeApi = { goalDraft: async () => { const e = new Error('too long') as Error & { status: number }; e.status = 400; throw e; } };
  const h400 = mount({ api: api400, initial: request });
  try {
    await h400.click(h400.optimizeButton());
    assert.equal(h400.phase(), 'error');
    const notice = h400.root().findByProps({ className: 'goal-optimize-notice' });
    assert.ok(nodeText(notice).includes(t('goalOptimize.rejected')));
    assert.equal(h400.root().findAll(n => n.type === 'button' && nodeText(n).includes(t('goalOptimize.retry'))).length, 0, 'no retry on 4xx');
  } finally { await act(async () => h400.renderer.unmount()); }

  const api502: GoalOptimizeApi = { goalDraft: async () => { const e = new Error('bad gateway') as Error & { status: number }; e.status = 502; throw e; } };
  const h502 = mount({ api: api502, initial: request });
  try {
    await h502.click(h502.optimizeButton());
    const retry = h502.buttonByText(t('goalOptimize.retry'));
    assert.ok(retry, '5xx keeps retry');
  } finally { await act(async () => h502.renderer.unmount()); }
});

test('optimize flow: an AuthError (401, no numeric status) is non-retryable and hides Retry', async () => {
  // The real Api client throws AuthError for 401; it carries no `.status`, so the name marker is
  // what must classify it as deterministic instead of offering a pointless retry.
  const apiAuth: GoalOptimizeApi = {
    goalDraft: async () => {
      const error = new Error('unauthorized') as Error & { name?: string };
      error.name = 'AuthError';
      throw error;
    },
  };
  const h = mount({ api: apiAuth, initial: request });
  try {
    await h.click(h.optimizeButton());
    await act(async () => { await new Promise(r => setImmediate(r)); });
    assert.equal(h.phase(), 'error');
    const notice = h.root().findByProps({ className: 'goal-optimize-notice' });
    assert.ok(nodeText(notice).includes(t('goalOptimize.rejected')));
    assert.equal(h.root().findAll(n => n.type === 'button' && nodeText(n).includes(t('goalOptimize.retry'))).length, 0, 'AuthError hides Retry');
  } finally { await act(async () => h.renderer.unmount()); }
});

test('regression: a REAL AuthError from ../src/api (name stays "Error", no status) is non-retryable and hides Retry', async () => {
  // The production Api client throws the genuine AuthError class for a 401. It never overrides
  // `name` (so realErr.name === 'Error') and never assigns `.status`; the strip must classify it
  // via `instanceof AuthError` instead of relying on the legacy name marker alone.
  const realAuthError = new AuthError('unauthorized', 'link_expired');
  assert.equal(realAuthError.name, 'Error', 'the real AuthError keeps the default Error name');
  assert.equal((realAuthError as { status?: number }).status, undefined, 'the real AuthError carries no numeric status');

  const api: GoalOptimizeApi = { goalDraft: async () => { throw realAuthError; } };
  let captured!: GoalOptimizeController;
  let renderer!: ReactTestRenderer;
  function Harness() {
    const [text, setText] = React.useState(request);
    const ctrl = useGoalOptimize({ api, cwd: null, text, scope: 's1', replaceText: setText, launch: () => {} });
    captured = ctrl;
    return (
      <div>
        <GoalOptimizeButton controller={ctrl} />
        {ctrl.phase === 'error' && ctrl.error && (
          <GoalOptimizeNotice error={ctrl.error} retryable={ctrl.errorRetryable} onRetry={ctrl.retry} onClose={ctrl.dismiss} />
        )}
      </div>
    );
  }
  try {
    await act(async () => { renderer = create(<Harness />); });
    const btn = renderer.root.findAll(n => n.type === 'button' && n.props.className?.includes('goal-optimize-btn'))[0];
    await act(async () => { btn.props.onClick(); });
    await act(async () => { await new Promise(r => setImmediate(r)); });
    assert.equal(captured.phase, 'error');
    assert.equal(captured.errorRetryable, false, 'a real AuthError must set errorRetryable=false');
    const retryButtons = renderer.root.findAll(n => n.type === 'button' && nodeText(n).includes(t('goalOptimize.retry')));
    assert.equal(retryButtons.length, 0, 'the Retry button is hidden for a real AuthError');
    const notice = renderer.root.findByProps({ className: 'goal-optimize-notice' });
    assert.ok(nodeText(notice).includes(t('goalOptimize.rejected')));
  } finally {
    await act(async () => renderer.unmount());
  }
});

test('regression: triggering tooLong while a fill-undo snapshot is active clears canUndoFill at hook state level', async () => {
  const api: GoalOptimizeApi = { goalDraft: async () => result };
  let captured!: GoalOptimizeController;
  let renderer!: ReactTestRenderer;
  function Harness() {
    const [text, setText] = React.useState(request);
    const ctrl = useGoalOptimize({
      api, cwd: null, text, scope: 's1',
      replaceText: setText, launch: () => {},
    });
    captured = ctrl;
    return (
      <div>
        <textarea aria-label="box" value={text} onChange={(e) => setText(e.target.value)} />
        <GoalOptimizeButton controller={ctrl} />
        {ctrl.phase === 'ready' && ctrl.result && (
          <GoalOptimizeStrip result={ctrl.result} onAccept={ctrl.accept} onFill={ctrl.fill} onDismiss={ctrl.dismiss} />
        )}
        {ctrl.phase === 'error' && ctrl.error && (
          <GoalOptimizeNotice error={ctrl.error} retryable={ctrl.errorRetryable} onRetry={ctrl.retry} onClose={ctrl.dismiss} />
        )}
        {ctrl.fillUndo && <GoalOptimizeFillUndo onUndo={ctrl.undoFill} onDismiss={ctrl.dismissFillUndo} />}
      </div>
    );
  }
  const optimizeButton = () => renderer.root.findAll(n => n.type === 'button' && n.props.className?.includes('goal-optimize-btn'))[0];
  try {
    await act(async () => { renderer = create(<Harness />); });
    await act(async () => { optimizeButton().props.onClick(); });
    await act(async () => { await new Promise(r => setImmediate(r)); });
    assert.equal(captured.phase, 'ready');
    await act(async () => { captured.fill(); });
    assert.equal(captured.canUndoFill, true, 'fill activates canUndoFill');
    assert.ok(renderer.root.findByProps({ className: 'goal-fill-undo' }), 'the undo chip is visible after fill');

    // Replace the draft with an over-long text and run again: the tooLong early return must clear
    // the fill-undo snapshot instead of leaving the chip stacked under the error notice.
    const longText = '字'.repeat(OPTIMIZE_MAX_CHARS + 1);
    await act(async () => { renderer.root.findByType('textarea').props.onChange({ target: { value: longText } }); });
    assert.equal(captured.canUndoFill, true, 'the snapshot survives typing before the next run');
    await act(async () => { optimizeButton().props.onClick(); });
    assert.equal(captured.phase, 'error');
    assert.equal(captured.canUndoFill, false, 'the tooLong branch clears canUndoFill');
    assert.equal(captured.fillUndo, null, 'the tooLong branch nulls fillUndo');
    assert.equal(renderer.root.findAll(n => n.props.className === 'goal-fill-undo').length, 0, 'the undo chip is removed');
    const notice = renderer.root.findByProps({ className: 'goal-optimize-notice' });
    assert.ok(nodeText(notice).includes(t('goalOptimize.tooLong')));
    assert.equal(renderer.root.findAll(n => n.type === 'button' && nodeText(n).includes(t('goalOptimize.retry'))).length, 0, 'tooLong hides Retry');
  } finally {
    await act(async () => renderer.unmount());
  }
});

test('optimize flow: the fill-undo chip clears on dismiss and on scope/cwd switch', async () => {
  const api: GoalOptimizeApi = { goalDraft: async () => result };
  const h = mount({ api, initial: request, scope: 's1', cwd: '/a' });
  try {
    await h.click(h.optimizeButton());
    await h.click(h.buttonByText(t('goalOptimize.fill')));
    assert.ok(h.root().findByProps({ className: 'goal-fill-undo' }));
    await h.click(h.root().findByProps({ className: 'goal-fill-undo-close' }));
    assert.equal(h.root().findAll(n => n.props.className === 'goal-fill-undo').length, 0, 'chip dismiss clears it');

    // Re-fill then switch cwd: the snapshot must not survive into the new workspace.
    await h.type(request);
    await h.click(h.optimizeButton());
    await h.click(h.buttonByText(t('goalOptimize.fill')));
    assert.ok(h.root().findByProps({ className: 'goal-fill-undo' }));
    await act(async () => { h.renderer.update(<Harness api={api} initial={request} scope="s1" cwd="/b" />); });
    assert.equal(h.root().findAll(n => n.props.className === 'goal-fill-undo').length, 0, 'cwd switch clears fill-undo');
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
    act(() => { renderer = create(<GoalOptimizeStrip result={rules} onAccept={() => {}} onFill={() => {}} onDismiss={() => {}} />); });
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

test('GoalOptimizeStrip: shows transparent model/agent attribution and honest rules fallback reasons', () => {
  const renderStrip = (value: GoalDraftResult) => {
    let renderer!: ReactTestRenderer;
    act(() => { renderer = create(<GoalOptimizeStrip result={value} onAccept={() => {}} onFill={() => {}} onDismiss={() => {}} />); });
    const strip = renderer.root.findByProps({ className: 'goal-optimize-strip' });
    const text = nodeText(strip);
    const reason = strip.props['data-fallback-reason'];
    act(() => renderer.unmount());
    return { text, reason };
  };

  const byModel = renderStrip({ ...result, generatedBy: 'model', agent: 'agy-cli', model: 'gemini-4-neon' });
  assert.ok(byModel.text.includes(t('goalOptimize.aiByTag', 'gemini-4-neon')));
  assert.equal(byModel.reason, undefined);

  const byAgent = renderStrip({ ...result, generatedBy: 'model', agent: 'codex', model: null });
  assert.ok(byAgent.text.includes(t('goalOptimize.aiByTag', 'codex')));

  const noAgent = renderStrip({ ...result, generatedBy: 'rules', fallbackReason: 'no_agent' });
  assert.ok(noAgent.text.includes(t('goalOptimize.rulesNoAgent')));
  assert.equal(noAgent.reason, 'no_agent');

  const timeout = renderStrip({ ...result, generatedBy: 'rules', fallbackReason: 'timeout' });
  assert.ok(timeout.text.includes(t('goalOptimize.rulesTimeout')));
  assert.equal(timeout.reason, 'timeout');

  const err = renderStrip({ ...result, generatedBy: 'rules', fallbackReason: 'error' });
  assert.ok(err.text.includes(t('goalOptimize.rulesError')));
  assert.equal(err.reason, 'error');
});

test('useGoalOptimize: forwards selected composer agent and model to goalDraft', async () => {
  const seen: any[] = [];
  const api: GoalOptimizeApi = {
    goalDraft: async (input) => {
      seen.push(input);
      return { ...result, generatedBy: 'model', agent: 'codex', model: 'gpt-5-codex' };
    },
  };
  const h = mount({ api, initial: request, cwd: '/tmp/repo', agent: 'codex', model: 'gpt-5-codex' });
  try {
    await h.click(h.optimizeButton());
    assert.equal(seen.length, 1);
    assert.equal(seen[0].agent, 'codex');
    assert.equal(seen[0].model, 'gpt-5-codex');
    assert.equal(seen[0].cwd, '/tmp/repo');
    assert.ok(nodeText(h.root().findByProps({ className: 'goal-optimize-strip' })).includes(t('goalOptimize.aiByTag', 'gpt-5-codex')));
  } finally { await act(async () => h.renderer.unmount()); }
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

test('P1#4: goalOptimizeAvailable exposes the trigger only on the writable fresh main draft', () => {
  const base = { selected: null, draftMain: true, draftTeam: false, demo: false, readOnlySession: false, voiceActive: false };
  assert.equal(goalOptimizeAvailable(base), true, 'the fresh main canvas is enabled');
  assert.equal(goalOptimizeAvailable({ ...base, selected: { id: 't1' } }), false, 'a selected thread hides it');
  assert.equal(goalOptimizeAvailable({ ...base, draftMain: false }), false, 'not the main draft hides it');
  assert.equal(goalOptimizeAvailable({ ...base, draftTeam: true }), false, 'team draft hides it');
  assert.equal(goalOptimizeAvailable({ ...base, demo: true }), false, 'demo session hides it');
  assert.equal(goalOptimizeAvailable({ ...base, readOnlySession: true }), false, 'read-only/link session hides it');
  assert.equal(goalOptimizeAvailable({ ...base, voiceActive: true }), false, 'active voice hides it');
});
