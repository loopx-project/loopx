import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { setLocale } from '../src/i18n/index.js';
import type { ManagerWorkStep } from '../src/loopx/manager-steps.js';
import {
  filterStewardStatusSteps,
  formatWorkStepDisplay,
  groupStewardWorkSteps,
  isNoiseStatusLabel,
  pickLatestStatusLabel,
  resolveStewardProgressLabel,
} from '../src/loopx/steward-work-steps.js';
import { StewardWorkSteps } from '../src/components/StewardWorkSteps.js';

(globalThis as unknown as { React: typeof React }).React = React;
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

function textOf(node: unknown): string {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textOf).join('');
  if (typeof node === 'object' && 'children' in node) {
    return textOf((node as { children?: unknown }).children);
  }
  return '';
}

test('denoises 16 noisy protocol-ack status lines across zh/en/ja into a single latest meaningful phase', () => {
  const spam16 = [
    'Agent 已开始处理',
    'Agent 已收到消息',
    'Agent 返回了处理状态',
    '正在读取授权范围内的 Goal 状态',
    'Agent 返回了处理状态',
    'Agent 正在思考',
    'Agent 返回了处理状态',
    'Agent 正在执行命令',
    'Agent 返回了处理状态',
    'Agent 正在思考',
    'Agent 返回了处理状态',
    'Agent 正在调用工具',
    'Agent 返回了处理状态',
    'Agent 正在执行命令',
    'Agent 返回了处理状态',
    'Agent 正在执行命令',
  ];
  assert.equal(spam16.length, 16);
  const filtered = filterStewardStatusSteps(spam16);
  assert.deepEqual(filtered, [
    '正在读取授权范围内的 Goal 状态',
    '正在思考',
    '正在执行命令',
    '正在思考',
    '正在调用工具',
    '正在执行命令',
  ]);
  assert.equal(pickLatestStatusLabel(spam16), '正在执行命令');

  // English & Japanese protocol acknowledgements are filtered as noise.
  for (const noise of [
    'Agent 返回了处理状态',
    'Agent 已收到消息',
    'Agent 已开始处理',
    'Agent returned status',
    'Agent returned processing status',
    'Agent received message',
    'Agent started processing',
    'Turn started',
    'Item completed',
    'Agent が処理ステータスを返しました',
    'エージェントがメッセージを受信しました',
    'Agent が処理を開始しました',
  ]) {
    assert.equal(isNoiseStatusLabel(noise), true, `expected noise: ${noise}`);
  }

  assert.equal(
    pickLatestStatusLabel(['Agent started processing', 'Agent received message', 'Agent is thinking', 'Agent returned status']),
    'Thinking',
  );
  assert.equal(
    pickLatestStatusLabel(['Agent が処理を開始しました', 'Agent がメッセージを受信しました', 'Agent がコマンドを実行中', 'Agent が処理ステータスを返しました']),
    'コマンドを実行中',
  );
  // Only noise while live falls back to a calm working label; when not live it stays null.
  assert.equal(
    resolveStewardProgressLabel({ statusSteps: ['Agent 已开始处理', 'Agent 已收到消息'], workSteps: [], live: true }),
    '正在处理',
  );
  assert.equal(
    resolveStewardProgressLabel({ statusSteps: ['Agent 已开始处理', 'Agent 已收到消息'], workSteps: [], live: false }),
    null,
  );
});

