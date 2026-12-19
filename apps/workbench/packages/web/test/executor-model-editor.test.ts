import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { ExecutorModelEditor, ManagerRuntimeEditor, StewardSettings } from '../src/components/ExecutorModelEditor';
import { readManagerRuntimeProfile, readStewardModel, saveManagerRuntimeProfile, saveStewardModel, stewardPolicyEditable } from '../src/loopx/executor-model';
import { setLoopxHostId } from '../src/loopx/host-url';
import { t } from '../src/i18n';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));

function textOf(node: ReactTestInstance | string): string {
  if (typeof node === 'string') return node;
  return node.children.map(textOf).join('');
}

function findButton(node: ReactTestInstance, label: string): ReactTestInstance {
  const button = node.findAllByType('button').find((b) => textOf(b) === label);
  assert.ok(button, `no button "${label}"`);
  return button;
}

function fieldTrigger(node: ReactTestInstance, label: string): ReactTestInstance {
  const trigger = node.findAllByProps({ className: 'bridge-model-choice' })
    .find(b => String(b.props['aria-label']).startsWith(label));
  assert.ok(trigger, `no field trigger "${label}"`);
  return trigger;
}

function radio(node: ReactTestInstance, label: string): ReactTestInstance {
  const item = node.findAllByProps({ role: 'menuitemradio' }).find(b => textOf(b) === label);
  assert.ok(item, `no menu item "${label}"`);
  return item;
}

const CATALOG = { capability_catalog: { capabilities: [{
  machine_namespace: 'steward_executor',
  configuration_editor: { fields: [
    { key: 'executor_endpoint', options: ['antigravity', 'codex', 'dsh'] },
    { key: 'selection_policy', options: ['preferred', 'pinned', 'flexible'] },
  ] },
}] } };

const ADAPTERS = { adapters: [
  { agent_id: 'codex', display_name: 'Codex', available: true },
  { agent_id: 'antigravity', display_name: 'Antigravity', available: true },
  { agent_id: 'claude-code', display_name: 'Claude Code', available: true },
] };

const MODEL_OPTIONS = { agent_id: 'codex', supported: true, model: {
  options: [{ value: 'gpt-5', label: 'GPT-5', reasoning_efforts: ['high', 'medium'] }] } };

const V0 = 'steward_executor_machine_defaults_v0';
const V1 = 'steward_executor_machine_defaults_v1';

const v0Record = { schema_version: V0, executor_endpoint: 'codex', executor_model: 'gpt-5', executor_reasoning_effort: 'high' };
const v1Record = { ...v0Record, schema_version: V1, selection_policy: 'preferred', eligible_endpoints: [],
  endpoint_models: { codex: { model: 'gpt-5', reasoning_effort: 'high' } } };

/** Replays the hub: GET reads, preview/apply writes, and the post-apply readback. */
function hubFixture(record: object, readbackAfterApply?: (stored: Record<string, unknown>) => object) {
  const stored: Record<string, unknown> = { ...record };
  const posts: Record<string, unknown>[] = [];
  let applied = false;
  const saved = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    const route = String(url).split('/').at(-1)!;
    const method = init?.method ?? 'GET';
    if (route === 'capabilities') return Response.json(ADAPTERS);
    if (route === 'agent-model-options') return Response.json(MODEL_OPTIONS);
    if (route === 'machine-configuration' && method === 'GET') {
      const shown = applied ? readbackAfterApply?.(stored) ?? stored : stored;
      return Response.json({ revision: 'rev-1', machine_configuration: { namespaces: { steward_executor: shown } }, ...CATALOG });
    }
    if (route === 'preview' && method === 'POST') {
      posts.push(JSON.parse(String(init!.body)));
      return Response.json({ plan_revision: 'plan-2', current_revision: 'rev-1' });
    }
    if (route === 'apply' && method === 'POST') {
      const body = JSON.parse(String(init!.body));
      posts.push(body);
      Object.assign(stored, body.namespace_configuration);
      applied = true;
      return Response.json({ transaction_id: 'txn-1' });
    }
    throw new Error('unexpected ' + method + ' ' + route);
  };
  return { posts, stored, applyBodies: () => posts.filter(b => 'expected_plan_revision' in b), restore: () => { globalThis.fetch = saved; } };
}

