import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { Api, type AgentInfo, type Thread } from '../src/api';
import { GoalConversationsList } from '../src/components/GoalConversationsList';
import { GoalDetails } from '../src/components/GoalDetails';
import { registerHooks } from 'node:module';
import { t } from '../src/i18n';
import { canRetryCoreBinding, coreBindingNoticeMessage, joinGoalConversation, rebindGoalConversation } from '../src/loopx/join';
import { RenameGoalDialog } from '../src/components/RenameGoalDialog';
import { useGoalDialogs, useLoopxStatus } from '../src/loopx/use-status';
import type { LoopxGoal, LoopxStatus } from '../src/loopx/status';

Object.assign(globalThis, {
  React, document: new EventTarget(), requestAnimationFrame: () => 0, cancelAnimationFrame() {},
  window: Object.assign(new EventTarget(), {
    matchMedia: () => Object.assign(new EventTarget(), { matches: true }),
    setTimeout, clearTimeout,
  }),
});
registerHooks({ load(url, context, next) {
  return url.endsWith('.css') ? { format: 'module', source: '', shortCircuit: true } : next(url, context);
} });
const { Composer } = await import('../src/components/Composer');
const { GoalChatCanvas } = await import('../src/components/GoalChatCanvas');
const h = React.createElement;
const goal = { goalId: 'g', title: 'Release review', status: 'active', activationState: 'active',
  objective: 'Review the release', registeredAgents: ['claude-code'] } as LoopxGoal;
const agents = ['codex', 'account', 'hidden', 'ordinary'].map(id => ({
  id, label: id.toUpperCase(), icon: 'M0 0', available: true, hidden: id === 'hidden',
})) as AgentInfo[];
const capabilities = agents.map(({ id }) => ({
  agent: id, goalAgentId: id === 'account' ? 'claude-code' : id, available: id !== 'ordinary', permissions: [],
}));
const older = { id: 'old', title: 'First', agent: 'codex', cwd: '/project', status: 'idle',
  loopxInfo: { goalId: 'g', goalTitle: goal.title }, updatedAt: '2026-01-01' } as Thread;
const recent = { ...older, id: 'new', title: 'Second', agent: 'account', status: 'running', updatedAt: '2026-01-03' } as Thread;
const pending = { ...older, id: 'wait', title: '{', waiting: true, updatedAt: '2026-01-02' } as Thread;
const switcher = { 'data-testid': 'goal-conversations-switcher' };

test('a single chat adds no switcher or extra action', () => {
  for (const conversations of [[], [older]]) {
    const renderer = create(h(GoalConversationsList, { goalId: 'g', conversations, onNewConversation() {} }));
    assert.equal(renderer.toJSON(), null);
    renderer.unmount();
  }
});

for (const source of ['classic', 'synthesized', 'agent_override']) {
  test(`the ${source} reader switches conversations and only offers authorized creation`, async context => {
    const api = source === 'classic' ? undefined : new Api('test');
    context.mock.method(globalThis, 'fetch', async (input: string) => Response.json(input.includes('goal-surfaces') ? {
      goalId: 'g', stage: 'explore', source,
      surface: { version: 'a2ui/0.9', catalogId: 'loopx-workbench-v0', surfaceId: 'demo', rootId: 'm',
        components: [{ id: 'm', type: 'StatusBanner', title: 'Progress' }] },
      dataModel: { goal: { id: 'g', title: goal.title, stage: 'explore' } },
    } : input.includes('stitch-loops') ? { ok: true, loops: [] } : { goal_filter: 'g', attention_queue: { items: [] } }));
    const opened: Thread[] = [];
    let added = 0;
    const page = (writable: boolean) => h(GoalDetails, {
      goalId: 'g', goal, agents, threads: [older, recent, pending], directReader: true, surfaceApi: api,
      onBrowseFiles() {}, onSelectConversation: thread => opened.push(thread),
      onNewConversation: writable ? () => { added++; } : undefined,
    });
    let renderer: ReactTestRenderer;
    await act(async () => { renderer = create(page(true)); await import('../src/components/GoalSurfaceRenderer'); });
    context.after(() => act(async () => renderer.unmount()));
    const list = () => renderer.root.findByProps(switcher);
    const rows = list().findAllByType('button');
    assert.deepEqual(rows.slice(1).map(row => row.props.title), ['Second', goal.title, 'First']);
    assert.equal(list().findAllByProps({ className: 'thread-row-dot is-waiting' }).length, 1);
    assert.equal(list().findAllByProps({ className: 'thread-row-dot is-running' }).length, 1);
    assert.equal(rows[3].findAllByType('time').length, 1);
    assert.equal(rows[3].findAllByProps({ role: 'img' }).length, 1, 'only the Agent mark on an idle chat');
    await act(async () => { rows[2].props.onClick(); rows[0].props.onClick(); });
    assert.deepEqual(opened, [pending]);
    assert.equal(added, 1);
    const menu = () => renderer.root.findByProps({ 'data-testid': api ? 'goal-reader-menu' : 'managed-goal-more' });
    const entry = { 'data-testid': 'goal-reader-new-chat' };
    await act(async () => menu().props.onClick());
    const add = renderer!.root.findByProps(entry);
    assert.ok(add.children.includes(t('loopx.goal.newChat')));
    await act(async () => add.props.onClick());
    assert.equal(menu().props['aria-expanded'], false);
    assert.equal(added, 2);
    await act(async () => renderer.update(page(false)));
    await act(async () => menu().props.onClick());
    assert.equal(renderer!.root.findAllByProps(entry).length, 0);
    assert.equal(list().findAllByType('button').length, 3);
  });
}

test('the canvas falls back to an offered agent and disables creation when none is eligible', async context => {
  const dialog = (available: AgentInfo[]) => h(GoalChatCanvas, {
    goal, recent, agents: available, capabilities, api: { thread: async () => recent }, onCreated() {}, onClose() {},
  });
  let renderer: ReactTestRenderer;
  await act(async () => { renderer = create(dialog([agents[0], agents[2]])); });
  context.after(() => act(async () => renderer.unmount()));
  assert.equal(renderer!.root.findByProps({ 'aria-pressed': true }).findByType('span').children[0], 'CODEX');
  await act(async () => renderer.update(dialog(agents.slice(2))));
  assert.equal(renderer!.root.findByProps({ className: 'send-btn' }).props.disabled, true);
  assert.equal(renderer!.root.findByType('p').children[0], t('loopx.newChat.noAgent'));
});

