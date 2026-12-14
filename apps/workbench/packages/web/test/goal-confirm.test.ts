import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import test from 'node:test';
import * as React from 'react';
import { act, create } from 'react-test-renderer';
import type { Api, ModelOption } from '../src/api';

registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith('.css')) return { format: 'module', shortCircuit: true, source: 'export default {};' };
    return nextLoad(url, context);
  },
});

const { GoalConfirm } = await import('../src/components/LoopxGoal');

(globalThis as unknown as { React: typeof React }).React = React;
const flush = () => new Promise<void>(resolve => setImmediate(resolve));

function installMinimalDom(ctx: test.TestContext) {
  const prevDoc = Object.getOwnPropertyDescriptor(globalThis, 'document');
  Object.defineProperty(globalThis, 'document', {
    configurable: true,
    value: {
      activeElement: null,
      addEventListener() {},
      removeEventListener() {},
    },
  });
  ctx.after(() => {
    if (prevDoc) Object.defineProperty(globalThis, 'document', prevDoc);
    else Reflect.deleteProperty(globalThis, 'document');
  });
}

function makeStubApi(modelsByAgent: Record<string, ModelOption[]>) {
  const modelCalls: string[] = [];
  const api = {
    models: async (agent: string) => {
      modelCalls.push(agent);
      return modelsByAgent[agent] ?? [];
    },
    createSchedule: async () => ({ id: 'sched-1' }),
    schedules: async () => [],
  } as unknown as Api;
  return { api, modelCalls };
}

test('GoalConfirm runs initial preview immediately, collapses optional details, and preserves selected model/effort across agent switches', async ctx => {
  installMinimalDom(ctx);
  const previewCalls: Record<string, unknown>[] = [];
  const applyBodies: Record<string, unknown>[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes('/api/loopx/capabilities')) {
      return Response.json({
        agents: [
          { agent: 'codex', available: true, permissions: [{ id: 'workspace_auto', available: true }] },
          { agent: 'pi', available: true, permissions: [{ id: 'workspace_auto', available: true }] },
        ],
      });
    }
    if (url.includes('/api/loopx/workspaces')) {
      return Response.json({ workspaces: [{ ref: 'ws-1', title: 'loopx', path: '/workspace/loopx' }] });
    }
    if (url.includes('/api/loopx/launch/preview')) {
      previewCalls.push(JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>);
      return Response.json({
        proposalId: `prop-${previewCalls.length}`,
        title: 'Bench Pi Run',
        summary: 'Run bench on Pi',
        agent: 'pi',
        permission: 'workspace_auto',
      });
    }
    if (url.includes('/api/loopx/launch/apply')) {
      applyBodies.push(JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>);
      return Response.json({ threadId: 'thread-pi-1' });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  });

  const { api, modelCalls } = makeStubApi({
    codex: [
      { id: 'gpt-5.4', label: 'GPT-5.4', isDefault: true, efforts: ['medium', 'high'] },
    ],
    pi: [
      { id: 'google-ai-ultra/gemini-4-hydrogen', label: 'Gemini 4 Hydrogen', isDefault: true, efforts: ['medium', 'high'] },
      { id: 'google-ai-ultra/gemini-4-carbon', label: 'Gemini 4 Carbon', efforts: ['medium', 'high'] },
    ],
  });

  let createdThreadId: string | null = null;
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(GoalConfirm, {
      api,
      token: 'tok',
      agent: 'codex',
      agentLabel: a => a.toUpperCase(),
      cwd: '/workspace/loopx',
      permission: 'workspace_auto',
      text: 'Run open-source benchmark suite on Pi',
      model: 'gpt-5.4',
      effort: 'medium',
      onCreated: tid => { createdThreadId = tid; },
      onCancel: () => undefined,
    }));
    await flush();
    await flush();
  });
  ctx.after(() => act(() => ui.unmount()));

  // 1. Initial preview fires immediately (0ms, no 500ms wait) and optional fields stay collapsed.
  assert.equal(previewCalls.length, 1, 'initial mount must fire previewGoal immediately without 500ms wait');
  const advanced = ui.root.findByProps({ 'data-goal-confirm-advanced': 'true' });
  assert.equal(advanced.props.open, false, 'secondary fields should stay collapsed by default');
  assert.deepEqual(modelCalls, ['codex']);

  // 2. Switch agent to pi -> fetches pi models and auto-selects default model.
  const { Popover } = await import('../src/components/Popover');
  const popovers = () => ui.root.findAllByType(Popover);
  const agentOptions = popovers()[0]!.props.children(() => {});
  const piOption = agentOptions.find((option: React.ReactElement) => option.key === 'pi');
  assert.ok(piOption);
  await act(async () => { piOption.props.onClick(); await flush(); await flush(); });
  assert.deepEqual(modelCalls, ['codex', 'pi']);

  // 3. Pick Gemini 4 Carbon + high effort right inside GoalConfirm.
  const modelPopover = popovers().find(p => p.props.triggerTestId === 'goal-confirm-model')!;
  assert.match(String(modelPopover.props.trigger), /Gemini 4 Hydrogen/);
  const modelOptions = modelPopover.props.children(() => {});
  const carbonOption = modelOptions.find((option: React.ReactElement) => option.key === 'google-ai-ultra/gemini-4-carbon');
  assert.ok(carbonOption);
  await act(async () => { carbonOption.props.onClick(); await flush(); });

  const effortPopover = popovers().find(p => p.props.triggerTestId === 'goal-confirm-effort')!;
  const effortOptions = effortPopover.props.children(() => {});
  const highOption = effortOptions.find((option: React.ReactElement) => option.key === 'high');
  assert.ok(highOption);
  await act(async () => { highOption.props.onClick(); await flush(); });

  // Looking at another model or agent is reversible inside this dialog.
  const choose = async (choices: React.ReactElement[], id: string) => {
    const choice = choices.find(item => item.key === id)!;
    await act(async () => { choice.props.onClick(); await flush(); await flush(); });
  };
  const models = () => popovers().find(p => p.props.triggerTestId === 'goal-confirm-model')!;
  const effort = () => popovers().find(p => p.props.triggerTestId === 'goal-confirm-effort')!;
  await choose(models().props.children(() => {}), 'google-ai-ultra/gemini-4-hydrogen');
  assert.notEqual(effort().props.trigger, 'high');
  await choose(models().props.children(() => {}), 'google-ai-ultra/gemini-4-carbon');
  assert.equal(effort().props.trigger, 'high');
  await choose(popovers()[0]!.props.children(() => {}), 'codex');
  assert.equal(effort().props.trigger, 'medium');
  await choose(popovers()[0]!.props.children(() => {}), 'pi');
  assert.match(String(models().props.trigger), /Gemini 4 Carbon/);
  assert.equal(effort().props.trigger, 'high');

  // Wait for 220ms edit debounce to refresh preview after agent switch.
  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, 260));
    await flush();
  });

  // 4. Confirm creation -> passes chosen pi model & effort instead of null.
  const confirmBtn = ui.root.findAll(n => n.type === 'button' && n.props.className === 'primary')[0]!;
  assert.equal(confirmBtn.props.disabled, false);
  await act(async () => { confirmBtn.props.onClick(); await flush(); await flush(); });

  assert.equal(createdThreadId, 'thread-pi-1');
  assert.equal(applyBodies.length, 1);
  assert.equal(applyBodies[0]!.agent, 'pi');
  assert.equal(applyBodies[0]!.model, 'google-ai-ultra/gemini-4-carbon');
  assert.equal(applyBodies[0]!.effort, 'high');
  await act(async () => ui.unmount());
});

