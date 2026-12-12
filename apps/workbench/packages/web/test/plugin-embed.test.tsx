import assert from 'node:assert/strict';
import { test } from 'node:test';
import { useState, type ComponentProps } from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import type { Api, Thread } from '../src/api';
import { PluginGoalCockpit } from '../src/components/PluginGoalCockpit';
import { parseLoopxStatus } from '../src/loopx/status';
import type { GoalSection } from '../src/loopx/goal-navigation';
import { createPluginBridge, detectPluginEmbed, usePluginEmbed } from '../src/plugin-embed';

test('explicit query wins over Webview and frame signals; exit overrides surface', () => {
  assert.deepEqual(detectPluginEmbed({ search: '?embed=plugin&host=agy&cwd=%2Fdemo%2Fmy+app', framed: true, vscode: true }),
    { active: true, detection: 'explicit_query', host: 'agy', cwd: '/demo/my app', canExitToFull: true });
  for (const search of ['?embed=1', '?surface=plugin']) assert.equal(detectPluginEmbed({ search }).detection, 'explicit_query');
  for (const embed of ['0', 'full']) {
    assert.deepEqual(detectPluginEmbed({ search: '?surface=plugin&host=agy&cwd=/demo&embed=' + embed, framed: true, vscode: true }),
      { active: false, detection: 'none', host: null, cwd: null, canExitToFull: false });
  }
});

test('standalone tabs, unrelated queries and extension-looking substrings stay off', () => {
  for (const search of ['', '?embed=yes', '?host=cursor&cwd=/demo']) {
    assert.equal(detectPluginEmbed({ search, referrer: 'https://outside.example/vscode-webview://id' }).active, false);
  }
  assert.equal(detectPluginEmbed({ search: '?embed=1&cwd=javascript:alert' }).cwd, null);
});

test('VS Code API, extension ancestors and plain frames are detected independently', () => {
  assert.equal(detectPluginEmbed({ search: '', vscode: true }).detection, 'vscode_webview');
  for (const scheme of ['vscode-webview', 'chrome-extension', 'moz-extension']) {
    const referrer = scheme + '://abc/view';
    assert.equal(detectPluginEmbed({ search: '', referrer, framed: true }).detection, 'vscode_webview');
    assert.equal(detectPluginEmbed({ search: '', ancestors: ['https://outside.example', referrer] }).detection, 'vscode_webview');
  }
  assert.equal(detectPluginEmbed({ search: '', framed: true }).detection, 'iframe');
});

function frame(origin = 'vscode-webview://test') {
  const sent: { data: Record<string, unknown>; target: string }[] = [];
  const parent = { postMessage: (data: Record<string, unknown>, target: string) => sent.push({ data, target }) };
  const listeners = new Set<(event: MessageEvent) => void>();
  const location = new URL('http://localhost:8080/?embed=plugin&cwd=/demo/project&keep=yes');
  const timers = new Map<number, () => void>();
  let seq = 0;
  const win = {
    location, parent, top: parent,
    document: { referrer: origin + '/view' },
    history: { replaceState: (_: unknown, _title: string, url: URL) => { location.href = url.href; } },
    addEventListener: (_: string, fn: (event: MessageEvent) => void) => listeners.add(fn),
    removeEventListener: (_: string, fn: (event: MessageEvent) => void) => listeners.delete(fn),
    setTimeout: (fn: () => void) => { timers.set(++seq, fn); return seq; },
    clearTimeout: (id: number) => timers.delete(id),
  } as unknown as Window;
  return { win, sent, listeners, location,
    tick() { for (const fn of timers.values()) fn(); timers.clear(); },
    emit(data: unknown, from = origin, source: unknown = parent) {
      for (const listener of listeners) listener({ data, origin: from, source } as MessageEvent);
    } };
}

