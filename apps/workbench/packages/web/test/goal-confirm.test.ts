import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import test from 'node:test';
import * as React from 'react';
import { act, create } from 'react-test-renderer';
import type { Api, ModelOption } from '../src/api';
import type { GoalAgentCapability } from '../src/loopx/launch';

registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith('.css')) return { format: 'module', shortCircuit: true, source: 'export default {};' };
    return nextLoad(url, context);
  },
});

const { GoalConfirm, GoalPermissionPicker } = await import('../src/components/LoopxGoal');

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

test('initial member defaults auto-continue on when continueGoal is true while keeping disclosure, model review and compatible-edit guard', async ctx => {
  installMinimalDom(ctx);
  const calls: any[] = [];
  const applies: any[] = [];
  let mismatch = true;
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const path = String(input);
    if (path.endsWith('/capabilities')) return Response.json({ agents: [
      { agent: 'runtime', available: true, permissions: [{ id: 'workspace_auto', available: true }],
        reviewedLaunch: { executorId: 'native-runtime', maxLength: 64, detailOverhead: 10 } },
    ] });
    if (path.endsWith('/workspaces')) return Response.json({ workspaces: [] });
    const body = JSON.parse(String(init?.body));
    if (path.endsWith('/preview')) {
      calls.push(body);
      return Response.json({ ...body, goalId: 'cart', goalAgent: 'native-runtime', title: 'Review', proposalId: 'review-' + calls.length,
        ...(body.unrestrictedExecutor && mismatch ? { model: 'another-model' } : {}) });
    }
    assert.ok(path.endsWith('/apply'));
    applies.push(body);
    return Response.json({ goalId: 'cart', threadId: 'initial', managedAgentId: body.managedAgentId, delivery: 'uncertain' });
  });
  const { api } = makeStubApi({ runtime: [{ id: 'chosen', label: 'Chosen' }] });
  let ui!: ReturnType<typeof create>;
  let uncertain = false;
  await act(async () => {
    ui = create(React.createElement(GoalConfirm, {
      api, token: 'fixture', agent: 'runtime', agentLabel: id => id, cwd: '/workspace/example',
      permission: 'workspace_auto', text: 'Review', model: 'chosen', effort: null, continueGoal: true,
      onCreated: (_, __, value) => { uncertain = Boolean(value); }, onCancel: () => {},
    }));
    await flush();
    await flush();
  });
  ctx.after(() => act(() => ui.unmount()));
  const toggle = () => ui.root.findByProps({ role: 'switch' });
  const button = () => ui.root.findByProps({ className: 'primary' });
  const edit = async (value: string) => act(async () => {
    ui.root.findAllByType('textarea')[0]!.props.onChange({ target: { value } });
  });
  const settle = async () => act(async () => { await new Promise(r => setTimeout(r, 260)); await flush(); });
  // Auto-continue starts enabled inside the explicit review dialog, with disclosure and single initial preview.
  assert.equal(toggle().props['aria-checked'], true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].executionOwner, 'core_turn');
  assert.equal(calls[0].model, 'chosen');
  assert.equal(calls[0].unrestrictedExecutor, 'native-runtime');
  assert.ok(JSON.stringify(ui.toJSON()).includes('native-runtime'));
  // Mismatched model response from preview stays blocked with an alert.
  assert.equal(button().props.disabled, true);
  assert.ok(ui.root.findAllByProps({ role: 'alert' }).length);
  mismatch = false;
  await edit('X'.repeat(65));
  await settle();
  assert.equal(button().props.disabled, true);
  assert.equal(calls.length, 1);
  await edit('Review cart');
  await settle();
  assert.equal(button().props.disabled, false);
  const name = async (value: string) => act(async () => {
    ui.root.findByProps({ id: 'goal-initial-member' }).props.onChange({ target: { value } });
  });
  await name('bad/id');
  assert.equal(button().props.disabled, true);
  await name('Cart Reviewer');
  assert.equal(button().props.disabled, true);
  await act(async () => toggle().props.onClick());
  await settle();
  assert.equal(button().props.disabled, true);
  assert.equal(calls.length, 2, 'do not drop the reviewed member and fall back to a local chat');
  await act(async () => toggle().props.onClick());
  await settle();
  assert.equal(calls.at(-1).managedAgentId, 'cart-reviewer');
  assert.equal(button().props.disabled, false);
  await act(async () => { button().props.onClick(); await flush(); });
  assert.equal(applies.length, 1);
  assert.equal(applies[0].executionOwner, 'core_turn');
  assert.equal(applies[0].unrestrictedExecutor, 'native-runtime');
  assert.equal(applies[0].model, 'chosen');
  assert.equal(applies[0].proposalId, 'review-3');
  assert.equal(applies[0].managedAgentId, 'cart-reviewer');
  assert.equal(uncertain, true);
  await act(async () => ui.unmount());
});

