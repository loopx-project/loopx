import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { ApiError } from '../src/api.js';
import { setLocale, t as tr } from '../src/i18n/index.js';
import type { ManagerWorkStep } from '../src/loopx/manager-steps.js';
import {
  filterStewardStatusSteps,
  formatWorkStepDisplay,
  groupStewardWorkSteps,
  isNoiseStatusLabel,
  pickLatestStatusLabel,
  resolveStewardProgressLabel,
} from '../src/loopx/steward-work-steps.js';
import { FileLinkJump } from '../src/components/EntityMarkdown.js';
import { CoreWorkTimeline, StewardWorkSteps } from '../src/components/StewardWorkSteps.js';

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
    '处理中',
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
  assert.equal(skillRead.activityKind, 'read');
  assert.equal(skillRead.isShellCommand, true);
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
  assert.equal(rgRegex.activityKind, 'search');
  assert.equal(rgRegex.isShellCommand, true);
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
  assert.equal(managerRead.activityKind, 'read');
  assert.equal(managerRead.isShellCommand, false);
  assert.equal(managerRead.groupKey, 'tool:manager_read');
  assert.equal(managerRead.mergeable, true);

  const genericTool = formatWorkStepDisplay({
    id: 's-tool',
    kind: 'tool',
    state: 'completed',
    title: 'mcp · custom_dispatch',
    detail: '{"ok":true}',
  });
  assert.equal(genericTool.activityKind, 'tool');
  assert.equal(genericTool.isShellCommand, false);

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