test('bridge pins target and source, rejects malformed commands and removes listeners', () => {
  const f = frame('chrome-extension://abc');
  const changes: string[] = [];
  const bridge = createPluginBridge(f.win, path => changes.push(path), id => changes.push(id));
  bridge.ready('one');
  bridge.openFile('docs/result.md');
  for (const path of ['../file', 'javascript:bad', 'https://outside.example', '//outside', '/api/token', 'bad\npath']) {
    assert.equal(bridge.openFile(path), false);
  }
  assert.deepEqual(f.sent, [
    { data: { type: 'loopx:ready', mode: 'plugin', goalId: 'one' }, target: 'chrome-extension://abc' },
    { data: { type: 'loopx:open-file', path: 'docs/result.md', goalId: 'one' }, target: 'chrome-extension://abc' },
  ]);
  const set = { type: 'loopx:set-cwd', cwd: '/other' };
  f.emit(set, 'https://outside.example');
  f.emit(set, 'chrome-extension://other');
  f.emit(set, undefined, {});
  for (const data of [null, [], 'bad', { ...set, cwd: 1 }, { ...set, cwd: 'relative' },
    { type: 'loopx:select-goal', goalId: '../bad' }, { type: 'loopx:select-goal', goalId: '' }, { type: 'loopx:run', goalId: 'one' }]) f.emit(data);
  f.emit(set);
  f.emit({ type: 'loopx:select-goal', goalId: 'two' });
  bridge.dispose();
  f.emit(set);
  assert.deepEqual(changes, ['/other', 'two']);
  assert.equal(f.listeners.size, 0);
});

test('a public frame gets no data and cannot drive the Workbench even with an explicit plugin URL', () => {
  for (const origin of ['https://outside.example', 'https://localhost.example', 'http://127.0.0.1.example']) {
    const f = frame(origin);
    const bridge = createPluginBridge(f.win, assert.fail, assert.fail);
    bridge.ready('one');
    bridge.openFile('/demo/report');
    f.emit({ type: 'loopx:set-cwd', cwd: '/other' });
    let fallback = 0;
    bridge.discuss('one', undefined, () => fallback++);
    assert.equal(fallback, 1);
    assert.equal(f.sent.length, 0);
    bridge.dispose();
  }
});

test('discussion waits for a matching receipt; stale, unmounted and superseded requests cannot navigate', () => {
  const f = frame('http://127.0.0.1:4567');
  const bridge = createPluginBridge(f.win, () => {}, assert.fail);
  let count = 0;
  const ask = () => bridge.discuss('one', 'task1', () => count++);
  ask();
  const { data } = f.sent[0];
  assert.equal(data.type, 'loopx:discuss-item');
  assert.equal(data.goalId, 'one');
  assert.equal(data.taskId, 'task1');
  f.emit({ type: 'loopx:ack', requestId: data.requestId });
  f.tick();
  assert.equal(count, 0);
  ask();
  f.emit({ type: 'loopx:ack', requestId: data.requestId });
  f.tick();
  assert.equal(count, 1);
  ask();
  bridge.ready('two');
  f.tick();
  ask();
  f.emit({ type: 'loopx:set-cwd', cwd: '/other' });
  f.tick();
  ask();
  bridge.dispose();
  f.tick();
  assert.equal(count, 1);
});

test('VS Code handle is acquired once across remounts and accepts native webview messages', () => {
  const f = frame();
  let calls = 0;
  const ids: string[] = [];
  const output: unknown[] = [];
  const win = Object.assign(f.win, { acquireVsCodeApi: () => {
    calls++;
    return { postMessage: (message: unknown) => output.push(message) };
  } });
  for (let i = 0; i < 2; i++) {
    const bridge = createPluginBridge(win, assert.fail, id => ids.push(id));
    bridge.ready(null);
    f.emit({ type: 'loopx:select-goal', goalId: 'test' }, '', null);
    bridge.dispose();
  }
  assert.equal(calls, 1);
  assert.equal(output.length, 2);
  assert.deepEqual(ids, ['test', 'test']);
  assert.equal(f.sent.length, 0);
});