test('stewardPolicyEditable mirrors the schema the writer accepts', () => {
  assert.equal(stewardPolicyEditable(v0Record), false);
  assert.equal(stewardPolicyEditable(v1Record), true);
  assert.equal(stewardPolicyEditable(undefined), false);
  assert.equal(stewardPolicyEditable({}), false);
});

test('a v0 record keeps the policy read-only while model changes still save', async () => {
  setLoopxHostId(null);
  const fx = hubFixture(v0Record);
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(ExecutorModelEditor, { hostId: null }));
      await tick(); await tick();
    });
    const root = renderer!.root;
    // Table row 2 (the reported bug): the policy control used to be offered on v0
    // and silently dropped on save. It must be closed with the reason visible.
    assert.equal(fieldTrigger(root, t('loopx.bridge.selectionPolicy')).props.disabled, true);
    assert.ok(textOf(root).includes(t('loopx.bridge.policyLegacy')));
    assert.ok(textOf(root).includes(t('loopx.bridge.modelShared')));

    await act(async () => { fieldTrigger(root, t('effort.label')).props.onClick(); });
    await act(async () => { radio(root, 'medium').props.onClick(); });
    await act(async () => { findButton(root, t('actions.save')).props.onClick(); await tick(); await tick(); });

    const apply = fx.applyBodies()[0] as { namespace_configuration: Record<string, unknown> };
    assert.equal(apply.namespace_configuration.schema_version, V0);
    assert.equal(apply.namespace_configuration.executor_reasoning_effort, 'medium');
    assert.equal('selection_policy' in apply.namespace_configuration, false);
    assert.equal('eligible_endpoints' in apply.namespace_configuration, false);
    assert.equal(root.findAllByProps({ role: 'alert' }).length, 0);
    assert.ok(textOf(root).includes(t('loopx.bridge.modelSaved', 'gpt-5 · medium')));
  } finally {
    renderer?.unmount();
    fx.restore();
  }
});

test('a v0 record cannot select a policy and the writer refuses one anyway', async () => {
  setLoopxHostId(null);
  const fx = hubFixture(v0Record);
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(ExecutorModelEditor, { hostId: null }));
      await tick(); await tick();
    });
    const root = renderer!.root;
    // Table row 1: a pinned selection on v0 must not reach the writer. The control
    // is disabled, so nothing is dirty and no save button is offered.
    assert.equal(fieldTrigger(root, t('loopx.bridge.selectionPolicy')).props.disabled, true);
    assert.equal(root.findAllByType('button').some(b => textOf(b) === t('actions.save')), false);

    const source = await readStewardModel(undefined, null);
    await saveStewardModel(undefined, source, { endpoint: 'codex', model: 'gpt-5', effort: 'high' },
      { selection_policy: 'pinned', eligible_endpoints: [] });
    const apply = fx.applyBodies()[0] as { namespace_configuration: Record<string, unknown> };
    assert.equal(apply.namespace_configuration.schema_version, V0);
    assert.equal('selection_policy' in apply.namespace_configuration, false);
    assert.equal('eligible_endpoints' in apply.namespace_configuration, false);
  } finally {
    renderer?.unmount();
    fx.restore();
  }
});