test('StewardWorkSteps renders a ThreadView-aligned borderless progress line, hairline timeline, elapsed time and on-demand command preview', async () => {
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

    const trigger = renderer!.root.findByProps({ 'data-steward-progress-bar': 'steps' });
    assert.equal(trigger.props['aria-expanded'], true);
    assert.match(trigger.props.className, /\bwork-toggle\b/);
    assert.equal(renderer!.root.findAllByProps({ className: 'steward-work-breath-dot' }).length, 1);
    const run = () => renderer!.root.findByProps({ className: 'step-head run-head' });
    assert.match(textOf(run().children), /6 步 · 运行中/);
    assert.doesNotMatch(JSON.stringify(renderer!.toJSON()), /steward-long-report|SKILL\.md/);
    await act(async () => run().props.onClick());
    assert.equal(textOf(trigger.children), '处理中· 6 步· 1 步失败');
    const panel = renderer!.root.findByProps({ 'data-steward-steps-panel': 'true' });
    assert.match(panel.props.className, /\bwork-body\b/);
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
    assert.match(panelText, /退出码 7/);
    assert.doesNotMatch(panelText, /失败 · 退出码 7/);
    assert.doesNotMatch(panelText, /cat \[local-path\]\/SKILL\.md/);
    assert.doesNotMatch(panelText, /rg -n 'Goal\|完成\|阻塞'/);

    // Click single shell command row to reveal raw command with ThreadView .step-command styling.
    const rgItem = renderer!.root.findByProps({ 'data-work-step': 'c2' });
    const rgBtn = rgItem.findByType('button');
    await act(async () => { rgBtn.props.onClick(); });
    const rgPre = rgItem.findByType('pre');
    assert.match(rgPre.props.className, /\bstep-command\b/);
    const codeNodes = rgItem.findAllByType('code');
    assert.equal(codeNodes.length, 1);
    assert.equal(textOf(codeNodes[0]!.children), "rg -n 'Goal|完成|阻塞' [local-path]");

    // Click merged tool group row to reveal its individual sub-calls (without .step-command prefix).
    const mgrGroup = renderer!.root.findByProps({ 'data-work-step-group': 'tool:manager_read' });
    await act(async () => { mgrGroup.findByType('button').props.onClick(); });
    assert.equal(mgrGroup.findAllByProps({ 'data-work-step': 't1' }).length, 1);
    assert.equal(mgrGroup.findAllByProps({ 'data-work-step': 't2' }).length, 1);
    assert.doesNotMatch(mgrGroup.findAllByType('pre')[0]!.props.className, /\bstep-command\b/);
    assert.match(textOf(mgrGroup.children), /\{"scope":"goals"\}/);
    assert.match(textOf(mgrGroup.children), /\{"scope":"todos"\}/);

    // When stream drops (!live) while a step is still running, mark Outcome unconfirmed.
    await act(async () => {
      renderer!.update(createElement(StewardWorkSteps, { statusSteps, steps, live: false }));
    });
    assert.equal(renderer!.root.findAllByProps({ className: 'steward-work-breath-dot' }).length, 0);
    assert.equal(trigger.props['aria-expanded'], false);
    assert.doesNotMatch(JSON.stringify(renderer!.toJSON()), /steward-long-report|SKILL\.md/);
    assert.equal(textOf(trigger.children), '结果未确认· 1 步失败');
    await act(async () => trigger.props.onClick());
    assert.equal(run().props['aria-expanded'], false);
    assert.match(textOf(run().children), /6 步 · 结果未确认/);
    await act(async () => run().props.onClick());
    const unconfirmedItem = renderer!.root.findByProps({ 'data-work-step': 'c4' });
    assert.match(textOf(unconfirmedItem.children), /结果未确认/);
    assert.equal(
      textOf(renderer!.root.findByProps({ 'data-steward-progress-bar': 'steps' }).children),
      '结果未确认· 6 步· 1 步失败',
    );

    // When all steps settle cleanly with start/end timestamps, render ThreadView "用时 23 秒 · 6 步 · 1 步失败".
    const settledSteps = steps.map(step => (step.state === 'running' ? { ...step, state: 'completed' as const, exit_code: 0 } : step));
    await act(async () => {
      renderer!.update(createElement(StewardWorkSteps, {
        statusSteps,
        steps: settledSteps,
        live: false,
        startedAt: '2026-12-08T01:00:00.000Z',
        endedAt: '2026-12-08T01:00:23.000Z',
      }));
    });
    assert.equal(
      textOf(renderer!.root.findByProps({ 'data-steward-progress-bar': 'steps' }).children),
      '用时 23 秒· 6 步· 1 步失败',
    );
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

test('0-step sending/streaming/stopping progress labels work across zh/en/ja and render ThreadView-aligned elapsed bar', async () => {
  const expectedByLocale = [
    ['zh', '正在发送给管家…', '正在思考…', '正在停止…'],
    ['en', 'Sending to steward…', 'Thinking…', 'Stopping…'],
    ['ja', '執事へ送信中…', '思考中…', '停止しています…'],
  ] as const;

  for (const [loc, sending, thinking, stopping] of expectedByLocale) {
    setLocale(loc);
    try {
      assert.equal(resolveStewardProgressLabel({ statusSteps: [], workSteps: [], live: true, turnState: 'sending' }), sending);
      assert.equal(resolveStewardProgressLabel({ statusSteps: [], workSteps: [], live: true, turnState: 'streaming' }), thinking);
      assert.equal(resolveStewardProgressLabel({ statusSteps: [], workSteps: [], live: true, stopping: true, turnState: 'stopping' }), stopping);
    } finally {
      setLocale('zh');
    }
  }

  let renderer: ReactTestRenderer | undefined;
  try {
    const startedAt = new Date(Date.now() - 18_200).toISOString();

    // 1) 0-step sending state renders breathing dot + direct sending phase + elapsed duration.
    await act(async () => {
      renderer = create(createElement(StewardWorkSteps, {
        statusSteps: [],
        steps: [],
        live: true,
        turnState: 'sending',
        startedAt,
      }));
    });
    const sendingBar = renderer!.root.findByProps({ 'data-steward-progress-bar': 'status-only' });
    assert.equal(sendingBar.props['data-turn-state'], 'sending');
    assert.match(sendingBar.props.className, /\bwork-toggle\b/);
    assert.equal(renderer!.root.findAllByProps({ className: 'steward-work-breath-dot' }).length, 1);
    assert.match(textOf(sendingBar.children), /^正在发送给管家… · 1[89] 秒$/);

    // 2) 0-step streaming state (e.g. reopened active_turn before SSE replay) renders thinking + elapsed.
    await act(async () => {
      renderer!.update(createElement(StewardWorkSteps, {
        statusSteps: [],
        steps: [],
        live: true,
        turnState: 'streaming',
        startedAt,
      }));
    });
    const thinkingBar = renderer!.root.findByProps({ 'data-steward-progress-bar': 'status-only' });
    assert.equal(thinkingBar.props['data-turn-state'], 'streaming');
    assert.match(textOf(thinkingBar.children), /^正在思考… · 1[89] 秒$/);

    // 3) 0-step stopping state renders stopping + elapsed.
    await act(async () => {
      renderer!.update(createElement(StewardWorkSteps, {
        statusSteps: [],
        steps: [],
        live: true,
        stopping: true,
        turnState: 'stopping',
        startedAt,
      }));
    });
    const stoppingBar = renderer!.root.findByProps({ 'data-steward-progress-bar': 'status-only' });
    assert.equal(stoppingBar.props['data-turn-state'], 'stopping');
    assert.match(textOf(stoppingBar.children), /^正在停止… · 1[89] 秒$/);

    // 4) Once steps arrive, switches cleanly into ThreadView-aligned steps trigger with elapsed time.
    await act(async () => {
      renderer!.update(createElement(StewardWorkSteps, {
        statusSteps: ['正在读取 Goal 状态'],
        steps: [
          { id: 's1', kind: 'tool', state: 'completed', title: 'loopx · loopx_manager_read', detail: '{}' },
          { id: 's2', kind: 'tool', state: 'completed', title: 'loopx · loopx_manager_read', detail: '{}' },
          { id: 's3', kind: 'command', verb: 'read', state: 'completed', title: 'README.md', detail: 'cat README.md', exit_code: 0 },
          { id: 's4', kind: 'command', verb: 'run', state: 'running', title: 'git status', detail: 'git status' },
        ],
        live: true,
        turnState: 'streaming',
        startedAt,
      }));
    });
    const trigger = renderer!.root.findByProps({ 'data-steward-progress-bar': 'steps' });
    assert.equal(trigger.props['data-turn-state'], 'streaming');
    assert.doesNotMatch(textOf(trigger.children), /检查工作区状态/);
    assert.equal(trigger.props['aria-expanded'], true);
    await act(async () => { trigger.props.onClick(); });
    assert.match(textOf(trigger.children), /^处理中 · 1[89] 秒· 4 步$/);
  } finally {
    await act(async () => renderer?.unmount());
  }
});

test('shortens workspace paths in step titles and targets, invokes onOpenFile with full path, and falls back to clipboard with timer cleanup', async t => {
  setLocale('zh');
  const root = '/repo/example-workspace';
  const fullPath = `${root}/apps/workbench/packages/web/src/components/ExamplePanel.tsx`;
  const readStep: ManagerWorkStep = {
    id: 'r-abs',
    kind: 'command',
    verb: 'read',
    state: 'completed',
    title: fullPath,
    detail: `cat ${fullPath}`,
    exit_code: 0,
  };
  const longNonPathStep: ManagerWorkStep = {
    id: 'note-long',
    kind: 'command',
    state: 'completed',
    title: 'Inspect the remote configuration and compare all active rules carefully',
    detail: 'loopx inspect --all',
    exit_code: 0,
  };
  const formatted = formatWorkStepDisplay(readStep, [root]);
  assert.equal(formatted.fullTarget, fullPath);
  assert.equal(formatted.displayTarget, 'apps/workbench/packages/web/src/components/ExamplePanel.tsx');
  assert.equal(formatted.isFileTarget, true);

  const nonPath = formatWorkStepDisplay(longNonPathStep, [root]);
  assert.equal(nonPath.isFileTarget, false);

  const opened: string[] = [];
  const copied: string[] = [];
  const prevDoc = Object.getOwnPropertyDescriptor(globalThis, 'document');
  const prevWin = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const prevNav = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
  Object.defineProperty(globalThis, 'window', { configurable: true, value: { isSecureContext: true } });
  Object.defineProperty(globalThis, 'navigator', {
    configurable: true,
    value: { clipboard: { writeText: async (value: string) => { copied.push(value); } } },
  });
  Object.defineProperty(globalThis, 'document', {
    configurable: true,
    value: {
      createElement: () => ({ value: '', style: {}, setAttribute() {}, select() {}, setSelectionRange() {}, remove() {} }),
      body: { appendChild() {} },
      execCommand: () => false,
    },
  });
  t.after(() => {
    if (prevDoc) Object.defineProperty(globalThis, 'document', prevDoc);
    else Reflect.deleteProperty(globalThis, 'document');
    if (prevWin) Object.defineProperty(globalThis, 'window', prevWin);
    else Reflect.deleteProperty(globalThis, 'window');
    if (prevNav) Object.defineProperty(globalThis, 'navigator', prevNav);
    else Reflect.deleteProperty(globalThis, 'navigator');
  });

  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(createElement(CoreWorkTimeline, {
      live: false,
      roots: [root],
      steps: [readStep, longNonPathStep],
      onOpenFile: async (path: string) => {
        opened.push(path);
        if (opened.length === 2) throw new Error('unavailable');
      },
    }));
  });
  await act(async () => { ui.root.findByProps({ className: 'step-head run-head' }).props.onClick(); });

  // Non-path long title renders plain target text without a clickable file button.
  const longItem = ui.root.findByProps({ 'data-work-step': 'note-long' });
  await act(async () => { longItem.findByType('button').props.onClick(); });
  assert.equal(longItem.findAllByProps({ className: 'file-link steward-work-step-target-btn' }).length, 0);

  // File step shows shortened path as a clickable button, keeps full path in title & invokes onOpenFile.
  const readItem = ui.root.findByProps({ 'data-work-step': 'r-abs' });
  await act(async () => { readItem.findByType('button').props.onClick(); });
  const targetBtn = readItem.findByProps({ className: 'file-link steward-work-step-target-btn' });
  assert.equal(textOf(targetBtn.children), 'apps/workbench/packages/web/src/components/ExamplePanel.tsx');
  assert.match(String(targetBtn.props.title), /\/repo\/example-workspace\/apps\/workbench\/packages\/web\/src\/components\/ExamplePanel\.tsx/);
  assert.match(readItem.findByType('pre').props.className, /\bstep-command\b/);

  await act(async () => { targetBtn.props.onClick(); });
  assert.deepEqual(opened, [fullPath]);
  assert.deepEqual(copied, []);

  // Second click fails onOpenFile and falls back to clipboard copy with status note, then unmounts cleanly.
  await act(async () => {
    targetBtn.props.onClick();
    await new Promise(resolve => setImmediate(resolve));
  });
  assert.deepEqual(opened, [fullPath, fullPath]);
  assert.deepEqual(copied, [fullPath]);
  assert.equal(textOf(readItem.findByProps({ role: 'status' }).children), tr('view.noPreviewCopied'));
  await act(async () => { ui.unmount(); });
});