test('GoalConfirm respects continueGoal=false, manual opt-out across refresh, and agent switches with initialCapabilities', async ctx => {
  installMinimalDom(ctx);
  const { Popover } = await import('../src/components/Popover');
  const capabilities: GoalAgentCapability[] = [
    { agent: 'agy', goalAgentId: 'agy-cli', available: true, permissions: [{ id: 'workspace_auto', available: true }],
      reviewedLaunch: { executorId: 'agy-cli', maxLength: 1000, detailOverhead: 10 } },
    { agent: 'pi', goalAgentId: 'pi', available: true, permissions: [{ id: 'workspace_auto', available: true }],
      reviewedLaunch: { executorId: 'pi', maxLength: 1000, detailOverhead: 10 } },
    { agent: 'codex', goalAgentId: 'codex', available: true, permissions: [{ id: 'workspace_auto', available: true }],
      managedLaunch: { maxLength: 1000, detailOverhead: 10 } },
    { agent: 'claude', goalAgentId: 'claude-code', available: true, permissions: [{ id: 'workspace_auto', available: true }] },
  ];
  let resolveCaps!: (res: Response) => void;
  const calls: any[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const path = String(input);
    if (path.endsWith('/capabilities')) {
      return await new Promise<Response>(resolve => { resolveCaps = resolve; });
    }
    if (path.endsWith('/workspaces')) return Response.json({ workspaces: [] });
    const body = JSON.parse(String(init?.body));
    calls.push(body);
    return Response.json({ ...body, goalId: 'g1', goalAgent: body.unrestrictedExecutor ?? body.agent, title: 'T', proposalId: 'p-' + calls.length });
  });
  const { api } = makeStubApi({ agy: [], pi: [], codex: [], claude: [] });

  // 1. continueGoal=false keeps reviewed auto-continue OFF by default.
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(GoalConfirm, {
      api, token: 'tok', agent: 'agy', agentLabel: id => id, cwd: '/workspace/loopx',
      permission: 'workspace_auto', text: 'Ship it', model: null, effort: null,
      continueGoal: false, initialCapabilities: capabilities,
      onCreated: () => {}, onCancel: () => {},
    }));
    await flush();
  });
  assert.equal(ui.root.findByProps({ role: 'switch' }).props['aria-checked'], false);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].executionOwner, undefined);
  assert.equal(calls[0].unrestrictedExecutor, undefined);
  await act(async () => { resolveCaps(Response.json({ agents: capabilities })); await flush(); });
  assert.equal(ui.root.findByProps({ role: 'switch' }).props['aria-checked'], false);
  await act(async () => ui.unmount());

  // 2. continueGoal=true with initialCapabilities starts ON immediately (no double-preview),
  // follows agent switches, and honors manual opt-out even after async capability refresh.
  calls.length = 0;
  await act(async () => {
    ui = create(React.createElement(GoalConfirm, {
      api, token: 'tok', agent: 'agy', agentLabel: id => id, cwd: '/workspace/loopx',
      permission: 'workspace_auto', text: 'Ship it', model: null, effort: null,
      continueGoal: true, initialCapabilities: capabilities,
      onCreated: () => {}, onCancel: () => {},
    }));
    await flush();
  });
  ctx.after(() => act(() => ui.unmount()));
  const toggle = () => ui.root.findByProps({ role: 'switch' });
  const pickAgent = async (id: string) => {
    const opts = ui.root.findAllByType(Popover)[0]!.props.children(() => {});
    const item = opts.find((el: React.ReactElement) => el.key === id)!;
    await act(async () => { item.props.onClick(); await flush(); });
  };
  assert.equal(toggle().props['aria-checked'], true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].executionOwner, 'core_turn');
  assert.equal(calls[0].unrestrictedExecutor, 'agy-cli');

  // Switch agy -> pi keeps reviewed auto-continue ON with executorId='pi'.
  await pickAgent('pi');
  assert.equal(toggle().props['aria-checked'], true);
  assert.ok(JSON.stringify(ui.toJSON()).includes('pi'));

  // Toggle OFF before async /capabilities resolves -> late refresh must NOT flip it back ON.
  await act(async () => toggle().props.onClick());
  assert.equal(toggle().props['aria-checked'], false);
  await act(async () => { resolveCaps(Response.json({ agents: capabilities })); await flush(); });
  assert.equal(toggle().props['aria-checked'], false);

  // Switching pi -> agy while opted out stays OFF; switching to claude hides the switch.
  await pickAgent('agy');
  assert.equal(toggle().props['aria-checked'], false);
  await pickAgent('claude');
  assert.equal(ui.root.findAllByProps({ role: 'switch' }).length, 0);
  await act(async () => ui.unmount());
});

