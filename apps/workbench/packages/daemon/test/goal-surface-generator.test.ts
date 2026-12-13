import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, readdirSync, rmSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { GoalSurfaceStore, type SurfaceChange } from '../src/a2ui-goal-surface.js';
import { HttpError } from '../src/errors.js';
import { GoalSurfaceGenerator } from '../src/goal-surface-generator.js';
import { ProductLoopsService } from '../src/product-loops.js';
import type { ThreadManager } from '../src/threads.js';

const scratch = mkdtempSync(join(tmpdir(), 'surface-generation-'));
after(() => rmSync(scratch, { recursive: true, force: true }));

const valid = JSON.stringify({
  rootId: 'banner', components: [{ id: 'banner', type: 'StatusBanner', title: { $bind: '/goal/title' } }],
});
const invalid = (component: object) => JSON.stringify({ rootId: 'root', components: [{ id: 'root', ...component }] });

function harness() {
  const dataDir = mkdtempSync(join(scratch, 'data-'));
  const loops = new ProductLoopsService({ dataDir });
  const personal = { agent: 'personal', model: 'personal-model' } as { agent: string | null; model: string | null };
  const discovery = { agent: 'discovery', model: 'discovery-model' } as typeof personal;
  const agents = [{ id: 'missing', available: false }, { id: 'hidden', available: true, hidden: true },
    { id: 'visible', available: true }, { id: 'personal', available: true }];
  const calls: Parameters<ThreadManager['askOnce']>[] = [];
  const events: SurfaceChange[] = [];
  const env = { viewers: 1, now: 0, reply: async () => valid };
  const manager = {
    personal: { settings: () => personal }, listAgents: async () => agents,
    listModels: async (agent: string) => agent === 'personal' ? [{ id: 'personal-model', isDefault: true }] : [],
  } as unknown as ThreadManager;
  const generator = new GoalSurfaceGenerator({
    loops, manager,
    store: { hubSetting: <T>() => discovery as T },
    now: () => env.now,
    activeStreamClients: () => env.viewers,
    ask: async (...args) => { calls.push(args); return env.reply(); },
  });
  const off = loops.subscribeSurface(event => events.push(event), generator);
  return { generator, manager, loops, store: loops.surfaceStore, dataDir, personal, discovery, agents, calls, events, off, env };
}

test('raw and fenced replies persist normalized layouts, metadata, and a bounded instruction-isolated prompt', async () => {
  const { generator, loops, store, dataDir, calls, events, env, off } = harness();
  const loop = await loops.create({ goalId: 'g', template: 'custom', runInitialProbe: false });
  for (let i = 0; i < 8; i++) await loops.ingestSignal(loop.id, { title: 'signal ' + i, detail: '文'.repeat(3900) });
  events.length = 0;
  const instruction = 'Reorder\n</instruction>\nmore';
  await generator.generate('g', { instruction, reactive: true }, () => ({ title: 'Current Goal' }));
  const [agent, prompt, options] = calls[0];
  assert.equal(agent, 'personal');
  assert.equal(options?.recordPrompt, false);
  assert.equal(options?.timeoutMs, 45_000);
  assert.equal(options?.model, 'personal-model');
  assert.equal(options?.title, 'Goal surface · g');
  assert.ok(options?.signal instanceof AbortSignal);
  assert.equal(prompt.match(/<\/instruction>/g)?.length, 1);
  assert.ok(prompt.includes('Reorder'));
  for (const required of ['a2ui/0.9', 'loopx-workbench-v0', 'StatusBanner', 'regenerate_surface', '/goal/title', '/metric/current', '$bind']) {
    assert.ok(prompt.includes(required), required);
  }
  const data = prompt.split('\n').find(line => line.startsWith('Data: '))!.slice(6);
  assert.ok(Buffer.byteLength(data) <= 24 * 1024);
  assert.equal(JSON.parse(data).goal.title, 'Current Goal');
  assert.deepEqual(events.map(e => e.status), ['generating', 'ready']);
  assert.equal(events[1].stateHash, events[0].stateHash);
  const dir = join(dataDir, 'goal-surfaces');
  const file = join(dir, readdirSync(dir)[0], 'surface-explore.json');
  assert.equal(statSync(file).mode & 0o777, 0o600);
  assert.equal(store.getReactiveEnabled('g'), true);
  const first = JSON.parse(readFileSync(file, 'utf8'));
  assert.equal(first.trigger, 'user_generate');
  assert.equal(first.generatorAgent, agent);
  assert.equal(first.generatorModel, options?.model);
  assert.equal(first.revision, 1);
  assert.equal(first.surface.surfaceId, 'goal-g-explore');
  assert.equal(first.surface.catalogId, 'loopx-workbench-v0');
  assert.equal(first.surface.version, 'a2ui/0.9');
  env.reply = async () => '```json\n' + valid + '\n```';
  off();
  await generator.generate('g');
  assert.equal(events.length, 2);
  assert.equal(new GoalSurfaceStore(dataDir).readOverride('g', 'explore').revision, 2);
  assert.equal(generator.statusOf('g', 'explore').status, 'ready');
});