test('new Goal chat stays open on refusal and retries readback without joining twice', async context => {
  const requests: { clientRequestId: string }[] = [];
  const opened: string[] = [];
  let reads = 0;
  context.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    assert.equal(url, '/api/loopx/launch/join');
    assert.equal(init.method, 'POST');
    requests.push(JSON.parse(String(init.body)));
    return requests.length === 1 ? Response.json({ error: 'Workspace unavailable' }, { status: 409 })
      : Response.json({ goalId: 'g', threadId: 'created' });
  });
  const api = { thread: async (id: string) => {
    if (++reads === 1) throw new Error('Read failed');
    return { ...recent, id };
  } };
  let renderer: ReactTestRenderer;
  await act(async () => { renderer = create(h(GoalChatCanvas, {
    goal, recent, agents, capabilities, api, onCreated: thread => opened.push(thread.id), onClose: () => opened.push('closed'),
  })); });
  context.after(() => act(async () => renderer.unmount()));
  const root = renderer!.root;
  assert.equal(root.findByType('h2').children.join(''), 'Release review');
  assert.ok(root.findByProps({ className: 'bound-goal-meta' }).findAllByType('span').some(item => item.children.includes('project')));
  const editor = root.findByType(Composer).props;
  assert.equal(editor.draftKey, 'new:goal:g');
  assert.equal(editor.allowEmptySend, true);
  assert.equal(editor.goal, undefined);
  assert.equal(editor.goalState, undefined);
  assert.ok(editor.hiddenCommands.includes('goal'));
  const options = root.findByProps({ className: 'join-agents' }).findAllByType('button');
  assert.deepEqual(options.map(option => option.findByType('span').children[0]), ['CODEX', 'ACCOUNT']);
  assert.equal(options[1].props['aria-pressed'], true);
  assert.equal(options[1].findAllByType('small').length, 0);
  const submit = () => act(async () => { await root.findByProps({ className: 'send-btn' }).props.onClick(); });
  await submit();
  const key = requests[0]!.clientRequestId;
  assert.match(key, /^[a-f0-9]{32}$/);
  assert.deepEqual(requests, [{ agent: 'account', goalId: 'g', clientRequestId: key }]);
  assert.equal(root.findByProps({ role: 'alert' }).children[0], 'Workspace unavailable');
  assert.deepEqual(opened, []);
  await act(async () => {
    options[0].props.onClick();
    root.findByType('textarea').props.onChange({ target: { value: '  check this  ' } });
  });
  await submit();
  assert.equal(root.findByProps({ role: 'alert' }).children[0], 'Read failed');
  const second = requests[1]!.clientRequestId;
  assert.notEqual(second, key);
  assert.deepEqual(requests[1], { agent: 'codex', goalId: 'g', text: 'check this', clientRequestId: second });
  await submit();
  assert.deepEqual(opened, ['created']);
  assert.equal(requests.length, 2);
});

test('manual retry after an unknown POST result reuses only the unchanged dialog intent', async context => {
  const keys: string[] = [];
  context.mock.method(globalThis, 'fetch', async (_url: string, init: RequestInit) => {
    keys.push(JSON.parse(String(init.body)).clientRequestId);
    throw new Error('response lost');
  });
  const dialog = (key: string) => h(GoalChatCanvas, {
    key, goal, recent, agents, capabilities, api: { thread: async () => recent }, onCreated() {}, onClose() {},
  });
  let renderer: ReactTestRenderer;
  await act(async () => { renderer = create(dialog('first')); });
  context.after(() => act(async () => renderer.unmount()));
  const submit = () => act(async () => renderer.root.findByProps({ className: 'send-btn' }).props.onClick());
  const edit = (value: string) => act(async () => renderer.root.findByType('textarea').props.onChange({ target: { value } }));
  await submit();
  await act(async () => renderer.update(dialog('first')));
  await submit();
  await edit('Updated');
  await submit();
  await edit(' Updated ');
  await submit();
  await act(async () => renderer.update(dialog('second')));
  await edit('Updated');
  await submit();
  assert.equal(keys.length, 5);
  assert.equal(keys[0], keys[1]);
  assert.equal(keys[2], keys[3]);
  assert.equal(new Set(keys).size, 3);
});

for (const recover of [true, false]) {
  test(`a lost join stays with its agent until ${recover ? 'it returns' : 'the user chooses another'}`, async context => {
    const posted: { agent: string; clientRequestId: string }[] = [];
    context.mock.method(globalThis, 'fetch', async (_url: string, init: RequestInit) => {
      posted.push(JSON.parse(String(init.body)));
      throw new Error('lost response');
    });
    const dialog = (available: boolean) => h(GoalChatCanvas, {
      goal, recent, agents, api: { thread: async () => recent }, onCreated() {}, onClose() {},
      capabilities: capabilities.map(cap => cap.agent === 'account' ? { ...cap, available } : cap),
    });
    let ui!: ReactTestRenderer;
    await act(async () => { ui = create(dialog(true)); });
    context.after(() => act(async () => ui.unmount()));
    const submit = () => ui.root.findByProps({ className: 'send-btn' });
    await act(async () => ui.root.findByType('textarea').props.onChange({ target: { value: 'Keep this draft' } }));
    await act(async () => submit().props.onClick());
    await act(async () => ui.update(dialog(false)));
    assert.equal(submit().props.disabled, true);
    assert.ok(ui.root.findAllByProps({ role: 'alert' }).some(row => row.children.includes(t('loopx.newChat.agentChanged'))));
    assert.equal(ui.root.findAllByProps({ 'aria-pressed': true }).length, 0);
    assert.equal(ui.root.findByType('textarea').props.value, 'Keep this draft');
    await act(async () => submit().props.onClick());
    assert.equal(posted.length, 1);
    if (recover) await act(async () => ui.update(dialog(true)));
    else await act(async () => ui.root.findByProps({ 'aria-pressed': false }).props.onClick());
    assert.equal(submit().props.disabled, false);
    await act(async () => submit().props.onClick());
    assert.deepEqual(posted.map(p => p.agent), ['account', recover ? 'account' : 'codex']);
    assert.equal(posted[0]!.clientRequestId === posted[1]!.clientRequestId, recover);
  });
}