test('humanizes raw shell commands, regex searches, long filenames and Steward tools while preserving raw details', () => {
  const skillRead = formatWorkStepDisplay({
    id: 's-skill',
    kind: 'command',
    verb: 'read',
    state: 'completed',
    title: 'SKILL.md',
    detail: 'cat [local-path]/skills/loopx-project/SKILL.md',
    exit_code: 0,
  });
  assert.equal(skillRead.title, '读取 SKILL.md');
  assert.equal(skillRead.rawDetail, 'cat [local-path]/skills/loopx-project/SKILL.md');

  const redactedCat = formatWorkStepDisplay({
    id: 's-cat',
    kind: 'command',
    verb: 'run',
    state: 'completed',
    title: 'cat [local-path]',
    detail: 'cat [local-path]',
    exit_code: 0,
  });
  assert.equal(redactedCat.title, '读取文件内容');
  assert.equal(redactedCat.rawDetail, 'cat [local-path]');

  const sedRead = formatWorkStepDisplay({
    id: 's-sed',
    kind: 'command',
    state: 'completed',
    title: "sed -n '1,80p' apps/workbench/README.md",
    exit_code: 0,
  });
  assert.equal(sedRead.title, '读取 README.md');
  assert.equal(sedRead.rawDetail, "sed -n '1,80p' apps/workbench/README.md");

  const rgRegex = formatWorkStepDisplay({
    id: 's-rg',
    kind: 'command',
    state: 'completed',
    title: "rg -n 'Goal|完成|阻塞|待验收' [local-path]",
    detail: "rg -n 'Goal|完成|阻塞|待验收' [local-path]",
    exit_code: 0,
  });
  assert.equal(rgRegex.title, '检索 Goal 相关内容');
  assert.equal(rgRegex.rawDetail, "rg -n 'Goal|完成|阻塞|待验收' [local-path]");

  const gitStatus = formatWorkStepDisplay({
    id: 's-git',
    kind: 'command',
    state: 'completed',
    title: 'git status --short --branch',
    exit_code: 0,
  });
  assert.equal(gitStatus.title, '检查工作区状态');
  assert.equal(gitStatus.rawDetail, 'git status --short --branch');

  const managerRead = formatWorkStepDisplay({
    id: 's-mgr',
    kind: 'tool',
    state: 'completed',
    title: 'loopx · loopx_manager_read',
    detail: '{"scope":"goals"}',
  });
  assert.equal(managerRead.title, '读取管家状态');
  assert.equal(managerRead.groupKey, 'tool:manager_read');
  assert.equal(managerRead.mergeable, true);

  const longFile = '2026-12-03T16-34-33-918Z-steward-daily-summary-and-handoff-notes.md';
  const longRead = formatWorkStepDisplay({
    id: 's-long',
    kind: 'command',
    verb: 'read',
    state: 'completed',
    title: longFile,
    detail: 'cat [local-path]',
    exit_code: 0,
  });
  assert.equal(longRead.title, `读取 ${longFile}`);
  assert.equal(longRead.fullTarget, longFile);
  assert.equal(longRead.rawDetail, 'cat [local-path]');

  // Plain non-shell human titles remain untouched.
  const fixture = formatWorkStepDisplay({
    id: 's-fix',
    kind: 'command',
    state: 'running',
    title: 'Read synthetic fixture',
    detail: 'SYNTHETIC_DETAIL',
  });
  assert.equal(fixture.title, 'Read synthetic fixture');
});

test('aggregates consecutive identical read-only tools without ever merging a failed step', () => {
  const steps: ManagerWorkStep[] = [
    { id: 'r1', kind: 'tool', state: 'completed', title: 'loopx · loopx_manager_read', detail: '{"scope":"goals"}' },
    { id: 'r2', kind: 'tool', state: 'completed', title: 'loopx · loopx_manager_read', detail: '{"scope":"todos"}' },
    { id: 'r3', kind: 'tool', state: 'failed', title: 'loopx · loopx_manager_read', detail: '{"scope":"broken"}', exit_code: 2 },
    { id: 'r4', kind: 'tool', state: 'completed', title: 'loopx · loopx_manager_read', detail: '{"scope":"monitors"}' },
  ];
  const groups = groupStewardWorkSteps(steps, true);
  assert.equal(groups.length, 3);
  assert.equal(groups[0]!.items.length, 2);
  assert.equal(groups[0]!.title, '读取管家状态');
  assert.equal(groups[0]!.state, 'completed');
  assert.equal(groups[1]!.items.length, 1);
  assert.equal(groups[1]!.state, 'failed');
  assert.equal(groups[1]!.exitCode, 2);
  assert.equal(groups[2]!.items.length, 1);
  assert.equal(groups[2]!.state, 'completed');
});

