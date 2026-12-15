import { randomUUID } from 'node:crypto';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { piSessionKey, PiRpcAdapter } from '../src/adapters/pi.js';
import { AttachmentStore } from '../src/attachments.js';
import type { EmittedEvent } from '../src/events.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import type { TurnHooks } from '../src/adapters/types.js';

const fixture = fileURLToPath(new URL('./fixtures/fake-pi.mjs', import.meta.url));
const image = { data: 'aW1hZ2U=', mimeType: 'image/png', path: '/tmp/fixture.png' };
const hooks = (events: EmittedEvent[]): TurnHooks => ({
  emit: event => events.push(event), requestApproval: async () => ({ cancelled: true }),
});

test('images use the live model after switching, without probing another process', async () => {
  const adapter = new PiRpcAdapter([process.execPath, fixture], { FAKE_PI_FORBID_PROBE: '1' });
  adapter.models = async () => { throw new Error('prompt must not consult the model catalog'); };
  const session = await adapter.start({ cwd: process.cwd() });
  try {
    for (const model of ['fake/think', 'fake/plain', 'fake/think']) {
      await session.setModel!(model);
      const events: EmittedEvent[] = [];
      const result = await session.prompt({ text: 'inspect-work-mode', images: [image] }, hooks(events));
      assert.equal(result.stopReason, 'end_turn');
      const output = JSON.parse(events.filter(e => e.type === 'message.delta').map(e => e.data.text).join(''));
      assert.equal(output.images.length, model === 'fake/plain' ? 0 : 1);
      if (model === 'fake/plain') assert.match(output.message, /fixture.png/);
      assert.deepEqual(events.filter(e => e.type === 'turn.phase').map(e => e.data.phase), ['image_check', 'image_ready', 'prompt_sent']);
    }
  } finally { await session.close(); }
});

test('cancelling during image preparation never submits the prompt', async () => {
  const session = await new PiRpcAdapter([process.execPath, fixture], { FAKE_PI_IMAGE_CHECK_DELAY_MS: '2000' }).start({ cwd: process.cwd() });
  try {
    const events: EmittedEvent[] = [];
    const result = session.prompt({ text: 'inspect-work-mode', images: [image] }, hooks(events));
    await session.cancel();
    let timeout: ReturnType<typeof setTimeout>;
    const deadline = new Promise<never>((_, reject) => { timeout = setTimeout(() => reject(new Error('cancellation waited for image preparation')), 1000); });
    try { assert.equal((await Promise.race([result, deadline])).stopReason, 'cancelled'); }
    finally { clearTimeout(timeout!); }
    assert.ok(!events.some(e => e.type === 'message.delta' || e.data.phase === 'prompt_sent'));
    assert.equal((await session.prompt({ text: 'inspect-work-mode', images: [] }, hooks([]))).stopReason, 'end_turn');
  } finally { await session.close(); }
});

test('model request milestone is emitted before the first output and cancellation ends the wait', async () => {
  const session = await new PiRpcAdapter([process.execPath, fixture]).start({ cwd: process.cwd() });
  try {
    const events: EmittedEvent[] = [];
    let requested!: () => void;
    const ready = new Promise<void>(resolve => { requested = resolve; });
    const callbacks = hooks(events);
    const result = session.prompt({ text: 'wait-first', images: [] }, { ...callbacks, emit: event => {
      callbacks.emit(event);
      if (event.data.phase === 'model_request') requested();
    } });
    await ready;
    assert.deepEqual(events.map(e => e.data.phase), ['prompt_sent', 'model_request']);
    await session.cancel();
    assert.equal((await result).stopReason, 'cancelled');
  } finally { await session.close(); }
});

test('handled slash commands stay attached when extension triggers follow-up and close when no-op', async () => {
  const session = await new PiRpcAdapter([process.execPath, fixture]).start({ cwd: process.cwd() });
  try {
    const noopEvents: EmittedEvent[] = [];
    const noopResult = await session.prompt({ text: '/handled-noop', images: [] }, hooks(noopEvents));
    assert.equal(noopResult.stopReason, 'end_turn');
    assert.deepEqual(noopEvents.filter(e => e.type === 'message.delta'), []);

    const followupEvents: EmittedEvent[] = [];
    const followupResult = await session.prompt({ text: '/handled-followup', images: [] }, hooks(followupEvents));
    assert.equal(followupResult.stopReason, 'end_turn');
    assert.equal(
      followupEvents.filter(e => e.type === 'message.delta').map(e => e.data.text).join(''),
      'extension follow-up reply',
    );
  } finally { await session.close(); }
});