const status = parseLoopxStatus({
  run_history: { goals: ['running', 'gate', 'completed', 'other', 'paused'].map(id =>
    ({ id, display_name: id, status: id === 'completed' ? 'completed' : 'active', activation_state: id === 'paused' ? 'stopped' : 'active' })) },
  attention_queue: { items: [{ goal_id: 'running', agent_todos: { total_count: 7, done_count: 4 } }] },
});
const threads = status.goals.map(({ goalId }) => ({
  id: 'thread-' + goalId, cwd: goalId === 'other' ? '/demo/project-old' : goalId === 'gate' ? '/worktrees/demo' : '/demo/project/',
  worktree: goalId === 'gate' ? { of: '/demo/project' } : undefined, loopxInfo: { goalId },
})) as Thread[];
const turns = (goalId: string) => ({
  ok: true, goalId, execution: { goalId, mode: goalId === 'running' ? 'autonomous' : 'co_create' }, budget: {},
  turns: [{ status: goalId === 'gate' ? 'needs_user' : 'verified',
    gate: goalId === 'gate' ? { prompt: 'Choose a release' } : null,
    evidenceSummary: goalId === 'completed' ? 'Tests passed' : 'Latest update',
    artifacts: goalId === 'completed' ? [{ label: 'PR 42', kind: 'pr', href: 'https://example.org/pull/42' },
      { label: 'Report', kind: 'file', href: 'report.md' }] : [] }],
});
const api = { goalInlineTurns: async (id: string) => turns(id) } as unknown as Api;
type Props = ComponentProps<typeof PluginGoalCockpit>;
function Harness({ createLoop, client }: { createLoop: (cwd?: string) => void; client: Api }) {
  const embed = usePluginEmbed();
  const [selection, select] = useState<{ id: string; section: GoalSection }>();
  if (!embed.active) return <aside>Workbench</aside>;
  return <PluginGoalCockpit embed={embed} api={client} threads={threads}
    read={{ status, failure: null, loading: false, at: 1, reload() {} }}
    control={{} as Props['control']} directory={!selection} goalId={selection?.id ?? null}
    section={selection?.section ?? 'overview'} onBack={() => select(undefined)} onNew={createLoop}
    onGoal={(id, section) => select({ id, section })} onChat={id => select({ id, section: 'conversations' })} onFile={assert.fail} />;
}

async function mount(client = api) {
  const f = frame();
  const created: (string | undefined)[] = [];
  const previous = globalThis.window;
  Object.assign(globalThis, { window: f.win });
  let tree!: ReactTestRenderer;
  await act(async () => { tree = create(<Harness createLoop={cwd => created.push(cwd)} client={client} />); });
  const text = (node: ReactTestInstance): string => node.children.map(child => typeof child === 'string' ? child : text(child)).join('');
  const button = (label: string) => tree.root.findAllByType('button').find(node => text(node).includes(label) || node.props['aria-label'] === label)!;
  return { ...f, created, tree, button, content: () => text(tree.root),
    click: (label: string) => act(async () => { button(label).props.onClick({ currentTarget: { closest: () => null } }); }),
    close() {
      act(() => tree.unmount());
      if (previous) Object.assign(globalThis, { window: previous });
      else Reflect.deleteProperty(globalThis, 'window');
    } };
}

test('cockpit groups scoped work, progress, gate, mode and result; paused work is not completed', async t => {
  const f = await mount();
  t.after(f.close);
  assert.deepEqual(f.tree.root.findAllByType('section').map(row => row.props['data-group']), ['needs', 'running', 'history']);
  assert.match(f.content(), /待处理 1进行中 1已完成 1/);
  assert.match(f.content(), /Choose a release.*running自动Latest update4\/7.*Tests passed.*PR 42/);
  assert.doesNotMatch(f.content(), /other/);
  await f.click('Report');
  assert.deepEqual(f.sent.at(-1)?.data, { type: 'loopx:open-file', path: 'report.md', goalId: 'completed' });
  await f.click('project');
  assert.match(f.content(), /other/);
  await f.click('全部项目');
  assert.doesNotMatch(f.content(), /other/);
  await f.click('新建');
  assert.deepEqual(f.created, ['/demo/project']);
});