test('a local initial member never follows a host switch or accepts an incomplete receipt', async ctx => {
  const { setLoopxHostId } = await import('../src/loopx/host-url');
  const { applyGoal, previewGoal } = await import('../src/loopx/launch');
  ctx.after(() => setLoopxHostId(null));
  const input = { agent: 'runtime', permission: 'workspace_auto', executionOwner: 'core_turn',
    unrestrictedExecutor: 'native-runtime', proposalId: 'current', cwd: '/workspace/example', objective: 'Review' } as const;
  const fetch = ctx.mock.method(globalThis, 'fetch', async () => Response.json({ threadId: 'unverified' }));
  setLoopxHostId('other-host');
  await assert.rejects(previewGoal('fixture', input), { code: 'launch_owner_mismatch' });
  await assert.rejects(applyGoal('fixture', input), { code: 'launch_owner_mismatch' });
  assert.equal(fetch.mock.callCount(), 0);
  setLoopxHostId(null);
  await assert.rejects(applyGoal('fixture', input), { code: 'managed_launch_unconfirmed' });
});

test('GoalPermissionPicker only renders permission options without a manual auto-continue toggle', async ctx => {
  installMinimalDom(ctx);
  const capability: GoalAgentCapability = {
    agent: 'agy',
    goalAgentId: 'agy-cli',
    available: true,
    permissions: [
      { id: 'workspace_auto', available: true },
      { id: 'read_only', available: false, reason: 'read_only_unavailable' },
    ],
  };

  let picked: string | null = null;
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(GoalPermissionPicker, {
      capability,
      value: 'workspace_auto',
      onChange: p => { picked = p; },
    }));
  });
  ctx.after(() => act(() => ui.unmount()));
  const trigger = ui.root.findByProps({ 'aria-haspopup': 'menu' });
  await act(async () => trigger.props.onClick());
  assert.equal(ui.root.findAllByProps({ 'data-goal-continue-menu-item': 'true' }).length, 0);
  const items = ui.root.findAllByProps({ role: 'menuitemradio' });
  assert.equal(items.length, 2);
  await act(async () => items[0]!.props.onClick());
  assert.equal(picked, 'workspace_auto');
  await act(async () => ui.unmount());
});