test('a receipt keeps the original agent, workspace and launch permission when only readback remains', async context => {
  let posts = 0, reads = 0;
  const opened: string[] = [];
  context.mock.method(globalThis, 'fetch', async () => {
    posts++;
    return Response.json({ goalId: 'g', threadId: 'joined', workspace: '/approved', permission: 'read_only' });
  });
  const api = { thread: async (id: string) => {
    if (++reads === 1) throw new Error('read failed');
    return { ...recent, id };
  } };
  const dialog = (available: AgentInfo[]) => h(GoalChatCanvas, {
    goal, recent, agents: available, capabilities, api, onCreated: thread => opened.push(thread.id), onClose() {},
  });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(dialog(agents)); });
  context.after(() => act(async () => ui.unmount()));
  const submit = () => ui.root.findByProps({ className: 'send-btn' });
  await act(async () => submit().props.onClick());
  await act(async () => ui.update(dialog([agents[0]!])));
  assert.ok(submit().props['aria-label'] === t('loopx.newChat.retryOpen'));
  const metaText = ui.root.findByProps({ className: 'bound-goal-meta' }).findAllByType('span').map(cell => cell.children.join('')).join(' ');
  assert.ok(metaText.includes('approved'));
  assert.ok(metaText.includes('ACCOUNT'));
  assert.ok(metaText.includes(t('loopx.goal.perm.read_only')));
  assert.equal(ui.root.findAllByProps({ 'aria-pressed': true }).length, 0);
  assert.equal(submit().props.disabled, false);
  await act(async () => submit().props.onClick());
  assert.deepEqual(opened, ['joined']);
  assert.equal(posts, 1);
});

for (const stage of ['join', 'readback']) {
  test(`stalled ${stage} releases the editor without automatically repeating a write`, async context => {
    const keys: string[] = [], opened: string[] = [];
    const timeout = new AbortController();
    let stalled = false;
    context.mock.method(AbortSignal, 'timeout', (ms: number) => {
      assert.ok(ms > 0 && ms <= 60_000);
      return stalled ? new AbortController().signal : timeout.signal;
    });
    context.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
      const posting = init.method === 'POST';
      if (posting) keys.push(JSON.parse(String(init.body)).clientRequestId);
      else assert.equal(url, '/api/threads/joined');
      if (!stalled && posting === (stage === 'join')) {
        stalled = true;
        assert.equal(init.signal, timeout.signal);
        return new Response(new ReadableStream({
          start(controller) {
            init.signal!.addEventListener('abort', () => controller.error(init.signal!.reason), { once: true });
          },
        }));
      }
      return Response.json(posting ? { goalId: 'g', threadId: 'joined' } : { ...recent, id: 'joined' });
    });
    let ui!: ReactTestRenderer;
    await act(async () => {
      ui = create(h(GoalChatCanvas, {
        goal, recent, agents, capabilities, api: new Api('test'),
        onCreated: thread => opened.push(thread.id), onClose() {},
      }));
    });
    context.after(() => act(async () => ui.unmount()));
    const editor = () => ui.root.findByType('textarea');
    const submit = () => ui.root.findByProps({ className: 'send-btn' });
    await act(async () => editor().props.onChange({ target: { value: 'Check status' } }));
    let flight!: Promise<void>;
    await act(async () => { flight = submit().props.onClick(); });
    assert.equal(stalled, true);
    assert.equal(submit().props.disabled, true);
    await act(async () => { timeout.abort(); await flight; });
    assert.deepEqual(opened, []);
    assert.equal(keys.length, 1);
    assert.equal(editor().props.value, 'Check status');
    assert.equal(editor().props.disabled, stage === 'readback');
    assert.equal(submit().props.disabled, false);
    assert.equal(ui.root.findByProps({ role: 'alert' }).children[0],
      t(stage === 'join' ? 'loopx.newChat.joinTimeout' : 'loopx.newChat.readTimeout'));
    await act(async () => submit().props.onClick());
    assert.deepEqual(opened, ['joined']);
    assert.deepEqual(keys, stage === 'join' ? [keys[0], keys[0]] : [keys[0]]);
  });

  for (const outage of ['closed', 'paused', 'recovered']) {
    test(`late ${stage} cannot navigate after the editor was ${outage}`, async context => {
      let release!: () => void;
      const held = new Promise<void>(resolve => { release = resolve; });
      let posts = 0, reads = 0;
      const opened: string[] = [];
      context.mock.method(globalThis, 'fetch', async () => {
        posts++;
        if (stage === 'join') await held;
        return Response.json({ goalId: 'g', threadId: 'joined' });
      });
      const api = { thread: async (id: string) => {
        reads++;
        if (stage === 'readback') await held;
        return { ...recent, id };
      } };
      const dialog = (paused = false) => h(GoalChatCanvas, {
        goal, recent, agents, capabilities, api, onCreated: thread => opened.push(thread.id), onClose() {},
        directoryError: paused ? { failure: { kind: 'unavailable', detail: '503', retryable: true }, retry() {} } : undefined,
      });
      let ui!: ReactTestRenderer;
      await act(async () => { ui = create(dialog()); });
      context.after(() => act(async () => ui.unmount()));
      const submit = () => ui.root.findByProps({ className: 'send-btn' });
      await act(async () => ui.root.findByType('textarea').props.onChange({ target: { value: 'Check status' } }));
      let flight!: Promise<void>;
      await act(async () => { flight = submit().props.onClick(); });
      assert.equal(posts, 1);
      assert.equal(reads, stage === 'join' ? 0 : 1);
      await act(async () => ui.update(outage === 'closed' ? h('div') : dialog(true)));
      if (outage === 'recovered') await act(async () => ui.update(dialog()));
      await act(async () => { release(); await flight; });
      assert.deepEqual(opened, []);
      assert.equal(reads, stage === 'join' ? 0 : 1);
      if (outage === 'closed') return;
      assert.equal(submit().props.disabled, outage === 'paused');
      await act(async () => ui.update(dialog()));
      assert.equal(ui.root.findByType('textarea').props.value, 'Check status');
      assert.equal(ui.root.findByType('textarea').props.disabled, true);
      assert.equal(submit().props.disabled, false);
      await act(async () => submit().props.onClick());
      assert.deepEqual(opened, ['joined']);
      assert.equal(posts, 1);
      assert.equal(reads, stage === 'join' ? 1 : 2);
    });
  }
}