test('StewardWorkSteps FileTargetButton routes through FileLinkJump with shortened labels and copy fallback', async t => {
  setLocale('zh');
  const root = '/repo/example-workspace';
  const textPath = `${root}/src/app.ts:12`;
  const imagePath = `${root}/shots/ui.png`;
  const htmlPath = `${root}/dist/index.html`;
  const htmlLinePath = `${root}/dist/index.html:4`;
  const missingPath = `${root}/src/missing.ts`;
  const brokenPath = `${root}/src/broken.ts`;
  const steps: ManagerWorkStep[] = [
    { id: 's-text', kind: 'command', verb: 'read', state: 'completed', title: textPath },
    { id: 's-img', kind: 'command', verb: 'read', state: 'completed', title: imagePath },
    { id: 's-html', kind: 'command', verb: 'read', state: 'completed', title: htmlPath },
    { id: 's-html-line', kind: 'command', verb: 'read', state: 'completed', title: htmlLinePath },
    { id: 's-missing', kind: 'command', verb: 'read', state: 'completed', title: missingPath },
    { id: 's-broken', kind: 'command', verb: 'read', state: 'completed', title: brokenPath },
  ];

  const textOpened: string[] = [];
  const fileOpened: string[] = [];
  const previewOpened: string[] = [];
  const copied: string[] = [];
  const prevDoc = Object.getOwnPropertyDescriptor(globalThis, 'document');
  const prevWin = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const prevNav = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
  Object.defineProperty(globalThis, 'window', { configurable: true, value: { isSecureContext: true } });
  Object.defineProperty(globalThis, 'navigator', {
    configurable: true,
    value: { clipboard: { writeText: async (value: string) => { copied.push(value); } } },
  });
  Object.defineProperty(globalThis, 'document', {
    configurable: true,
    value: {
      createElement: () => ({ value: '', style: {}, setAttribute() {}, select() {}, setSelectionRange() {}, remove() {} }),
      body: { appendChild() {} },
      execCommand: () => false,
    },
  });
  t.after(() => {
    if (prevDoc) Object.defineProperty(globalThis, 'document', prevDoc);
    else Reflect.deleteProperty(globalThis, 'document');
    if (prevWin) Object.defineProperty(globalThis, 'window', prevWin);
    else Reflect.deleteProperty(globalThis, 'window');
    if (prevNav) Object.defineProperty(globalThis, 'navigator', prevNav);
    else Reflect.deleteProperty(globalThis, 'navigator');
  });

  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(
      createElement(
        FileLinkJump.Provider,
        {
          value: {
            openText: async (path: string) => {
              if (path === missingPath) throw new ApiError('not found', {}, 404);
              if (path === brokenPath) throw new Error('boom');
              textOpened.push(path);
            },
            openFile: async (path: string) => {
              fileOpened.push(path);
            },
            openPreview: (path: string) => {
              previewOpened.push(path);
            },
          },
        },
        createElement(StewardWorkSteps, {
          live: false,
          roots: [root],
          steps,
        }),
      ),
    );
  });
  t.after(() => act(async () => { ui.unmount(); }));

  await act(async () => { ui.root.findByProps({ 'data-steward-progress-bar': 'steps' }).props.onClick(); });
  await act(async () => { ui.root.findByProps({ className: 'step-head run-head' }).props.onClick(); });

  const clickTarget = async (stepId: string, expectedDisplay: string) => {
    const item = ui.root.findByProps({ 'data-work-step': stepId });
    await act(async () => { item.findByType('button').props.onClick(); });
    const btn = item.findByProps({ className: 'file-link steward-work-step-target-btn' });
    assert.equal(textOf(btn.children), expectedDisplay);
    await act(async () => {
      btn.props.onClick();
      await new Promise(resolve => setImmediate(resolve));
    });
    return item;
  };

  await clickTarget('s-text', 'src/app.ts:12');
  await clickTarget('s-img', 'shots/ui.png');
  await clickTarget('s-html', 'dist/index.html');
  await clickTarget('s-html-line', 'dist/index.html:4');
  const missingItem = await clickTarget('s-missing', 'src/missing.ts');
  const brokenItem = await clickTarget('s-broken', 'src/broken.ts');

  assert.deepEqual(textOpened, [textPath, htmlLinePath]);
  assert.deepEqual(fileOpened, [imagePath]);
  assert.deepEqual(previewOpened, [htmlPath]);
  assert.deepEqual(copied, [missingPath, brokenPath]);
  assert.equal(textOf(missingItem.findByProps({ role: 'status' }).children), tr('view.missingCopied'));
  assert.equal(textOf(brokenItem.findByProps({ role: 'status' }).children), tr('view.noPreviewCopied'));
});

test('CoreWorkTimeline shortens absolute path command titles via roots and preserves fullTitle tooltip', () => {
  setLocale('zh');
  const root = '/repo/workspace';
  const step: ManagerWorkStep = {
    id: 'cmd-abs',
    kind: 'command',
    state: 'completed',
    title: `Check ${root}/apps/workbench/src/index.ts`,
    detail: `node ${root}/apps/workbench/src/index.ts`,
    exit_code: 0,
  };
  const formatted = formatWorkStepDisplay(step, [root]);
  assert.equal(formatted.title, 'Check apps/workbench/src/index.ts');
  assert.equal(formatted.fullTitle, `Check ${root}/apps/workbench/src/index.ts`);
  const groups = groupStewardWorkSteps([step], false, [root]);
  assert.equal(groups[0]!.title, 'Check apps/workbench/src/index.ts');
  assert.equal(groups[0]!.fullTitle, `Check ${root}/apps/workbench/src/index.ts`);
});