test('GoalConfirm re-gates preview when continueGoal flips from false to true before capabilities load', async ctx => {
  installMinimalDom(ctx);
  const agyCap: GoalAgentCapability = {
    agent: 'agy', goalAgentId: 'agy-cli', available: true,
    permissions: [{ id: 'workspace_auto', available: true }],
    reviewedLaunch: { executorId: 'agy-cli', maxLength: 1000, detailOverhead: 10 },
  };
  let resolveCaps!: (res: Response) => void;
  const previews: Record<string, unknown>[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const path = String(input);
    if (path.endsWith('/capabilities')) return await new Promise<Response>(resolve => { resolveCaps = resolve; });
    if (path.endsWith('/workspaces')) return Response.json({ workspaces: [] });
    const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
    previews.push(body);
    return Response.json({ ...body, goalId: 'g1', goalAgent: body.unrestrictedExecutor ?? body.agent, title: 'T', proposalId: 'p-' + previews.length });
  });
  const { api } = makeStubApi({ agy: [] });
  const render = (continueGoal: boolean) => React.createElement(GoalConfirm, {
    api, token: 'tok', agent: 'agy', agentLabel: id => id, cwd: '/workspace/loopx',
    permission: 'workspace_auto', text: 'Ship it', model: null, effort: null,
    continueGoal, initialCapabilities: [],
    onCreated: () => {}, onCancel: () => {},
  });
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(render(false)); await flush(); });
  ctx.after(() => act(() => ui.unmount()));
  assert.equal(previews.length, 1);
  assert.equal(previews[0]!.executionOwner, undefined);

  await act(async () => { ui.update(render(true)); await flush(); });
  // Must stay paused until /capabilities resolves rather than previewing a local fallback.
  await act(async () => { await new Promise(r => setTimeout(r, 260)); await flush(); });
  assert.equal(previews.length, 1);

  await act(async () => { resolveCaps(Response.json({ agents: [agyCap] })); await flush(); await flush(); });
  await act(async () => { await new Promise(r => setTimeout(r, 260)); await flush(); });
  assert.equal(previews.length, 2);
  assert.equal(previews[1]!.executionOwner, 'core_turn');
  assert.equal(previews[1]!.unrestrictedExecutor, 'agy-cli');
  await act(async () => ui.unmount());
});