test('a v1 record saves the policy and the effort together', async () => {
  setLoopxHostId(null);
  const fx = hubFixture(v1Record);
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(ExecutorModelEditor, { hostId: null }));
      await tick(); await tick();
    });
    const root = renderer!.root;
    assert.equal(fieldTrigger(root, t('loopx.bridge.selectionPolicy')).props.disabled, false);

    await act(async () => { fieldTrigger(root, t('loopx.bridge.selectionPolicy')).props.onClick(); });
    await act(async () => { radio(root, t('loopx.bridge.policyPinned')).props.onClick(); });
    await act(async () => { fieldTrigger(root, t('effort.label')).props.onClick(); });
    await act(async () => { radio(root, 'medium').props.onClick(); });
    await act(async () => { findButton(root, t('actions.save')).props.onClick(); await tick(); await tick(); });

    const apply = fx.applyBodies()[0] as { namespace_configuration: Record<string, unknown> };
    assert.equal(apply.namespace_configuration.schema_version, V1);
    assert.equal(apply.namespace_configuration.selection_policy, 'pinned');
    assert.deepEqual(apply.namespace_configuration.eligible_endpoints, []);
    assert.equal(apply.namespace_configuration.executor_reasoning_effort, 'medium');
    assert.deepEqual(apply.namespace_configuration.endpoint_models, { codex: { model: 'gpt-5', reasoning_effort: 'medium' } });
    assert.equal(root.findAllByProps({ role: 'alert' }).length, 0);
    // The note under the editor follows the selection instead of claiming the
    // routing is unchanged.
    assert.ok(textOf(root).includes(t('loopx.bridge.modelSharedPolicy', t('loopx.bridge.policyPinned'))));
  } finally {
    renderer?.unmount();
    fx.restore();
  }
});

test('a policy reverted between apply and readback surfaces as stale with a refresh', async () => {
  setLoopxHostId(null);
  const fx = hubFixture(v1Record, stored => ({ ...stored, selection_policy: 'preferred' }));
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(ExecutorModelEditor, { hostId: null }));
      await tick(); await tick();
    });
    const root = renderer!.root;
    await act(async () => { fieldTrigger(root, t('loopx.bridge.selectionPolicy')).props.onClick(); });
    await act(async () => { radio(root, t('loopx.bridge.policyPinned')).props.onClick(); });
    await act(async () => { findButton(root, t('actions.save')).props.onClick(); await tick(); await tick(); });

    const alerts = root.findAllByProps({ role: 'alert' });
    assert.equal(alerts.length, 1);
    assert.ok(textOf(alerts[0]!).includes(t('loopx.bridge.modelStale')));
    assert.ok(textOf(root).includes(t('loopx.bridge.refresh')));
  } finally {
    renderer?.unmount();
    fx.restore();
  }
});

test('ManagerRuntimeEditor exposes current permission mode and saves through preview/apply/readback', async () => {
  setLoopxHostId(null);
  const stored: Record<string, unknown> = { steward_executor: v1Record };
  const posts: Record<string, unknown>[] = [];
  const savedFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    const route = String(url).split('/').at(-1)!;
    const method = init?.method ?? 'GET';
    if (route === 'machine-configuration' && method === 'GET') {
      return Response.json({ revision: 'rev-1', status: 'ready', machine_configuration: { namespaces: { ...stored } }, ...CATALOG });
    }
    if (route === 'preview' && method === 'POST') {
      posts.push(JSON.parse(String(init!.body)));
      return Response.json({ plan_revision: 'plan-2', current_revision: 'rev-1' });
    }
    if (route === 'apply' && method === 'POST') {
      const body = JSON.parse(String(init!.body)) as { namespace: string; namespace_configuration: Record<string, unknown> };
      posts.push(body);
      stored[body.namespace] = body.namespace_configuration;
      return Response.json({ transaction_id: 'txn-rt' });
    }
    throw new Error(`unexpected ${method} ${route}`);
  };
  let observed: string | null = null;
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(ManagerRuntimeEditor, { hostId: null, onSaved: p => { observed = p; } }));
      await tick(); await tick();
    });
    const root = renderer!.root;
    const trustedBtn = findButton(root, t('loopx.stewardRuntime.trustedOwner'));
    const restrictedBtn = findButton(root, t('loopx.stewardRuntime.restricted'));
    assert.equal(trustedBtn.props['aria-pressed'], true);
    assert.equal(restrictedBtn.props['aria-pressed'], false);
    await act(async () => { restrictedBtn.props.onClick(); });
    await act(async () => { findButton(root, t('actions.save')).props.onClick(); await tick(); await tick(); });
    assert.equal(observed, 'restricted');
    assert.deepEqual(stored.manager_runtime, { schema_version: 'manager_runtime_profile_v0', runtime_profile: 'restricted' });
    assert.equal(posts.length, 2);
    assert.ok(textOf(root).includes(t('loopx.stewardRuntime.saved', t('loopx.stewardRuntime.restricted'))));
  } finally {
    renderer?.unmount();
    globalThis.fetch = savedFetch;
  }
});