test('a wrong-Goal reply never requests a thread or becomes a readback receipt', async context => {
  const requests: string[] = [], opened: string[] = [];
  context.mock.method(globalThis, 'fetch', async (_url: string, init: RequestInit) => {
    requests.push(JSON.parse(String(init.body)).clientRequestId);
    return Response.json(requests.length === 1 ? { goalId: 'other', threadId: 'foreign' } : { goalId: 'g', threadId: 'ours' });
  });
  const reads: string[] = [];
  const api = { thread: async (id: string) => { reads.push(id); return { ...recent, id }; } };
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(h(GoalChatCanvas, {
    goal, recent, agents, capabilities, api, onCreated: thread => opened.push(thread.id), onClose() {},
  })); });
  context.after(() => act(() => ui.unmount()));
  const submit = () => act(async () => ui.root.findByProps({ className: 'send-btn' }).props.onClick());
  await submit();
  assert.deepEqual(reads, []);
  assert.deepEqual(opened, []);
  await submit();
  assert.deepEqual(requests, [requests[0], requests[0]]);
  assert.deepEqual(reads, ['ours']);
  assert.deepEqual(opened, ['ours']);
});

test('join accepts typed Core results only for the returned Workbench thread and supports older daemons', async context => {
  const input = { agent: 'codex', goalId: 'g' };
  const binding = { threadId: 'created', agentId: 'codex', status: 'unavailable', hostSurface: 'workbench', reason: 'bind_failed' };
  let coreBinding: unknown;
  context.mock.method(globalThis, 'fetch', async () => Response.json({ threadId: 'created', coreBinding }));
  const read = async () => (await joinGoalConversation(undefined, input)).coreBinding;
  assert.equal(await read(), undefined);
  coreBinding = binding;
  assert.deepEqual(await read(), binding);
  for (coreBinding of [null, 'recorded', { ...binding, status: 'other' }, { ...binding, status: 'recorded', threadId: 'other' }]) {
    assert.equal(await read(), null);
  }
});

test('coreBindingNoticeMessage maps typed Core error reasons and rebindGoalConversation calls /api/loopx/launch/rebind', async context => {
  assert.equal(coreBindingNoticeMessage({ threadId: 't1', agentId: 'codex', hostSurface: 'workbench', status: 'agent_not_registered', reason: 'agent_not_registered' }), t('loopx.newChat.notRegistered'));
  assert.equal(coreBindingNoticeMessage({ threadId: 't1', agentId: 'codex', hostSurface: 'workbench', status: 'unavailable', reason: 'goal_not_found' }), t('loopx.newChat.reason.goalNotFound'));
  assert.equal(coreBindingNoticeMessage({ threadId: 't1', agentId: 'codex', hostSurface: 'workbench', status: 'unavailable', reason: 'source_registry_goal_missing' }), t('loopx.newChat.reason.sourceRegistryMissing'));
  assert.equal(coreBindingNoticeMessage({ threadId: 't1', agentId: 'codex', hostSurface: 'workbench', status: 'unavailable', reason: 'global_registry_write_denied' }), t('loopx.newChat.reason.writeDenied'));
  assert.equal(coreBindingNoticeMessage({ threadId: 't1', agentId: 'codex', hostSurface: 'workbench', status: 'unavailable', reason: 'thread_agent_binding_conflict' }), t('loopx.newChat.reason.conflict'));
  assert.equal(coreBindingNoticeMessage({ threadId: 't1', agentId: 'codex', hostSurface: 'workbench', status: 'unavailable', reason: 'bind_timeout' }), t('loopx.newChat.reason.timeout'));
  assert.equal(coreBindingNoticeMessage({ threadId: 't1', agentId: 'codex', hostSurface: 'workbench', status: 'unavailable', reason: 'bind_failed' }), t('loopx.newChat.unavailable'));
  assert.equal(canRetryCoreBinding({ threadId: 't1', agentId: 'codex', hostSurface: 'workbench', status: 'recorded' }), false);
  assert.equal(canRetryCoreBinding({ threadId: 't1', agentId: 'codex', hostSurface: 'workbench', status: 'unavailable', reason: 'thread_agent_binding_conflict' }), false);
  assert.equal(canRetryCoreBinding({ threadId: 't1', agentId: 'codex', hostSurface: 'workbench', status: 'unavailable', reason: 'goal_not_found' }), true);

  let calledUrl = '';
  let calledBody = '';
  context.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    calledUrl = url;
    calledBody = String(init.body ?? '');
    return Response.json({
      threadId: 't1',
      goalId: 'g',
      coreBinding: { threadId: 't1', agentId: 'codex', hostSurface: 'workbench', status: 'recorded' },
    });
  });
  const result = await rebindGoalConversation('tok', 't1');
  assert.equal(calledUrl, '/api/loopx/launch/rebind');
  assert.deepEqual(JSON.parse(calledBody), { threadId: 't1' });
  assert.deepEqual(result, { threadId: 't1', agentId: 'codex', hostSurface: 'workbench', status: 'recorded' });
});