test('GoalConfirm enables reviewed auto-continue for agy full_access, blocks read_only downgrade, and keeps codex full_access local', async ctx => {
  installMinimalDom(ctx);
  const { Popover } = await import('../src/components/Popover');
  const capabilities: GoalAgentCapability[] = [
    {
      agent: 'agy', goalAgentId: 'agy-cli', available: true,
      permissions: [
        { id: 'read_only', available: true },
        { id: 'workspace_auto', available: true },
        { id: 'full_access', available: true },
      ],
      reviewedLaunch: { executorId: 'agy-cli', maxLength: 1000, detailOverhead: 10 },
    },
    {
      agent: 'codex', goalAgentId: 'codex', available: true,
      permissions: [
        { id: 'read_only', available: true },
        { id: 'workspace_auto', available: true, sandboxed: true },
        { id: 'full_access', available: true },
      ],
      managedLaunch: { maxLength: 1000, detailOverhead: 10 },
    },
  ];
  const previews: Record<string, unknown>[] = [];
  const applies: Record<string, unknown>[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const path = String(input);
    if (path.endsWith('/capabilities')) return Response.json({ agents: capabilities });
    if (path.endsWith('/workspaces')) return Response.json({ workspaces: [] });
    const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
    if (path.endsWith('/preview')) {
      previews.push(body);
      return Response.json({ ...body, goalId: 'g-full', goalAgent: body.unrestrictedExecutor ?? body.agent, title: 'Full Access Goal', proposalId: `p-${previews.length}` });
    }
    applies.push(body);
    return Response.json({ goalId: 'g-full', threadId: 't-full' });
  });
  const { api } = makeStubApi({ agy: [], codex: [] });
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(GoalConfirm, {
      api, token: 'tok', agent: 'agy', agentLabel: id => id, cwd: '/workspace/loopx',
      permission: 'full_access', text: 'Ship full access reviewed loop', model: null, effort: null,
      continueGoal: true, initialCapabilities: capabilities,
      onCreated: () => {}, onCancel: () => {},
    }));
    await flush();
  });
  ctx.after(() => act(() => ui.unmount()));

  // 1. agy + full_access starts with reviewed auto-continue ON.
  assert.equal(ui.root.findByProps({ role: 'switch' }).props['aria-checked'], true);
  assert.equal(previews.length, 1);
  assert.equal(previews[0]!.permission, 'full_access');
  assert.equal(previews[0]!.executionOwner, 'core_turn');
  assert.equal(previews[0]!.unrestrictedExecutor, 'agy-cli');

  // 2. Switching permission to read_only while consent is set blocks confirm instead of silently downgrading.
  const pickPerm = async (id: string) => {
    const picker = ui.root.findByType(GoalPermissionPicker);
    await act(async () => { picker.props.onChange(id as never); await flush(); });
  };
  const settle = async () => act(async () => { await new Promise(r => setTimeout(r, 260)); await flush(); });
  await pickPerm('read_only');
  await settle();
  assert.equal(ui.root.findByProps({ className: 'primary' }).props.disabled, true);
  assert.equal(previews.length, 1);

  // 3. Restoring full_access unblocks and confirms with full_access + core_turn + agy-cli.
  await pickPerm('full_access');
  await settle();
  assert.equal(ui.root.findByProps({ className: 'primary' }).props.disabled, false);

  // 4. Switching agent to codex under full_access keeps codex on a local Workbench thread (no core_turn sandbox downgrade).
  const pickAgent = async (id: string) => {
    const opts = ui.root.findAllByType(Popover)[0]!.props.children(() => {});
    const item = opts.find((el: React.ReactElement) => el.key === id)!;
    await act(async () => { item.props.onClick(); await flush(); });
  };
  await pickAgent('codex');
  await settle();
  assert.equal(ui.root.findAllByProps({ role: 'switch' }).length, 0);
  assert.equal(previews.at(-1)!.agent, 'codex');
  assert.equal(previews.at(-1)!.permission, 'full_access');
  assert.equal(previews.at(-1)!.executionOwner, undefined);
  assert.equal(previews.at(-1)!.unrestrictedExecutor, undefined);

  // 5. Switching back to agy restores reviewed auto-continue under full_access and applies cleanly.
  await pickAgent('agy');
  await settle();
  assert.equal(ui.root.findByProps({ role: 'switch' }).props['aria-checked'], true);
  await act(async () => { ui.root.findByProps({ className: 'primary' }).props.onClick(); await flush(); });
  assert.equal(applies.length, 1);
  assert.equal(applies[0]!.agent, 'agy');
  assert.equal(applies[0]!.permission, 'full_access');
  assert.equal(applies[0]!.executionOwner, 'core_turn');
  assert.equal(applies[0]!.unrestrictedExecutor, 'agy-cli');
  await act(async () => ui.unmount());
});