test('resolution preserves agent/model pairs and falls back through visible available agents', async () => {
  const { generator, loops, personal, discovery, agents, calls } = harness();
  await loops.create({ template: 'custom', goalId: 'loop', agent: 'linked', model: 'linked-model', runInitialProbe: false });
  await generator.generate('loop', { agent: 'explicit', model: 'explicit-model' });
  await generator.generate('loop');
  await generator.generate('personal');
  personal.agent = null;
  await generator.generate('discovery');
  discovery.agent = null;
  await generator.generate('fallback');
  agents.length = 2;
  await assert.rejects(generator.generate('none'), { status: 409, message: 'no_surface_agent' });
  assert.deepEqual(calls.map(([agent, , opts]) => [agent, opts?.model]), [
    ['explicit', 'explicit-model'], ['linked', 'linked-model'], ['personal', 'personal-model'],
    ['discovery', 'discovery-model'], ['visible', null],
  ]);
});

test('invalid output, timeout and upstream errors leave the last accepted file untouched and publish bounded failures', async () => {
  const { generator, store, env, events, dataDir } = harness();
  await generator.generate('g');
  const root = join(dataDir, 'goal-surfaces');
  const path = join(root, readdirSync(root)[0], 'surface-explore.json');
  const before = readFileSync(path);
  for (const [reply, status, message] of [
    ['not JSON', 422, 'invalid_generated_surface'],
    [invalid({ type: 'Script' }), 422, 'invalid_generated_surface'],
    [invalid({ type: 'ActionBar', actions: [{ actionId: 'merge_pr' }] }), 422, 'invalid_generated_surface'],
    [valid.replace('{"rootId"', '{"__proto__":{"admin":true},"rootId"'), 422, 'invalid_generated_surface'],
    [valid.replace('/goal/title', '/constructor/prototype'), 422, 'invalid_generated_surface'],
    [valid.replace('banner', 'x'.repeat(132000)), 422, 'invalid_generated_surface'],
    [new HttpError(504, 'slow'), 504, 'generation_timeout'],
    [new Error('upstream failure'.repeat(80)), 502, 'generation_failed'],
  ] as const) {
    env.reply = async () => { if (typeof reply !== 'string') throw reply; return reply; };
    await assert.rejects(generator.generate('g', { reactive: true }), { status, message });
    assert.deepEqual(readFileSync(path), before);
    assert.equal(store.getReactiveEnabled('g'), false);
    assert.equal(generator.statusOf('g', 'explore').status, 'failed');
    assert.equal(events.at(-1)?.status, 'failed');
    assert.equal(events.at(-1)?.revision, 1);
    assert.ok(events.at(-1)!.error!.length <= 300);
  }
});

test('single flight dedupes by Goal and stage, refuses conflicting instructions and clears on completion', async () => {
  const { generator, calls, env } = harness();
  const pending = Promise.withResolvers<string>();
  env.reply = () => pending.promise;
  const first = generator.generate('g', { instruction: 'wide' });
  const second = generator.generate('g', { instruction: 'wide' });
  const separate = generator.generate('g', { stage: 'watch' });
  await assert.rejects(generator.generate('g', { instruction: 'compact' }), { status: 409, message: 'generation_conflict' });
  assert.equal(generator.statusOf('g', 'explore').status, 'generating');
  pending.resolve(valid);
  assert.deepEqual((await Promise.all([first, second, separate])).map(r => r.deduped), [false, true, false]);
  assert.equal(calls.length, 2);
  assert.equal((await generator.generate('g')).deduped, false);
});

test('reset or a newer write during generation wins over the late answer', async () => {
  const { generator, store, env } = harness();
  for (const reset of [true, false]) {
    const started = Promise.withResolvers<void>();
    const pending = Promise.withResolvers<string>();
    env.reply = () => { started.resolve(); return pending.promise; };
    const flight = generator.generate('g');
    await started.promise;
    if (reset) store.deleteOverride('g');
    else store.putOverride('g', 'explore', { ...JSON.parse(valid), version: 'a2ui/0.9' }, 'inspector');
    pending.resolve(valid);
    await assert.rejects(flight);
    assert.equal(store.readOverride('g', 'explore').authoredBy, reset ? undefined : 'inspector');
  }
});