test('a directory outage pauses the editor and preserves a successful join for readback only', async context => {
  const posts: { clientRequestId: string }[] = [];
  const opened: string[] = [];
  let reads = 0;
  let code: number | 'offline' | 'interrupted' | 'invalid' | 'other' = 200;
  context.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    if (url === '/api/loopx/status.json') {
      if (code === 'offline') throw new TypeError('No response');
      if (code === 'interrupted') return new Response(new ReadableStream({
        start(controller) { controller.error(new TypeError('Stream interrupted')); },
      }));
      if (code === 'invalid') return new Response('{');
      if (code === 'other') throw new Error('No response');
      return Response.json({ run_history: { goals: [{ id: 'g', title: goal.title, activation_state: 'active' }] } }, { status: code });
    }
    if (url === '/api/loopx/goal-surfaces') return Response.json({ goals: [] });
    posts.push(JSON.parse(String(init.body)));
    return Response.json({ goalId: 'g', threadId: 'joined' });
  });
  const api = { thread: async (id: string) => {
    if (++reads === 1) throw new Error('Read failed');
    return { ...recent, id };
  } };
  let dialogs!: ReturnType<typeof useGoalDialogs>, read!: ReturnType<typeof useLoopxStatus>;
  function Page() {
    read = useLoopxStatus('session');
    dialogs = useGoalDialogs(read, 'session', null, true, true);
    const common = { directoryError: dialogs.directoryError, onClose: dialogs.closeGoalDialog };
    if (dialogs.renameTarget) return h(RenameGoalDialog, {
      ...common, ...dialogs.renameTarget, token: 'session', onSaved() {},
    });
    return dialogs.newChatGoal ? h(GoalChatCanvas, {
      ...common, goal: dialogs.newChatGoal, agents, capabilities, api, recent, onCreated: thread => opened.push(thread.id),
    }) : null;
  }
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(h(Page)); });
  context.after(() => act(async () => ui.unmount()));
  const submit = () => ui.root.findByProps({ className: dialogs.renameTarget ? 'primary' : 'send-btn' });
  const send = () => act(async () => { await submit().props.onClick(); });
  const refresh = (status: typeof code) => act(async () => { code = status; read.reload(); });
  await act(async () => dialogs.openNewChat('g'));
  await act(async () => ui.root.findByType('textarea').props.onChange({ target: { value: 'Check this' } }));
  await refresh(503);
  await send();
  assert.equal(posts.length, 0);
  await refresh(200);
  assert.equal(ui.root.findByType('textarea').props.value, 'Check this');
  await send();
  assert.equal(reads, 1);
  await refresh('offline');
  assert.equal(submit().props.disabled, true);
  await send();
  assert.equal(reads, 1);
  await refresh('interrupted');
  assert.equal(submit().props.disabled, true);
  await refresh(503);
  assert.equal(read.status, null);
  assert.equal(submit().props.disabled, true);
  assert.equal(ui.root.findByType('textarea').props.value, 'Check this');
  await send();
  assert.equal(reads, 1);
  await act(async () => {
    code = 200;
    ui.root.findAllByType('button').find(button => button.children.includes(t('loopx.goal.refreshState')))!.props.onClick();
  });
  assert.equal(reads, 1);
  assert.equal(ui.root.findByType('textarea').props.disabled, true);
  await send();
  assert.deepEqual(opened, ['joined']);
  assert.equal(reads, 2);
  const clientRequestId = posts[0]!.clientRequestId;
  assert.match(clientRequestId, /^[a-f0-9]{32}$/);
  assert.deepEqual(posts, [{ goalId: 'g', agent: 'account', text: 'Check this', clientRequestId }]);

  await act(async () => dialogs.closeGoalDialog());
  await act(async () => dialogs.openRenameGoal!('g', goal.title));
  await act(async () => ui.root.findByType('input').props.onChange({ target: { value: 'New name' } }));
  await refresh(502);
  await refresh('offline');
  assert.equal(submit().props.disabled, true);
  await send();
  await refresh(200);
  assert.equal(ui.root.findByType('input').props.value, 'New name');
  assert.equal(submit().props.disabled, false);
  assert.equal(posts.length, 1);
  for (const failure of [401, 403, 404, 'invalid', 'other'] as const) {
    await refresh('offline');
    assert.equal(submit().props.disabled, true);
    await refresh(failure);
    assert.equal(ui.root.findAllByType('input').length, 0);
    await refresh(200);
    assert.equal(ui.root.findAllByType('input').length, 0);
    await act(async () => dialogs.openRenameGoal!('g', goal.title));
  }
});

test('a dismissed or invalid Goal editor stays closed after recovery and cannot close a later editor', async context => {
  let dialogs!: ReturnType<typeof useGoalDialogs>;
  function Page({ token = 'one', host = null, writable = true, goals = [goal] }: {
    token?: string; host?: string | null; writable?: boolean; goals?: LoopxGoal[];
  }) {
    dialogs = useGoalDialogs({ status: { goals } as LoopxStatus, failure: null, reload() {} }, token, host, writable, writable);
    return null;
  }
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(h(Page)); });
  context.after(() => act(async () => ui.unmount()));
  for (const change of [{ token: 'two' }, { host: 'other' }, { writable: false }, { goals: [] },
    { goals: [{ ...goal, activationState: 'inactive' }] }]) {
    await act(async () => dialogs.openNewChat('g'));
    assert.equal(dialogs.newChatGoal?.goalId, 'g');
    await act(async () => ui.update(h(Page, change)));
    assert.equal(dialogs.newChatGoal, undefined);
    await act(async () => ui.update(h(Page)));
    assert.equal(dialogs.newChatGoal, undefined);
  }
  await act(async () => dialogs.openRenameGoal!('g', goal.title));
  const lateClose = dialogs.closeGoalDialog;
  await act(async () => ui.update(h(Page, { goals: [] })));
  await act(async () => ui.update(h(Page)));
  assert.equal(dialogs.renameTarget, undefined);
  await act(async () => dialogs.openNewChat('g'));
  await act(async () => lateClose());
  assert.equal(dialogs.newChatGoal?.goalId, 'g');
});

test('existing Goal uses host-scoped choices and keeps one retry ID until model, effort or permission changes', async context => {
  const posted: Record<string, unknown>[] = [];
  const paths: string[] = [];
  const permissions = ['read_only', 'workspace_auto', 'full_access'].map(id => ({ id, available: true, isDefault: id === 'workspace_auto' }));
  context.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    if (init.method === 'GET') {
      paths.push(url);
      return Response.json({ joinGoalId: 'g', workspace: '/current', agents: [{ ...capabilities[0], permissions }] });
    }
    posted.push(JSON.parse(String(init.body)));
    throw new Error('reply lost');
  });
  const agent = { ...agents[0]!, capabilities: { modelCatalog: true, effortLevels: ['low', 'high'] } } as AgentInfo;
  const api = new Api('owner', '', 'desk');
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(h(GoalChatCanvas, {
    api, token: 'owner', goal, agents: [agent], capabilities, recent, onCreated() {}, onClose() {},
    modelsByAgent: { codex: [{ id: 'large', label: 'Large' }] }, onNeedModels() {},
  })); });
  context.after(() => act(async () => ui.unmount()));
  assert.deepEqual(paths, ['/api/hosts/desk/proxy/loopx/capabilities?joinGoalId=g']);
  assert.ok(ui.root.findByProps({ className: 'bound-goal-meta' }).findAllByType('span').some(d => d.props.title === '/current' && d.children.includes('current')));
  const { GoalPermissionPicker } = await import('../src/components/LoopxGoal');
  const { ModelPicker } = await import('../src/components/Pickers');
  const submit = () => act(async () => { await ui.root.findByProps({ className: 'send-btn' }).props.onClick(); });
  await submit();
  await submit();
  await act(async () => ui.root.findByType(ModelPicker).props.onModel('large'));
  await submit();
  await act(async () => ui.root.findByType(ModelPicker).props.onEffort('high'));
  await submit();
  await act(async () => ui.root.findByType(GoalPermissionPicker).props.onChange('full_access'));
  await submit();
  assert.equal(posted[0]!.clientRequestId, posted[1]!.clientRequestId);
  assert.equal(new Set(posted.map(p => p.clientRequestId)).size, 4);
  assert.equal(posted[0]!.permission, 'workspace_auto');
  assert.deepEqual(posted[4], { goalId: 'g', agent: 'codex', cwd: '/current', model: 'large', effort: 'high',
    permission: 'full_access', clientRequestId: posted[4]!.clientRequestId });
});