test('ManagerRuntimeEditor blocks saving trusted_owner on an unsupported executor and repairs invalid config', async () => {
  setLoopxHostId(null);
  const savedFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    const route = String(url).split('/').at(-1)!;
    const method = init?.method ?? 'GET';
    if (route === 'machine-configuration' && method === 'GET') {
      return Response.json({
        revision: 'rev-inv',
        status: 'invalid',
        invalid_namespaces: ['manager_runtime'],
        machine_configuration: null,
        ...CATALOG,
      });
    }
    if (route === 'capabilities' && method === 'GET') {
      return Response.json({
        manager: { channel_binding: { configured_endpoint: 'claude-code' } },
      });
    }
    if (route === 'preview' && method === 'POST') return Response.json({ plan_revision: 'plan-fix', current_revision: 'rev-inv' });
    if (route === 'apply' && method === 'POST') {
      return Response.json({ transaction_id: 'txn-fix' });
    }
    throw new Error(`unexpected ${method} ${route}`);
  };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(ManagerRuntimeEditor, { hostId: null }));
      await tick(); await tick();
    });
    const root = renderer!.root;
    assert.ok(textOf(root).includes(t('loopx.stewardRuntime.invalid')));
    await act(async () => { findButton(root, t('loopx.stewardRuntime.trustedOwner')).props.onClick(); });
    assert.ok(textOf(root).includes(t('loopx.stewardRuntime.unsupportedEndpoint', 'claude-code')));
    assert.equal(findButton(root, t('actions.save')).props.disabled, true);
    await act(async () => { findButton(root, t('loopx.stewardRuntime.restricted')).props.onClick(); });
    assert.equal(findButton(root, t('actions.save')).props.disabled, false);
  } finally {
    renderer?.unmount();
    globalThis.fetch = savedFetch;
  }
});

test('readManagerRuntimeProfile ignores sibling invalid namespaces and saveManagerRuntimeProfile short-circuits unchanged stored profile', async () => {
  setLoopxHostId(null);
  const savedFetch = globalThis.fetch;
  let writes = 0;
  let status = 'invalid';
  globalThis.fetch = async (url, init) => {
    const route = String(url).split('/').at(-1)!;
    const method = init?.method ?? 'GET';
    if (route === 'machine-configuration' && method === 'GET') {
      return status === 'invalid'
        ? Response.json({ revision: 'rev-sib', status: 'invalid', invalid_namespaces: ['steward_executor'], machine_configuration: null })
        : Response.json({
            revision: 'rev-ok',
            status: 'ready',
            machine_configuration: { namespaces: { manager_runtime: { schema_version: 'manager_runtime_profile_v0', runtime_profile: 'restricted' } } },
          });
    }
    if (route === 'capabilities' && method === 'GET') {
      return Response.json({
        manager: {
          runtime: { runtime_profile: 'restricted' },
          channel_binding: { configured_endpoint: 'codex' },
        },
      });
    }
    if (route === 'preview' || route === 'apply') {
      writes++;
      throw new Error(`unexpected write ${route}`);
    }
    throw new Error(`unexpected ${method} ${route}`);
  };
  try {
    const siblingInvalid = await readManagerRuntimeProfile(undefined, null);
    assert.equal(siblingInvalid.invalid, false);
    assert.equal(siblingInvalid.profile, 'restricted');
    assert.equal(siblingInvalid.configuredEndpoint, 'codex');

    status = 'ready';
    const current = await readManagerRuntimeProfile(undefined, null);
    const unchanged = await saveManagerRuntimeProfile(undefined, current, 'restricted');
    assert.equal(unchanged.profile, 'restricted');
    assert.equal(writes, 0);
  } finally {
    globalThis.fetch = savedFetch;
  }
});