test('card opens overview before chat, tabs work, unacknowledged discussion falls back and exit removes the bridge', async t => {
  const f = await mount();
  t.after(f.close);
  assert.equal(f.location.searchParams.has('cwd'), false);
  await f.click('running');
  assert.equal(f.button('总览').props['aria-pressed'], true);
  assert.equal(f.button('对话').props['aria-pressed'], false);
  assert.equal(f.sent.at(-1)?.data.goalId, 'running');
  await f.click('任务');
  assert.equal(f.button('任务').props['aria-pressed'], true);
  await f.click('讨论');
  assert.equal(f.sent.at(-1)?.data.type, 'loopx:discuss-item');
  act(f.tick);
  assert.equal(f.button('对话').props['aria-pressed'], true);
  await f.click('全部进度');
  await f.click('完整工作台');
  assert.equal(f.content(), 'Workbench');
  assert.equal(f.listeners.size, 0);
  assert.equal(f.location.searchParams.get('embed'), 'full');
  assert.equal(f.location.searchParams.get('keep'), 'yes');
});

test('host selection and workspace changes reset the filter, empty state creates in the new workspace', async t => {
  const f = await mount();
  t.after(f.close);
  await f.click('project');
  act(() => f.emit({ type: 'loopx:select-goal', goalId: 'other' }));
  assert.equal(f.button('总览').props['aria-pressed'], true);
  await act(async () => f.emit({ type: 'loopx:set-cwd', cwd: '/demo/project-old' }));
  assert.match(f.content(), /other/);
  assert.doesNotMatch(f.content(), /running/);
  await act(async () => f.emit({ type: 'loopx:set-cwd', cwd: '/demo/new' }));
  await f.click('新建当前项目 Loop');
  assert.deepEqual(f.created, ['/demo/new']);
});

test('mismatched inline responses never expose foreign results or erase the Core counts', async t => {
  const f = await mount({ goalInlineTurns: async () => turns('foreign') } as unknown as Api);
  t.after(f.close);
  assert.doesNotMatch(f.content(), /Latest update/);
  assert.match(f.content(), /4\/7.*回合状态未更新/);
});

test('late turn responses after a workspace change are abandoned', async t => {
  let resolve!: (value: ReturnType<typeof turns>) => void;
  const pending = new Promise<ReturnType<typeof turns>>(done => { resolve = done; });
  const f = await mount({ goalInlineTurns: async (id: string) => id === 'running' ? pending : turns(id) } as unknown as Api);
  t.after(f.close);
  await act(async () => f.emit({ type: 'loopx:set-cwd', cwd: '/demo/project-old' }));
  await act(async () => resolve({ ...turns('running'), turns: [{ ...turns('running').turns[0], evidenceSummary: 'Old result' }] }));
  assert.match(f.content(), /other/);
  assert.doesNotMatch(f.content(), /Old result/);
});

test('a referrer-less parent is pinned on the first trusted message', () => {
  const f = frame();
  Object.assign(f.win.document, { referrer: '' });
  const selected: string[] = [];
  const bridge = createPluginBridge(f.win, assert.fail, id => selected.push(id));
  f.emit({ type: 'loopx:select-goal', goalId: 'one' }, 'http://localhost:3001');
  f.emit({ type: 'loopx:select-goal', goalId: 'two' }, 'http://localhost:3002');
  bridge.ready('one');
  assert.equal(f.sent[0].target, 'http://localhost:3001');
  assert.deepEqual(selected, ['one']);
  bridge.dispose();
});