test('unsolicited Pi background auto-continuation turns stream through SessionHooks', async () => {
  const session = await new PiRpcAdapter([process.execPath, fixture]).start({ cwd: process.cwd() });
  try {
    const bgEvents: EmittedEvent[] = [];
    let bgStartedId = '';
    let bgStartedMeta: { background?: boolean } | undefined;
    let bgFinished!: (res: { id: string; stopReason: string }) => void;
    const bgDone = new Promise<{ id: string; stopReason: string }>((resolve) => { bgFinished = resolve; });

    session.setSessionHooks?.({
      turnStarted: (id, opts) => {
        bgStartedId = id;
        bgStartedMeta = opts;
        return hooks(bgEvents);
      },
      turnFinished: (id, result) => {
        bgFinished({ id, stopReason: result.stopReason });
      },
    });

    const initialEvents: EmittedEvent[] = [];
    const initial = await session.prompt({ text: 'trigger-bg-turn', images: [] }, hooks(initialEvents));
    assert.equal(initial.stopReason, 'end_turn');
    assert.equal(initialEvents.filter(e => e.type === 'message.delta').map(e => e.data.text).join(''), 'initial turn done');

    const settled = await bgDone;
    assert.equal(settled.id, bgStartedId);
    assert.equal(settled.stopReason, 'end_turn');
    assert.equal(bgStartedMeta?.background, true);
    assert.equal(
      bgEvents.filter(e => e.type === 'message.delta').map(e => e.data.text).join(''),
      'background auto-continuation update',
    );
    assert.ok(bgEvents.some(e => e.type === 'turn.phase' && e.data.phase === 'model_request'));
  } finally { await session.close(); }
});

test('legacy Pi pauses omit the input warning and still need explicit resume', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'pi-goal-bridge-'));
  const piConfigDir = join(dir, 'pi-agent');
  const sessionDir = join(piConfigDir, 'sessions', '--proj--');
  const projectDir = join(dir, 'proj');
  mkdirSync(sessionDir, { recursive: true });
  mkdirSync(join(projectDir, '.loopx', 'pi'), { recursive: true });
  const sessionId = randomUUID();
  const sessionFile = join(sessionDir, `2026-12-10T15-00-00-000Z_${sessionId}.jsonl`);
  writeFileSync(sessionFile, `${JSON.stringify({ type: 'session', version: 3, id: sessionId, cwd: projectDir })}\n`);
  const key = piSessionKey(sessionFile);
  const bridgeFile = join(projectDir, '.loopx', 'pi', `${key}.json`);
  writeFileSync(bridgeFile, JSON.stringify({
    schemaVersion: 'loopx_pi_goal_bridge_v0',
    directory: projectDir,
    goalId: 'sample-project-maintenance',
    agentId: 'sample-validation-agent',
    autoResume: false,
    terminal: false,
    pauseReason: 'user_prompt',
    sessionKey: key,
  }, null, 2));

  const adapter = new PiRpcAdapter([process.execPath, fixture], {
    PI_CODING_AGENT_DIR: piConfigDir,
    FAKE_PI_SESSION_FILE: sessionFile,
    FAKE_PI_BRIDGE_FILE: bridgeFile,
  });

  // Read-only adapter goalState works without starting a live Pi process.
  const offline = await adapter.goalState(sessionId, projectDir);
  assert.equal(offline?.status, 'paused');
  assert.equal(offline?.objective, 'sample-project-maintenance');

  const goalSnapshots: Array<{ status: string; objective: string } | null> = [];
  const session = await adapter.start({
    cwd: projectDir,
    resumeId: sessionId,
    onGoal: (g) => goalSnapshots.push(g ? { status: g.status, objective: g.objective } : null),
  });
  try {
    const livePaused = await session.goalState?.();
    assert.equal(livePaused?.status, 'paused');

    const resumeEvents: EmittedEvent[] = [];
    const resumed = await session.prompt({ text: '/goal resume', images: [] }, hooks(resumeEvents));
    assert.equal(resumed.stopReason, 'end_turn');
    assert.equal(resumeEvents.filter(e => e.type === 'message.delta').map(e => e.data.text).join(''), 'loopx resumed');

    const liveActive = await session.goalState?.();
    assert.equal(liveActive?.status, 'active');
    assert.equal(liveActive?.objective, 'sample-project-maintenance');
    // Settlement resolves the prompt before the asynchronous card refresh.
    const deadline = Date.now() + 2000;
    while (!goalSnapshots.some(g => g?.status === 'active')) {
      assert.ok(Date.now() < deadline, 'missing active goal notification');
      await new Promise(resolve => setTimeout(resolve, 10));
    }
    await session.controlGoal!('pause');
    const manual = await session.goalState?.();
    assert.equal(manual?.status, 'paused');
    assert.match(manual?.objective ?? '', /手动暂停/);
  } finally { await session.close(); rmSync(dir, { recursive: true, force: true }); }
});

