import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { act, create, type ReactTestInstance } from 'react-test-renderer';
import { GoalControllerProfile } from '../src/components/GoalControllerProfile';
import { setLocale, t } from '../src/i18n';
import type { ControllerProfilePreview } from '../src/loopx/launch';

(globalThis as unknown as { React: typeof React }).React = React;

function textOf(node: ReactTestInstance | null | undefined): string {
  if (!node) return '';
  return node.children.map(child => (typeof child === 'string' ? child : textOf(child))).join('');
}

async function renderReviewedPreview(preview: ControllerProfilePreview) {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes('/api/loopx/status.json')) {
      return new Response(JSON.stringify({
        goal_filter: 'goal-1',
        attention_queue: {
          items: [{
            goal_id: 'goal-1',
            agent_todos: {
              items: [{ todo_id: 'todo_1', text: 'Audit effective config', status: 'open', task_class: 'advancement_task' }],
            },
            user_todos: { items: [] },
          }],
        },
      }), { status: 200, headers: { 'Content-Type': 'application/json' } });
    }
    if (url.includes('/api/loopx/controller-profile/')) {
      return new Response(JSON.stringify(preview), { status: 200, headers: { 'Content-Type': 'application/json' } });
    }
    return new Response('{}', { status: 404 });
  }) as typeof fetch;

  try {
    const ui = create(React.createElement(GoalControllerProfile, {
      token: 'tok', goalId: 'goal-1', threadId: 'thread-1', writable: true,
    }));
    const chooseLabel = t('loopx.controller.profile.chooseTask');
    const trigger = ui.root.find(node => node.type === 'button' && textOf(node).includes(chooseLabel));
    await act(async () => { trigger.props.onClick(); });
    await act(async () => { await new Promise(r => setImmediate(r)); });
    const pick = ui.root.find(node => node.type === 'button' && textOf(node) === 'Audit effective config');
    await act(async () => { pick.props.onClick(); });

    const inputs = ui.root.findAllByType('input');
    await act(async () => { inputs[0]!.props.onChange({ target: { value: 'packages/worker' } }); });
    await act(async () => { inputs[1]!.props.onChange({ target: { value: '120' } }); });

    const form = ui.root.findByType('form');
    await act(async () => { form.props.onSubmit({ preventDefault: () => {} }); });
    await act(async () => { await new Promise(r => setImmediate(r)); });
    return ui;
  } finally {
    globalThis.fetch = originalFetch;
  }
}

test('GoalControllerProfile renders Fold high_watermark, Git rollback-safe isolation, and expandable startup fingerprint', async () => {
  setLocale('en');
  const fp = '0123456789abcdef'.repeat(4);
  const ui = await renderReviewedPreview({
    iterationContext: 'fresh',
    operatorInput: false,
    workSelected: true,
    launchId: '11111111-1111-4111-8111-111111111111',
    workerWorkspace: 'packages/worker',
    effectiveLaunchConfig: {
      schemaVersion: 'loopx_effective_launch_config_v0',
      startupFingerprint: fp,
      startupFingerprintShort: fp.slice(0, 12),
      fold: {
        configuredMode: 'high_watermark',
        effectiveMode: 'high_watermark',
        source: 'goal_policy',
        hostId: 'codex-cli',
        hostTier: 'orchestrated_app',
        hostSupportsFold: true,
        keepRawFallback: false,
        fallbackReason: null,
        highWatermarkRatio: 0.85,
        highWatermarkTokens: null,
      },
      workspaceIsolation: {
        mode: 'git_worktree',
        rollbackSafe: true,
        nonGitDegraded: false,
      },
    },
  });
  try {
    const fold = ui.root.findByProps({ 'data-testid': 'controller-effective-fold' });
    const iso = ui.root.findByProps({ 'data-testid': 'controller-workspace-isolation' });
    const digest = ui.root.findByProps({ 'data-testid': 'controller-startup-fingerprint' });
    assert.match(textOf(fold), /High-watermark fold · orchestrated_app/);
    assert.match(textOf(iso), /Git worktree · rollback safe/);
    assert.equal(iso.props.className, undefined);
    assert.ok(textOf(digest).includes(fp.slice(0, 12)));
    assert.ok(textOf(digest).includes(fp));
  } finally {
    ui.unmount();
  }
});

test('GoalControllerProfile renders KeepRaw host-unsupported fallback and non-Git degraded warning honestly', async () => {
  setLocale('zh');
  const fp = 'fedcba9876543210'.repeat(4);
  const ui = await renderReviewedPreview({
    iterationContext: 'fresh',
    operatorInput: true,
    workSelected: true,
    launchId: '22222222-2222-4222-8222-222222222222',
    workerWorkspace: 'worker',
    effectiveLaunchConfig: {
      schemaVersion: 'loopx_effective_launch_config_v0',
      startupFingerprint: fp,
      startupFingerprintShort: fp.slice(0, 12),
      fold: {
        configuredMode: 'high_watermark',
        effectiveMode: 'keep_raw',
        source: 'cli',
        hostId: 'generic-cli',
        hostTier: 'boundary_cli',
        hostSupportsFold: false,
        keepRawFallback: true,
        fallbackReason: 'host_unsupported',
        highWatermarkRatio: null,
        highWatermarkTokens: null,
      },
      workspaceIsolation: {
        mode: 'non_git_degraded',
        rollbackSafe: false,
        nonGitDegraded: true,
      },
    },
  });
  try {
    const fold = ui.root.findByProps({ 'data-testid': 'controller-effective-fold' });
    const iso = ui.root.findByProps({ 'data-testid': 'controller-workspace-isolation' });
    assert.match(textOf(fold), /KeepRaw（宿主不支持折叠）· boundary_cli/);
    assert.match(textOf(iso), /非 Git 目录 · 降级模式/);
    assert.equal(iso.props.className, 'goal-controller-profile-degraded');
  } finally {
    setLocale('en');
    ui.unmount();
  }
});

test('GoalControllerProfile omits effective launch rows cleanly when older Core preview does not supply them', async () => {
  setLocale('en');
  const ui = await renderReviewedPreview({
    iterationContext: 'fresh',
    operatorInput: false,
    workSelected: true,
    launchId: '33333333-3333-4333-8333-333333333333',
    workerWorkspace: 'worker',
  });
  try {
    assert.equal(ui.root.findAllByProps({ 'data-testid': 'controller-effective-fold' }).length, 0);
    assert.equal(ui.root.findAllByProps({ 'data-testid': 'controller-workspace-isolation' }).length, 0);
    assert.equal(ui.root.findAllByProps({ 'data-testid': 'controller-startup-fingerprint' }).length, 0);
  } finally {
    ui.unmount();
  }
});