test('GoalConfirm auto-expands advanced options when prefill includes a schedule or criteria', async ctx => {
  installMinimalDom(ctx);
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL) => {
    const url = String(input);
    if (url.includes('/capabilities')) return Response.json({ agents: [] });
    if (url.includes('/workspaces')) return Response.json({ workspaces: [] });
    if (url.includes('/preview')) return Response.json({ proposalId: 'p1', title: 'Scheduled', summary: 's', agent: 'codex', permission: 'workspace_auto' });
    return Response.json({});
  });
  const { api } = makeStubApi({});
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(GoalConfirm, {
      api,
      token: 'tok',
      agent: 'codex',
      agentLabel: a => a,
      cwd: '/workspace/loopx',
      permission: 'workspace_auto',
      text: 'Scheduled check',
      prefill: { text: 'Scheduled check', suggestedSchedule: { cron: '0 10 * * *', prompt: 'Scheduled check', maxRuns: null, endAt: null } },
      model: null,
      effort: null,
      onCreated: () => undefined,
      onCancel: () => undefined,
    }));
    await flush();
  });
  ctx.after(() => act(() => ui.unmount()));

  const advanced = ui.root.findByProps({ 'data-goal-confirm-advanced': 'true' });
  assert.equal(advanced.props.open, true);
  await act(async () => ui.unmount());
});

test('selectableGoalWorkspaces keeps only Core-granted directories when granted metadata is present', async () => {
  const { selectableGoalWorkspaces } = await import('../src/loopx/launch.js');
  const mixed = [
    { ref: 'ws-core', title: 'loopx-core', path: '/workspace/loopx', granted: true },
    { ref: 'ws-null', title: 'remote-only', path: null, granted: true },
    { ref: 'ws-local', title: 'personal', path: '/workspace/personal', granted: false },
  ];
  assert.deepEqual(selectableGoalWorkspaces(mixed).map(w => w.ref), ['ws-core']);
  // Legacy daemon without granted field preserves all path-bearing entries.
  const legacy = [
    { ref: 'ws-a', title: 'a', path: '/workspace/a' },
    { ref: 'ws-b', title: 'b', path: null },
  ];
  assert.deepEqual(selectableGoalWorkspaces(legacy).map(w => w.ref), ['ws-a']);
});