test('StewardSettings refreshes sibling editor revision and endpoint after sequential saves', async () => {
  setLoopxHostId(null);
  let rev = 1;
  const stored: Record<string, unknown> = {
    steward_executor: { ...v1Record, executor_endpoint: 'codex', executor_model: 'gpt-5', executor_reasoning_effort: 'medium' },
    manager_runtime: { schema_version: 'manager_runtime_profile_v0', runtime_profile: 'trusted_owner' },
  };
  const savedFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    const route = String(url).split('/').at(-1)!;
    const method = init?.method ?? 'GET';
    if (route === 'capabilities') {
      return Response.json({
        adapters: [
          { agent_id: 'codex', display_name: 'Codex', available: true },
          { agent_id: 'dsh', display_name: 'DSH', available: true },
        ],
      });
    }
    if (route === 'agent-model-options') {
      const req = JSON.parse(String(init!.body)) as { agent_id?: string };
      return Response.json(req.agent_id === 'dsh'
        ? {
            agent_id: 'dsh',
            supported: true,
            model: { options: [{ value: 'dsh-1', label: 'DSH 1', reasoning_efforts: ['medium'] }] },
          }
        : {
            agent_id: 'codex',
            supported: true,
            model: { options: [{ value: 'gpt-5', label: 'GPT-5', reasoning_efforts: ['medium'] }] },
          });
    }
    if (route === 'machine-configuration' && method === 'GET') {
      return Response.json({ revision: `rev-${rev}`, status: 'ready', machine_configuration: { namespaces: { ...stored } }, ...CATALOG });
    }
    if (route === 'preview' && method === 'POST') {
      return Response.json({ plan_revision: `plan-${rev}`, current_revision: `rev-${rev}` });
    }
    if (route === 'apply' && method === 'POST') {
      const body = JSON.parse(String(init!.body)) as { namespace: string; namespace_configuration: Record<string, unknown>; expected_plan_revision: string };
      assert.equal(body.expected_plan_revision, `plan-${rev}`);
      rev++;
      stored[body.namespace] = body.namespace_configuration;
      return Response.json({ transaction_id: `txn-${rev}` });
    }
    throw new Error(`unexpected ${method} ${route}`);
  };
  let renderer: ReactTestRenderer | undefined;
  try {
    await act(async () => {
      renderer = create(React.createElement(StewardSettings, { hostId: null, onNavigate() {} }));
      await tick(); await tick(); await tick();
    });
    const root = renderer!.root;
    // Switch runtime from trusted_owner -> restricted first (bumps rev 1 -> 2).
    await act(async () => { findButton(root, t('loopx.stewardRuntime.restricted')).props.onClick(); });
    await act(async () => { findButton(root, t('actions.save')).props.onClick(); await tick(); await tick(); });
    assert.equal(rev, 2);
    // Now save StewardModel (must see rev-2, not stale rev-1).
    await act(async () => { fieldTrigger(root, t('loopx.bridge.executor')).props.onClick(); });
    await act(async () => { radio(root, 'DSH').props.onClick(); await tick(); await tick(); });
    await act(async () => { fieldTrigger(root, t('statusPanel.model')).props.onClick(); });
    await act(async () => { radio(root, 'DSH 1').props.onClick(); });
    await act(async () => { findButton(root, t('actions.save')).props.onClick(); await tick(); await tick(); });
    assert.equal(rev, 3);
    assert.ok(textOf(root).includes(t('loopx.bridge.modelSaved', 'dsh-1 · medium')));
    // ManagerRuntimeEditor must now see configuredEndpoint='dsh' and block trusted_owner.
    await act(async () => { findButton(root, t('loopx.stewardRuntime.trustedOwner')).props.onClick(); });
    assert.ok(textOf(root).includes(t('loopx.stewardRuntime.unsupportedEndpoint', 'dsh')));
    assert.equal(findButton(root, t('actions.save')).props.disabled, true);
  } finally {
    renderer?.unmount();
    globalThis.fetch = savedFetch;
  }
});