test('StewardWorkSteps renders a single-line status bar, compact timeline without liveOnly/exit-0 noise, and on-demand command preview', async () => {
  const steps: ManagerWorkStep[] = [
    { id: 't1', kind: 'tool', state: 'completed', title: 'loopx · loopx_manager_read', detail: '{"scope":"goals"}' },
    { id: 't2', kind: 'tool', state: 'completed', title: 'loopx · loopx_manager_read', detail: '{"scope":"todos"}' },
    { id: 'c1', kind: 'command', verb: 'read', state: 'completed', title: 'SKILL.md', detail: 'cat [local-path]/SKILL.md', exit_code: 0 },
    { id: 'c2', kind: 'command', state: 'completed', title: "rg -n 'Goal|完成|阻塞' [local-path]", detail: "rg -n 'Goal|完成|阻塞' [local-path]", exit_code: 0 },
    { id: 'c3', kind: 'command', state: 'failed', title: 'npm test -w @loopx/workbench-web', detail: 'npm test -w @loopx/workbench-web', exit_code: 7 },
    { id: 'c4', kind: 'command', verb: 'read', state: 'running', title: '2026-12-03T16-34-33-918Z-steward-long-report-archive.md', detail: 'cat [local-path]' },
  ];
  const statusSteps = [
    'Agent 已开始处理',
    'Agent 已收到消息',
    'Agent 返回了处理状态',
    'Agent 正在执行命令',
    'Agent 返回了处理状态',
  ];

  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(createElement(StewardWorkSteps, { statusSteps, steps, live: true }));
    });

    // Collapsed: single summary button, no panel, no vertical status spam.
    const trigger = renderer!.root.findByProps({ 'data-steward-progress-bar': 'steps' });
    assert.equal(trigger.props['aria-expanded'], false);
    assert.equal(textOf(trigger.children), '正在执行命令 · 已执行 6 步 · 1 步失败');
    assert.equal(renderer!.root.findAllByProps({ 'data-steward-steps-panel': 'true' }).length, 0);

    // Expand timeline.
    await act(async () => { trigger.props.onClick(); });
    const panel = renderer!.root.findByProps({ 'data-steward-steps-panel': 'true' });
    const panelText = textOf(panel.children);

    // No liveOnly subtitle, no numbered <ol>, no repeated "已结束" / "退出码 0".
    assert.equal(renderer!.root.findAllByType('ol').length, 0);
    assert.doesNotMatch(panelText, /仅当前实时预览/);
    assert.doesNotMatch(panelText, /已结束/);
    assert.doesNotMatch(panelText, /退出码 0/);

    // Consecutive loopx_manager_read merged as ×2; raw commands hidden until clicked.
    assert.match(panelText, /读取管家状态×2/);
    assert.match(panelText, /读取 SKILL\.md/);
    assert.match(panelText, /检索 Goal 相关内容/);
    assert.match(panelText, /运行测试/);
    assert.match(panelText, /失败 · 退出码 7/);
    assert.doesNotMatch(panelText, /cat \[local-path\]\/SKILL\.md/);
    assert.doesNotMatch(panelText, /rg -n 'Goal\|完成\|阻塞'/);

    // Click single step row to reveal its raw command in <code>.
    const rgItem = renderer!.root.findByProps({ 'data-work-step': 'c2' });
    const rgBtn = rgItem.findByType('button');
    await act(async () => { rgBtn.props.onClick(); });
    const codeNodes = rgItem.findAllByType('code');
    assert.equal(codeNodes.length, 1);
    assert.equal(textOf(codeNodes[0]!.children), "rg -n 'Goal|完成|阻塞' [local-path]");

    // Click merged group row to reveal its individual sub-calls.
    const mgrGroup = renderer!.root.findByProps({ 'data-work-step-group': 'tool:manager_read' });
    await act(async () => { mgrGroup.findByType('button').props.onClick(); });
    assert.equal(mgrGroup.findAllByProps({ 'data-work-step': 't1' }).length, 1);
    assert.equal(mgrGroup.findAllByProps({ 'data-work-step': 't2' }).length, 1);
    assert.match(textOf(mgrGroup.children), /\{"scope":"goals"\}/);
    assert.match(textOf(mgrGroup.children), /\{"scope":"todos"\}/);

    // When stream drops (!live), the running step visibly marks itself as Outcome unconfirmed.
    await act(async () => {
      renderer!.update(createElement(StewardWorkSteps, { statusSteps, steps, live: false }));
    });
    const unconfirmedItem = renderer!.root.findByProps({ 'data-work-step': 'c4' });
    assert.match(textOf(unconfirmedItem.children), /结果未确认/);
    assert.match(textOf(renderer!.root.findByProps({ 'data-steward-progress-bar': 'steps' }).children), /结果未确认 · 已执行 6 步 · 1 步失败/);
  } finally {
    await act(async () => renderer?.unmount());
  }
});

test('StewardWorkSteps renders a single quiet line for status-only turns without a button or status waterfall', async () => {
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(createElement(StewardWorkSteps, {
        statusSteps: ['Agent 已开始处理', 'Agent 已收到消息', '正在读取授权范围内的 Goal 状态', 'Agent 返回了处理状态'],
        steps: [],
        live: true,
      }));
    });
    const bar = renderer!.root.findByProps({ 'data-steward-progress-bar': 'status-only' });
    assert.equal(textOf(bar.children), '正在读取授权范围内的 Goal 状态');
    assert.equal(renderer!.root.findAllByType('button').length, 0);
  } finally {
    await act(async () => renderer?.unmount());
  }
});

test('English locale formats progress summary and humanized steps cleanly', () => {
  setLocale('en');
  try {
    const read = formatWorkStepDisplay({
      id: 'en1',
      kind: 'command',
      verb: 'read',
      state: 'completed',
      title: 'SKILL.md',
      detail: 'cat [local-path]/SKILL.md',
    });
    const search = formatWorkStepDisplay({
      id: 'en2',
      kind: 'command',
      verb: 'search',
      state: 'completed',
      title: 'Goal|blocked',
      detail: "rg -n 'Goal|blocked' .",
    });
    assert.equal(read.title, 'Read SKILL.md');
    assert.equal(search.title, 'Search for Goal');
  } finally {
    setLocale('zh');
  }
});