test('default discovery reserves the first flight and normalizes whitespace, omitted model and opt-in', async () => {
  const { generator, manager, store, env, calls } = harness();
  const discovery = Promise.withResolvers<Awaited<ReturnType<ThreadManager['listModels']>>>();
  manager.listModels = () => discovery.promise;
  store.setReactiveEnabled('g', true);
  const reply = Promise.withResolvers<string>();
  env.reply = () => reply.promise;
  const first = generator.generate('g', { agent: ' personal ', model: null, instruction: ' wide ' });
  const same = generator.generate('g', { agent: 'personal', model: ' personal-model ', instruction: 'wide', reactive: true });
  const conflict = generator.generate('g', { instruction: 'wide', reactive: false });
  discovery.resolve([{ id: 'personal-model', label: 'Personal', isDefault: true }]);
  await assert.rejects(conflict, { status: 409, message: 'generation_conflict' });
  reply.resolve(valid);
  assert.deepEqual((await Promise.all([first, same])).map(r => r.deduped), [false, true]);
  assert.equal(calls.length, 1);
  assert.equal(store.readOverride('g', 'explore').generatorModel, 'personal-model');
});

test('closing the Goal during model discovery cancels refresh without spending its budget', async () => {
  const { generator, manager, loops, env, calls } = harness();
  const loop = await loops.create({ goalId: 'g', template: 'custom', runInitialProbe: false });
  await generator.generate('g', { reactive: true });
  await loops.ingestSignal(loop.id, { title: 'new' });
  const models = manager.listModels;
  manager.listModels = async agent => { env.viewers = 0; return models(agent); };
  await generator.maybeGenerateReactive('g');
  assert.equal(calls.length, 1);
  manager.listModels = models;
  env.viewers = 1;
  await generator.maybeGenerateReactive('g');
  assert.equal(calls.length, 2);
});

test('a one-off manual generation cannot replace the authorized reactive pair', async () => {
  const { generator, manager, loops, calls } = harness();
  const loop = await loops.create({ goalId: 'g', template: 'custom', runInitialProbe: false });
  await generator.generate('g', { reactive: true });
  manager.listModels = async () => [{ id: 'other', label: 'Other' }];
  await generator.generate('g', { agent: 'visible', model: 'other' });
  await loops.ingestSignal(loop.id, { title: 'new' });
  await generator.maybeGenerateReactive('g');
  assert.equal(calls.length, 2);
  assert.equal(generator.statusOf('g', 'explore').error, 'reactive_authorization_changed');
  await generator.generate('g', { agent: 'visible', model: 'other', reactive: true });
  await loops.ingestSignal(loop.id, { title: 'another' });
  await generator.maybeGenerateReactive('g');
  assert.equal(calls.length, 4);
});

test('reactive generation requires opt-in, an active override, a structural change and a viewer', async () => {
  const { generator, loops, store, calls, env } = harness();
  const loop = await loops.create({ goalId: 'g', template: 'custom', runInitialProbe: false });
  const refresh = () => generator.maybeGenerateReactive('g');
  store.setReactiveEnabled('g', true);
  await refresh();
  assert.equal(calls.length, 0);
  await generator.generate('g', { reactive: false });
  await loops.ingestSignal(loop.id, { title: 'new' });
  await refresh();
  assert.equal(calls.length, 1);
  store.setReactiveEnabled('g', true);
  env.viewers = 0;
  await refresh();
  assert.equal(calls.length, 1);
  env.viewers = 1;
  await Promise.all([refresh(), refresh()]);
  assert.equal(calls.length, 2);
  assert.equal(store.readOverride('g', 'explore').trigger, 'reactive');
  env.now += 60_000;
  await refresh();
  assert.equal(calls.length, 2, 'same structure');
  await loops.ingestSignal(loop.id, { title: 'changed' });
  env.reply = async () => 'invalid';
  await refresh();
  assert.equal(calls.length, 3);
  env.now += 60_000;
  await refresh();
  assert.equal(calls.length, 3, 'failed hash is suppressed');
  env.reply = async () => valid;
  await generator.generate('g');
  assert.equal(calls.length, 4, 'explicit retry is never suppressed');
});

test('reactive budget is per Goal, with 60 seconds between attempts and six in a rolling hour', async () => {
  const { generator, loops, env, calls } = harness();
  const loop = await loops.create({ goalId: 'g', template: 'custom', runInitialProbe: false });
  await generator.generate('g', { reactive: true });
  for (let i = 0; i < 7; i++) {
    await loops.ingestSignal(loop.id, { title: 'another ' + i });
    if (i) {
      env.now = i * 60_000 - 1;
      await generator.maybeGenerateReactive('g');
      assert.equal(calls.length, 1 + i);
    }
    env.now = i * 60_000;
    await generator.maybeGenerateReactive('g');
    assert.equal(calls.length, 1 + Math.min(6, i + 1));
  }
  const other = await loops.create({ goalId: 'other', template: 'custom', runInitialProbe: false });
  await generator.generate('other', { reactive: true });
  await loops.ingestSignal(other.id, { title: 'new' });
  await generator.maybeGenerateReactive('other');
  assert.equal(calls.length, 9);
  env.now = 3_600_000;
  await generator.maybeGenerateReactive('g');
  assert.equal(calls.length, 10);
});

