import { after, test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, readFileSync, readdirSync, realpathSync, rmSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { DatabaseSync } from 'node:sqlite';
import { fileURLToPath } from 'node:url';
import { A2UI_COMPONENT_TYPES, ALLOWED_SURFACE_ACTION_IDS, GoalSurfaceStore, validateA2UISurface, type SurfaceChange } from '../src/a2ui-goal-surface.js';
import { AgyAdapter } from '../src/adapters/agy.js';
import { LoopxBindings } from '../src/adapters/loopx/binding.js';
import { AttachmentStore } from '../src/attachments.js';
import { HttpError } from '../src/errors.js';
import { GoalSurfaceGenerator } from '../src/goal-surface-generator.js';
import { readReactiveGovernance, REACTIVE_HOURLY_LIMIT, REACTIVE_MIN_INTERVAL_MS } from '../src/goal-surface-store.js';
import { ProductLoopsService } from '../src/product-loops.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';

const scratch = realpathSync(mkdtempSync(join(tmpdir(), 'surface-generation-')));
after(() => rmSync(scratch, { recursive: true, force: true }));

const valid = JSON.stringify({
  rootId: 'banner', components: [{ id: 'banner', type: 'StatusBanner', title: { $bind: '/goal/title' } }],
});
const invalid = (component: object) => JSON.stringify({ rootId: 'root', components: [{ id: 'root', ...component }] });

function harness(timeoutMs?: number) {
  const dataDir = mkdtempSync(join(scratch, 'data-'));
  const loops = new ProductLoopsService({ dataDir });
  const bindings = new LoopxBindings(join(dataDir, 'loopx-threads.json'));
  const threads = new Map<string, { agent: string; model: string | null }>();
  const personal = { agent: 'personal', model: 'personal-model' } as { agent: string | null; model: string | null };
  const discovery = { agent: 'discovery', model: 'discovery-model' } as typeof personal;
  const agents = [{ id: 'missing', available: false }, { id: 'hidden', available: true, hidden: true },
    { id: 'visible', available: true }, { id: 'personal', available: true }, { id: 'discovery', available: true }];
  const calls: Parameters<ThreadManager['askOnce']>[] = [];
  const events: SurfaceChange[] = [];
  const env = { viewers: 1, now: 0, reply: async () => valid };
  const manager = {
    personal: { settings: () => personal }, listAgents: async () => agents,
    listModels: async (agent: string) => agent === 'personal' ? [{ id: 'personal-model', isDefault: true }] : [],
  } as unknown as ThreadManager;
  const generator = new GoalSurfaceGenerator({
    loops, manager, bindings, timeoutMs,
    store: { hubSetting: <T>() => discovery as T, getThread: id => threads.get(id) ?? null },
    now: () => env.now,
    activeStreamClients: () => env.viewers,
    ask: async (...args) => { calls.push(args); return env.reply(); },
  });
  const off = loops.subscribeSurface(event => events.push(event), generator);
  return { generator, manager, loops, bindings, threads, store: loops.surfaceStore, dataDir, personal, discovery, agents, calls, events, off, env };
}

test('governance reports the local reactive budget before authorization and after an attempt reservation', async () => {
  const { generator, loops, dataDir } = harness();
  const file = join(dataDir, 'goal-surfaces', 'reactive.db');
  assert.equal(existsSync(file), false);
  assert.deepEqual(readReactiveGovernance(dataDir, 'g', 0), { hourlyUsed: 0, authorizedPair: null });
  assert.equal(existsSync(file), false, 'read-only governance does not create reactive.db');
  const before = generator.statusOf('g', 'explore').governance!;
  assert.deepEqual(before, { owner: 'workbench_local_budget', hourlyUsed: 0, hourlyLimit: REACTIVE_HOURLY_LIMIT,
    minIntervalMs: REACTIVE_MIN_INTERVAL_MS, reactiveAuthorized: false, authorizedPair: null });

  const loop = await loops.create({ goalId: 'g', template: 'custom', runInitialProbe: false });
  await generator.generate('g', { reactive: true });
  const authorized = generator.statusOf('g', 'explore').governance!;
  assert.deepEqual(authorized, { ...before, reactiveAuthorized: true, authorizedPair: { agent: 'personal', model: 'personal-model' } });
  assert.equal(authorized.hourlyUsed, 0, 'manual authorization does not reserve a reactive attempt');

  await loops.ingestSignal(loop.id, { title: 'Synthetic change' });
  await generator.maybeGenerateReactive('g');
  const reserved = generator.statusOf('g', 'explore').governance!;
  assert.equal(reserved.hourlyUsed, 1);
  assert.equal(reserved.hourlyLimit, 6);
  assert.equal(reserved.minIntervalMs, 60_000);
  assert.equal(reserved.reactiveAuthorized, true);
  assert.deepEqual(reserved.authorizedPair, { agent: 'personal', model: 'personal-model' });
});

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
  assert.equal(options?.effort, 'low');
  assert.equal(options?.timeoutMs, 120_000);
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

test('askOnce sends low effort to the scratch session only when the selected model supports it', async t => {
  const dir = mkdtempSync(join(scratch, 'ask-'));
  const adapter = new AgyAdapter([process.execPath, fileURLToPath(new URL('./fixtures/fake-agy.mjs', import.meta.url))]);
  const store = new Store(dir);
  const manager = new ThreadManager(store, new Map([['agy', adapter]]),
    new Workdirs([dir], null, join(dir, 'scratch')), new AttachmentStore(dir));
  t.after(async () => { await manager.shutdown(); store.close(); });
  assert.match(await manager.askOnce('agy', 'layout', { model: 'fast', effort: 'low' }), /model:fast;effort:low;/);
  assert.match(await manager.askOnce('agy', 'layout', { model: 'big-thinking', effort: 'low' }), /model:big-thinking;mode:/);
  assert.match(await manager.askOnce('agy', 'layout', { model: 'fast' }), /model:fast;mode:/);
});

test('the compact prompt names the whole catalog and models a valid briefing with live bindings', async () => {
  const { generator, calls } = harness();
  await generator.generate('g');
  const prompt = calls[0][1];
  assert.match(prompt, /Return ONLY the compact JSON object immediately without lengthy deliberation; do NOT call tools\./);
  assert.match(prompt, /Goal language.*失败任务.*待验收.*已完成/);
  const example = prompt.split('Reference: ')[1].split('\nData: ')[0];
  assert.ok(example.length < 1200 && example.split('\n').length <= 15);
  const surface = JSON.parse(example);
  assert.equal(validateA2UISurface(surface).ok, true);
  assert.equal(surface.surfaceId, 'goal-g-explore');
  const byType = Object.fromEntries(surface.components.map((c: { type: string }) => [c.type, c]));
  for (const literal of [...A2UI_COMPONENT_TYPES, ...ALLOWED_SURFACE_ACTION_IDS, 'neutral|info|success|warning|danger',
    'done|active|blocked|pending', 'positive|warning|neutral', 'conclusion|decision|risk', 'primary|positive|secondary']) {
    assert.ok(prompt.includes(literal), literal);
  }
  assert.equal(typeof byType.StatusBanner.title, 'string');
  assert.equal(byType.Grid.columns, 3);
  assert.equal(byType.MilestoneTrack.items[0].status, 'done');
  assert.equal(byType.ComparisonMatrix.rows[0].cells.length, 2);
  assert.ok(byType.InsightDeck.items[0].actionPrompt);
  assert.ok(byType.Grid.children.includes(byType.MetricCard.id));
  assert.deepEqual(surface.components.filter((c: any) => c.type === 'MetricCard').map((c: any) => c.value.$bind),
    ['/executionTasks/failed', '/executionTasks/awaitingReview', '/executionTasks/completed']);
  assert.ok(byType.Stack.children.includes(byType.Section.id));
  assert.deepEqual(byType.Section.children, [byType.DeliveryChecks.id]);
  assert.equal(byType.DeliveryChecks.checks.$bind, '/deliveryChecks');
  assert.equal(byType.VerifyTreeExplorer.mounted.$bind, '/mountedVerifyTree');
});

test('resolution preserves agent/model pairs and falls back through visible available agents', async () => {
  const { generator, loops, personal, discovery, agents, calls } = harness();
  agents.push({ id: 'explicit', available: true }, { id: 'linked', available: true });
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

test('a uniquely bound conversation supplies its instance and model without a loop, subject to visibility', async () => {
  const { generator, loops, bindings, threads, agents, calls, personal } = harness();
  assert.equal(loops.latestLoopForGoal('g'), null);
  for (const id of ['old', 'latest']) {
    bindings.set(id, { goalId: 'g', goalAgentId: 'codex', managedAgentId: null, goalInstanceId: null,
      workspace: '.', permission: 'read_only' });
  }
  agents.push({ id: 'codex-team', available: true });
  threads.set('latest', { agent: 'codex-team', model: 'thread-model' });
  await generator.generate('g');
  assert.equal(calls.shift()![0], 'personal');
  bindings.delete('old');
  for (const agent of ['codex-team', 'hidden', 'missing', 'unregistered']) {
    threads.set('latest', { agent, model: 'thread-model' });
    await generator.generate('g');
  }
  personal.agent = 'hidden';
  threads.clear();
  await generator.generate('g');
  assert.deepEqual(calls.map(([agent, , opts]) => [agent, opts?.model]), [
    ['codex-team', 'thread-model'], ...Array(3).fill(['personal', 'personal-model']), ['discovery', 'discovery-model'],
  ]);
});

test('manual startup failure retries Codex once and persists only the successful pair', async () => {
  const { generator, manager, agents, calls, store, personal, discovery, env } = harness();
  agents.push({ id: 'claude', available: true }, { id: 'codex', available: true });
  personal.agent = discovery.agent = 'claude';
  manager.listModels = async id => [{ id: id + '-default', label: id, isDefault: true }];
  env.reply = async () => {
    if (calls.length === 1) throw new HttpError(502, 'claude-acp exited (code=1, signal=null)');
    return valid;
  };
  await generator.generate('g', { reactive: false });
  assert.deepEqual(calls.map(([agent, , opts]) => [agent, opts?.model]), [['claude', 'personal-model'], ['codex', 'codex-default']]);
  const saved = store.readOverride('g', 'explore');
  assert.deepEqual([saved.revision, saved.authoredBy, saved.generatorAgent, saved.generatorModel], [1, 'codex', 'codex', 'codex-default']);
  const status = generator.statusOf('g', 'explore');
  assert.deepEqual([status.status, status.agent, status.model], ['ready', 'codex', 'codex-default']);
});

test('automatic selection prefers Codex and stops after three distinct startup failures', async () => {
  const { generator, agents, personal, discovery, calls, env } = harness();
  personal.agent = discovery.agent = null;
  agents.push({ id: 'codex', available: true }, { id: 'claude-magpie', available: true });
  env.reply = async () => { throw new Error('spawn adapter ENOENT'); };
  await assert.rejects(generator.generate('g'), { message: 'generation_failed' });
  assert.deepEqual(calls.map(([id]) => id), ['codex', 'claude-magpie', 'visible']);
});

test('only adapter availability failures may change agents, never cancellation, quota or timeout', async () => {
  for (const [cause, retry] of [
    [new HttpError(409, 'sign in', { code: 'agent_login_required' }), true],
    [new Error('unknown model for personal: old'), true],
    [new Error('spawn failed'), true],
    [new Error('upstream error'), false],
    [new HttpError(429, 'agent unavailable: quota exhausted'), false],
    [new HttpError(504, 'adapter exited too late'), false],
    [new DOMException('adapter exited', 'AbortError'), false],
  ] as const) {
    const { generator, calls, env } = harness();
    env.reply = async () => { if (calls.length === 1) throw cause; return valid; };
    if (retry) await generator.generate('g');
    else await assert.rejects(generator.generate('g'));
    assert.deepEqual(calls.map(([id]) => id), retry ? ['personal', 'discovery'] : ['personal']);
  }
});

test('an explicit choice cannot join an automatic retry or switch after adapter exit', async () => {
  const { generator, env, calls } = harness();
  const first = generator.generate('g');
  await assert.rejects(generator.generate('g', { agent: 'personal' }), { message: 'generation_conflict' });
  await first;
  env.reply = async () => { throw new Error('adapter exited code=1'); };
  for (const request of [{ agent: 'personal' }, { reactive: true }]) {
    await assert.rejects(generator.generate('g', request), { message: 'generation_failed' });
  }
  assert.deepEqual(calls.map(([id]) => id), ['personal', 'personal', 'personal']);
});

test('a reactive adapter exit never switches the authorized pair or overwrites the last surface', async () => {
  const { generator, loops, env, calls, personal, store } = harness();
  const loop = await loops.create({ goalId: 'g', template: 'custom', runInitialProbe: false });
  await generator.generate('g', { reactive: true });
  personal.agent = 'visible';
  env.reply = async () => { throw new Error('adapter exited code=1'); };
  await loops.ingestSignal(loop.id, { title: 'changed' });
  await generator.maybeGenerateReactive('g');
  assert.deepEqual(calls.map(([agent, , opts]) => [agent, opts?.model]), Array(2).fill(['personal', 'personal-model']));
  assert.equal(store.readOverride('g', 'explore').revision, 1);
  assert.equal(generator.statusOf('g', 'explore').error, 'generation_failed');
});

test('manual generation corrects prose or invalid schema once on the same agent and deadline', async () => {
  for (const bad of ['Here is your layout.', invalid({ type: 'StatusBanner' })]) {
    const { generator, env, calls, events, store } = harness(1000);
    env.reply = async () => {
      if (calls.length === 1) { env.now += 700; return bad; }
      return valid;
    };
    await generator.generate('g', { instruction: 'compact', reactive: true });
    assert.deepEqual(calls.map(([id, , opts]) => [id, opts?.model, opts?.timeoutMs]), [
      ['personal', 'personal-model', 1000], ['personal', 'personal-model', 300],
    ]);
    assert.equal(calls[0][2]?.signal, calls[1][2]?.signal);
    assert.ok(calls[1][1].startsWith(calls[0][1]));
    assert.ok(calls[1][1].endsWith('Output ONLY the raw JSON object starting with { and ending with }'));
    assert.deepEqual(events.map(event => event.status), ['generating', 'ready']);
    assert.equal(store.readOverride('g', 'explore').revision, 1);
  }
});

test('an expired manual deadline leaves no budget for a correction', async () => {
  const { generator, env, calls } = harness(1000);
  env.reply = async () => { env.now += 1000; return 'prose'; };
  await assert.rejects(generator.generate('g'), { message: 'invalid_generated_surface' });
  assert.equal(calls.length, 1);
});

test('one wrapped object is accepted, repeated unsafe, ambiguous or malformed answers never reach storage', async t => {
  const { generator, env, store, calls } = harness();
  const fenced = '```json\n' + valid + '\n```';
  const status = '\n[进度] 待验收：布局已生成';
  const wrapped = ['Layout follows.\n' + valid + '\nReady.', fenced, valid + status, fenced + status,
    valid + '\r\n<status state="ready" />\r\n',
    invalid({ type: 'StatusBanner', title: 'Quoted "}" and { braces' }) + status];
  for (const wrapper of wrapped) {
    env.reply = async () => wrapper;
    await generator.generate('g');
  }
  const write = t.mock.method(store, 'putOverride');
  const rejected = ['[' + valid + ']', valid + valid, valid.slice(0, -1), invalid({ type: 'Script' }),
    valid.replace('/goal/title', '/__proto__'), valid.replace('{', '{"version":"bad",'),
    valid + '\n[]', valid + '\n[true]', valid + '\n' + valid, '{"nested":' + valid, valid + '\n{"partial":'];
  for (const text of rejected) {
    for (const suffix of ['', status]) {
      env.reply = async () => 'Layout:\n' + text + suffix;
      await assert.rejects(generator.generate('g'), { message: 'invalid_generated_surface' });
    }
  }
  assert.equal(store.readOverride('g', 'explore').revision, wrapped.length);
  assert.equal(write.mock.callCount(), 0);
  assert.equal(calls.length, wrapped.length + 2 * rejected.length * 2);
});

test('a completion marker permits one verbatim replay, never competing or invalid layouts', async () => {
  const { generator, env, store } = harness();
  const repeat = (first: string, second = first) => first + '\n\n' + second + '\n<!-- GOAL_COMPLETE -->';
  env.reply = async () => repeat(valid);
  await generator.generate('g');
  assert.equal(store.readOverride('g', 'explore').surface?.rootId, 'banner');
  for (const reply of [valid + '\n\n' + valid, repeat(valid, valid.replace('/goal/title', '/goal/status')),
    repeat(invalid({ type: 'Script' })), repeat(valid.slice(0, -1))]) {
    env.reply = async () => reply;
    await assert.rejects(generator.generate('g'), { status: 422 });
  }
  assert.equal(store.readOverride('g', 'explore').revision, 1);
});

test('adapter failures keep the cause in the daemon and send only a bounded diagnostic to HTTP, GET and SSE', async t => {
  const { generator, env, events } = harness();
  const log = t.mock.method(console, 'warn', () => {});
  env.reply = async () => { throw new Error('claude-acp exited code=1 /private/test/script.js C:\\Users\\test\\file token=dummy-notpublic'); };
  const error = await generator.generate('g', { agent: 'personal' }).catch(cause => cause);
  assert.equal(error.details.code, 'generation_failed');
  const detail = error.details.detail;
  assert.match(detail, /personal.*exit/i);
  assert.ok(detail.length <= 160);
  assert.doesNotMatch(detail, /private|test|Users|notpublic/);
  assert.equal(generator.statusOf('g', 'explore').detail, detail);
  assert.equal(events.at(-1)?.detail, detail);
  const logged = JSON.stringify(log.mock.calls[0].arguments);
  assert.match(logged, /personal-model/);
  assert.match(logged, /claude-acp exited code=1/);
  assert.doesNotMatch(logged, /notpublic/);
  for (const path of ['/private/test', 'C:\\Users\\test']) {
    env.reply = async () => { throw new Error('service failed token=dummy-notpublic at ' + path + '\nprivate context'); };
    await assert.rejects(generator.generate('g'), { message: 'generation_failed' });
    const failure = generator.statusOf('g', 'explore');
    assert.equal(failure.code, 'generation_failed');
    assert.match(failure.detail!, /service failed/);
    assert.doesNotMatch(failure.detail!, /private|test|Users|notpublic/);
  }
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

test('default discovery reserves the first flight and normalizes whitespace, omitted model and explicit opt-in', async () => {
  const { generator, manager, store, env, calls } = harness();
  const discovery = Promise.withResolvers<Awaited<ReturnType<ThreadManager['listModels']>>>();
  manager.listModels = () => discovery.promise;
  store.setReactiveEnabled('g', true);
  const reply = Promise.withResolvers<string>();
  env.reply = () => reply.promise;
  const first = generator.generate('g', { agent: ' personal ', model: null, instruction: ' wide ', reactive: true });
  const same = generator.generate('g', { agent: 'personal', model: ' personal-model ', instruction: 'wide', reactive: true });
  const omittedConflict = generator.generate('g', { agent: 'personal', model: 'personal-model', instruction: 'wide' });
  const conflict = generator.generate('g', { instruction: 'wide', reactive: false });
  discovery.resolve([{ id: 'personal-model', label: 'Personal', isDefault: true }]);
  await assert.rejects(omittedConflict, { status: 409, message: 'generation_conflict' });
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
  assert.equal(calls[1][2]?.timeoutMs, 60_000);
  assert.equal(calls[1][2]?.effort, 'low');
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

for (const timeoutMs of [undefined, 25]) {
  const deadline = timeoutMs ?? 120_000;
  test(`a hung provider is aborted at ${deadline}ms without replacing the saved revision`, async t => {
    const { generator, store, calls, env } = harness(timeoutMs);
    await generator.generate('g');
    const started = Promise.withResolvers<void>();
    env.reply = () => { started.resolve(); return new Promise(() => {}); };
    t.mock.timers.enable({ apis: ['setTimeout'] });
    const flight = generator.generate('g');
    await started.promise;
    assert.equal(calls[1][2]?.timeoutMs, deadline);
    t.mock.timers.tick(deadline - 1);
    assert.equal(calls[1][2]?.signal?.aborted, false);
    t.mock.timers.tick(1);
    await assert.rejects(flight, { status: 504, message: 'generation_timeout' });
    assert.equal(calls[1][2]?.signal?.aborted, true);
    assert.equal(store.readOverride('g', 'explore').revision, 1);
  });
}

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
  const reference = JSON.parse(prompt.split('Reference: ')[1].split('\nData: ')[0]);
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

test('generation alone sees eight indexed, redacted assistant highlights scoped to a unique binding', async t => {
  const { dataDir, manager, bindings } = harness();
  const store = new Store(dataDir);
  t.after(() => store.close());
  const loops = new ProductLoopsService({ dataDir, store, bindings });
  const write = store.db.prepare('INSERT INTO turn_text VALUES (?, ?, ?, ?, ?)');
  for (const id of ['old', 'main']) {
    store.createThread({ id, agent: 'test', title: id, cwd: scratch, permissionMode: 'ask', model: null, effort: null });
    bindings.set(id, { goalId: 'g', goalAgentId: 'test', managedAgentId: null, goalInstanceId: null, workspace: scratch, permission: 'read_only' });
  }
  write.run('old', 'old', 'assistant', '99', 'foreign');
  write.run('main', 'user', 'user', '99', 'user-only');
  for (let i = 0; i < 10; i++) write.run('main', String(i), 'assistant', '01',
    'PR #' + i + ' /data00/example/log，CPU 36% → 0% password=dummy-hidden ' + '验证'.repeat(300));
  let prompt = '';
  const generator = new GoalSurfaceGenerator({ loops, manager, ask: async (_, input) => { prompt = String(input); return valid; } });
  const read = async () => {
    await generator.generate('g', {}, () => ({ title: 'Board', quota: { tokens_used: 12, token_budget: 50, private: 'hidden' },
      agentTodos: { items: [{ id: 't', text: 'Review release', status: 'open' }] } }));
    return JSON.parse(prompt.split('\nData: ')[1]);
  };
  const ambiguous = await read();
  assert.equal(ambiguous.recentTurns, undefined);
  assert.equal(ambiguous.latestProgress, undefined);
  assert.doesNotMatch(prompt, /foreign|user-only|CPU 36%/);
  bindings.delete('old');
  const data = await read();
  assert.equal(data.recentTurns.length, 8);
  assert.ok(Buffer.byteLength(JSON.stringify({ recentTurns: data.recentTurns })) <= 4096);
  data.recentTurns.forEach((text: string, i: number) => {
    assert.ok(text.length <= 360 && text.isWellFormed());
    assert.ok(text.startsWith('PR #' + (9 - i)));
    assert.match(text, /CPU 36% → 0%/);
  });
  assert.doesNotMatch(prompt, /foreign|user-only|data00|hidden/);
  assert.equal(data.quota.tokensUsed, 12);
  assert.equal(data.quota.tokenBudget, 50);
  assert.match(prompt, /Review release/);
  assert.ok(!('recentTurns' in loops.buildGoalSurfaceDataModel('g')));
  bindings.update('main', { goalMissing: true });
  assert.equal((await read()).recentTurns, undefined);
});

test('a generated briefing retains reachable native checks even when the model omits them or reuses their IDs', async () => {
  const { generator, store, env } = harness();
  const detail = () => ({
    goal_acceptance_contract: { acceptance_tree: {
      schema_version: 'loopx_goal_acceptance_tree_v0', gates: [{ id: 'safety', verdict: 'failed' }],
    } },
    mounted_verify_tree: { schema_version: 'mounted_verify_tree_explorer_v0', public_pack: { pack_id: 'base' }, external_packs: [] },
    guards: [{ reason: 'Review latest results' }],
    agentTodos: { items: [{ id: 'a', text: 'Check results', status: 'open' }] },
  });
  const deck = { id: 'acceptance', type: 'InsightDeck', title: 'Review', items: [{ kind: 'risk', title: 'Retry' }] };
  const verify = { id: 'v', type: 'VerifyTreeExplorer', mounted: { $bind: '/mountedVerifyTree' } };
  const stack = { id: 'root', type: 'Stack', children: [deck.id, 's'] };
  const section = { id: 's', type: 'Section', children: ['v'] };
  for (const nodes of [[deck], [stack, deck, section, verify,
    { id: 'orphan', type: 'AcceptanceTreeCard', tree: { $bind: '/acceptanceTree' } }]]) {
    env.reply = async () => JSON.stringify({ rootId: nodes[0].id, components: nodes });
    await generator.generate('g', { stage: 'review' }, detail);
    const surface = store.readOverride('g', 'review').surface!;
    assert.ok(validateA2UISurface(surface).ok);
    const visible = (id: string): typeof surface.components => {
      const node = surface.components.find(c => c.id === id)!;
      return [node, ...(node.children ?? []).flatMap(visible)];
    };
    const shown = visible(surface.rootId);
    assert.deepEqual(shown.find(c => c.type === 'InsightDeck'), deck);
    for (const [type, key, path] of [['AcceptanceTreeCard', 'tree', '/acceptanceTree'],
      ['VerifyTreeExplorer', 'mounted', '/mountedVerifyTree'], ['DeliveryChecks', 'checks', '/deliveryChecks']]) {
      assert.deepEqual(shown.filter(c => c.type === type).map(c => c[key]), [{ $bind: path }]);
    }
  }
  env.reply = async () => JSON.stringify({ rootId: stack.id, components: [stack, deck, section, { ...verify, mounted: [] }] });
  await assert.rejects(generator.generate('g', { stage: 'review' }, detail), { status: 422 });
  assert.equal(store.readOverride('g', 'review').revision, 2);
});

test('concurrent generation distinguishes explicit reactive authorization intent across single, both conflict orders and same-intent dedupe', async () => {
  const readGrant = (dataDir: string, goalId: string) => {
    const db = new DatabaseSync(join(dataDir, 'goal-surfaces', 'reactive.db'), { readOnly: true });
    try {
      const row = db.prepare('SELECT agent, model FROM grants WHERE goal = ?').get(goalId) as
        | { agent: string; model: string }
        | undefined;
      return row ? { agent: row.agent, model: row.model } : null;
    } finally {
      db.close();
    }
  };

  async function seedAlpha() {
    const h = harness();
    h.agents.push({ id: 'alpha', available: true }, { id: 'beta', available: true });
    h.manager.listModels = async (agent: string) => (agent === 'alpha'
      ? [{ id: 'a', label: 'A', isDefault: true }]
      : agent === 'beta'
        ? [{ id: 'b', label: 'B', isDefault: true }]
        : []);
    const loop = await h.loops.create({ goalId: 'demo', template: 'custom', runInitialProbe: false });
    await h.generator.generate('demo', { agent: 'alpha', model: 'a', instruction: 'wide', reactive: true });
    assert.deepEqual(readGrant(h.dataDir, 'demo'), { agent: 'alpha', model: 'a' });
    assert.equal(h.calls.length, 1);
    return { ...h, loop };
  }

  // 1. Single beta/b with explicit reactive: true updates persisted grant to beta/b and viewer refresh succeeds.
  {
    const h = await seedAlpha();
    await h.generator.generate('demo', { agent: 'beta', model: 'b', instruction: 'wide', reactive: true });
    assert.deepEqual(readGrant(h.dataDir, 'demo'), { agent: 'beta', model: 'b' });
    await h.loops.ingestSignal(h.loop.id, { title: 'signal-1' });
    await h.generator.maybeGenerateReactive('demo');
    assert.equal(h.calls.length, 3);
    assert.equal(h.generator.statusOf('demo', 'explore').status, 'ready');
    assert.deepEqual(h.calls.map(([a, , o]) => [a, o?.model]), [['alpha', 'a'], ['beta', 'b'], ['beta', 'b']]);
  }

  // 2. Single beta/b omitting reactive preserves persisted grant alpha/a and viewer refresh rejects mismatch.
  {
    const h = await seedAlpha();
    await h.generator.generate('demo', { agent: 'beta', model: 'b', instruction: 'wide' });
    assert.deepEqual(readGrant(h.dataDir, 'demo'), { agent: 'alpha', model: 'a' });
    await h.loops.ingestSignal(h.loop.id, { title: 'signal-2' });
    await h.generator.maybeGenerateReactive('demo');
    assert.equal(h.calls.length, 2);
    assert.equal(h.generator.statusOf('demo', 'explore').error, 'reactive_authorization_changed');
  }

  // 3. Concurrent order 1: beta/b omitting reactive held in flight, then beta/b with reactive: true & wait: false -> 409.
  {
    const h = await seedAlpha();
    const started = Promise.withResolvers<void>();
    const pending = Promise.withResolvers<string>();
    h.env.reply = () => { started.resolve(); return pending.promise; };
    const first = h.generator.generate('demo', { agent: 'beta', model: 'b', instruction: 'wide' });
    await started.promise;
    await assert.rejects(
      h.generator.generate('demo', { agent: 'beta', model: 'b', instruction: 'wide', reactive: true, wait: false }),
      { status: 409, message: 'generation_conflict' },
    );
    pending.resolve(valid);
    assert.equal((await first).deduped, false);
    assert.deepEqual(readGrant(h.dataDir, 'demo'), { agent: 'alpha', model: 'a' });
    h.env.reply = async () => valid;
    await h.loops.ingestSignal(h.loop.id, { title: 'signal-3' });
    await h.generator.maybeGenerateReactive('demo');
    assert.equal(h.calls.length, 2);
    assert.equal(h.generator.statusOf('demo', 'explore').error, 'reactive_authorization_changed');
  }

  // 4. Concurrent order 2: beta/b with reactive: true held in flight, then beta/b omitting reactive -> 409.
  {
    const h = await seedAlpha();
    const started = Promise.withResolvers<void>();
    const pending = Promise.withResolvers<string>();
    h.env.reply = () => { started.resolve(); return pending.promise; };
    const first = h.generator.generate('demo', { agent: 'beta', model: 'b', instruction: 'wide', reactive: true });
    await started.promise;
    await assert.rejects(
      h.generator.generate('demo', { agent: 'beta', model: 'b', instruction: 'wide', wait: false }),
      { status: 409, message: 'generation_conflict' },
    );
    pending.resolve(valid);
    assert.equal((await first).deduped, false);
    assert.deepEqual(readGrant(h.dataDir, 'demo'), { agent: 'beta', model: 'b' });
    h.env.reply = async () => valid;
    await h.loops.ingestSignal(h.loop.id, { title: 'signal-4' });
    await h.generator.maybeGenerateReactive('demo');
    assert.equal(h.calls.length, 3);
    assert.equal(h.generator.statusOf('demo', 'explore').status, 'ready');
  }

  // 5a. Concurrent same-intent control: two beta/b omitting reactive join (deduped) and keep grant alpha/a.
  {
    const h = await seedAlpha();
    const started = Promise.withResolvers<void>();
    const pending = Promise.withResolvers<string>();
    h.env.reply = () => { started.resolve(); return pending.promise; };
    const first = h.generator.generate('demo', { agent: 'beta', model: 'b', instruction: 'wide' });
    await started.promise;
    const second = await h.generator.generate('demo', { agent: 'beta', model: 'b', instruction: 'wide', wait: false });
    assert.deepEqual(second, { stage: 'explore', deduped: true, accepted: true });
    pending.resolve(valid);
    assert.equal((await first).deduped, false);
    assert.equal(h.calls.length, 2);
    assert.deepEqual(readGrant(h.dataDir, 'demo'), { agent: 'alpha', model: 'a' });
    h.env.reply = async () => valid;
    await h.loops.ingestSignal(h.loop.id, { title: 'signal-5a' });
    await h.generator.maybeGenerateReactive('demo');
    assert.equal(h.calls.length, 2);
    assert.equal(h.generator.statusOf('demo', 'explore').error, 'reactive_authorization_changed');
  }

  // 5b. Concurrent same-intent control: two beta/b with explicit reactive: true join (deduped), persist beta/b, and viewer refresh succeeds.
  {
    const h = await seedAlpha();
    const started = Promise.withResolvers<void>();
    const pending = Promise.withResolvers<string>();
    h.env.reply = () => { started.resolve(); return pending.promise; };
    const first = h.generator.generate('demo', { agent: 'beta', model: 'b', instruction: 'wide', reactive: true });
    await started.promise;
    const second = await h.generator.generate('demo', { agent: 'beta', model: 'b', instruction: 'wide', reactive: true, wait: false });
    assert.deepEqual(second, { stage: 'explore', deduped: true, accepted: true });
    pending.resolve(valid);
    assert.equal((await first).deduped, false);
    assert.equal(h.calls.length, 2);
    assert.deepEqual(readGrant(h.dataDir, 'demo'), { agent: 'beta', model: 'b' });
    h.env.reply = async () => valid;
    await h.loops.ingestSignal(h.loop.id, { title: 'signal-5b' });
    await h.generator.maybeGenerateReactive('demo');
    assert.equal(h.calls.length, 3);
    assert.equal(h.generator.statusOf('demo', 'explore').status, 'ready');
  }
});

test('cross-stage reactive enable cannot swallow explicit reactive: false onto an in-flight omitted request, while matching explicit-off requests still dedupe', async () => {
  function setup() {
    const h = harness();
    h.agents.push({ id: 'alpha', available: true });
    h.manager.listModels = async (agent: string) =>
      agent === 'alpha' ? [{ id: 'a', label: 'A', isDefault: true }] : [];
    return h;
  }

  // 1. Cross-stage enable while explore(omit) is blocked -> explore(reactive: false) gets 409, then succeeds on retry.
  {
    const h = setup();
    const loop = await h.loops.create({ goalId: 'demo', template: 'custom', runInitialProbe: false });
    assert.equal(h.store.getReactiveEnabled('demo'), false);

    const exploreStarted = Promise.withResolvers<void>();
    const exploreReply = Promise.withResolvers<string>();
    let releaseExploreNext = true;
    h.env.reply = () => {
      if (releaseExploreNext) {
        releaseExploreNext = false;
        exploreStarted.resolve();
        return exploreReply.promise;
      }
      return Promise.resolve(valid);
    };

    const exploreOmit = h.generator.generate('demo', { stage: 'explore', agent: 'alpha', model: 'a', instruction: 'wide' });
    await exploreStarted.promise;

    await h.generator.generate('demo', { stage: 'review', agent: 'alpha', model: 'a', reactive: true });
    assert.equal(h.store.getReactiveEnabled('demo'), true);

    await assert.rejects(
      h.generator.generate('demo', { stage: 'explore', agent: 'alpha', model: 'a', instruction: 'wide', reactive: false, wait: false }),
      { status: 409, message: 'generation_conflict' },
    );
    await assert.rejects(
      h.generator.generate('demo', { stage: 'explore', agent: 'alpha', model: 'a', instruction: 'wide', reactive: false }),
      { status: 409, message: 'generation_conflict' },
    );

    exploreReply.resolve(valid);
    assert.equal((await exploreOmit).deduped, false);
    assert.equal(h.store.getReactiveEnabled('demo'), true);

    const retryOff = await h.generator.generate('demo', { stage: 'explore', agent: 'alpha', model: 'a', instruction: 'wide', reactive: false });
    assert.equal(retryOff.deduped, false);
    assert.equal(h.store.getReactiveEnabled('demo'), false);
    assert.equal(h.calls.length, 3);

    await h.loops.ingestSignal(loop.id, { title: 'after-explicit-off' });
    await h.generator.maybeGenerateReactive('demo');
    assert.equal(h.calls.length, 3);
  }

  // 2. Reverse order: explicit reactive: false held in flight rejects concurrent omitted request with 409.
  {
    const h = setup();
    const started = Promise.withResolvers<void>();
    const reply = Promise.withResolvers<string>();
    h.env.reply = () => { started.resolve(); return reply.promise; };

    const explicitOff = h.generator.generate('demo', { stage: 'explore', agent: 'alpha', model: 'a', instruction: 'wide', reactive: false });
    await started.promise;

    await assert.rejects(
      h.generator.generate('demo', { stage: 'explore', agent: 'alpha', model: 'a', instruction: 'wide', wait: false }),
      { status: 409, message: 'generation_conflict' },
    );
    reply.resolve(valid);
    assert.equal((await explicitOff).deduped, false);
    assert.equal(h.store.getReactiveEnabled('demo'), false);
    assert.equal(h.calls.length, 1);
  }

  // 3. Control: concurrent explicit reactive: false requests on the same stage still dedupe and execute the model once.
  {
    const h = setup();
    const started = Promise.withResolvers<void>();
    const reply = Promise.withResolvers<string>();
    let holdExplore = true;
    h.env.reply = () => {
      if (holdExplore) {
        holdExplore = false;
        started.resolve();
        return reply.promise;
      }
      return Promise.resolve(valid);
    };

    const first = h.generator.generate('demo', { stage: 'explore', agent: 'alpha', model: 'a', instruction: 'wide', reactive: false });
    await started.promise;

    // Even if another stage turns reactive on mid-flight, explicit reactive: false requests share the exact same write intent.
    await h.generator.generate('demo', { stage: 'review', agent: 'alpha', model: 'a', reactive: true });
    assert.equal(h.store.getReactiveEnabled('demo'), true);

    const asyncJoined = await h.generator.generate('demo', { stage: 'explore', agent: 'alpha', model: 'a', instruction: 'wide', reactive: false, wait: false });
    assert.deepEqual(asyncJoined, { stage: 'explore', deduped: true, accepted: true });
    const syncJoined = h.generator.generate('demo', { stage: 'explore', agent: 'alpha', model: 'a', instruction: 'wide', reactive: false });

    reply.resolve(valid);
    assert.equal((await first).deduped, false);
    assert.equal((await syncJoined).deduped, true);
    assert.equal(h.calls.length, 2);
    assert.equal(h.store.getReactiveEnabled('demo'), false);
  }
});

test('pre-flight reactive rejections (authorization change or temporary unavailability) never poison failedHash on recovery', async () => {
  const readReactiveDb = (dataDir: string, goalId: string) => {
    const db = new DatabaseSync(join(dataDir, 'goal-surfaces', 'reactive.db'), { readOnly: true });
    try {
      const grant = db.prepare('SELECT agent, model FROM grants WHERE goal = ?').get(goalId) as
        | { agent: string; model: string }
        | undefined;
      const attempts = db.prepare('SELECT at FROM attempts WHERE goal = ? ORDER BY at').all(goalId) as
        Array<{ at: number }>;
      return { grant: grant ? { agent: grant.agent, model: grant.model } : null, attempts: attempts.length };
    } finally {
      db.close();
    }
  };

  function setup() {
    const h = harness();
    h.agents.push({ id: 'alpha', available: true }, { id: 'beta', available: true });
    h.manager.listModels = async (agent: string) => (agent === 'alpha'
      ? [{ id: 'a', label: 'A', isDefault: true }]
      : agent === 'beta'
        ? [{ id: 'b', label: 'B', isDefault: true }]
        : []);
    return h;
  }

  // 1. Cross-stage A -> B -> A recovery on the same data hash (same generator instance).
  {
    const h = setup();
    const loop = await h.loops.create({ goalId: 'demo', template: 'custom', runInitialProbe: false });
    await h.generator.generate('demo', { stage: 'explore', agent: 'alpha', model: 'a', reactive: true });
    assert.equal(h.store.readOverride('demo', 'explore').revision, 1);
    assert.deepEqual(readReactiveDb(h.dataDir, 'demo'), { grant: { agent: 'alpha', model: 'a' }, attempts: 0 });

    await h.generator.generate('demo', { stage: 'review', agent: 'beta', model: 'b', reactive: true });
    assert.equal(h.store.readOverride('demo', 'review').revision, 2);
    assert.deepEqual(readReactiveDb(h.dataDir, 'demo'), { grant: { agent: 'beta', model: 'b' }, attempts: 0 });

    await h.loops.ingestSignal(loop.id, { title: 'signal-mismatch' });
    const eventsBefore = h.events.length;
    await h.generator.maybeGenerateReactive('demo');
    assert.equal(h.calls.length, 2);
    assert.equal(h.store.readOverride('demo', 'explore').revision, 1);
    assert.equal(h.generator.statusOf('demo', 'explore').error, 'reactive_authorization_changed');
    assert.deepEqual(readReactiveDb(h.dataDir, 'demo'), { grant: { agent: 'beta', model: 'b' }, attempts: 0 });
    assert.equal(h.events.slice(eventsBefore).filter(e => e.status === 'failed').length, 1);

    // Repeating the pre-flight check while still unauthorized makes 0 model calls and emits no duplicate failed event.
    const eventsAfterFirstReject = h.events.length;
    await h.generator.maybeGenerateReactive('demo');
    assert.equal(h.calls.length, 2);
    assert.equal(h.events.length, eventsAfterFirstReject);
    assert.deepEqual(readReactiveDb(h.dataDir, 'demo'), { grant: { agent: 'beta', model: 'b' }, attempts: 0 });

    // Re-authorize alpha/a from review, advance 1h + 1ms, and trigger explore with the exact same data hash.
    await h.generator.generate('demo', { stage: 'review', agent: 'alpha', model: 'a', reactive: true });
    assert.equal(h.store.readOverride('demo', 'review').revision, 3);
    assert.deepEqual(readReactiveDb(h.dataDir, 'demo'), { grant: { agent: 'alpha', model: 'a' }, attempts: 0 });

    h.env.now += 3_600_001;
    await h.generator.maybeGenerateReactive('demo');
    assert.equal(h.calls.length, 4);
    assert.deepEqual(h.calls.at(-1)?.[0], 'alpha');
    assert.equal(h.calls.at(-1)?.[2]?.model, 'a');
    assert.equal(h.store.readOverride('demo', 'explore').revision, 4);
    assert.equal(h.generator.statusOf('demo', 'explore').status, 'ready');
    assert.equal(h.generator.statusOf('demo', 'explore').error, undefined);
    assert.deepEqual(readReactiveDb(h.dataDir, 'demo'), { grant: { agent: 'alpha', model: 'a' }, attempts: 1 });

    // Triggering again with the same unchanged data hash is idempotent (0 additional calls).
    h.env.now += 60_000;
    await h.generator.maybeGenerateReactive('demo');
    assert.equal(h.calls.length, 4);
    assert.equal(h.store.readOverride('demo', 'explore').revision, 4);
    assert.deepEqual(readReactiveDb(h.dataDir, 'demo'), { grant: { agent: 'alpha', model: 'a' }, attempts: 1 });
  }

  // 2. External grant restoration (another generator writing to the same SQLite DB) and temporary agent unavailability both recover on the same hash.
  {
    const h = setup();
    const loop = await h.loops.create({ goalId: 'demo', template: 'custom', runInitialProbe: false });
    await h.generator.generate('demo', { stage: 'explore', agent: 'alpha', model: 'a', reactive: true });
    await h.generator.generate('demo', { stage: 'review', agent: 'beta', model: 'b', reactive: true });
    await h.loops.ingestSignal(loop.id, { title: 'signal-external' });
    await h.generator.maybeGenerateReactive('demo');
    assert.equal(h.generator.statusOf('demo', 'explore').error, 'reactive_authorization_changed');

    // Another generator restores alpha/a in the shared SQLite store without touching h.generator's in-memory status map.
    const external = new GoalSurfaceGenerator({
      loops: h.loops, manager: h.manager, now: () => h.env.now, ask: async () => valid,
    });
    await external.generate('demo', { stage: 'review', agent: 'alpha', model: 'a', reactive: true });
    h.env.now += 3_600_001;
    await h.generator.maybeGenerateReactive('demo');
    assert.equal(h.calls.length, 3);
    assert.equal(h.store.readOverride('demo', 'explore').revision, 4);
    assert.equal(h.generator.statusOf('demo', 'explore').status, 'ready');

    // Temporary agent unavailability on a new signal must also recover once available again, without poisoning failedHash.
    await h.loops.ingestSignal(loop.id, { title: 'signal-unavail' });
    h.env.now += 60_000;
    const alphaEntry = h.agents.find(a => a.id === 'alpha')!;
    alphaEntry.available = false;
    await h.generator.maybeGenerateReactive('demo');
    assert.equal(h.calls.length, 3);
    assert.equal(h.generator.statusOf('demo', 'explore').error, 'reactive_agent_unavailable');
    alphaEntry.available = true;
    await h.generator.maybeGenerateReactive('demo');
    assert.equal(h.calls.length, 4);
    assert.equal(h.store.readOverride('demo', 'explore').revision, 5);
    assert.equal(h.generator.statusOf('demo', 'explore').status, 'ready');
  }
});

test('buildGoalSurfaceDataModel unifies Core AcceptanceTree primary metric and Core snake_case todoProgress without misreporting unbound Goals as zero', () => {
  const { loops } = harness();

  // 1. Core AcceptanceTree supplies primary metric directly when no separate StitchLoop probe is attached.
  const coreDetail = {
    goal_id: 'g-search',
    status: 'active',
    user_todos: { done_count: 1, total_count: 2, open_count: 1, items: [{ todo_id: 'u1', text: 'Confirm threshold', status: 'open' }] },
    agent_todos: { done_count: 4, total_count: 6, open_count: 2, items: [{ todo_id: 'a1', text: 'Tune index', status: 'open' }] },
    goal_acceptance_contract: {
      acceptance_tree: {
        schema_version: 'loopx_goal_acceptance_tree_v0',
        goal_id: 'g-search',
        revision: 4,
        objective: 'Reduce retrieval P95 under 150ms',
        capability_profile: { active_tier: 'default_on', first_screen_mode: 'climbing_curve' },
        milestone_status: 'in_progress',
        gates: [],
        metrics: [
          {
            id: 'metric-p95',
            title: 'Retrieval P95 latency',
            metric: 'p95_ms',
            unit: 'ms',
            higher_is_better: false,
            primary: true,
            theoretical_bound: 150,
            ratchet: { baseline_value: 240, best_value: 162, best_basis_digest: 'b2', historical_best_value: 148, historical_best_candidate_ref: 'pr#11900' },
            history: [
              { turn_index: 1, candidate_ref: 'pr#11900', value: 148, status: 'promoted', basis_digest: 'b1', recorded_at: '2026-12-20T01:00:00Z' },
              { turn_index: 2, candidate_ref: 'baseline', value: 240, status: 'promoted', basis_digest: 'b2', recorded_at: '2026-12-24T01:00:00Z' },
              { turn_index: 3, candidate_ref: 'cache-miss', value: 205, status: 'regressed', basis_digest: 'b2', recorded_at: '2026-12-24T02:00:00Z' },
              { turn_index: 4, candidate_ref: 'pr#12400', value: 162, status: 'promoted', basis_digest: 'b2', recorded_at: '2026-12-24T03:00:00Z' },
            ],
          },
        ],
      },
    },
  };
  const model = loops.buildGoalSurfaceDataModel('g-search', coreDetail);
  // Authoritative Core counts (1+4)/(2+6) = 5/8 preserved even when items[] only lists open todos and 0 local Workbench dispatches exist.
  assert.equal(model.goal.todoProgress, '5/8');
  assert.equal(model.executionTasks, undefined);
  assert.equal(model.metric.label, 'Retrieval P95 latency');
  assert.equal(model.metric.current, 162);
  assert.equal(model.metric.unit, 'ms');
  assert.equal(model.metric.direction, 'lower_is_better');
  assert.equal(model.metric.target, 150);
  assert.equal(model.metric.freshness, 'fresh');
  // Active basis only (excludes prior-basis 148ms from history sparkline).
  assert.deepEqual(model.metric.history, [240, 205, 162]);
  assert.equal(model.metric.observedAt, '2026-12-24T03:00:00Z');

  // 2. Unmeasured metric after basis reset stays unavailable/null (No Silent Zero) and empty unbound Goal omits todoProgress.
  const awaitingBaseline = loops.buildGoalSurfaceDataModel('g-unmeasured', {
    goal_id: 'g-unmeasured',
    status: 'active',
    goal_acceptance_contract: {
      acceptance_tree: {
        schema_version: 'loopx_goal_acceptance_tree_v0',
        goal_id: 'g-unmeasured',
        revision: 2,
        objective: 'Measure new basis',
        capability_profile: { active_tier: 'default_on', first_screen_mode: 'climbing_curve' },
        milestone_status: 'cold_start_ready',
        gates: [],
        metrics: [
          {
            id: 'metric-p95',
            title: 'Retrieval P95 latency',
            metric: 'p95_ms',
            unit: 'ms',
            higher_is_better: false,
            primary: true,
            ratchet: { baseline_value: null, best_value: null, historical_best_value: 148 },
            history: [],
          },
        ],
      },
    },
  });
  assert.equal(awaitingBaseline.goal.todoProgress, undefined);
  assert.equal(awaitingBaseline.metric.current, null);
  assert.equal(awaitingBaseline.metric.freshness, 'unavailable');
  assert.match(awaitingBaseline.metric.reason ?? '', /Awaiting baseline/);
});
