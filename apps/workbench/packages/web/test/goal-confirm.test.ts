import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import test from 'node:test';
import * as React from 'react';
import { act, create } from 'react-test-renderer';
import { t } from '../src/i18n';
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
          { agent: 'codex', goalAgentId: 'codex', available: true, managedLaunch: { subscriptions: true }, permissions: [{ id: 'workspace_auto', available: true }] },
          { agent: 'pi', goalAgentId: 'pi', available: true, reviewedLaunch: { executorId: 'pi' }, permissions: [{ id: 'workspace_auto', available: true }] },
        ],
      });
    }
    if (url.includes('/managed-subscriptions')) {
      return Response.json({ slots: [] });
    }
    if (url.includes('/api/loopx/workspaces')) {
      return Response.json({ workspaces: [{ ref: 'ws-1', title: 'loopx', path: '/workspace/loopx' }] });
    }
    if (url.includes('/api/loopx/launch/preview')) {
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      previewCalls.push(body);
      return Response.json({
        ...body,
        executionOwner: 'core_turn',
        goalId: 'goal-pi-1',
        goalAgent: body.unrestrictedExecutor ?? body.agent,
        proposalId: `prop-${previewCalls.length}`,
        title: 'Bench Pi Run',
        summary: 'Run bench on Pi',
      });
    }
    if (url.includes('/api/loopx/launch/apply')) {
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      applyBodies.push(body);
      return Response.json({ threadId: 'thread-pi-1', goalId: 'goal-pi-1' });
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
  assert.equal(advanced.findByProps({ id: 'goal-initial-member' }).props.value, '');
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

test('GoalConfirm auto-expands advanced options for prefilled criteria without offering a timer', async ctx => {
  installMinimalDom(ctx);
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes('/capabilities')) return Response.json({ agents: [{ agent: 'codex', goalAgentId: 'codex', available: true, managedLaunch: {}, permissions: [{ id: 'workspace_auto', available: true }] }] });
    if (url.includes('/workspaces')) return Response.json({ workspaces: [] });
    if (url.includes('/preview')) {
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      return Response.json({ ...body, executionOwner: 'core_turn', proposalId: 'p1', goalId: 'g-sched', goalAgent: 'codex', title: 'Scheduled', summary: 's' });
    }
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
      text: 'Review',
      prefill: { text: 'Review', initialCompletion: 'Check the requested evidence' },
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
  assert.equal(advanced.findAllByType('input').some(i => i.props.type === 'checkbox'), false);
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

test('initial member defaults auto-continue on, allows >1000-char prompts, and keeps Core managed_runtime even when auto-continue is toggled off', async ctx => {
  installMinimalDom(ctx);
  const calls: any[] = [];
  const applies: any[] = [];
  let mismatch = true;
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const path = String(input);
    if (path.endsWith('/capabilities')) return Response.json({ agents: [
      { agent: 'runtime', available: true, permissions: [{ id: 'workspace_auto', available: true }],
        reviewedLaunch: { executorId: 'native-runtime' } },
    ] });
    if (path.endsWith('/workspaces')) return Response.json({ workspaces: [] });
    const body = JSON.parse(String(init?.body));
    if (path.endsWith('/preview')) {
      calls.push(body);
      return Response.json({ ...body, executionOwner: 'core_turn', goalId: 'cart', goalAgent: 'native-runtime', title: 'Review', proposalId: 'review-' + calls.length,
        ...(body.unrestrictedExecutor && mismatch ? { model: 'another-model' } : {}) });
    }
    assert.ok(path.endsWith('/apply'));
    applies.push(body);
    if (applies.length === 1) throw new TypeError('Lost response');
    return Response.json({ goalId: 'cart', threadId: 'initial', managedAgentId: body.managedAgentId, delivery: 'uncertain' });
  });
  const { api } = makeStubApi({ runtime: [{ id: 'chosen', label: 'Chosen' }] });
  let ui!: ReturnType<typeof create>;
  let uncertain = false;
  await act(async () => {
    ui = create(React.createElement(GoalConfirm, {
      api, token: 'fixture', agent: 'runtime', agentLabel: id => id, cwd: '/workspace/example',
      permission: 'workspace_auto', text: 'Review', model: 'chosen', effort: null, continueGoal: true,
      onCreated: (_, value) => { uncertain = Boolean(value); }, onCancel: () => {},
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
  // Prompts >1000 chars are natively accepted and previewed on Core managed_runtime (never kicked out).
  const longPrompt = 'X'.repeat(1500);
  await edit(longPrompt);
  await settle();
  assert.equal(button().props.disabled, false);
  assert.equal(calls.at(-1).executionOwner, 'core_turn');
  assert.equal(calls.at(-1).objective, longPrompt);
  const name = async (value: string) => act(async () => {
    ui.root.findByProps({ id: 'goal-initial-member' }).props.onChange({ target: { value } });
  });
  await name('bad/id');
  assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 1);
  assert.ok(ui.root.findByProps({ role: 'alert' }).children.includes(t('loopx.original.registerAgentInvalid')));
  assert.equal(button().props.disabled, true);
  await name('Cart Reviewer');
  await settle();
  assert.equal(button().props.disabled, false);
  assert.equal(calls.at(-1).managedAgentId, 'cart-reviewer');
  // Toggling ContinuationSwitch off keeps Core managed_runtime + unrestrictedExecutor + managedAgentId with continueGoal=false.
  await act(async () => toggle().props.onClick());
  await settle();
  assert.equal(button().props.disabled, false);
  assert.equal(calls.at(-1).executionOwner, 'core_turn');
  assert.equal(calls.at(-1).continueGoal, false);
  assert.equal(calls.at(-1).managedAgentId, 'cart-reviewer');
  assert.equal(calls.at(-1).unrestrictedExecutor, 'native-runtime');
  await act(async () => toggle().props.onClick());
  await settle();
  assert.equal(calls.at(-1).continueGoal, undefined);
  assert.equal(calls.at(-1).managedAgentId, 'cart-reviewer');
  assert.equal(button().props.disabled, false);
  await act(async () => { button().props.onClick(); await flush(); });
  assert.equal(applies.length, 1);
  assert.equal(applies[0].executionOwner, 'core_turn');
  assert.equal(applies[0].unrestrictedExecutor, 'native-runtime');
  assert.equal(applies[0].model, 'chosen');
  assert.equal(applies[0].managedAgentId, 'cart-reviewer');
  assert.equal(uncertain, false);
  assert.ok(ui.root.findByProps({ role: 'alert' }).children.includes(t('loopx.goal.checkManagedLaunch')));
  assert.equal(ui.root.findByProps({ role: 'alert' }).parent?.type, 'fieldset', 'the result stays outside the scrollable form fields');
  const previewCount = calls.length;
  await act(async () => toggle().props.onClick());
  await settle();
  await act(async () => { button().props.onClick(); await flush(); });
  assert.equal(calls.length, previewCount, 'changing continuation after a lost reply must not create a second proposal');
  assert.equal(applies.length, 2);
  assert.equal(applies[1].proposalId, applies[0].proposalId);
  assert.equal(applies[1].continueGoal, false);
  assert.equal(uncertain, true);
  await act(async () => ui.unmount());
});

test('GoalConfirm respects continueGoal=false, manual opt-out across refresh, claude OAR support, and Codex subscriptionSlot selection', async ctx => {
  installMinimalDom(ctx);
  const { Popover } = await import('../src/components/Popover');
  const capabilities: GoalAgentCapability[] = [
    { agent: 'agy', goalAgentId: 'agy-cli', available: true, permissions: [{ id: 'workspace_auto', available: true }],
      reviewedLaunch: { executorId: 'agy-cli' } },
    { agent: 'pi', goalAgentId: 'pi', available: true, permissions: [{ id: 'workspace_auto', available: true }],
      reviewedLaunch: { executorId: 'pi' } },
    { agent: 'claude', goalAgentId: 'claude-code', available: true, permissions: [{ id: 'workspace_auto', available: true }, { id: 'full_access', available: true }],
      reviewedLaunch: { executorId: 'claude-code' } },
    { agent: 'codex', goalAgentId: 'codex', available: true, permissions: [{ id: 'workspace_auto', available: true }],
      managedLaunch: { subscriptions: true } },
    { agent: 'codex-work', goalAgentId: 'codex', available: true, permissions: [{ id: 'workspace_auto', available: true }] },
  ];
  let resolveCaps!: (res: Response) => void;
  const calls: any[] = [];
  const applies: any[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const path = String(input);
    if (path.endsWith('/capabilities')) {
      return await new Promise<Response>(resolve => { resolveCaps = resolve; });
    }
    if (path.includes('/managed-subscriptions')) return Response.json({ ok: true, slots: ['team-pro', 'work-plus'] });
    if (path.endsWith('/workspaces')) return Response.json({ workspaces: [] });
    if (path.includes('/launch/uploads/')) return Response.json({ id: 'vid-1' });
    const body = JSON.parse(String(init?.body));
    if (path.endsWith('/apply')) {
      applies.push(body);
      return Response.json({ goalId: 'g1', threadId: 't-slot' });
    }
    calls.push(body);
    return Response.json({ ...body, executionOwner: 'core_turn', goalId: 'g1', goalAgent: body.unrestrictedExecutor ?? body.agent, title: 'T', proposalId: 'p-' + calls.length });
  });
  const { api } = makeStubApi({ agy: [], pi: [], codex: [], claude: [] });

  // 1. continueGoal=false keeps auto-continue OFF by default while STILL opening on Core managed_runtime with unrestrictedExecutor.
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
  assert.equal(calls[0].executionOwner, 'core_turn');
  assert.equal(calls[0].continueGoal, false);
  assert.equal(calls[0].unrestrictedExecutor, 'agy-cli');
  await act(async () => { resolveCaps(Response.json({ agents: capabilities })); await flush(); });
  assert.equal(ui.root.findByProps({ role: 'switch' }).props['aria-checked'], false);
  await act(async () => ui.unmount());

  // 2. continueGoal=true with initialCapabilities starts ON immediately, supports claude OAR, and wires Codex subscriptionSlot + staged videos.
  calls.length = 0;
  const video = new File([new Uint8Array([1, 2, 3])], 'clip.mp4', { type: 'video/mp4' });
  await act(async () => {
    ui = create(React.createElement(GoalConfirm, {
      api, token: 'tok', agent: 'agy', agentLabel: id => id, cwd: '/workspace/loopx',
      permission: 'workspace_auto', text: 'Ship it', model: null, effort: null,
      videos: [video],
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
    await act(async () => { item.props.onClick(); await flush(); await flush(); });
  };
  const settle = async () => act(async () => { await new Promise(r => setTimeout(r, 260)); await flush(); });
  assert.equal(toggle().props['aria-checked'], true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].executionOwner, 'core_turn');
  assert.equal(calls[0].unrestrictedExecutor, 'agy-cli');
  // Non-managed named account is disabled in the agent picker.
  const namedOpt = ui.root.findAllByType(Popover)[0]!.props.children(() => {}).find((el: React.ReactElement) => el.key === 'codex-work');
  assert.equal(namedOpt.props.disabled, true);

  // Switch agy -> claude keeps auto-continue ON with executorId='claude-code'.
  await pickAgent('claude');
  await settle();
  assert.equal(toggle().props['aria-checked'], true);
  assert.equal(calls.at(-1).unrestrictedExecutor, 'claude-code');

  // Toggle OFF before async /capabilities resolves -> late refresh must NOT flip it back ON.
  await act(async () => toggle().props.onClick());
  assert.equal(toggle().props['aria-checked'], false);
  await act(async () => { resolveCaps(Response.json({ agents: capabilities })); await flush(); });
  assert.equal(toggle().props['aria-checked'], false);

  // Switch to codex -> single ContinuationSwitch remains present, subscriptionSlot picker appears, and apply sends subscriptionSlot + stagedUploads.
  await pickAgent('codex');
  await settle();
  assert.equal(ui.root.findAllByProps({ role: 'switch' }).length, 1);
  const subPopover = ui.root.findAllByType(Popover).find(p => p.props.triggerTestId === 'goal-confirm-subscription')!;
  const subOpts = subPopover.props.children(() => {});
  const workPlus = subOpts.find((el: React.ReactElement) => el.key === 'work-plus')!;
  await act(async () => { workPlus.props.onClick(); await flush(); });
  await settle();
  assert.equal(calls.at(-1).subscriptionSlot, 'work-plus');
  await act(async () => { ui.root.findByProps({ className: 'primary' }).props.onClick(); await flush(); await flush(); });
  assert.equal(applies.length, 1);
  assert.equal(applies[0].executionOwner, 'core_turn');
  assert.equal(applies[0].continueGoal, false);
  assert.equal(applies[0].subscriptionSlot, 'work-plus');
  assert.deepEqual(applies[0].stagedUploads?.videos, ['vid-1']);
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

test('GoalPermissionPicker hosts auto-continue progressively inside its menu and respects availability', async ctx => {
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

  let toggles = 0;
  let ui!: ReturnType<typeof create>;
  const renderPicker = (autoContinue?: Parameters<typeof GoalPermissionPicker>[0]['autoContinue']) => (
    React.createElement(GoalPermissionPicker, {
      capability,
      value: 'workspace_auto',
      onChange: () => {},
      autoContinue,
    })
  );

  // Without autoContinue option (e.g. named account / existing Goal), no execution-mode row appears.
  await act(async () => { ui = create(renderPicker(undefined)); });
  ctx.after(() => act(() => ui.unmount()));
  const openMenu = async () => {
    const trigger = ui.root.findByProps({ 'aria-haspopup': 'menu' });
    await act(async () => trigger.props.onClick());
  };
  await openMenu();
  assert.equal(ui.root.findAllByProps({ 'data-goal-continue-menu-item': 'true' }).length, 0);

  // With reviewed auto-continue ON, menu shows checked item and toggles on click.
  await act(async () => {
    ui.update(renderPicker({ checked: true, available: true, reviewed: true, onChange: () => { toggles++; } }));
  });
  const item = ui.root.findByProps({ 'data-goal-continue-menu-item': 'true' });
  assert.equal(item.props.role, 'menuitemcheckbox');
  assert.equal(item.props['aria-checked'], true);
  assert.equal(item.props.disabled, false);
  await act(async () => item.props.onClick());
  assert.equal(toggles, 1);

  // When unavailable (e.g. read-only permission), the item stays visible but disabled with its reason.
  await openMenu();
  await act(async () => {
    ui.update(renderPicker({
      checked: true,
      available: false,
      disabledReason: 'Requires workspace write permission',
      onChange: () => { toggles++; },
    }));
  });
  const disabledItem = ui.root.findByProps({ 'data-goal-continue-menu-item': 'true' });
  assert.equal(disabledItem.props['aria-checked'], false);
  assert.equal(disabledItem.props.disabled, true);
  assert.equal(disabledItem.props.title, 'Requires workspace write permission');

  // Default fallback hint distinguishes reviewed OAR read-only restriction from codex workspace-write restriction.
  const { t } = await import('../src/i18n');
  await act(async () => {
    ui.update(renderPicker({ checked: true, available: false, reviewed: true, onChange: () => {} }));
  });
  assert.equal(ui.root.findByProps({ 'data-goal-continue-menu-item': 'true' }).props.title, t('loopx.goal.autoContinueReadOnlyHint'));
  await act(async () => {
    ui.update(renderPicker({ checked: true, available: false, reviewed: false, onChange: () => {} }));
  });
  assert.equal(ui.root.findByProps({ 'data-goal-continue-menu-item': 'true' }).props.title, t('loopx.goal.autoContinuePermissionHint'));
  await act(async () => ui.unmount());
});

test('GoalConfirm never promotes or launches stale read-only choices on Codex or OAR', async ctx => {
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
      reviewedLaunch: { executorId: 'agy-cli' },
    },
    {
      agent: 'codex', goalAgentId: 'codex', available: true,
      permissions: [
        { id: 'read_only', available: true },
        { id: 'workspace_auto', available: true, sandboxed: true },
        { id: 'full_access', available: true },
      ],
      managedLaunch: { fullAccess: true },
    },
  ];
  const previews: Record<string, unknown>[] = [];
  const applies: Record<string, unknown>[] = [];
  ctx.mock.method(globalThis, 'fetch', async (input: string | URL, init?: RequestInit) => {
    const path = String(input);
    if (path.endsWith('/capabilities')) return Response.json({ agents: capabilities });
    if (path.endsWith('/machine-configuration')) return Response.json({
      revision: 'current', namespace_catalog: { namespaces: [{ namespace: 'managed_loop' }] },
    });
    if (path.endsWith('/workspaces')) return Response.json({ workspaces: [] });
    const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
    if (path.endsWith('/preview')) {
      previews.push(body);
      return Response.json({ ...body, executionOwner: 'core_turn', goalId: 'g-full', goalAgent: body.unrestrictedExecutor ?? body.agent, title: 'Full Access Goal', proposalId: `p-${previews.length}` });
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

  // 2. Switching OAR permission to read_only blocks confirm instead of silently downgrading to Attached mode.
  const pickPerm = async (id: string) => {
    const picker = ui.root.findByType(GoalPermissionPicker);
    await act(async () => { picker.props.onChange(id as never); await flush(); });
  };
  const settle = async () => act(async () => { await new Promise(r => setTimeout(r, 260)); await flush(); });
  await pickPerm('read_only');
  await settle();
  assert.equal(ui.root.findByProps({ className: 'primary' }).props.disabled, true);
  assert.equal(previews.length, 1);

  // 3. Restoring full_access unblocks.
  await pickPerm('full_access');
  await settle();
  assert.equal(ui.root.findByProps({ className: 'primary' }).props.disabled, false);

  // 4. Switching agent to codex under full_access keeps Core managed_runtime (dangerFullAccess) with single ContinuationSwitch ON!
  const pickAgent = async (id: string) => {
    const opts = ui.root.findAllByType(Popover)[0]!.props.children(() => {});
    const item = opts.find((el: React.ReactElement) => el.key === id)!;
    await act(async () => { item.props.onClick(); await flush(); });
  };
  await pickAgent('codex');
  await settle();
  assert.equal(ui.root.findByProps({ role: 'switch' }).props['aria-checked'], true);
  assert.equal(previews.at(-1)!.agent, 'codex');
  assert.equal(previews.at(-1)!.permission, 'full_access');
  assert.equal(previews.at(-1)!.executionOwner, 'core_turn');
  assert.equal(previews.at(-1)!.unrestrictedExecutor, undefined);

  // A saved choice from an earlier client still needs a new explicit grant.
  const previous = previews.length;
  assert.deepEqual(ui.root.findByType(GoalPermissionPicker).props.capability.permissions.map(
    (p: { id: string }) => p.id), ['workspace_auto', 'full_access']);
  await pickPerm('read_only');
  await settle();
  assert.equal(ui.root.findByProps({ className: 'primary' }).props.disabled, true);
  assert.equal(previews.length, previous);
  assert.equal(applies.length, 0);

  await pickPerm('full_access');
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