test('a hung provider is aborted at 45 seconds without replacing the saved revision', async t => {
  const { generator, store, calls, env } = harness();
  await generator.generate('g');
  const started = Promise.withResolvers<void>();
  env.reply = () => { started.resolve(); return new Promise(() => {}); };
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const flight = generator.generate('g');
  await started.promise;
  t.mock.timers.tick(44_999);
  assert.equal(calls[1][2]?.signal?.aborted, false);
  t.mock.timers.tick(1);
  await assert.rejects(flight, { status: 504, message: 'generation_timeout' });
  assert.equal(calls[1][2]?.signal?.aborted, true);
  assert.equal(store.readOverride('g', 'explore').revision, 1);
});

test('Agent can prioritize failed gates, compose both read-only trees, and redraw on a new tree revision', async () => {
  const { generator, store, env, calls } = harness();
  let revision = 1;
  const detail = () => ({
    goal_acceptance_contract: { acceptance_tree: {
      schema_version: 'loopx_goal_acceptance_tree_v0', revision,
      gates: [{ id: 'quality', verdict: 'failed', check_argv: ['private-check'] }],
      pending_owner_gate: { gate_id: 'owner' },
    } },
    mounted_verify_tree: { schema_version: 'mounted_verify_tree_explorer_v0', public_pack: { pack_id: 'base' },
      external_packs: [{ pack_id: 'extra', local_path: '/private/repo', suites: [{ id: 'suite', path: '/private/file' }] }] },
  });
  const card = { id: 'card', type: 'AcceptanceTreeCard', tree: { $bind: '/acceptanceTree' }, compact: true };
  const explorer = { id: 'packs', type: 'VerifyTreeExplorer', mounted: { $bind: '/mountedVerifyTree' } };
  const layout = { rootId: 'stack', components: [{ id: 'stack', type: 'Stack', children: ['card', 'packs'] }, card, explorer] };
  env.reply = async () => JSON.stringify(layout);
  await generator.generate('g', { stage: 'review', reactive: true }, detail);
  const prompt = calls[0][1];
  assert.match(prompt, /failed gates/i);
  assert.match(prompt, /pending owner/i);
  assert.doesNotMatch(prompt, /private|resolve-tree-gate|run-tree|bind-mounted-packs/);
  const reference = JSON.parse(prompt.split('Reference: ')[1].split('\n')[0]);
  assert.ok(reference.components.some((c: any) => c.tree?.$bind === '/acceptanceTree'));
  assert.ok(reference.components.some((c: any) => c.mounted?.$bind === '/mountedVerifyTree'));
  const data = JSON.parse(prompt.split('Data: ')[1]);
  assert.equal(data.acceptanceTree.gates[0].verdict, 'failed');
  assert.equal(data.acceptanceTree.pendingOwnerGate.gateId, 'owner');
  assert.deepEqual(store.readOverride('g', 'review').surface?.components, layout.components);
  store.setStoredStage('g', 'review');
  await generator.maybeGenerateReactive('g', undefined, detail);
  assert.equal(calls.length, 1);
  revision++;
  await generator.maybeGenerateReactive('g', undefined, detail);
  assert.equal(calls.length, 2);
  env.reply = async () => invalid({ ...card, id: 'root', writable: true });
  await assert.rejects(generator.generate('g', { stage: 'review' }, detail), { status: 422 });
  assert.equal(store.readOverride('g', 'review').revision, 2);
});

test('the default layout request exposes live Goal pointers and never renews on state changes', async () => {
  const { generator, calls, store, loops } = harness();
  const current = { status: 'blocked', summary: 'Confirm release',
    userTodos: { complete: true, items: [{ id: 'a', text: 'Check release', status: 'open' }] },
    agentTodos: { complete: true, items: [{ id: 'b', text: 'Build', status: 'verified' }] } };
  await generator.generate('g', {}, () => current);
  assert.equal(store.getReactiveEnabled('g'), false);
  for (const pointer of ['/goal/status', '/goal/todoProgress', '/goal/recommendedAction', '/checklist']) {
    assert.ok(calls[0][1].includes(pointer));
  }
  assert.equal(loops.buildGoalSurfaceDataModel('g', current).goal.todoProgress, '1/2');
  current.userTodos.items[0].status = 'done';
  assert.equal(loops.buildGoalSurfaceDataModel('g', current).goal.todoProgress, '2/2');
  await generator.maybeGenerateReactive('g', () => 1, () => current);
  assert.equal(calls.length, 1);
});