test('unverified Goal choices cannot borrow another Goal or the new Loop access default', async context => {
  let count = 0;
  context.mock.method(globalThis, 'fetch', async () => {
    count++;
    return Response.json({ joinGoalId: 'different', workspace: '/other', agents: capabilities });
  });
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(h(GoalChatCanvas, {
    api: new Api('owner'), token: 'owner', goal, agents, capabilities, recent, onCreated() {}, onClose() {},
  })); });
  context.after(() => act(async () => ui.unmount()));
  const submit = ui.root.findByProps({ className: 'send-btn' });
  assert.equal(submit.props.disabled, true);
  await act(async () => submit.props.onClick());
  assert.equal(count, 1);
  assert.ok(ui.root.findByProps({ role: 'alert' }));
});

test('a media draft sends only after reading the correct joined thread and does not join twice', async context => {
  const posts: Record<string, unknown>[] = [];
  const sends: unknown[] = [];
  const opened: string[] = [];
  let reads = 0;
  context.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    assert.equal(url, '/api/loopx/launch/join');
    posts.push(JSON.parse(String(init.body)));
    return Response.json({ goalId: 'g', threadId: 'media' });
  });
  const api: Pick<Api, 'thread' | 'startTurn'> = {
    thread: async () => ({ ...recent, id: ++reads === 1 ? 'unrelated' : 'media' }),
    startTurn: async (id, text, images) => {
      sends.push({ id, text, images });
      return { turnId: 'first' };
    },
  };
  let ui!: ReactTestRenderer;
  await act(async () => { ui = create(h(GoalChatCanvas, {
    goal, recent, agents, capabilities, api, onCreated: thread => opened.push(thread.id), onClose() {},
  })); });
  context.after(() => act(() => ui.unmount()));
  const send = () => ui.root.findByType(Composer).props.onSend('caption', [
    { id: 'img', name: 'note.png', data: 'AA==', mimeType: 'image/png', previewUrl: 'blob:local' },
  ]);
  await act(async () => { await assert.rejects(send()); });
  assert.equal(posts[0]?.text, undefined);
  assert.deepEqual(sends, []);
  assert.deepEqual(opened, []);
  await act(async () => { await send(); });
  assert.equal(posts.length, 1);
  assert.deepEqual(sends, [{ id: 'media', text: 'caption', images: [{ data: 'AA==', mimeType: 'image/png' }] }]);
  assert.deepEqual(opened, ['media']);
});

test('local owner Goal chat defaults to Core managed launch with auto-continue toggle and routes to join-managed', async context => {
  const requests: Array<{ url: string; body: Record<string, unknown> }> = [];
  const opened: Array<{ id: string; managedAgentId?: string }> = [];
  const permissions = (['read_only', 'workspace_auto', 'full_access'] as const).map(id => ({ id, available: true, isDefault: id === 'workspace_auto' }));
  const managedCapabilities = [
    { agent: 'codex', goalAgentId: 'codex', available: true, managedLaunch: { fullAccess: true }, permissions },
    { agent: 'account', goalAgentId: 'claude-code', available: true, permissions: [{ id: 'read_only' as const, available: true, isDefault: true }] },
  ];
  context.mock.method(globalThis, 'fetch', async (url: string, init: RequestInit) => {
    if (init.method === 'GET') {
      return Response.json({
        joinGoalId: 'g',
        workspace: '/repo',
        agents: [{ agent: 'codex', goalAgentId: 'codex', available: true, permissions: [{ id: 'read_only', available: true, isDefault: true }] }],
      });
    }
    const body = JSON.parse(String(init.body));
    requests.push({ url, body });
    if (requests.length === 1) throw new Error('temporary network error');
    return Response.json({
      goalId: 'g',
      threadId: 'managed-thread-2',
      managedAgentId: 'codex-2',
      sessionId: '5'.repeat(32),
      workspace: '/repo',
      permission: body.permission,
    });
  });
  const api = { thread: async (id: string) => ({ ...recent, id, agent: 'codex' }) };
  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(h(GoalChatCanvas, {
      api,
      token: 'owner',
      ownerView: true,
      goal,
      recent,
      agents,
      capabilities: managedCapabilities,
      onCreated: (thread, joined) => opened.push({ id: thread.id, managedAgentId: joined.managedAgentId }),
      onClose() {},
    }));
  });
  context.after(() => act(async () => ui.unmount()));

  // Defaults to the managed-capable agent (codex) even though `recent` was a local-only agent.
  assert.equal(ui.root.findByProps({ 'data-bound-canvas': true }).props['data-managed-mode'], 'true');
  assert.equal(ui.root.findByProps({ 'aria-pressed': true }).findByType('span').children[0], 'CODEX');
  assert.ok(ui.root.findByProps({ className: 'bound-goal-meta' }).findAllByType('span').some(span => span.children.includes(t('loopx.newChat.managedAuto'))));

  const { GoalPermissionPicker } = await import('../src/components/LoopxGoal');
  const picker = () => ui.root.findByType(GoalPermissionPicker);
  assert.equal(picker().props.autoContinue?.checked, true);
  assert.equal(picker().props.value, 'workspace_auto');

  const submit = () => act(async () => { await ui.root.findByProps({ className: 'send-btn' }).props.onClick(); });
  await act(async () => ui.root.findByType('textarea').props.onChange({ target: { value: 'Audit mobile flow' } }));
  await submit();
  assert.equal(requests[0]!.url, '/api/loopx/launch/join-managed');
  assert.equal(requests[0]!.body.permission, 'workspace_auto');
  assert.equal(requests[0]!.body.continueGoal, undefined);

  // Turning off auto-continue keeps managed mode (on-demand) and mints a fresh clientRequestId.
  await act(async () => picker().props.autoContinue.onChange());
  assert.ok(ui.root.findByProps({ className: 'bound-goal-meta' }).findAllByType('span').some(span => span.children.includes(t('loopx.newChat.managedManual'))));
  await submit();
  assert.equal(requests[1]!.url, '/api/loopx/launch/join-managed');
  assert.equal(requests[1]!.body.continueGoal, false);
  assert.notEqual(requests[1]!.body.clientRequestId, requests[0]!.body.clientRequestId);
  assert.deepEqual(opened, [{ id: 'managed-thread-2', managedAgentId: 'codex-2' }]);
});