test('GoalConfirm auto-arms reviewed OAR consent when becoming eligible or after auth resolves, without overriding opt-out', async ctx => {
  installMinimalDom(ctx);
  const capabilities: GoalAgentCapability[] = [
    {
      agent: 'agy', goalAgentId: 'agy-cli', available: true,
      permissions: [
        { id: 'read_only', available: true },
        { id: 'workspace_auto', available: true },
        { id: 'full_access', available: true },
      ],
      reviewedLaunch: { executorId: 'agy-cli', maxLength: 1000, detailOverhead: 13 },
    },
    {
      agent: 'codex', goalAgentId: 'codex', available: true,
      permissions: [
        { id: 'read_only', available: true },
        { id: 'workspace_auto', available: true, sandboxed: true },
      ],
      managedLaunch: { maxLength: 1000, detailOverhead: 13 },
    },
  ];
  const previews: Record<string, unknown>[] = [];
  const applies: Record<string, unknown>[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const path = String(input);
    if (path.endsWith('/capabilities')) return Response.json({ agents: capabilities });
    if (path.endsWith('/workspaces')) return Response.json({ workspaces: [] });
    const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
    if (path.endsWith('/preview')) {
      previews.push(body);
      return Response.json({ ...body, goalId: 'g-arm', goalAgent: body.unrestrictedExecutor ?? body.agent, title: 'Armed Goal', proposalId: `p-${previews.length}` });
    }
    applies.push(body);
    return Response.json({ goalId: 'g-arm', threadId: 't-arm' });
  });
  const { api } = makeStubApi({ agy: [], codex: [] });
  const settle = async () => act(async () => { await new Promise(r => setTimeout(r, 260)); await flush(); });

  // 1. Starts read_only -> switching to workspace_auto arms reviewed consent automatically and sends core_turn.
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(GoalConfirm, {
      api, token: 'tok', agent: 'agy', agentLabel: id => id, cwd: '/workspace/loopx',
      permission: 'read_only', text: 'Inspect workflow', model: null, effort: null,
      continueGoal: true, initialCapabilities: capabilities,
      onCreated: () => {}, onCancel: () => {},
    }));
    await flush();
  });
  ctx.after(() => act(() => ui.unmount()));
  assert.equal(ui.root.findAllByProps({ role: 'switch' }).length, 0);
  await act(async () => { ui.root.findByType(GoalPermissionPicker).props.onChange('workspace_auto'); await flush(); });
  await settle();
  assert.equal(ui.root.findByProps({ role: 'switch' }).props['aria-checked'], true);
  assert.equal(previews.at(-1)!.executionOwner, 'core_turn');
  assert.equal(previews.at(-1)!.unrestrictedExecutor, 'agy-cli');
  await act(async () => { ui.root.findByProps({ className: 'primary' }).props.onClick(); await flush(); });
  assert.equal(applies.length, 1);
  assert.equal(applies[0]!.executionOwner, 'core_turn');
  assert.equal(applies[0]!.unrestrictedExecutor, 'agy-cli');
  await act(async () => ui.unmount());

  // 2. Starts scheduled -> unchecking schedule arms reviewed consent automatically.
  previews.length = 0;
  await act(async () => {
    ui = create(React.createElement(GoalConfirm, {
      api, token: 'tok', agent: 'agy', agentLabel: id => id, cwd: '/workspace/loopx',
      permission: 'workspace_auto', text: 'Track rollout',
      prefill: { text: 'Track rollout', suggestedSchedule: { cron: '0 10 * * 1-5', prompt: 'Track rollout', maxRuns: 5, endAt: null } },
      model: null, effort: null, continueGoal: true, initialCapabilities: capabilities,
      onCreated: () => {}, onCancel: () => {},
    }));
    await flush();
  });
  assert.equal(ui.root.findAllByProps({ role: 'switch' }).length, 0);
  const checkbox = ui.root.find(n => n.type === 'input' && n.props.type === 'checkbox');
  await act(async () => { checkbox.props.onChange({ target: { checked: false } }); await flush(); });
  await settle();
  assert.equal(ui.root.findByProps({ role: 'switch' }).props['aria-checked'], true);
  assert.equal(previews.at(-1)!.executionOwner, 'core_turn');
  assert.equal(previews.at(-1)!.unrestrictedExecutor, 'agy-cli');
  await act(async () => ui.unmount());

  // 3. Starts >1000 chars -> shortening text arms reviewed consent automatically.
  previews.length = 0;
  await act(async () => {
    ui = create(React.createElement(GoalConfirm, {
      api, token: 'tok', agent: 'agy', agentLabel: id => id, cwd: '/workspace/loopx',
      permission: 'workspace_auto', text: 'x'.repeat(1001), model: null, effort: null,
      continueGoal: true, initialCapabilities: capabilities,
      onCreated: () => {}, onCancel: () => {},
    }));
    await flush();
  });
  assert.equal(ui.root.findAllByProps({ role: 'switch' }).length, 0);
  await act(async () => { ui.root.findAllByType('textarea')[0]!.props.onChange({ target: { value: 'Short objective' } }); await flush(); });
  await settle();
  assert.equal(ui.root.findByProps({ role: 'switch' }).props['aria-checked'], true);
  assert.equal(previews.at(-1)!.executionOwner, 'core_turn');
  assert.equal(previews.at(-1)!.unrestrictedExecutor, 'agy-cli');
  await act(async () => ui.unmount());

  // 4. Starts with continueGoal=undefined (auth loading) -> transitions to true -> arms consent automatically.
  previews.length = 0;
  await act(async () => {
    ui = create(React.createElement(GoalConfirm, {
      api, token: 'tok', agent: 'agy', agentLabel: id => id, cwd: '/workspace/loopx',
      permission: 'workspace_auto', text: 'Auth late', model: null, effort: null,
      continueGoal: undefined, initialCapabilities: capabilities,
      onCreated: () => {}, onCancel: () => {},
    }));
    await flush();
  });
  assert.equal(ui.root.findAllByProps({ role: 'switch' }).length, 0);
  await act(async () => {
    ui.update(React.createElement(GoalConfirm, {
      api, token: 'tok', agent: 'agy', agentLabel: id => id, cwd: '/workspace/loopx',
      permission: 'workspace_auto', text: 'Auth late', model: null, effort: null,
      continueGoal: true, initialCapabilities: capabilities,
      onCreated: () => {}, onCancel: () => {},
    }));
    await flush();
  });
  await settle();
  assert.equal(ui.root.findByProps({ role: 'switch' }).props['aria-checked'], true);
  assert.equal(previews.at(-1)!.executionOwner, 'core_turn');
  assert.equal(previews.at(-1)!.unrestrictedExecutor, 'agy-cli');

  // 5. Negative: manual opt-out stays off across permission changes.
  await act(async () => { ui.root.findByProps({ role: 'switch' }).props.onClick(); await flush(); });
  assert.equal(ui.root.findByProps({ role: 'switch' }).props['aria-checked'], false);
  await act(async () => { ui.root.findByType(GoalPermissionPicker).props.onChange('full_access'); await flush(); });
  await settle();
  assert.equal(ui.root.findByProps({ role: 'switch' }).props['aria-checked'], false);
  assert.equal(previews.at(-1)!.executionOwner, undefined);
  await act(async () => ui.unmount());

  // 6. Negative: continueGoal transitioning undefined -> false on codex keeps auto-continue off.
  previews.length = 0;
  await act(async () => {
    ui = create(React.createElement(GoalConfirm, {
      api, token: 'tok', agent: 'codex', agentLabel: id => id, cwd: '/workspace/loopx',
      permission: 'workspace_auto', text: 'Opted out', model: null, effort: null,
      continueGoal: undefined, initialCapabilities: capabilities,
      onCreated: () => {}, onCancel: () => {},
    }));
    await flush();
  });
  await act(async () => {
    ui.update(React.createElement(GoalConfirm, {
      api, token: 'tok', agent: 'codex', agentLabel: id => id, cwd: '/workspace/loopx',
      permission: 'workspace_auto', text: 'Opted out', model: null, effort: null,
      continueGoal: false, initialCapabilities: capabilities,
      onCreated: () => {}, onCancel: () => {},
    }));
    await flush();
  });
  await settle();
  assert.equal(ui.root.findByProps({ role: 'switch' }).props['aria-checked'], false);
  assert.equal(previews.at(-1)!.executionOwner, undefined);
  await act(async () => ui.unmount());
});