test('a restart reopens only a scheduled Workbench goal on its original idle Pi session, without sending input', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'pi-wake-'));
  const cwd = join(dir, 'project');
  const sessions = join(dir, 'sessions', '--project--');
  const folder = join(cwd, '.loopx', 'pi');
  for (const path of [sessions, folder]) mkdirSync(path, { recursive: true });
  const sessionId = randomUUID();
  const sessionFile = join(sessions, 'session_' + sessionId + '.jsonl');
  const header = { type: 'session', version: 3, id: sessionId, cwd };
  const key = piSessionKey(sessionFile);
  const file = join(folder, key + '.json');
  const store = new Store(dir);
  const adapter = new PiRpcAdapter([process.execPath, fixture], {
    PI_CODING_AGENT_DIR: dir, FAKE_PI_SESSION_FILE: sessionFile,
  });
  const started: Array<Parameters<typeof adapter.start>[0]> = [];
  const start = adapter.start.bind(adapter);
  adapter.start = opts => { started.push(opts); return start(opts); };
  const manager = new ThreadManager(store, new Map([['pi', adapter]]), [cwd], new AttachmentStore(dir));
  try {
    const { id } = await manager.createThread({ agent: 'pi', cwd });
    const hubTurnAt = '2026-01-01T01:00:00.000Z';
    store.updateThread(id, { agentSessionId: sessionId, hubTurnAt });
    const goal = { goalId: 'one', goalAgentId: 'pi', workspace: cwd, goalInstanceId: null, managedAgentId: null,
      permission: 'workspace_auto' as const, basis: 'core' as const, goalMissing: false };
    const hooks = { binding: () => goal, info: () => null, context: async () => '', refuse: () => null, requireOrdinaryTurn: async () => {} };
    const core = { schemaVersion: 'loopx_pi_goal_bridge_v0', sessionKey: key, directory: cwd,
      goalId: goal.goalId, agentId: 'agent', terminal: false, pauseReason: '', generation: 3, autoResume: true };
    const pendingWake = { goalId: 'one', agentId: 'agent', generation: 3, dueAt: Date.now() + 120_000, threadId: id };
    const bridge = { ...core, pendingWake };
    writeFileSync(sessionFile, JSON.stringify(header) + '\n');
    writeFileSync(file, JSON.stringify(bridge));
    await manager.restoreGoalWakes(); // no daemon binding
    assert.equal(started.length, 0, "missing binding");
    manager.loopx = hooks;
    for (const changes of [{ pendingWake: null }, { generation: 4 }, { agentId: 'other' }, { autoResume: false },
      { terminal: true }, { pauseReason: 'aborted' }, { goalId: 'other' }, { sessionKey: 'other' },
      { pendingWake: { ...pendingWake, threadId: 'foreign' } }, { pendingWake: { ...pendingWake, dueAt: 'bad' } }]) {
      writeFileSync(file, JSON.stringify({ ...bridge, ...changes }));
      await manager.restoreGoalWakes();
      assert.equal(started.length, 0, JSON.stringify(changes));
    }
    writeFileSync(file, JSON.stringify(bridge));
    writeFileSync(sessionFile, JSON.stringify({ ...header, id: 'wrong' }) + '\n');
    await manager.restoreGoalWakes();
    writeFileSync(sessionFile, JSON.stringify(header) + '\n');
    assert.equal(started.length, 0, 'header');
    goal.goalMissing = true;
    await manager.restoreGoalWakes();
    assert.equal(started.length, 0, 'orphan');
    goal.goalMissing = false;
    store.setThreadProgress(id, { doneAt: hubTurnAt });
    await manager.restoreGoalWakes();
    assert.equal(started.length, 0, 'done');
    store.setThreadProgress(id, { doneAt: null });
    for (const patch of [{ externalAt: '2026-01-02' }, { archivedAt: hubTurnAt },
      { workMode: 'plan' as const }, { status: 'running' as const }, { status: 'error' as const }]) {
      store.updateThread(id, patch);
      await manager.restoreGoalWakes();
      assert.equal(started.length, 0, JSON.stringify(patch));
      store.updateThread(id, { externalAt: null, archivedAt: null, workMode: 'execute', status: 'idle' });
    }
    const inspect = adapter.pendingGoalWake.bind(adapter);
    adapter.pendingGoalWake = async opts => {
      const wake = await inspect(opts);
      store.setThreadProgress(id, { doneAt: hubTurnAt });
      return wake;
    };
    await manager.restoreGoalWakes();
    adapter.pendingGoalWake = inspect;
    store.setThreadProgress(id, { doneAt: null });
    assert.equal(started.length, 0);
    const before = manager.listEvents(id, 0).length;
    await Promise.all([manager.restoreGoalWakes(), manager.restoreGoalWakes()]);
    await manager.restoreGoalWakes();
    assert.equal(started.length, 1);
    assert.equal(started[0].resumeId, sessionId);
    assert.equal(started[0].workbenchThreadId, id);
    assert.deepEqual(started[0].goalWake, { ...pendingWake, sessionKey: key });
    assert.equal(store.getThread(id)?.agentSessionId, sessionId);
    assert.equal(store.getThread(id)?.status, 'idle');
    assert.ok(manager.listEvents(id, 0).slice(before).every(e => e.type !== 'turn.started'));
  } finally {
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

test('Pi messages keep the active goal and deliver once when native continuation wins the prompt race', { timeout: 10_000 }, async () => {
  const dir = mkdtempSync(join(tmpdir(), 'pi-thread-bg-'));
  const piConfigDir = join(dir, 'pi-agent');
  const sessionDir = join(piConfigDir, 'sessions', '--work--');
  const projectDir = join(dir, 'work');
  const dataDir = join(dir, 'data');
  mkdirSync(sessionDir, { recursive: true });
  mkdirSync(join(projectDir, '.loopx', 'pi'), { recursive: true });
  mkdirSync(dataDir, { recursive: true });

  const sessionId = randomUUID();
  const sessionFile = join(sessionDir, `2026-12-10T15-00-00-000Z_${sessionId}.jsonl`);
  writeFileSync(sessionFile, `${JSON.stringify({ type: 'session', version: 3, id: sessionId, cwd: projectDir })}\n`);
  const key = piSessionKey(sessionFile);
  writeFileSync(join(projectDir, '.loopx', 'pi', `${key}.json`), JSON.stringify({
    schemaVersion: 'loopx_pi_goal_bridge_v0',
    directory: projectDir,
    goalId: 'sample-project-maintenance',
    agentId: 'sample-validation-agent',
    autoResume: true,
    terminal: false,
    pauseReason: '',
    sessionKey: key,
  }, null, 2));

  const store = new Store(dataDir);
  const adapter = new PiRpcAdapter([process.execPath, fixture], {
    PI_CODING_AGENT_DIR: piConfigDir,
    FAKE_PI_SESSION_FILE: sessionFile,
  });
  const manager = new ThreadManager(store, new Map([['pi', adapter]]), [projectDir], new AttachmentStore(dataDir));
  const waitUntil = async (condition: () => boolean) => {
    const deadline = Date.now() + 8000;
    while (!condition()) {
      if (Date.now() > deadline) throw new Error('timed out waiting for Pi background turn');
      await new Promise(resolve => setTimeout(resolve, 15));
    }
  };
  try {
    const thread = await manager.createThread({ agent: 'pi', cwd: projectDir });
    store.updateThread(thread.id, { agentSessionId: sessionId });

    const goal = await manager.goalView(thread.id);
    assert.equal(goal?.status, 'active');
    assert.equal(goal?.objective, 'sample-project-maintenance');

    // Prompt triggers an initial turn followed by an unsolicited background auto-continuation turn.
    await manager.startTurn(thread.id, { text: 'trigger-bg-turn' });
    await waitUntil(() => {
      const events = manager.listEvents(thread.id, 0);
      const bgStart = events.find(e => e.type === 'turn.started' && e.data.source === 'background');
      if (!bgStart) return false;
      return events.some(e => e.turnId === bgStart.turnId && e.type === 'turn.done');
    });

    const events = manager.listEvents(thread.id, 0);
    const bgStart = events.find(e => e.type === 'turn.started' && e.data.source === 'background')!;
    const bgText = events
      .filter(e => e.turnId === bgStart.turnId && e.type === 'message.delta')
      .map(e => String(e.data.text ?? ''))
      .join('');
    assert.equal(bgText, 'background auto-continuation update');
    // Pi may already be streaming before the daemon observes its next agent_start.
    await manager.startTurn(thread.id, { text: 'race-with-continuation' });
    await waitUntil(() => store.getThread(thread.id)?.status !== 'running');
    const latest = manager.listEvents(thread.id, 0).slice(events.length);
    assert.deepEqual(latest.filter(e => e.type === 'turn.error'), []);
    assert.equal(latest.filter(e => e.type === 'turn.done').length, 1);
    assert.equal(latest.filter(e => e.type === 'message.delta').map(e => e.data.text).join(''), 'followUp delivered');
    assert.equal((await manager.goalView(thread.id))?.status, 'active');
    assert.equal(store.getThread(thread.id)?.status, 'idle');
  } finally {
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

test('delayed get_session_stats does not bleed a native continuation into the settled Pi turn', { timeout: 10_000 }, async () => {
  const dir = mkdtempSync(join(tmpdir(), 'pi-thread-delayed-stats-'));
  const projectDir = join(dir, 'work');
  const dataDir = join(dir, 'data');
  mkdirSync(projectDir, { recursive: true });
  mkdirSync(dataDir, { recursive: true });

  const store = new Store(dataDir);
  const adapter = new PiRpcAdapter([process.execPath, fixture], {
    FAKE_PI_STATS_DELAY_MS: '175',
  });
  const manager = new ThreadManager(store, new Map([['pi', adapter]]), [projectDir], new AttachmentStore(dataDir));
  const waitUntil = async (condition: () => boolean) => {
    const deadline = Date.now() + 8000;
    while (!condition()) {
      if (Date.now() > deadline) throw new Error('timed out waiting for delayed-stats turns to finish');
      await new Promise(resolve => setTimeout(resolve, 15));
    }
  };
  try {
    const thread = await manager.createThread({ agent: 'pi', cwd: projectDir });

    await manager.startTurn(thread.id, { text: 'trigger-bg-turn' });
    await waitUntil(() => {
      const events = manager.listEvents(thread.id, 0);
      const starts = events.filter(e => e.type === 'turn.started');
      if (starts.length < 2) return false;
      return starts.every(start => events.some(e => e.turnId === start.turnId && e.type === 'turn.done'))
        && store.getThread(thread.id)?.status === 'idle';
    });

    const events = manager.listEvents(thread.id, 0);
    const starts = events.filter(e => e.type === 'turn.started');
    assert.equal(starts.length, 2);

    const manualStart = starts.find(e => e.data.source !== 'background');
    const bgStart = starts.find(e => e.data.source === 'background');
    assert.ok(manualStart?.turnId, 'expected manual turn.started event');
    assert.ok(bgStart?.turnId, 'expected background turn.started event');
    assert.notEqual(manualStart.turnId, bgStart.turnId);

    const textFor = (turnId: string) => events
      .filter(e => e.turnId === turnId && e.type === 'message.delta')
      .map(e => String(e.data.text ?? ''))
      .join('');
    assert.equal(textFor(manualStart.turnId), 'initial turn done');
    assert.equal(textFor(bgStart.turnId), 'background auto-continuation update');

    const manualDone = events.find(e => e.turnId === manualStart.turnId && e.type === 'turn.done');
    const bgDone = events.find(e => e.turnId === bgStart.turnId && e.type === 'turn.done');
    assert.equal(manualDone?.data.stopReason, 'end_turn');
    assert.equal(bgDone?.data.stopReason, 'end_turn');

    const manualUsage = events.find(e => e.turnId === manualStart.turnId && e.type === 'usage.updated');
    const bgUsage = events.find(e => e.turnId === bgStart.turnId && e.type === 'usage.updated');
    assert.deepEqual(manualUsage?.data, { used: 1200, size: 200000, cost: { amount: 0.02, currency: 'USD' } });
    assert.deepEqual(bgUsage?.data, { used: 1200, size: 200000, cost: { amount: 0.02, currency: 'USD' } });
    assert.equal(store.getThread(thread.id)?.status, 'idle');
  } finally {
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

const waitUntil = async (condition: () => boolean, label = 'condition') => {
  const deadline = Date.now() + 8000;
  while (!condition()) {
    if (Date.now() > deadline) throw new Error(`timed out waiting for ${label}`);
    await new Promise(resolve => setTimeout(resolve, 15));
  }
};

test('Pi sees pending input until the final queue item is withdrawn or delivered', { timeout: 10_000 }, async () => {
  const dir = mkdtempSync(join(tmpdir(), 'pi-waiting-'));
  const store = new Store(dir);
  const log = join(dir, 'queue-path');
  const adapter = new PiRpcAdapter([process.execPath, fixture], { FAKE_PI_QUEUE_LOG: log });
  const manager = new ThreadManager(store, new Map([['pi', adapter]]), [dir], new AttachmentStore(dir));
  try {
    const { id } = await manager.createThread({ agent: 'pi', cwd: dir });
    await manager.startTurn(id, { text: 'first' });
    await waitUntil(() => existsSync(log + '1'), 'first statistics request');
    const marker = readFileSync(log + '1', 'utf8');
    assert.ok(marker);
    assert.equal(existsSync(marker), false);
    const enqueue = async (text: string) => {
      const result = await manager.startTurn(id, { text, queue: true, fromUser: true });
      assert.ok('queued' in result);
      assert.equal(existsSync(marker), true);
      return result.id;
    };
    const first = await enqueue('edit me');
    const last = await enqueue('take back');
    manager.removeQueued(id, first);
    assert.equal(existsSync(marker), true);
    manager.removeQueued(id, last);
    assert.equal(existsSync(marker), false);
    await enqueue('delivered');
    writeFileSync(log + '1.release', '');
    await waitUntil(() => existsSync(log + '2'), 'queued statistics request');
    const events = () => manager.listEvents(id, 0);
    assert.ok(events().some(e => e.type === 'message.delta' && String(e.data.text).includes('delivered')));
    assert.equal(existsSync(marker), true);
    writeFileSync(log + '2.release', '');
    await waitUntil(() => store.getThread(id)?.status === 'idle', 'delivery settled');
    assert.equal(existsSync(marker), false);
    assert.equal(events().filter(e => e.type === 'turn.done').length, 2);
  } finally {
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

for (const { source, keepQueue, reject = '', bound = true } of [
  { source: 'extension', keepQueue: false },
  { source: 'prompt', keepQueue: false },
  { source: 'extension', keepQueue: true },
  { source: 'extension', keepQueue: false, reject: 'catalog' },
  { source: 'extension', keepQueue: false, reject: 'pause' },
  { source: 'extension', keepQueue: false, reject: 'binding' },
  { source: 'extension', keepQueue: false, reject: 'readback' },
  { source: 'extension', keepQueue: false, bound: false },
]) {
  test(`Pi settlement with ${bound ? source : 'no binding'} and ${keepQueue ? 'keepQueue' : 'Stop'}${reject && ' after rejected ' + reject}`, { timeout: 10_000 }, async () => {
    const dir = mkdtempSync(join(tmpdir(), 'pi-stop-'));
    const log = join(dir, 'stats');
    const sessionFile = join(dir, 'session.jsonl');
    const key = piSessionKey(sessionFile);
    const bridge = join(dir, key + '.json');
    const binding = { schemaVersion: 'loopx_pi_goal_bridge_v0', sessionKey: key, goalId: 'docs', autoResume: true };
    if (bound) writeFileSync(bridge, JSON.stringify(binding));
    const store = new Store(dir);
    const adapter = new PiRpcAdapter([process.execPath, fixture], {
      LOOPX_PI_STATE_DIR: dir, FAKE_PI_SESSION_FILE: sessionFile, FAKE_PI_BRIDGE_FILE: bridge,
      FAKE_PI_QUEUE_LOG: log, FAKE_PI_LOOPX_SOURCE: source, FAKE_PI_REJECT_STOP: reject,
    });
    const manager = new ThreadManager(store, new Map([['pi', adapter]]), [dir], new AttachmentStore(dir));
    try {
      const { id } = await manager.createThread({ agent: 'pi', cwd: dir });
      await manager.startTurn(id, { text: 'first' });
      await waitUntil(() => existsSync(log + '1'), 'waiting on stats after agent_settled');
      const marker = readFileSync(log + '1', 'utf8');
      const queued = await manager.startTurn(id, { text: 'queued', queue: true, fromUser: true });
      assert.ok('queued' in queued);
      if (reject) {
        // Exercise an unreadable binding before discovery and a malformed
        // readback after a successful command acknowledgement.
        if (reject === 'binding') {
          rmSync(bridge);
          mkdirSync(bridge);
        }
        await assert.rejects(manager.cancelTurn(id), /unavailable/);
        if (reject === 'binding' || reject === 'readback') {
          rmSync(bridge, { recursive: true });
          writeFileSync(bridge, JSON.stringify(binding));
        }
        const [restored] = manager.threadView(id).queued;
        assert.equal(restored?.id, queued.id);
        assert.ok(restored?.error);
        assert.equal(existsSync(log + '.pause'), reject === 'pause' || reject === 'readback');
        assert.equal(existsSync(marker), true);
        writeFileSync(log + '1.release', '');
        await waitUntil(() => store.getThread(id)?.status === 'idle', 'failed Stop returned');
        assert.equal(existsSync(marker), true);
      }
      assert.deepEqual((await manager.cancelTurn(id, { keepQueue })).dropped, keepQueue ? [] : ['queued']);
      const pause = bound && !keepQueue && source === 'extension';
      if (reject) assert.deepEqual(manager.threadView(id).queued, []);
      assert.equal(existsSync(log + '.pause'), pause);
      if (pause) assert.equal(readFileSync(log + '.pause', 'utf8'), 'true');
      assert.equal(existsSync(bridge), bound);
      if (bound) assert.deepEqual(JSON.parse(readFileSync(bridge, 'utf8')), pause
        ? { ...binding, autoResume: false, pauseReason: 'explicit_pause' } : binding);
      writeFileSync(log + '1.release', '');
      if (keepQueue) {
        await waitUntil(() => existsSync(log + '2'), 'queued turn');
        assert.equal(existsSync(marker), true);
        writeFileSync(log + '2.release', '');
      }
      await waitUntil(() => store.getThread(id)?.status === 'idle', 'settlement');
      assert.equal(existsSync(marker), false);
      assert.equal(manager.listEvents(id, 0).filter(e => e.type === 'turn.started').length, keepQueue ? 2 : 1);
    } finally {
      writeFileSync(log + '1.release', '');
      await manager.shutdown();
      store.close();
      rmSync(dir, { recursive: true, force: true });
    }
  });
}

for (const overlap of ['admission', 'context'] as const) {
  test(`queued guidance survives Pi continuation during ${overlap} lookup`, { timeout: 12_000 }, async () => {
    const dir = mkdtempSync(join(tmpdir(), 'pi-queue-'));
    const store = new Store(dir);
    const adapter = new PiRpcAdapter([process.execPath, fixture], { FAKE_PI_STATS_DELAY_MS: '90' });
    const manager = new ThreadManager(store, new Map([['pi', adapter]]), [dir], new AttachmentStore(dir));
    try {
      const { id } = await manager.createThread({ agent: 'pi', cwd: dir });
      const events = () => manager.listEvents(id, 0);
      const background = () => events().filter(e => e.type === 'turn.started' && e.data.source === 'background');
      let preparing = false;
      let overlapped = false;
      const hold = async (stage: string) => {
        if (!preparing || stage !== overlap || overlapped) return;
        await waitUntil(() => background().length === 2, 'native continuation');
        overlapped = true;
      };
      manager.loopx = {
        binding: () => null, info: () => null, refuse: () => null,
        requireOrdinaryTurn: () => hold('admission'),
        context: async () => { await hold('context'); return ''; },
      };
      await manager.startTurn(id, { text: 'trigger-double-bg-turn' });
      const queued = await manager.startTurn(id, { text: 'use sample B', queue: true, fromUser: true });
      assert.ok('queued' in queued);
      preparing = true;
      await waitUntil(() => overlapped, 'guidance preparation overlapping a background turn');
      const sid = store.getThread(id)?.agentSessionId;
      assert.ok(sid);
      writeFileSync(join(dir, 'bg-turn2-release'), 'done');
      await waitUntil(() => events().some(e => e.type === 'turn.error') ||
        (store.getThread(id)?.status === 'idle' && events().filter(e => e.type === 'turn.done').length === 4) ||
        manager.threadView(id).queued.some(q => q.error), 'guidance completion');
      assert.deepEqual(events().filter(e => e.type === 'turn.error'), []);
      assert.equal(manager.threadView(id).queued.length, 0);
      assert.equal(store.getThread(id)?.agentSessionId, sid);
      assert.equal(events().filter(e => e.type === 'turn.done').length, 4);
      const reply = events().filter(e => e.type === 'message.delta' && String(e.data.text).includes('use sample B'));
      assert.equal(reply.length, 1);
      assert.ok(!background().some(turn => turn.turnId === reply[0].turnId));
    } finally {
      await manager.shutdown();
      store.close();
      rmSync(dir, { recursive: true, force: true });
    }
  });
}

test('back-to-back Pi background turns with delayed stats keep thread running until last turn finishes', { timeout: 10_000 }, async () => {
  const dir = mkdtempSync(join(tmpdir(), 'pi-thread-double-bg-'));
  const projectDir = join(dir, 'work');
  const dataDir = join(dir, 'data');
  mkdirSync(projectDir, { recursive: true });
  mkdirSync(dataDir, { recursive: true });

  const store = new Store(dataDir);
  const adapter = new PiRpcAdapter([process.execPath, fixture], {
    FAKE_PI_STATS_DELAY_MS: '180',
  });
  const manager = new ThreadManager(store, new Map([['pi', adapter]]), [projectDir], new AttachmentStore(dataDir));
  try {
    const thread = await manager.createThread({ agent: 'pi', cwd: projectDir });

    await manager.startTurn(thread.id, { text: 'trigger-double-bg-turn' });
    // Wait until bg1 finishes (including delayed stats) while bg2 is already running and held by bg-turn2-release.
    await waitUntil(() => {
      const events = manager.listEvents(thread.id, 0);
      const bgStarts = events.filter(e => e.type === 'turn.started' && e.data.source === 'background');
      if (bgStarts.length < 2) return false;
      const bg1 = bgStarts[0];
      return events.some(e => e.turnId === bg1.turnId && e.type === 'turn.done')
        && events.some(e => e.turnId === bg1.turnId && e.type === 'usage.updated');
    }, 'bg1 turn.done while bg2 in flight');

    const eventsMid = manager.listEvents(thread.id, 0);
    const bgStartsMid = eventsMid.filter(e => e.type === 'turn.started' && e.data.source === 'background');
    const bg2Mid = bgStartsMid[1];
    assert.ok(!eventsMid.some(e => e.turnId === bg2Mid.turnId && e.type === 'turn.done'));
    assert.equal(store.getThread(thread.id)?.status, 'running');
    await new Promise(resolve => setTimeout(resolve, 40));
    assert.equal(store.getThread(thread.id)?.status, 'running');

    writeFileSync(join(projectDir, 'bg-turn2-release'), 'done');

    await waitUntil(() => {
      const events = manager.listEvents(thread.id, 0);
      const starts = events.filter(e => e.type === 'turn.started');
      return starts.length === 3
        && starts.every(start => events.some(e => e.turnId === start.turnId && e.type === 'turn.done'))
        && store.getThread(thread.id)?.status === 'idle';
    }, 'all three turns done and thread idle');

    const events = manager.listEvents(thread.id, 0);
    const starts = events.filter(e => e.type === 'turn.started');
    assert.equal(starts.length, 3);
    const bgStarts = starts.filter(e => e.data.source === 'background');
    assert.equal(bgStarts.length, 2);
    const textFor = (turnId: string) => events
      .filter(e => e.turnId === turnId && e.type === 'message.delta')
      .map(e => String(e.data.text ?? ''))
      .join('');
    assert.equal(textFor(starts[0].turnId!), 'initial turn done');
    assert.equal(textFor(bgStarts[0].turnId!), 'bg turn 1 update');
    assert.equal(textFor(bgStarts[1].turnId!), 'bg turn 2 in flight');
    assert.equal(store.getThread(thread.id)?.status, 'idle');
  } finally {
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

test('cancelTurn clears an idle handled slash command awaiting get_state without rejecting the next prompt', { timeout: 10_000 }, async () => {
  const dir = mkdtempSync(join(tmpdir(), 'pi-handled-cancel-'));
  const projectDir = join(dir, 'work');
  const dataDir = join(dir, 'data');
  mkdirSync(projectDir, { recursive: true });
  mkdirSync(dataDir, { recursive: true });

  const store = new Store(dataDir);
  const adapter = new PiRpcAdapter([process.execPath, fixture], {
    FAKE_PI_GET_STATE_DELAY_MS: '350',
  });
  const manager = new ThreadManager(store, new Map([['pi', adapter]]), [projectDir], new AttachmentStore(dataDir));
  try {
    const thread = await manager.createThread({ agent: 'pi', cwd: projectDir });

    await manager.startTurn(thread.id, { text: '/handled-noop' });
    // Wait long enough for /handled-noop RPC response to start the delayed get_state probe (350ms).
    await new Promise(resolve => setTimeout(resolve, 60));

    const cancelStartedAt = Date.now();
    await manager.cancelTurn(thread.id);
    const cancelElapsedMs = Date.now() - cancelStartedAt;
    assert.ok(cancelElapsedMs < 250, `expected cancelTurn to clear without waiting for 350ms get_state, took ${cancelElapsedMs}ms`);
    await waitUntil(() => store.getThread(thread.id)?.status === 'idle', 'cancelled handled turn idle');

    // Immediately starting the next prompt must succeed instead of rejecting with "a turn is already running",
    // and the late get_state reply from the cancelled probe must not finish the new turn.
    await manager.startTurn(thread.id, { text: 'follow-up after stop' });
    await new Promise(resolve => setTimeout(resolve, 400));
    await waitUntil(() => {
      const events = manager.listEvents(thread.id, 0);
      const starts = events.filter(e => e.type === 'turn.started');
      return starts.length === 2
        && starts.every(start => events.some(e => e.turnId === start.turnId && e.type === 'turn.done'))
        && store.getThread(thread.id)?.status === 'idle';
    }, 'second turn done after late get_state');

    const events = manager.listEvents(thread.id, 0);
    const starts = events.filter(e => e.type === 'turn.started');
    assert.equal(starts.length, 2);
    const firstDone = events.find(e => e.turnId === starts[0].turnId && e.type === 'turn.done');
    const secondDone = events.find(e => e.turnId === starts[1].turnId && e.type === 'turn.done');
    assert.equal(firstDone?.data.stopReason, 'cancelled');
    assert.equal(secondDone?.data.stopReason, 'end_turn');
  } finally {
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

for (const command of ['/handled-streaming', '/handled-queued', '/handled-early-ack']) {
  test(`stopping ${command} keeps a busy probe and its native follow-up in one turn`, { timeout: 10_000 }, async () => {
    const dir = mkdtempSync(join(tmpdir(), 'pi-busy-stop-'));
    const store = new Store(dir);
    const adapter = new PiRpcAdapter([process.execPath, fixture]);
    const manager = new ThreadManager(store, new Map([['pi', adapter]]), [dir], new AttachmentStore(dir));
    try {
      const thread = await manager.createThread({ agent: 'pi', cwd: dir });
      const events = () => manager.listEvents(thread.id, 0);
      await manager.startTurn(thread.id, { text: command });
      await waitUntil(() => existsSync(join(dir, 'probe-ready')), 'pending state probe');
      const stopped = manager.cancelTurn(thread.id);
      await waitUntil(() => events().some(e => e.type === 'turn.done' || (e.type === 'turn.phase' && e.data.phase === 'model_request')), 'busy reply');
      writeFileSync(join(dir, 'release-native-start'), '');
      await stopped;
      await waitUntil(() => store.getThread(thread.id)?.status === 'idle', 'native cancellation');
      const starts = events().filter(e => e.type === 'turn.started');
      assert.equal(starts.length, 1);
      const done = events().filter(e => e.type === 'turn.done');
      assert.deepEqual(done.map(e => [e.turnId, e.data.stopReason]), [[starts[0].turnId, 'cancelled']]);
      assert.ok(events().some(e => e.turnId === starts[0].turnId && e.type === 'message.delta' && e.data.text === 'in flight'));
    } finally {
      await manager.shutdown();
      store.close();
      rmSync(dir, { recursive: true, force: true });
    }
  });
}