test('join-managed localizes daemon error codes in en and ja without leaking raw Chinese copy', async context => {
  const { setLocale } = await import('../src/i18n');
  const cases = [
    { code: 'managed_member_limit', raw: '此 Goal 下该 Agent 的托管成员名额已满，请在 Goal 详情中手动新增成员', key: 'loopx.newChat.error.managedMemberLimit' as const },
    { code: 'join_binding_changed', raw: '上次创建的会话绑定已变化，请重新查看会话列表', key: 'loopx.newChat.error.joinBindingChanged' as const },
    { code: 'workspace_mismatch', raw: 'Goal 的工作目录已变化，请重新加入', key: 'loopx.newChat.error.workspaceMismatch' as const },
    { code: 'goal_not_found', raw: 'LoopX 核心里没有这个 Goal', key: 'loopx.goal.stateUnavailable' as const },
    { code: 'join_unconfirmed', raw: '无法确认上次创建结果，请先查看此 Goal 的会话列表', key: 'loopx.goal.checkManagedLaunch' as const },
    { code: 'goal_not_active', raw: '这个 Goal 当前不是活跃状态（stopped）', key: 'loopx.newChat.error.goalNotActive' as const },
    { code: 'goal_root_unknown', raw: 'registry 里读不到这个 Goal 的工作目录', key: 'loopx.goal.error.workspaceMissing' as const },
    { code: 'workspace_not_allowed', raw: 'Goal 的工作目录不在允许的目录内', key: 'loopx.goal.error.workspaceOutside' as const },
    { code: 'permission_mismatch', raw: '所选权限超过此 Goal 的权限上限', key: 'loopx.newChat.error.permissionMismatch' as const },
    { code: 'agent_not_goal_capable', raw: '该 agent 还不能承载 LoopX Goal', key: 'loopx.newChat.noAgent' as const },
  ];
  let current = cases[0]!;
  context.mock.method(globalThis, 'fetch', async () =>
    Response.json({ error: current.raw, code: current.code }, { status: 409 }),
  );
  try {
    for (const locale of ['en', 'ja'] as const) {
      setLocale(locale);
      for (const entry of cases) {
        current = entry;
        await assert.rejects(
          () => joinGoalConversation('owner', {
            goalId: 'g',
            agent: 'codex',
            clientRequestId: 'req_1234567890123456',
            permission: 'workspace_auto',
            managed: true,
          }),
          (err: unknown) => {
            assert.ok(err instanceof Error);
            assert.equal(err.message, t(entry.key), `[${locale}] ${entry.code}`);
            assert.notEqual(err.message, entry.raw, `[${locale}] ${entry.code} must not leak raw Chinese`);
            if (locale === 'en') {
              assert.equal(/[\u4e00-\u9fff]/.test(err.message), false, `[en] ${entry.code} leaked CJK: ${err.message}`);
            }
            return true;
          },
        );
      }
    }
    // Legacy non-managed /launch/join preserves existing raw error pass-through.
    setLocale('en');
    current = cases[0]!;
    await assert.rejects(
      () => joinGoalConversation('owner', {
        goalId: 'g',
        agent: 'codex',
        clientRequestId: 'req_1234567890123456',
        permission: 'workspace_auto',
      }),
      (err: unknown) => err instanceof Error && err.message === current.raw,
    );
  } finally {
    setLocale('zh');
  }
});

test('joinGoalConversation preserves workspace_not_allowed code and concrete workspace on LoopxError', async context => {
  const { joinGoalConversation } = await import('../src/loopx/join');
  const { LoopxError } = await import('../src/loopx/launch');
  context.mock.method(globalThis, 'fetch', async () => Response.json(
    { error: 'Goal 的工作目录不在允许的目录内', code: 'workspace_not_allowed', workspace: '/tmp/outside-repo' },
    { status: 400 },
  ));
  await assert.rejects(
    () => joinGoalConversation('owner', { goalId: 'g', agent: 'codex' }),
    (err: unknown) => err instanceof LoopxError && err.status === 400 && err.code === 'workspace_not_allowed' && err.workspace === '/tmp/outside-repo',
  );
});

test('GoalChatCanvas exposes workspace authorization inside the composer GoalPermissionPicker and unlocks on check', async context => {
  const { GoalPermissionPicker } = await import('../src/components/LoopxGoal');
  let allowed = false;
  let capCalls = 0;
  let addCalls = 0;
  let releaseAdd!: () => void;
  let failOnce = true;
  const addedDirs: string[] = [];
  const synced: string[][] = [];
  context.mock.method(globalThis, 'fetch', async (url: string) => {
    assert.ok(url.includes('/api/loopx/capabilities?joinGoalId=g'));
    capCalls++;
    if (!allowed) {
      return Response.json(
        { error: 'Goal 的工作目录不在允许的目录内', code: 'workspace_not_allowed', workspace: '/tmp/outside-repo' },
        { status: 400 },
      );
    }
    const unlockedCaps = capabilities.map(cap => ({
      ...cap,
      permissions: [
        { id: 'read_only', available: true, isDefault: true },
        { id: 'workspace_auto', available: true, isDefault: false, sandboxed: true },
        { id: 'full_access', available: true, isDefault: false },
      ],
    }));
    return Response.json({ joinGoalId: 'g', workspace: '/tmp/outside-repo', agents: unlockedCaps });
  });
  const api = {
    thread: async (id: string) => ({ ...recent, id }),
    addWorkdir: async (path: string) => {
      addCalls++;
      addedDirs.push(path);
      if (failOnce) {
        failOnce = false;
        throw new Error('disk busy');
      }
      await new Promise<void>(resolve => { releaseAdd = resolve; });
      allowed = true;
      return { workdirs: ['/approved', path], pinned: ['/approved', path] };
    },
  };
  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(h(GoalChatCanvas, {
      api, token: 'owner', goal, agents, capabilities, recent,
      onWorkdirAdded: cfg => synced.push(cfg.workdirs),
      onCreated() {}, onClose() {},
    }));
  });
  context.after(() => act(async () => ui.unmount()));

  // No generic stateUnavailable alert; composer left keeps GoalPermissionPicker mounted with workspaceAccess.
  assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 0);
  const submit = () => ui.root.findByProps({ className: 'send-btn' });
  assert.equal(submit().props.disabled, true);
  const picker = () => ui.root.findByType(GoalPermissionPicker);
  assert.equal(picker().props.workspaceAccess?.path, '/tmp/outside-repo');
  assert.equal(picker().props.workspaceAccess?.allowed, false);
  assert.equal(picker().props.workspaceAccess?.canAuthorize, true);

  // First authorize fails -> releases lock and exposes inline error for retry.
  await act(async () => { await picker().props.workspaceAccess!.onAuthorize(); });
  assert.equal(addCalls, 1);
  assert.equal(picker().props.workspaceAccess?.busy, false);
  assert.match(picker().props.workspaceAccess?.error ?? '', /disk busy/);
  assert.equal(submit().props.disabled, true);

  // Concurrent double-click while in flight dedupes to a single addWorkdir call.
  let firstFlight!: Promise<void>;
  await act(async () => {
    firstFlight = Promise.resolve(picker().props.workspaceAccess!.onAuthorize());
    void picker().props.workspaceAccess!.onAuthorize();
  });
  assert.equal(addCalls, 2);
  assert.equal(picker().props.workspaceAccess?.busy, true);
  assert.equal(submit().props.disabled, true);

  await act(async () => { releaseAdd(); await firstFlight; });
  assert.deepEqual(addedDirs, ['/tmp/outside-repo', '/tmp/outside-repo']);
  assert.deepEqual(synced, [['/approved', '/tmp/outside-repo']]);
  assert.equal(capCalls, 2);
  assert.equal(picker().props.workspaceAccess?.allowed, true);
  assert.equal(picker().props.workspaceAccess?.path, '/tmp/outside-repo');
  assert.equal(submit().props.disabled, false);
});

test('GoalChatCanvas blocks folder authorization in readOnlySession and discards stale addWorkdir after Goal switch', async context => {
  const { GoalPermissionPicker } = await import('../src/components/LoopxGoal');
  let addCalls = 0;
  let releaseAdd!: () => void;
  const synced: string[][] = [];
  context.mock.method(globalThis, 'fetch', async () => Response.json(
    { error: 'Goal 的工作目录不在允许的目录内', code: 'workspace_not_allowed', workspace: '/tmp/outside-repo' },
    { status: 400 },
  ));
  const api = {
    thread: async (id: string) => ({ ...recent, id }),
    addWorkdir: async (path: string) => {
      addCalls++;
      await new Promise<void>(resolve => { releaseAdd = resolve; });
      return { workdirs: ['/approved', path], pinned: ['/approved', path] };
    },
  };
  let ui!: ReactTestRenderer;
  await act(async () => {
    ui = create(h(GoalChatCanvas, {
      api, token: 'owner', goal, agents, capabilities, recent, readOnlySession: true,
      onWorkdirAdded: cfg => synced.push(cfg.workdirs),
      onCreated() {}, onClose() {},
    }));
  });
  context.after(() => act(async () => ui.unmount()));
  const picker = () => ui.root.findByType(GoalPermissionPicker);
  assert.equal(picker().props.workspaceAccess?.canAuthorize, false);
  await act(async () => { await picker().props.workspaceAccess!.onAuthorize(); });
  assert.equal(addCalls, 0);

  // Switch to writable session, start addWorkdir, then switch Goal mid-flight -> stale completion must be ignored.
  await act(async () => {
    ui.update(h(GoalChatCanvas, {
      api, token: 'owner', goal, agents, capabilities, recent, readOnlySession: false,
      onWorkdirAdded: cfg => synced.push(cfg.workdirs),
      onCreated() {}, onClose() {},
    }));
  });
  let flight!: Promise<void>;
  await act(async () => { flight = Promise.resolve(picker().props.workspaceAccess!.onAuthorize()); });
  assert.equal(addCalls, 1);
  await act(async () => {
    ui.update(h(GoalChatCanvas, {
      api, token: 'owner', goal: { ...goal, goalId: 'g-other' }, agents, capabilities, recent, readOnlySession: false,
      onWorkdirAdded: cfg => synced.push(cfg.workdirs),
      onCreated() {}, onClose() {},
    }));
  });
  await act(async () => { releaseAdd(); await flight; });
  assert.deepEqual(synced, []);
});

test('GoalChatCanvas discards stale addWorkdir snapshot when unmounted via keyed Goal switch mid-flight', async context => {
  const { GoalPermissionPicker } = await import('../src/components/LoopxGoal');
  let releaseA!: () => void;
  const synced: string[][] = [];
  context.mock.method(globalThis, 'fetch', async () => Response.json(
    { error: 'Goal 的工作目录不在允许的目录内', code: 'workspace_not_allowed', workspace: '/tmp/goal-a-repo' },
    { status: 400 },
  ));
  const api = {
    thread: async (id: string) => ({ ...recent, id }),
    addWorkdir: async (path: string) => {
      await new Promise<void>(resolve => { releaseA = resolve; });
      return { workdirs: ['/approved', path], pinned: ['/approved', path] };
    },
  };
  let ui!: ReactTestRenderer;
  // Mount Goal A with key="g-a" (matching App.tsx <GoalChatCanvas key={newChatGoal.goalId} />).
  await act(async () => {
    ui = create(h(GoalChatCanvas, {
      key: 'g-a',
      api, token: 'owner', goal: { ...goal, goalId: 'g-a' }, agents, capabilities, recent,
      onWorkdirAdded: cfg => synced.push(cfg.workdirs),
      onCreated() {}, onClose() {},
    }));
  });
  context.after(() => act(async () => ui.unmount()));

  const picker = ui.root.findByType(GoalPermissionPicker);
  let flightA!: Promise<void>;
  await act(async () => { flightA = Promise.resolve(picker.props.workspaceAccess!.onAuthorize()); });

  // Switch to Goal B with a different React key -> unmounts Goal A's instance while addWorkdir is in flight.
  await act(async () => {
    ui.update(h(GoalChatCanvas, {
      key: 'g-b',
      api, token: 'owner', goal: { ...goal, goalId: 'g-b' }, agents, capabilities, recent,
      onWorkdirAdded: cfg => synced.push(cfg.workdirs),
      onCreated() {}, onClose() {},
    }));
  });

  // Goal A's stale addWorkdir response now arrives -> must NOT publish stale workdir snapshot to parent.
  await act(async () => { releaseA(); await flightA; });
  assert.deepEqual(synced, [], 'unmounted GoalChatCanvas must not invoke onWorkdirAdded with stale snapshot');
});
