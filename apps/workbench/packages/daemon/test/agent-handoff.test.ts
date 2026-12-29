import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { appendFileSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { createServer, type Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import { setTimeout as delay } from 'node:timers/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { test, type TestContext } from 'node:test';
import { fileURLToPath } from 'node:url';
import { codexWakeStopped } from '../src/adapters/loopx/attached-sessions.js';
import { PiRpcAdapter, piSessionKey } from '../src/adapters/pi.js';
import { AgyAdapter } from '../src/adapters/agy.js';
import { LoopxService } from '../src/adapters/loopx/service.js';
import { sessionCommand } from '../src/adapters/loopx/session-reader.js';
import { AttachmentStore } from '../src/attachments.js';
import { createHttpServer } from '../src/http.js';
import { LinkTokens } from '../src/link-tokens.js';
import { LocalSessions } from '../src/local-sessions.js';
import { Scheduler } from '../src/scheduler.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { runningThreadCount } from '../src/workbench-lifecycle.js';
import { Workdirs } from '../src/workdirs.js';

const sessionId = 'source-chapter';
const receiver = 'd'.repeat(32);
const model = 'example';
const effort = 'high';
const listen = async (s: Server) => {
  await new Promise<void>(resolve => s.listen(0, '127.0.0.1', resolve));
  return new URL(`http://127.0.0.1:${(s.address() as AddressInfo).port}`);
};

async function setup(t: TestContext, host: 'agy' | 'pi' = 'agy') {
  const dir = realpathSync(mkdtempSync(join(tmpdir(), 'agent-handoff-')));
  const pi = host === 'pi';
  const logs = pi ? join(dir, 'sessions', 'book') : join(dir, 'brain', sessionId, '.system_generated', 'logs');
  mkdirSync(logs, { recursive: true });
  const source = join(logs, pi ? 'book_' + sessionId + '.jsonl' : 'transcript.jsonl');
  const row = { session_id: pi ? piSessionKey(source) : sessionId, host_surface: host, agent_id: 'writer', goal_id: 'book' };
  const pause = (patch: object = {}) => writeFileSync(join(dir, row.session_id + '.json'), JSON.stringify({
    schemaVersion: 'loopx_pi_goal_bridge_v0', goalId: 'book', agentId: 'writer', directory: dir, sessionKey: row.session_id,
    autoResume: false, terminal: false, pauseReason: 'explicit_pause', generation: 7, pendingWake: null, ...patch,
  }));
  const record = (value: object) => appendFileSync(source, JSON.stringify(value) + '\n');
  const append = (content: string) => record(pi
    ? { type: 'message', id: randomUUID(), parentId: 'final', message: { role: 'assistant', stopReason: 'stop', content } }
    : { type: 'PLANNER_RESPONSE', content });
  if (pi) {
    pause();
    record({ type: 'session', id: sessionId, version: 3, cwd: dir });
    record({ type: 'message', id: 'request', parentId: null, message: { role: 'user', content: 'Review chapter' } });
    record({ type: 'message', id: 'abandoned', parentId: 'request', message: { role: 'assistant', stopReason: 'stop', content: 'Unrelated' } });
    record({ type: 'message', id: 'tool', parentId: 'request', message: { role: 'toolResult', content: 'Output' } });
    record({ type: 'message', id: 'final', parentId: 'tool', message: { role: 'assistant', stopReason: 'stop',
      content: [{ type: 'thinking', text: 'Hidden' }, { type: 'text', text: 'Found typos' }, { type: 'image', text: 'Image' }] } });
    record({ type: 'message', id: 'failure', parentId: 'final', message: { role: 'assistant', stopReason: 'error', content: 'Transient' } });
    record({ type: 'model_change', id: 'change', parentId: 'failure' });
  } else {
    record({ type: 'USER_INPUT', content: 'Review chapter' });
    append('Found typos');
  }
  const registry = join(dir, 'registry.global.json');
  writeFileSync(registry, JSON.stringify({ goals: [{ id: 'book', repo: dir, attachment: row }] }));
  const registryGoal = () => JSON.parse(readFileSync(registry, 'utf8')).goals[0];
  const patchGoal = (patch: object) => writeFileSync(registry, JSON.stringify({ goals: [{ ...registryGoal(), ...patch }] }));
  const facts = {
    duringRead: undefined as (() => void) | undefined,
    interruptReader: false, queued: undefined as Record<string, unknown> | undefined, wrongReceipt: false,
    guardReading: false, readingConditions: [] as unknown[], changeReader: false,
    transfer: false, dropTransfer: false, transfers: 0, reconnects: 0, rejectReconnect: false, denyTransfer: false, codexQuotaError: '',
    dropPreparation: '' as string | Record<string, unknown>,
    lookup: '', preparationIds: [] as string[], selectorWait: undefined as Promise<void> | undefined, selectorStatus: 0, state: pi ? 'unknown' : 'idle', reason: pi ? 'unsupported_host' : '', repause: false, clash: false, peerState: '', peerAfter: '', peerDrift: false, incomplete: false, read: true, late: false, changedModel: false,
    paused: undefined as boolean | undefined, laterTurn: false, unknownWake: false, guarded: false, conditions: [] as string[], onPrepare: undefined as (() => void) | undefined, onEnable: undefined as (() => void) | undefined,
    enableFailure: 0, noReadback: false, afterReleaseRead: undefined as (() => void) | undefined, reread: false, subscription: '', denySlot: false, createConflict: '', driftSlot: false, native: true, preflight: 'eligible', prepares: 0, failReadback: false, lostAck: false, enables: 0, opens: 0, turns: 0, instance: 'edition', actor: 'writer' };
  const target: Record<string, any> = { updated_at: 'verified', last_activity_at: new Date(Date.now() - 5_000).toISOString(), goal_id: 'book', managed_agent_id: 'writer', channel_id: 'agent.writer', session_id: receiver,
    goal_instance_id: 'edition', session_mode: 'managed_runtime', agent_id: 'codex', executor_endpoint_id: 'codex',
    agent_model_id: model, agent_reasoning_effort: effort, active_turn_id: null, last_error_code: null, status: 'ready', continue_goal: false };
  const activityReads: Array<string | null> = [];
  const submitted = new Map<string, string>();
  const messages: { turn_id: string; role: string; text: string }[] = [];
  const core = createServer(async (req, res) => {
    const { pathname: path, searchParams } = new URL(req.url!, 'http://localhost');
    const ok = (result: object) => res.end(JSON.stringify({ ok: true, ...result }));
    const released = registryGoal().released;
    const peers = facts.peerState ? [{ ...row, host_surface: 'codex-app', session_id: 'prior-edition' }] : [];
    const peerBindings = peers.map(p => ({ ...p, thread_id: facts.peerDrift ? 'unrelated' : p.session_id }));
    const peerActivity = peers.map(p => ({ ...p, state: (released && facts.peerAfter) || facts.peerState }));
    let raw = '';
    for await (const chunk of req) raw += chunk;
    const body = raw ? JSON.parse(raw) : null;
    switch (path) {
      case '/api/chat/todo/handoff':
        assert.equal(req.method, 'GET');
        assert.deepEqual(Object.fromEntries(searchParams), { ...row, goal_instance_id: 'edition' });
        facts.duringRead?.();
        return ok({ goal_id: 'book', agent_id: facts.actor, goal_instance_id: 'edition',
          provider_revision: 'snapshot', claimed_count: 1, preview: { todo_id: 'todo_a', failed_attempt_count: 1 } });
      case '/api/attached-sessions':
        return ok({ managed_upstream_complete: !facts.incomplete, managed_upstream_sessions: [],
          bindings: released && !facts.failReadback ? peers : facts.clash ? [row, { ...row, session_id: 'sibling' }] : [row, ...peers] });
      case '/status.json':
        return ok({ run_history: { goals: [{ id: 'book', status: 'active', activation_state: 'active', registry_member: true,
          coordination: { registered_agents: ['writer'], thread_agent_bindings: released ? peerBindings : [{ ...row, thread_id: row.session_id }, ...peerBindings] },
          host_thread_activity: { schema_version: 'loopx_host_thread_activity_v0', completeness: 'complete',
            observed_at: new Date().toISOString(), threads: released ? peerActivity : [{ ...row, state: facts.state, reason: facts.reason }, ...peerActivity] } }] } });
      case '/api/chat/capabilities':
        return ok({ adapters: [{ agent_id: 'codex', adapter_kind: 'codex_app_server', available: true, tool_calls: true, trust_scope: 'read_only',
          managed_session_supported: true, source: 'builtin', managed_handoff_supported: facts.transfer,
          managed_handoff_permission: 'workspace_write', managed_handoff_permissions: ['workspace_write'],
          ...(facts.guardReading && { supports_turn_precondition: true }) },
          ...(facts.transfer ? [{ agent_id: 'agy-cli', oar_runtime_id: 'antigravity', source: 'builtin_oar', adapter_kind: 'oar_runtime',
            available: false, unavailable_reason: 'oar_read_only_unavailable', managed_unrestricted_available: !facts.denyTransfer, tool_calls: true,
            managed_handoff_permission: 'unrestricted_explicit', managed_handoff_permissions: ['unrestricted_explicit'],
            managed_session_supported: true, managed_handoff_supported: true, trust_scope: 'unrestricted_native' }] : [])] });
      case '/api/chat/managed-subscriptions':
        return facts.subscription ? ok({ slots: [facts.subscription] }) : res.writeHead(404).end();
      case '/api/chat/agent-model-options':
        return ok({ agent_id: 'codex', supported: true, model: { options: [{ value: model, reasoning_efforts: [effort] }] } });
      case '/api/chat/sessions':
        if (!body) {
          const selected = searchParams.get('session_id');
          activityReads.push(selected);
          if (selected) await facts.selectorWait;
          if (selected && facts.selectorStatus) return res.writeHead(facts.selectorStatus).end();
        }
        if (!body) return ok({ schema_version: 'loopx_chat_session_list_v1', goal_id: 'book', managed_agent_id: 'writer',
          goal_instance_id: facts.instance, sessions: facts.opens ? [target] : [] });
        if (facts.createConflict) return res.writeHead(409).end(JSON.stringify({ error_code: facts.createConflict }));
        if (facts.denySlot) return res.writeHead(424).end(JSON.stringify({ error_code: 'model_auth_unavailable' }));
        facts.opens++;
        if (body.subscription_slot) Object.assign(target, { subscription_slot: body.subscription_slot });
        assert.deepEqual(body, { goal_id: 'book', mode: 'new', managed_agent_id: 'writer', agent_id: 'codex',
          if_no_managed_session: { goal_instance_id: 'edition', ...(facts.subscription ? {} : { subscription_slot: null }) },
          agent_model_id: model, agent_reasoning_effort: effort,
          ...(facts.subscription ? { subscription_slot: facts.subscription } : {}) });
        return ok({ schema_version: 'loopx_chat_session_v1', session_id: receiver, session: target, resumed: false,
          goal_id: 'book', agent_id: 'codex', agent_model_id: model });
      case '/api/chat/sessions/' + receiver: {
        const key = searchParams.get('client_turn_id');
        const match = key && submitted.get(key);
        if (key && !match) return res.writeHead(400).end();
        const selected = match && facts.lookup !== 'missing' ? {
          turn_id: facts.lookup === 'mismatch' ? '0'.repeat(32) : match, terminal: facts.lookup !== 'running',
        } : undefined;
        return ok({ schema_version: 'loopx_chat_store_v1', active_turn: key ? null : facts.queued ?? null, selected_turn: selected,
          messages: key ? messages.filter(m => m.turn_id === match)
            .map(m => facts.lookup === 'edited' ? { ...m, text: 'Another message' } : m)
            : facts.laterTurn ? [...messages, { role: 'agent', turn_id: 'other', text: 'Next answer' }] : messages,
          session: { ...target, continue_goal: target.continue_goal || undefined, ...(facts.driftSlot ? { subscription_slot: 'foreign' } : {}), managed_agent_id: facts.actor, agent_model_id: facts.changedModel ? 'substitution' : target.agent_model_id } });
      }
      case '/api/chat/sessions/' + receiver + '/managed-handoff':
        assert.equal(released, facts.codexQuotaError ? undefined : true);
        assert.equal(target.continue_goal, false);
        if (body.reconnect_after_turn_id !== undefined) {
          assert.equal(target.agent_id, 'agy-cli');
          assert.deepEqual(body, { goal_id: 'book', goal_instance_id: 'edition', managed_agent_id: 'writer',
            from_executor: 'agy-cli', executor: 'agy-cli', agent_model_id: 'carbon', agent_reasoning_effort: 'medium',
            if_permission_mode: 'unrestricted_explicit', confirm_unrestricted: true, if_session_updated_at: 'new-stamp',
            reconnect_after_turn_id: facts.preparationIds[0],
            ...(facts.codexQuotaError && { failed_read_client_turn_id: [...submitted.keys()][0] }) });
          if (facts.rejectReconnect) return res.writeHead(400).end();
          facts.reconnects++;
          Object.assign(target, { managed_permission: { required_mode: 'unrestricted_explicit', adapter_mode: 'unrestricted_explicit' } });
          return ok({ session: target });
        }
        assert.equal(target.agent_id, 'codex');
        assert.equal(facts.turns, facts.reread ? 2 : 1);
        assert.equal(facts.prepares, facts.reread ? 2 : 1);
        assert.deepEqual(body, { goal_id: 'book', goal_instance_id: 'edition', managed_agent_id: 'writer',
          from_executor: 'codex', executor: 'agy-cli', agent_model_id: 'carbon',
          agent_reasoning_effort: 'medium', if_permission_mode: 'unrestricted_explicit', confirm_unrestricted: true,
          if_session_updated_at: facts.codexQuotaError ? target.updated_at : (facts.reread ? 'verified-again' : 'verified') });
        facts.transfers++;
        Object.assign(target, { agent_id: 'agy-cli', executor_endpoint_id: 'agy-cli', agent_model_id: 'carbon',
          agent_reasoning_effort: 'medium', updated_at: 'new-stamp', last_error_code: null, subscription_slot: undefined,
          managed_permission: { required_mode: 'unrestricted_explicit', adapter_mode: 'unrestricted_explicit' } });
        if (facts.dropTransfer) return res.writeHead(503).end();
        return ok({ session: target });
      case '/api/chat/sessions/' + receiver + '/native-turn':
        if (released && !body && facts.noReadback) return res.writeHead(503).end();
        if (released && !body) facts.afterReleaseRead?.();
        if (body?.prepare_continuation) {
          assert.deepEqual(body, { agent_id: 'writer', prepare_continuation: true });
          assert.equal(target.continue_goal, false);
          facts.prepares++;
          facts.onPrepare?.();
          return ok({ ...(facts.guarded && { can_guard_launch: true }), session_id: receiver, managed_agent_id: 'writer', continuation: { state: facts.preflight } });
        }
        if (body) {
          facts.onEnable?.();
          if (body.if_session_updated_at !== undefined) {
            facts.conditions.push(body.if_session_updated_at);
            if (!facts.guarded || target.updated_at !== body.if_session_updated_at) return res.writeHead(409).end();
          }
          assert.deepEqual(body, { agent_id: 'writer', continue_goal: true,
            ...(body.if_session_updated_at !== undefined && { if_session_updated_at: target.updated_at }) });
          assert.equal(released, true);
          if (facts.enableFailure) return res.writeHead(facts.enableFailure).end();
          facts.enables++;
          target.continue_goal = true;
          if (facts.lostAck) return res.writeHead(503).end();
        }
        return ok({ available: facts.native, can_prepare_continuation: true, session_id: receiver, managed_agent_id: 'writer',
          continuation_paused: facts.paused, continue_goal: facts.unknownWake ? undefined : target.continue_goal });
      case '/api/chat/sessions/' + receiver + '/turns': {
        facts.readingConditions.push(body.if_session_updated_at);
        if (facts.changeReader) target.updated_at = 'switched';
        if (body.if_session_updated_at !== undefined && body.if_session_updated_at !== target.updated_at) {
          return res.writeHead(409, { 'Content-Type': 'application/json' }).end(JSON.stringify({
            error: 'Session changed', turn_replay_safe: true, delivery_state: 'not_delivered',
          }));
        }
        if (facts.dropPreparation === 'refused') {
          return res.writeHead(400, { 'Content-Type': 'application/json' }).end(JSON.stringify({
            ok: false, error: 'Goal temporarily unavailable', turn_replay_safe: true, delivery_state: 'not_delivered',
          }));
        }
        const turn_id = body.resume_queued_turn_id ?? randomUUID().replaceAll('-', '');
        if (facts.queued) {
          assert.equal(body.resume_queued_turn_id, facts.queued.turn_id);
          assert.equal(body.client_turn_id, facts.queued.client_turn_id);
          assert.equal(body.message, facts.queued.message);
          assert.equal(body.if_session_updated_at, target.updated_at);
          if (facts.wrongReceipt) return ok({ session_id: receiver, turn_id, created: true });
          facts.queued = undefined;
          Object.assign(target, { active_turn_id: null, last_error_code: null, status: 'ready' });
        } else {
          assert.equal(body.resume_queued_turn_id, undefined);
          facts.turns++;
          if (facts.interruptReader && target.agent_id === 'agy-cli') {
            facts.queued = { turn_id, session_id: receiver, client_turn_id: body.client_turn_id, message: body.message,
              status: 'queued', origin: 'web', delta_count: 0, started_at: null, completed_at: null, first_event_at: null,
              upstream_turn_id: null, error: null, error_code: null, response: null };
            Object.assign(target, { status: 'busy', active_turn_id: turn_id, updated_at: 'queued',
              adapter_kind: 'oar_runtime', resumable: true, last_error_code: 'resume_failed' });
            messages.push({ turn_id, role: 'user', text: body.message });
            return res.writeHead(424).end(JSON.stringify({ error_code: 'resume_failed' }));
          }
        }
        if (facts.codexQuotaError && target.agent_id === 'codex') {
          target.last_error_code = facts.codexQuotaError;
          target.updated_at = 'quota-blocked';
          facts.preparationIds.push(turn_id);
          submitted.set(body.client_turn_id, turn_id);
          messages.push({ turn_id, role: 'user', text: body.message }, { turn_id, role: 'error', text: 'No response' });
          return ok({ session_id: receiver, turn_id });
        }
        if (target.agent_id === 'agy-cli') target.updated_at = 'agy-read-stamp';
        if (facts.guarded && facts.reread) target.updated_at = 'verified-again';
        facts.preparationIds.push(turn_id);
        assert.equal(released, facts.reread ? true : undefined);
        assert.doesNotMatch(body.message, /Review chapter|Found typos|Final copy/);
        const match = /'session' '([^']+)' read_slice (\d+)\n/.exec(body.message)!;
        const page = await sessionCommand([match[1], 'read_slice', match[2]]);
        assert.equal(page.operation, 'read_slice');
        assert.equal(page.receiver, receiver);
        assert.equal(page.session_id, sessionId);
        if (pi) {
          assert.equal(page.text, facts.reread ? 'Latest revision' : 'Found typos');
          assert.equal(page.events, facts.reread ? 3 : 2);
          assert.equal(page.turn, 1);
          if (facts.repause) pause({ generation: 9 });
        }
        const text = facts.read ? 'Read it\nHANDOFF_READ ' + page.read_ref : 'I promise I read it';
        submitted.set(body.client_turn_id, turn_id);
        if (!body.resume_queued_turn_id) messages.push({ turn_id, role: 'user', text: body.message });
        messages.push({ turn_id, role: 'agent', text });
        if (facts.dropPreparation === 'disconnect') return res.destroy();
        if (facts.dropPreparation === 'unavailable') return res.writeHead(503).end();
        if (typeof facts.dropPreparation === 'object') return res.writeHead(503).end(JSON.stringify(facts.dropPreparation));
        if (facts.late) append('Final copy');
        return ok({ session_id: receiver, turn_id, created: !body.resume_queued_turn_id });
      }
      default: return res.writeHead(404).end();
    }
  });
  const rpc = join(dir, 'agy-rpc.jsonl');
  const adapter = pi ? new PiRpcAdapter([process.execPath], { PI_CODING_AGENT_DIR: dir, LOOPX_PI_STATE_DIR: dir })
    : new AgyAdapter([process.execPath, fileURLToPath(new URL('./fixtures/fake-agy.mjs', import.meta.url))], {
    LOOPX_WORKBENCH_AGY_HOME: dir, LOOPX_WORKBENCH_ACP_SCHEDULE_IDLE_MS: '40',
    FAKE_AGY_RPC_LOG: rpc, FAKE_AGY_SCHEDULE_WAIT_MS: '60000',
  });
  adapter.getSession = async id => ({ id, cwd: dir, title: 'Chapter', updatedAt: new Date(Date.now() - 7 * 86400_000).toISOString() });
  if (pi) adapter.loadHistory = async () => [];
  else adapter.loadHistory = async () => { throw new Error('must not materialize the transcript'); };
  const adapters = new Map([[host, adapter]]);
  const dirs = new Workdirs([dir], null);
  const store = new Store(dir);
  const manager = new ThreadManager(store, adapters, dirs, new AttachmentStore(dir));
  const cli = { command: [process.execPath, fileURLToPath(new URL('./fixtures/fake-loopx.mjs', import.meta.url))], registry };
  const deps = { dataDir: dir, adapters, dirs, cli, core: await listen(core) };
  const service = new LoopxService(deps);
  service.attach(manager);
  manager.loopx = service;
  const linkTokens = new LinkTokens(dir);
  const link = (await linkTokens.issue()).token;
  const token = randomUUID();
  const localSessions = new LocalSessions({ adapters, workdirs: () => [dir], importedSessions: () => new Map(), instances: () => [] });
  const server = createHttpServer({ manager, token, linkTokens, webDir: null, version: 'test', loopx: service, localSessions });
  const stream = () => fetch(new URL('/api/stream', url), { headers: { Authorization: 'Bearer ' + token } });
  const url = await listen(server);
  t.after(async () => {
    server.close();
    core.close();
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  });
  await service.lookup().bindings();
  await service.syncSessions([{ agent: host, sessionId, cwd: dir, updatedAt: null,
    loopx: { basis: 'core', goalId: 'book', source: host, goalTitle: 'Book', agentId: 'writer' } }]);
  const thread = manager.threadOfSession(host, sessionId)!;
  const call = async (body?: object, kind = 'agent-handoff', auth = token, transfer = body && 'destination' in body && body.destination !== undefined) => {
    const path = `/api/loopx/${kind}/${thread.id}` + (transfer ? '/managed-handoff' : '');
    const res = await fetch(new URL(path, url), {
      headers: { Authorization: 'Bearer ' + auth, 'Content-Type': 'application/json' },
      ...(body ? { method: 'POST', body: JSON.stringify(body) } : {}),
    });
    return { status: res.status, ...await res.json() as any };
  };
  const claims = (revision: string, auth = token) => fetch(new URL(
    '/api/loopx/agent-handoff/' + thread.id + '/managed-handoff?' + new URLSearchParams({ revision }), url),
    { headers: { Authorization: 'Bearer ' + auth } });
  const selection = async () => {
    const preview = await call();
    assert.equal(preview.status, 200, preview.error);
    assert.equal(preview.agentId, 'writer');
    return { revision: preview.revision, model, effort };
  };
  return { stream, activityReads, call, claims, selection, append, source, pause, facts, registryGoal, patchGoal, link, manager, service, thread, store, deps, target, messages, rpc };
}

for (const host of ['agy', 'pi'] as const) test(host + ': only the reviewed source can read task continuity', async t => {
  const { selection, claims, facts, link, append, pause, registryGoal } = await setup(t, host);
  const { revision } = await selection();
  assert.equal((await claims(revision, link)).status, 403);
  const response = await claims(revision);
  assert.equal(response.status, 200);
  assert.deepEqual((await response.json()).preview, { todo_id: 'todo_a', failed_attempt_count: 1 });
  facts.actor = 'other';
  assert.equal((await claims(revision)).status, 409);
  facts.actor = 'writer';
  facts.duringRead = () => host === 'pi' ? pause({ generation: 8 }) : append('A newer outcome');
  assert.equal((await claims(revision)).status, 409);
  facts.duringRead = undefined;
  assert.equal((await claims(revision)).status, 409);
  assert.equal(facts.opens + facts.prepares + facts.turns + facts.transfers + facts.enables, 0);
  assert.ok(!registryGoal().released);
});

test('a Core attachment is a pointer, including after viewing, searching, syncing and reading a newer host message', async t => {
  const { call, append, manager, thread, store, link } = await setup(t);
  assert.equal((await call(undefined, 'agent-handoff', link)).status, 403);
  const read = (query: object) => call(query, 'session-reader');
  assert.equal((await read({ operation: 'locate', path: 'another' })).status, 409);
  const original = await read({ operation: 'timeline' });
  assert.equal(original.hits[0].preview, 'Found typos');
  append('Final copy');
  assert.equal((await read({ operation: 'read_slice', event: 2, revision: original.revision })).code, 'handoff_changed');
  assert.equal((await read({ operation: 'search', text: 'final' })).hits[0].preview, 'Final copy');
  assert.equal((await manager.syncThread(thread.id)).added, 0);
  assert.equal(store.listEventsOfType(thread.id, 'turn.started').length, 0);
});

test('recency follows host activity until cutover and only the exact receiver afterward, without opening the thread', async t => {
  const { call, selection, manager, service, thread, store, target, facts } = await setup(t);
  assert.ok(Date.parse(thread.updatedAt) < Date.now() - 6 * 86400_000);
  const tick = (ms: number) => new Date(Date.now() - ms).toISOString();
  const host = tick(60_000);
  const scan = (updatedAt: string) => service.syncSessions([{ agent: 'agy', sessionId, updatedAt,
    loopx: { basis: 'core', goalId: 'book', source: 'agy', goalTitle: 'Book', agentId: 'writer' } }]);
  const latest = () => manager.listThreads()[0]!;
  await scan(host);
  assert.equal(latest().updatedAt, host);
  await scan(tick(120_000));
  assert.equal(latest().updatedAt, host);
  assert.equal((await call(await selection())).handoff.phase, 'completed');
  assert.equal(latest().updatedAt, target.last_activity_at);
  const before = latest().updatedAt;
  target.last_activity_at = tick(1_000);
  facts.instance = 'other-edition';
  await scan(tick(0));
  assert.equal(latest().updatedAt, before);
  facts.instance = 'edition';
  target.session_id = 'f'.repeat(32);
  await scan(tick(0));
  assert.equal(latest().updatedAt, before);
  target.session_id = receiver;
  await service.syncSessions([]);
  assert.equal(latest().updatedAt, target.last_activity_at);
  assert.equal(store.listEventsOfType(thread.id, 'turn.started').length, 0);
  assert.equal(manager.listThreads().length, 1);
});

test('live sidebars share pinned activity reads and the last disconnect stops them', async t => {
  // Construct and dispose the manager under the same clock. A mocked
  // clearInterval cannot cancel an already-running native quota watcher.
  t.mock.timers.enable({ apis: ['setInterval'] });
  const { call, selection, manager, service, target, activityReads, store, thread } = await setup(t);
  assert.equal((await call(await selection())).handoff.phase, 'completed');
  const observed = () => manager.listThreads().find(row => row.id === thread.id)!.updatedAt;
  const verify = async () => {
    for (let i = 0; i < 100 && observed() !== target.last_activity_at; i++) await delay(10);
    assert.equal(observed(), target.last_activity_at);
  };
  activityReads.length = 0;
  const now = Date.now();
  target.last_activity_at = new Date(now - 2000).toISOString();
  const first = service.watchManagedActivity();
  const second = service.watchManagedActivity();
  await verify();
  assert.deepEqual(activityReads, [receiver]);
  first();
  target.last_activity_at = new Date(now - 1000).toISOString();
  t.mock.timers.tick(30_000);
  await verify();
  assert.deepEqual(activityReads, [receiver, receiver]);
  second();
  const before = observed();
  target.last_activity_at = new Date(now).toISOString();
  t.mock.timers.tick(90_000);
  await delay(40);
  assert.equal(observed(), before);
  assert.equal(activityReads.length, 2);
  assert.equal(store.listEventsOfType(thread.id, 'turn.started').length, 0);
});

test('a discovery scan joining a sidebar tick retains its own older Core fallback', async t => {
  const { call, selection, facts, service, activityReads, manager, target, thread } = await setup(t);
  assert.equal((await call(await selection())).handoff.phase, 'completed');
  for (const status of [400, 403]) {
    activityReads.length = 0;
    facts.selectorStatus = status;
    let release!: () => void;
    facts.selectorWait = new Promise<void>(resolve => { release = resolve; });
    const stop = service.watchManagedActivity();
    try {
      for (let i = 0; i < 100 && !activityReads.length; i++) await delay(10);
      assert.deepEqual(activityReads, [receiver]);
      target.last_activity_at = new Date(Date.now() - 1000).toISOString();
      const scan = service.syncSessions([]);
      release();
      await scan;
      assert.equal(activityReads.filter(row => row === null).length, status === 400 ? 1 : 0);
      if (status === 400) {
        assert.equal(manager.listThreads().find(row => row.id === thread.id)?.updatedAt, target.last_activity_at);
      }
    } finally { release(); stop(); }
  }
});

test('the sidebar stream never turns a rejected selector into a directory scan', async t => {
  const { call, selection, stream, facts, service, activityReads } = await setup(t);
  assert.equal((await call(await selection())).handoff.phase, 'completed');
  activityReads.length = 0;
  facts.selectorStatus = 400;
  const view = await stream();
  try {
    assert.equal(view.status, 200);
    for (let i = 0; i < 100 && !activityReads.length; i++) await delay(10);
    await delay(40);
    assert.deepEqual(activityReads, [receiver]);
    await service.syncSessions([]);
    assert.deepEqual(activityReads, [receiver, receiver, null], 'the regular scan retains older Core compatibility');
    facts.selectorStatus = 403;
    await service.syncSessions([]);
    assert.deepEqual(activityReads, [receiver, receiver, null, receiver], 'refusal never widens a read');
  } finally { await view.body?.cancel(); }
});

test('no receiver is created when the source has no answer or a partial final record', async t => {
  const { call, selection, source, facts, registryGoal } = await setup(t);
  writeFileSync(source, JSON.stringify({ type: 'USER_INPUT', content: 'First question' }) + '\n');
  assert.equal((await call(await selection())).code, 'handoff_original');
  appendFileSync(source, '{"type":"PLANNER_RESPONSE"');
  assert.equal((await call(await selection())).code, 'handoff_original');
  assert.equal(facts.opens, 0);
  assert.equal(registryGoal().released, undefined);
});

test('an old import timestamp may be corrected backwards, never an authored Workbench turn', async t => {
  const { manager, store, thread } = await setup(t);
  const observed = new Date(Date.now() - 86400_000).toISOString();
  const legacy = { hubTurnAt: thread.createdAt, externalAt: thread.createdAt };
  store.updateThread(thread.id, legacy, { activityAt: thread.createdAt });
  manager.observeActivity(thread.id, observed);
  assert.equal(manager.threadView(thread.id).updatedAt, observed);
  store.updateThread(thread.id, legacy, { activityAt: thread.createdAt });
  store.appendEvent(thread.id, randomUUID(), 'turn.started', { text: 'Workbench message' });
  manager.observeActivity(thread.id, observed);
  assert.equal(manager.threadView(thread.id).updatedAt, thread.createdAt);
});

test('only a fresh, unique, idle source and a catalog selection may open a receiver', async t => {
  const { call, facts, registryGoal, selection, append } = await setup(t);
  const input = await selection();
  facts.state = 'turn_open';
  assert.equal((await call(input)).code, 'handoff_busy');
  facts.state = 'unknown';
  assert.equal((await call(input)).code, 'handoff_busy');
  facts.state = 'idle';
  facts.clash = true;
  assert.equal((await call(input)).code, 'handoff_binding');
  facts.clash = false;
  facts.incomplete = true;
  assert.equal((await call(input)).code, 'handoff_incomplete');
  facts.incomplete = false;
  assert.equal((await call({ ...input, model: 'unavailable' })).code, 'handoff_selection');
  assert.equal((await call({ ...input, agentId: 'replacement' })).code, 'handoff_selection');
  append('Final copy');
  assert.equal((await call(input)).code, 'handoff_changed');
  assert.equal(facts.opens, 0);
  assert.equal(registryGoal().released, undefined);
});

test('an archived peer on a different host is preserved, while ambiguity or live peers prevent handoff', async t => {
  const { call, selection, facts, registryGoal } = await setup(t);
  const input = await selection();
  for (const state of ['turn_open', 'idle', 'unknown']) {
    facts.peerState = state;
    assert.equal((await call(input)).code, 'handoff_binding');
  }
  facts.peerState = 'archived';
  facts.peerDrift = true;
  assert.equal((await call(input)).code, 'handoff_binding');
  assert.equal(facts.opens, 0);
  facts.peerDrift = false;
  const done = await call(input);
  assert.equal(done.handoff?.phase, 'completed');
  assert.equal(done.handoff.source.sessionId, sessionId);
  assert.equal(registryGoal().calls, 1);
  assert.equal(facts.enables, 1);
});

test('an archived peer becoming live at cutover blocks activation without creating another receiver', async t => {
  const { call, selection, facts } = await setup(t);
  facts.peerState = 'archived';
  const input = await selection();
  facts.peerAfter = 'turn_open';
  assert.equal((await call(input)).code, 'handoff_binding');
  assert.equal(facts.enables, 0);
  facts.peerAfter = 'archived';
  assert.equal((await call(input)).handoff.phase, 'completed');
  assert.equal(facts.opens, 1);
  assert.equal(facts.enables, 1);
});

test('a refused preparation allows a newer source revision on the same receiver', async t => {
  const { call, selection, append, service, thread, facts, registryGoal, manager, deps } = await setup(t);
  const original = await selection();
  facts.dropPreparation = 'refused';
  assert.equal((await call(original)).status, 502);
  assert.equal(registryGoal().released, undefined);
  const pending = service.binding(thread.id)!.handoff!;
  assert.equal(pending.turnId, undefined);
  assert.deepEqual([facts.opens, facts.turns, facts.enables], [1, 0, 0]);
  append('New source revision');
  facts.dropPreparation = '';
  const restarted = new LoopxService(deps);
  manager.loopx = restarted;
  const revision = (await restarted.handoffs.preview(manager, thread.id)).revision!;
  assert.notEqual(revision, original.revision);
  const { handoff } = await restarted.handoffs.apply(manager, thread.id, { ...original, revision });
  assert.equal(handoff.sessionId, pending.sessionId);
  assert.equal(handoff.phase, 'completed');
  assert.equal(handoff.turnId, facts.preparationIds[0]);
  assert.deepEqual([facts.opens, facts.turns, facts.enables], [1, 1, 1]);
});

for (const [loss, response] of Object.entries({
  disconnect: 'disconnect', unavailable: 'unavailable',
  'replay only': { ok: false, error_code: 'chat_turn_acceptance_unavailable', turn_replay_safe: true },
  'delivery only': { ok: false, delivery_state: 'not_delivered' },
  contradiction: { ok: true, turn_replay_safe: true, delivery_state: 'not_delivered' },
})) {
  test('reconcile an unacknowledged preparation before replacing its client ID after restart: ' + loss, async t => {
    const { call, selection, append, manager, service, thread, deps, facts, registryGoal } = await setup(t);
    facts.dropPreparation = response;
    const original = await selection();
    assert.equal((await call(original)).status, 502);
    const pending = service.binding(thread.id)!.handoff!;
    assert.equal(pending.turnId, undefined);
    assert.ok(pending.promptDigest);
    // A refusal on retry says nothing about the earlier lost response.
    facts.dropPreparation = 'refused';
    assert.equal((await call(original)).status, 502);
    assert.equal(service.binding(thread.id)?.handoff?.promptDigest, pending.promptDigest);
    facts.dropPreparation = '';
    append('New source revision');
    const restarted = new LoopxService(deps);
    manager.loopx = restarted;
    const fresh = { ...original, revision: (await restarted.handoffs.preview(manager, thread.id)).revision! };
    assert.notEqual(fresh.revision, original.revision);
    for (const hold of ['missing', 'running', 'mismatch', 'edited']) {
      facts.lookup = hold;
      await assert.rejects(restarted.handoffs.apply(manager, thread.id, fresh), /pending/);
      assert.equal(restarted.binding(thread.id)?.handoff?.clientTurnId, pending.clientTurnId);
      assert.equal(facts.turns, 1);
      assert.equal(registryGoal().released, undefined);
    }
    facts.lookup = '';
    const { handoff } = await restarted.handoffs.apply(manager, thread.id, fresh);
    assert.deepEqual(handoff.priorPreparationTurnIds, [facts.preparationIds[0]]);
    assert.equal(handoff.turnId, facts.preparationIds[1]);
    assert.deepEqual([facts.opens, facts.turns, facts.enables], [1, 2, 1]);
  });
}

test('a fresh read after missing proof cannot supersede a later receiver turn', async t => {
  const { facts, call, selection, registryGoal, thread, service, target, messages } = await setup(t);
  Object.assign(facts, { read: false, guardReading: true });
  const input = await selection();
  assert.equal((await call(input)).code, 'handoff_unread');
  const before = service.binding(thread.id)!.handoff!;
  assert.deepEqual(before.priorPreparationTurnIds, [facts.preparationIds[0]]);

  facts.read = true;
  const turn_id = randomUUID().replaceAll('-', '');
  messages.push({ turn_id, role: 'user', text: 'Check the new draft' }, { turn_id, role: 'agent', text: 'Checked' });
  target.updated_at = 'newer-turn';
  const retry = await call(input);
  assert.equal(retry.status, 409);
  assert.equal(retry.code, 'handoff_receiver');
  assert.deepEqual(service.binding(thread.id)!.handoff, before);
  assert.deepEqual([facts.opens, facts.turns, facts.prepares, facts.enables], [1, 1, 0, 0]);
  assert.equal(registryGoal().released, undefined);
  assert.equal(target.continue_goal, false);
});

test('read proof, native eligibility and fresh source are required before retiring the exact writer', async t => {
  const { call, selection, facts, registryGoal, manager, thread, deps } = await setup(t);
  const first = await selection();
  facts.read = false;
  assert.equal((await call(first)).code, 'handoff_unread');
  facts.read = true;
  facts.late = true;
  assert.equal((await call(first)).code, 'handoff_changed');
  facts.late = false;
  const fresh = await selection();
  facts.native = false;
  assert.equal((await call(fresh)).code, 'handoff_receiver');
  assert.equal(registryGoal().released, undefined);
  facts.native = true;
  const results = await Promise.all([call(fresh), call(fresh)]);
  assert.deepEqual(results.map(r => r.status).sort(), [200, 409]);
  assert.equal(facts.opens, 1);
  assert.equal(facts.turns, 3);
  assert.equal(registryGoal().calls, 1);
  assert.equal((await call(fresh)).handoff.sessionId, receiver);
  const restarted = new LoopxService(deps);
  manager.loopx = restarted;
  assert.equal((await restarted.handoffs.apply(manager, thread.id, fresh)).handoff.phase, 'completed');
  assert.equal(registryGoal().calls, 1);
  await assert.rejects(manager.startTurn(thread.id, { text: 'duplicate' }), /handoff/);
  await assert.rejects(manager.deleteThread(thread.id), /original/);
});

test('lifecycle holds idle source threads only while the handoff request is in flight', async t => {
  const { service, manager, thread, selection, facts, call } = await setup(t);
  const input = await selection();
  const running = () => runningThreadCount(manager, service.handoffs);
  facts.preflight = 'workspace_required';
  const apply = service.handoffs.apply(manager, thread.id, input);
  const visible = () => manager.listThreads().find(row => row.id === thread.id)?.loopx?.handoffInProgress;
  const during = running();
  const active = visible();
  await assert.rejects(apply);
  assert.equal(active, true);
  assert.equal(visible(), undefined);
  assert.equal(during, 1);
  assert.equal(running(), 0);
  facts.preflight = 'scheduled';
  assert.equal((await call(input)).handoff.phase, 'completed');
  assert.equal(service.handoffLocked(thread.id), true);
  assert.equal(visible(), undefined);
  assert.equal(running(), 0);
});

test('a blocked preflight leaves the old wakes intact and reuses the proof after recovery', async t => {
  const { call, facts, registryGoal, selection } = await setup(t);
  const input = await selection();
  facts.preflight = 'workspace_required';
  assert.equal((await call(input)).code, 'handoff_prepare');
  assert.equal(registryGoal().released, undefined);
  assert.equal(facts.enables, 0);
  facts.preflight = 'scheduled';
  assert.equal((await call(input)).handoff.phase, 'completed');
  assert.equal(facts.prepares, 2);
  assert.equal(facts.turns, 1);
  assert.equal(facts.enables, 1);
});

test('activate the exact receiver by default, preserving a long minimum and a later manual stop', async t => {
  const { call, facts, target, patchGoal, selection } = await setup(t);
  const next = Date.now() + 720 * 60_000;
  const cadence = { min_interval_minutes: 720, enabled: true, pre_model_admission: 'managed_turn_only',
    enforcement: 'managed_turn_atomic_admission_and_schedule_recommendation',
    eligibility: { eligible_now: false, next_eligible_at_ms: next } };
  patchGoal({ cadence });
  assert.deepEqual((await call()).cadence, { minIntervalMinutes: 720, eligibleNow: false, nextEligibleAtMs: next });
  const input = await selection();
  patchGoal({ cadence: { ...cadence, pre_model_admission: 'not_qualified' } });
  assert.equal((await call(input)).code, 'handoff_cadence');
  assert.equal(facts.opens, 0);
  patchGoal({ cadence });
  assert.equal((await call(input)).handoff.autoContinue, true);
  assert.equal(target.continue_goal, true);
  assert.equal(facts.turns, 1); // Only the read, no forced work during cooldown.
  target.continue_goal = false;
  assert.equal((await call(input)).handoff.phase, 'completed');
  assert.equal(facts.enables, 1);
  assert.equal(target.continue_goal, false);
  assert.equal((await call()).cadence.minIntervalMinutes, 720);
});


test('a guarded handoff enables the verified receiver once and preserves a later pause', async t => {
  const { call, selection, facts, target } = await setup(t);
  facts.guarded = true;
  const input = await selection();
  const verified = target.updated_at;
  const { handoff } = await call(input);
  assert.equal(handoff.phase, 'completed');
  assert.equal(handoff.autoContinue, true);
  assert.deepEqual(facts.conditions, [verified]);
  target.continue_goal = false;
  target.updated_at = 'paused';
  assert.equal((await call(input)).handoff.phase, 'completed');
  assert.equal(target.continue_goal, false);
  assert.equal(facts.enables, 1);
});

for (const timing of ['preparation', 'release', 'write', 'recovery']) {
  test('a newer receiver pause wins during guarded handoff ' + timing, async t => {
    const { call, selection, facts, target, registryGoal, thread, manager, deps } = await setup(t, 'pi');
    const input = await selection();
    const verified = target.updated_at;
    facts.guarded = true;
    const pause = () => { target.updated_at = 'paused'; };
    if (timing === 'preparation') facts.onPrepare = pause;
    if (timing === 'release') facts.afterReleaseRead = pause;
    if (timing === 'write') facts.onEnable = pause;
    if (timing === 'recovery') {
      facts.lostAck = true;
      assert.equal((await call(input)).status, 502);
      assert.equal(target.continue_goal, true);
      target.continue_goal = false;
      pause();
      facts.lostAck = false;
    }
    const recovered = timing === 'recovery' ? new LoopxService(deps) : null;
    if (recovered) manager.loopx = recovered;
    const { handoff } = recovered ? await recovered.handoffs.apply(manager, thread.id, input) : await call(input);
    assert.equal(handoff?.phase, 'completed');
    assert.equal(handoff.autoContinue, false);
    assert.equal(target.continue_goal, false);
    assert.equal(registryGoal().released, true);
    assert.equal(facts.opens, 1);
    assert.equal(facts.turns, 1);
    assert.equal(facts.enables, timing === 'recovery' ? 1 : 0);
    assert.deepEqual(facts.conditions, ['write', 'recovery'].includes(timing) ? [verified] : []);
  });
}

test('a transient failure cannot drop the receiver guard or promote a pause to launch permission', async t => {
  const { call, selection, target, facts, service, thread } = await setup(t);
  facts.guarded = true;
  const input = await selection();
  facts.enableFailure = 409;
  assert.ok((await call(input)).status >= 400);
  assert.equal(service.binding(thread.id)?.handoff?.phase, 'activating');
  facts.enableFailure = 0;
  facts.guarded = false;
  assert.equal((await call(input)).code, 'handoff_receiver');
  assert.deepEqual(facts.conditions, ['verified']);
  facts.guarded = true;
  target.updated_at = 'paused';
  assert.equal((await call(input)).handoff.autoContinue, false);
  assert.equal(facts.enables, 0);
});

for (const paused of [true, false]) {
  test('a fresh Pi proof keeps a separate pause across retries: ' + paused, async t => {
    const { call, selection, facts, append, target } = await setup(t, 'pi');
    facts.guarded = true;
    facts.enableFailure = 503;
    assert.ok((await call(await selection())).status >= 400);
    if (paused) target.updated_at = 'paused';
    facts.enableFailure = 0;
    facts.reread = true;
    append('Latest revision');
    const { handoff } = await call(await selection());
    assert.equal(handoff.phase, 'completed');
    assert.equal(handoff.autoContinue, !paused);
    assert.equal(target.continue_goal, !paused);
    assert.deepEqual(facts.conditions, paused ? ['verified'] : ['verified', 'verified-again']);
    assert.deepEqual([facts.opens, facts.turns], [1, 2]);
  });
}

test('a guarded handoff keeps the source fenced while the wake is unknown', async t => {
  const { call, selection, target, facts, service, thread } = await setup(t);
  facts.guarded = true;
  const input = await selection();
  facts.onEnable = () => { target.updated_at = 'paused'; facts.unknownWake = true; };
  assert.ok((await call(input)).status >= 400);
  assert.equal(service.binding(thread.id)?.handoff?.phase, 'activating');
  facts.unknownWake = false;
  assert.equal((await call(input)).handoff.autoContinue, false);
  assert.equal(facts.enables, 0);
  assert.deepEqual(facts.conditions, ['verified']);
});

test('a guarded handoff respects a pause before the proof is visible', async t => {
  const { call, selection, facts, target } = await setup(t);
  facts.guarded = true;
  facts.paused = true;
  const result = await call(await selection());
  assert.equal(result.handoff?.phase, 'completed');
  assert.equal(result.handoff?.autoContinue, false);
  assert.equal(target.continue_goal, false);
  assert.equal(facts.enables, 0);
});

test('a guarded handoff recognizes a resumed idle receiver without a pause', async t => {
  const { call, selection, facts, target } = await setup(t);
  facts.guarded = true;
  facts.paused = false;
  facts.afterReleaseRead = () => { target.updated_at = 'restored'; };
  assert.equal((await call(await selection())).handoff?.autoContinue, true);
  assert.deepEqual(facts.conditions, ['restored']);
});

test('a guarded handoff recovers a lost enable followed by work and a pause', async t => {
  const { call, selection, facts, target } = await setup(t);
  const input = await selection();
  facts.guarded = true;
  facts.lostAck = true;
  assert.equal((await call(input)).status, 502);
  facts.laterTurn = true;
  facts.paused = true;
  target.continue_goal = false;
  target.updated_at = 'paused';
  const result = await call(input);
  assert.equal(result.handoff?.phase, 'completed');
  assert.equal(result.handoff?.autoContinue, false);
  assert.equal(facts.enables, 1);
});

test('a guarded handoff refuses an undated receiver before release', async t => {
  const { call, selection, facts, target, registryGoal } = await setup(t);
  facts.guarded = true;
  target.updated_at = '';
  assert.equal((await call(await selection())).code, 'handoff_receiver');
  assert.equal(facts.enables, 0);
  assert.notEqual(registryGoal().released, true);
});

test('explicit opt-out still stops the source and never enables managed continuation', async t => {
  const { call, facts, target, selection, registryGoal } = await setup(t);
  const input = await selection();
  assert.equal((await call({ ...input, autoContinue: 'false' })).code, 'handoff_selection');
  assert.equal((await call({ ...input, autoContinue: false })).handoff.autoContinue, false);
  assert.equal(registryGoal().released, true);
  assert.equal(facts.prepares, 0);
  assert.equal(facts.enables, 0);
  assert.equal(target.continue_goal, false);
});

test('lost activation acknowledgement can resume across restart, even after the first native Turn starts', async t => {
  const { call, selection, facts, target, service, thread, manager, deps, registryGoal } = await setup(t);
  const input = await selection();
  facts.lostAck = true;
  assert.equal((await call(input)).status, 502);
  assert.equal((await call()).handoff.phase, 'activating');
  assert.equal(service.handoffLocked(thread.id), true);
  assert.equal((await call({ ...input, autoContinue: false })).code, 'handoff_selection');
  const restarted = new LoopxService(deps);
  manager.loopx = restarted;
  target.status = 'busy';
  facts.native = false;
  assert.equal((await restarted.handoffs.apply(manager, thread.id, input)).handoff.phase, 'completed');
  assert.equal(target.continue_goal, true);
  assert.equal(registryGoal().calls, 1);
  assert.deepEqual([facts.opens, facts.turns, facts.enables], [1, 1, 1]);
});

test('changed Goal lifetime, model and registered Agent cannot be adopted', async t => {
  const { call, facts, selection, registryGoal, target } = await setup(t);
  const input = await selection();
  facts.changedModel = true;
  assert.equal((await call(input)).code, 'handoff_receiver');
  facts.changedModel = false;
  facts.actor = 'other';
  assert.equal((await call(input)).code, 'handoff_receiver');
  facts.instance = 'recreated';
  assert.equal((await call(input)).code, 'handoff_binding');
  assert.equal(facts.turns, 0);
  facts.instance = 'edition';
  target.continue_goal = true;
  assert.equal((await call(input)).code, 'handoff_receiver');
  assert.equal(facts.turns, 0);
  assert.equal(registryGoal().released, undefined);
});

test('interrupted readback resumes the release with no second receiver or model turn', async t => {
  const { call, facts, selection, service, thread, registryGoal } = await setup(t);
  const input = await selection();
  facts.failReadback = true;
  assert.equal((await call(input)).code, 'handoff_release');
  assert.equal(service.binding(thread.id)?.handoff?.phase, 'releasing');
  assert.equal(service.handoffLocked(thread.id), true);
  assert.equal(registryGoal().released, true);
  facts.failReadback = false;
  assert.equal((await call(input)).handoff.phase, 'completed');
  assert.equal(facts.turns, 1);
  assert.equal(facts.opens, 1);
});

for (const kind of ['PLANNER_RESPONSE', 'TOOL_RESULT']) {
  test('an append during interrupted release requires fresh proof on the same fenced receiver: ' + kind, async t => {
    const { call, facts, selection, thread, registryGoal, source, manager, deps, target } = await setup(t);
    const input = await selection();
    facts.failReadback = true;
    assert.equal((await call(input)).code, 'handoff_release');
    assert.equal(registryGoal().released, true);
    facts.failReadback = false;
    facts.reread = true;
    appendFileSync(source, JSON.stringify({ type: kind, content: 'Revision after release' }) + '\n');
    const restarted = new LoopxService(deps);
    manager.loopx = restarted;
    const apply = (revision: string) => restarted.handoffs.apply(manager, thread.id, { ...input, revision });
    const fresh = await restarted.handoffs.preview(manager, thread.id);
    assert.notEqual(fresh.revision, input.revision);
    await assert.rejects(apply(input.revision), /changed/);
    assert.equal(facts.turns, 1);
    facts.read = false;
    await assert.rejects(apply(fresh.revision!), /unread/);
    assert.equal(restarted.handoffLocked(thread.id), true);
    assert.equal(restarted.binding(thread.id)?.handoff?.phase, 'releasing');
    assert.equal(target.continue_goal, false);
    assert.deepEqual([facts.opens, facts.turns, facts.enables], [1, 2, 0]);
    facts.read = true;
    const result = await apply(fresh.revision!);
    assert.equal(result.handoff.phase, 'completed');
    assert.equal(result.handoff.sessionId, receiver);
    assert.equal(result.handoff.revision, fresh.revision);
    assert.deepEqual(result.handoff.priorPreparationTurnIds, facts.preparationIds.slice(0, 2));
    assert.equal(result.handoff.turnId, facts.preparationIds[2]);
    assert.deepEqual(new LoopxService(deps).binding(thread.id)?.handoff?.priorPreparationTurnIds, facts.preparationIds.slice(0, 2));
    assert.deepEqual([facts.opens, facts.turns, facts.enables], [1, 3, 1]);
    // Replay checks host cleanup again (including a loaded watchdog), but cannot remove a binding twice.
    assert.deepEqual([registryGoal().calls, registryGoal().writes], [2, 1]);
  });
}

test('stop only the source wakes after reading, persist the stops and refuse rearming through old controls', async t => {
  const { call, selection, facts, thread, store, manager, deps } = await setup(t);
  const scheduler = new Scheduler(store, manager, deps.adapters);
  t.after(() => scheduler.dispose());
  const id = thread.id;
  const task = { mode: 'same', agent: 'agy', threadId: id, cron: '0 12 * * *', prompt: 'Review again' };
  await assert.rejects(scheduler.create(task), /普通对话/);
  const other = await scheduler.create({ ...task, mode: 'new', threadId: null, cwd: thread.cwd });
  // Simulate an older daemon's binding. It cannot be created through the current API.
  const original = { ...store.getSchedule(other.id)!, id: 'old-loop-schedule', mode: 'same' as const, threadId: id };
  store.createSchedule(original);
  const watch = { origin: 'user', agent: 'agy', nextCheckAt: '2099-01-01T00:00:00Z' };
  store.saveHubSetting('handover.resumes', { [id]: watch, sibling: watch });
  manager.autoHandover.setOverride(id, true);
  assert.deepEqual((await call()).continuation, { hostWake: true, parked: false, schedules: 1, autoHandover: true, resume: true });
  const input = await selection();
  facts.read = false;
  assert.equal((await call(input)).code, 'handoff_unread');
  assert.equal(store.getSchedule(original.id)?.enabled, true);
  assert.ok(manager.quotaResume.view(id));
  assert.equal(manager.autoHandover.view(id).enabled, true);
  facts.read = true;
  assert.equal((await call(input)).handoff.phase, 'completed');
  assert.ok(!store.getSchedule(original.id));
  assert.equal(store.getSchedule(other.id)?.enabled, true);
  assert.equal(manager.quotaResume.view(id), null);
  assert.ok(manager.quotaResume.view('sibling'));
  assert.equal(manager.autoHandover.view(id).override, false);
  assert.throws(() => manager.autoHandover.setOverride(id, null), /handoff/);
  await assert.rejects(scheduler.create(task), /handoff/);
  await assert.rejects(scheduler.update(other.id, { mode: 'same', threadId: id, enabled: true }), /handoff/);
  assert.equal(store.getSchedule(other.id)?.threadId, null);
});

test('a nominally successful unbind with surviving wake-ups stays fenced and retries on the same reader', async t => {
  const { call, selection, patchGoal, service, thread, facts } = await setup(t);
  const input = await selection();
  for (const fault of ['hookLeft', ...(process.platform === 'darwin' ? ['stillLoaded', 'plistLeft'] : [])]) {
    patchGoal({ [fault]: true });
    assert.equal((await call(input)).code, 'handoff_continuation');
    assert.equal(service.binding(thread.id)?.handoff?.phase, 'releasing');
    assert.equal(service.handoffLocked(thread.id), true);
    patchGoal({ [fault]: false });
  }
  assert.equal((await call(input)).handoff.phase, 'completed');
  assert.equal(facts.turns, 1);
  assert.equal(facts.opens, 1);
});

test('Codex host automation status is read only, exact to the session and required when installed', t => {
  const home = mkdtempSync(join(tmpdir(), 'wake-test-'));
  t.after(() => rmSync(home, { recursive: true, force: true }));
  assert.equal(codexWakeStopped(home, sessionId), true);
  mkdirSync(join(home, 'automations', 'sample'), { recursive: true });
  assert.equal(codexWakeStopped(home, sessionId), false);
  mkdirSync(join(home, 'sqlite'));
  const db = new DatabaseSync(join(home, 'sqlite', 'codex.db'));
  try {
    assert.equal(codexWakeStopped(home, sessionId), false);
    db.exec("CREATE TABLE automations(target_thread_id TEXT, status TEXT); INSERT INTO automations VALUES ('sibling', 'ACTIVE')");
    assert.equal(codexWakeStopped(home, sessionId), true);
    db.prepare("INSERT INTO automations VALUES (?, 'ACTIVE')").run(sessionId);
    assert.equal(codexWakeStopped(home, sessionId), false);
    assert.equal(db.prepare('SELECT status FROM automations WHERE target_thread_id = ?').get(sessionId)?.status, 'ACTIVE');
    db.prepare("UPDATE automations SET status = 'PAUSED' WHERE target_thread_id = ?").run(sessionId);
    assert.equal(codexWakeStopped(home, sessionId), true);
  } finally { db.close(); }
});

test('an in-flight quota lookup cannot rearm the source after ownership changed', async t => {
  const { call, selection, manager, thread, store } = await setup(t);
  const failed = randomUUID();
  store.appendEvent(thread.id, failed, 'turn.started', { text: 'Edit' });
  store.appendEvent(thread.id, failed, 'turn.error', { code: 'plan_exhausted' });
  let answer!: () => void;
  const delayed = new Promise<never>((_, reject) => { answer = () => reject(new Error('quota unavailable')); });
  const quota = t.mock.method(manager, 'agentQuota', () => delayed);
  const pending = manager.setResume(thread.id, true);
  assert.equal(quota.mock.callCount(), 1);
  assert.equal((await call(await selection())).handoff.phase, 'completed');
  answer();
  await assert.rejects(pending, /handoff/);
  assert.equal(manager.quotaResume.view(thread.id), null);
});

test('an idle AGY thread can still hold a native timer and must acknowledge its cancellation before detach', async t => {
  const { call, selection, manager, service, rpc, thread, facts, registryGoal } = await setup(t);
  t.mock.method(service, 'context', async () => '');
  const started = await manager.startTurn(thread.id, { text: 'schedule-wait', fromUser: true });
  assert.ok('turnId' in started);
  const deadline = Date.now() + 10_000;
  while (!manager.handoffIdle(thread.id) && Date.now() < deadline) await delay(15);
  const cancellations = () => readFileSync(rpc, 'utf8').trim().split('\n').map(line => JSON.parse(line))
    .filter(msg => msg.method === 'session/cancel').map(msg => msg.params.sessionId);
  assert.equal(manager.threadView(thread.id).status, 'idle');
  assert.equal((await call()).continuation.parked, true);
  const input = await selection();
  facts.read = false;
  assert.equal((await call(input)).code, 'handoff_unread');
  assert.deepEqual(cancellations(), []);
  assert.equal(registryGoal().released, undefined);
  facts.read = true;
  assert.equal((await call(input)).handoff.phase, 'completed');
  assert.deepEqual(cancellations(), [sessionId]);
  assert.equal(manager.handoffContinuation(thread.id).parked, false);
});

for (const definitive of [true, false]) {
  test('only a pre-creation member conflict releases the creating checkpoint: ' + definitive, async t => {
    const { call, selection, facts, registryGoal } = await setup(t);
    const input = await selection();
    facts.createConflict = definitive ? 'managed_session_conflict' : 'unknown_conflict';
    const first = await call(input);
    assert.ok(first.status >= 400);
    if (definitive) assert.equal(first.code, 'handoff_conflict');
    assert.equal((await call()).handoff?.phase, definitive ? undefined : 'creating');
    assert.equal(facts.opens + facts.turns + facts.enables, 0);
    assert.equal(registryGoal().released, undefined);
    facts.createConflict = '';
    const retry = await call(input);
    if (definitive) assert.equal(retry.handoff.phase, 'completed');
    else assert.equal(retry.code, 'handoff_conflict');
    assert.equal(facts.opens, Number(definitive));
  });
}

test('an explicit native subscription survives retries and must match before any read or detachment', async t => {
  const { call, selection, facts, registryGoal } = await setup(t);
  const stale = { ...await selection(), subscriptionSlot: 'worker' };
  assert.equal((await call(stale)).code, 'handoff_subscription');
  facts.subscription = 'worker';
  assert.deepEqual((await call()).subscriptionSlots, ['worker']);
  facts.denySlot = true;
  assert.equal((await call(stale)).code, 'handoff_subscription');
  assert.equal((await call()).handoff, undefined);
  assert.equal(facts.opens, 0);
  facts.denySlot = false;
  facts.driftSlot = true;
  assert.equal((await call(stale)).code, 'handoff_receiver');
  assert.equal(facts.turns, 0);
  assert.equal(registryGoal().released, undefined);
  assert.equal((await call(await selection())).code, 'handoff_subscription');
  facts.driftSlot = false;
  assert.equal((await call(stale)).handoff.subscriptionSlot, 'worker');
  assert.equal(facts.opens, 1);
  assert.equal(facts.enables, 1);
});

test('a manually paused Pi conversation retains local history and transfers its exact Core key to one subscription', async t => {
  const { call, selection, thread, service, facts, registryGoal, target, manager } = await setup(t, 'pi');
  const binding = service.binding(thread.id, sessionId);
  assert.equal(binding?.nativeHistory, undefined);
  assert.equal(binding?.canHandoff, true);
  facts.subscription = 'worker';
  const choice = { ...await selection(), subscriptionSlot: 'worker' };
  const result = await call(choice);
  assert.equal(result.status, 200, result.error);
  assert.equal(result.handoff.phase, 'completed');
  assert.equal(result.handoff.source.sessionId, sessionId);
  assert.equal(result.handoff.source.agentId, 'writer');
  assert.equal(result.handoff.subscriptionSlot, 'worker');
  assert.equal((await call(choice)).handoff.sessionId, receiver);
  assert.equal(registryGoal().calls, 1);
  assert.equal(facts.opens, 1);
  assert.equal(facts.enables, 1);
  assert.equal(target.continue_goal, true);
  assert.throws(() => manager.requireSourceAvailable(thread.id));
  const original = await call({ operation: 'timeline' }, 'session-reader');
  assert.deepEqual(original.hits.map((hit: any) => hit.preview), ['Found typos', 'Review chapter']);
});

test('Pi handoff requires a matching explicit pause, no pending wake, and unambiguous Core evidence', async t => {
  const { call, pause, facts, selection, registryGoal } = await setup(t, 'pi');
  for (const patch of [{ autoResume: true }, { pauseReason: 'aborted' }, { pendingWake: {} }, { terminal: true },
    { directory: 'wrong' }, { sessionKey: 'wrong' }, { generation: 0 }, { goalId: 'another' }, { agentId: 'another' }]) {
    pause(patch);
    assert.equal((await call()).code, 'handoff_host_wake', JSON.stringify(patch));
  }
  pause();
  facts.reason = 'unavailable';
  assert.equal((await call()).code, 'handoff_busy');
  facts.reason = 'unsupported_host';
  facts.state = 'active';
  assert.equal((await call()).code, 'handoff_busy');
  facts.state = 'unknown';
  facts.clash = true;
  assert.equal((await call()).code, 'handoff_binding');
  facts.clash = false;
  assert.equal(facts.opens, 0);
  facts.repause = true;
  assert.equal((await call(await selection())).code, 'handoff_changed');
  assert.equal(facts.opens, 1);
  assert.equal(facts.enables, 0);
  assert.equal(registryGoal().released, undefined);
});

for (const change of ['resume', 'generation', 'append']) {
  test('Pi stays fenced if the source changes during the last admission read: ' + change, async t => {
    const { call, selection, facts, pause, append, target, manager, thread, service } = await setup(t, 'pi');
    const input = await selection();
    let reads = 0;
    facts.afterReleaseRead = () => {
      if (++reads !== 2) return;
      if (change === 'append') append('Latest revision');
      else pause(change === 'resume' ? { autoResume: true } : { generation: 9 });
    };
    const result = await call(input);
    assert.equal(facts.enables, 0);
    assert.equal(reads, 2);
    assert.equal(result.code, change === 'resume' ? 'handoff_host_wake' : 'handoff_changed');
    assert.equal(target.continue_goal, false);
    assert.equal(service.binding(thread.id)?.handoff?.phase, 'releasing');
    assert.throws(() => manager.requireSourceAvailable(thread.id));
    if (change === 'append') {
      facts.reread = true;
      assert.equal((await call(await selection())).handoff.phase, 'completed');
      assert.equal(facts.opens, 1);
      assert.equal(facts.turns, 2);
      assert.equal(facts.enables, 1);
    }
  });
}

test('a lost Pi enable acknowledgement recovers without another enable or proof turn', async t => {
  const { call, selection, facts, target } = await setup(t, 'pi');
  const input = await selection();
  facts.lostAck = true;
  assert.equal((await call(input)).status, 502);
  assert.equal(target.continue_goal, true);
  assert.equal((await call(input)).handoff.phase, 'completed');
  assert.equal(facts.opens, 1);
  assert.equal(facts.turns, 1);
  assert.equal(facts.enables, 1);
});

for (const [failure, paused] of [[409, false], [503, false], [503, true]] as const) {
  test(`refresh after an unsuccessful enable re-reads new Pi content on the same receiver: ${failure}, paused=${paused}`, async t => {
    const { call, selection, facts, append, service, thread, target, manager, deps } = await setup(t, 'pi');
    const input = await selection();
    facts.guarded = true;
    facts.paused = false;
    facts.enableFailure = failure;
    assert.ok((await call(input)).status >= 400);
    assert.equal(service.binding(thread.id)?.handoff?.phase, 'activating');
    assert.equal(target.continue_goal, false);
    facts.enableFailure = 0;
    if (paused) {
      facts.paused = true;
      target.updated_at = 'owner-paused';
    }
    append('Latest revision');
    const restarted = new LoopxService(deps);
    manager.loopx = restarted;
    facts.noReadback = true;
    await assert.rejects(restarted.handoffs.apply(manager, thread.id, input));
    assert.equal(restarted.binding(thread.id)?.handoff?.phase, 'activating');
    assert.deepEqual([facts.opens, facts.turns, facts.enables], [1, 1, 0]);
    facts.noReadback = false;
    const fresh = await restarted.handoffs.preview(manager, thread.id);
    assert.notEqual(fresh.revision, input.revision);
    await assert.rejects(restarted.handoffs.apply(manager, thread.id, input), /changed/);
    assert.throws(() => manager.requireSourceAvailable(thread.id));
    facts.reread = true;
    const result = await restarted.handoffs.apply(manager, thread.id, { ...input, revision: fresh.revision! });
    assert.equal(result.handoff.sessionId, receiver);
    assert.equal(result.handoff.phase, 'completed');
    assert.equal(result.handoff.autoContinue, !paused);
    assert.equal(target.continue_goal, !paused);
    assert.deepEqual([facts.opens, facts.turns, facts.enables], [1, 2, paused ? 0 : 1]);
  });
}

test('a declined enable with unchanged Pi history reuses the same proof', async t => {
  const { call, selection, facts } = await setup(t, 'pi');
  const input = await selection();
  facts.enableFailure = 409;
  assert.ok((await call(input)).status >= 400);
  facts.enableFailure = 0;
  assert.equal((await call(await selection())).handoff.phase, 'completed');
  assert.deepEqual([facts.opens, facts.turns, facts.enables], [1, 1, 1]);
});

const destination = { executor: 'agy-cli', model: 'carbon', effort: 'medium', permissionMode: 'unrestricted_explicit', confirmUnrestricted: true };

for (const autoContinue of [false, true]) test('attached transfer preserves proof and uses only the new stamp, continue=' + autoContinue, async t => {
  const { facts, manager, call, selection, target, link } = await setup(t);
  Object.assign(facts, { transfer: true, guarded: true, paused: false, subscription: 'primary' });
  t.mock.method(manager, 'listModels', async () => [{ id: 'carbon', efforts: ['medium'] }]);
  const preview = await call();
  assert.equal(preview.destinations[0].id, 'agy-cli');
  const request = { ...await selection(), destination, subscriptionSlot: 'primary', autoContinue };
  assert.equal((await call(request, 'agent-handoff', link)).status, 403);
  assert.equal((await call(request, 'agent-handoff', undefined, false)).status, 403);
  const result = await call(request);
  assert.equal(result.status, 200, JSON.stringify(result));
  assert.equal(result.handoff.phase, 'completed');
  assert.equal(result.handoff.sessionId, receiver);
  assert.deepEqual(facts.readingConditions, [undefined]);
  assert.equal(target.agent_id, 'agy-cli');
  assert.equal(target.continue_goal, autoContinue);
  assert.deepEqual(facts.conditions, autoContinue ? ['new-stamp'] : []);
  assert.equal((await call(request)).status, 200);
  assert.deepEqual([facts.opens, facts.turns, facts.transfers, facts.enables], [1, 1, 1, Number(autoContinue)]);
});

test('an older Core keeps the source bound and a retry reuses the same verified reader', async t => {
  const { facts, manager, call, selection, registryGoal } = await setup(t);
  Object.assign(facts, { transfer: true, guarded: false, paused: false });
  t.mock.method(manager, 'listModels', async () => [{ id: 'carbon', efforts: ['medium'] }]);
  const request = { ...await selection(), destination };
  assert.equal((await call(request)).code, 'handoff_launch_guard');
  assert.notEqual(registryGoal().released, true);
  assert.deepEqual([facts.turns, facts.prepares, facts.transfers, facts.enables], [1, 1, 0, 0]);
  // Count the replacement Core's preparation independently of the old process.
  facts.prepares = 0;
  facts.guarded = true;
  const result = await call(request);
  assert.equal(result.handoff.phase, 'completed');
  assert.deepEqual([facts.opens, facts.turns, facts.transfers], [1, 1, 1]);
});

test('attached handoff checks receiver consent, models and live availability before retiring the reader', async t => {
  const { facts, manager, call, selection, registryGoal } = await setup(t);
  Object.assign(facts, { transfer: true, guarded: true, paused: false });
  t.mock.method(manager, 'listModels', async () => [{ id: 'carbon', efforts: ['medium'] }]);
  const base = await selection();
  for (const change of [{ executor: 'foreign' }, { model: 'unknown' }, { effort: null }, { confirmUnrestricted: false },
    { permissionMode: undefined }, { permissionMode: 'workspace_write' },
    { subscriptionSlot: 'primary' }]) {
    assert.equal((await call({ ...base, destination: { ...destination, ...change } })).status, 409);
  }
  assert.equal(facts.opens, 0);
  facts.onPrepare = () => { facts.denyTransfer = true; };
  assert.equal((await call({ ...base, destination })).status, 409);
  assert.equal(registryGoal().released, undefined);
  assert.deepEqual([facts.turns, facts.transfers, facts.enables], [1, 0, 0]);
});

test('a dropped transfer reply only resumes from the same paused target and original proof', async t => {
  const { facts, manager, call, selection, target } = await setup(t);
  Object.assign(facts, { transfer: true, guarded: true, paused: false, dropTransfer: true });
  t.mock.method(manager, 'listModels', async () => [{ id: 'carbon', efforts: ['medium'] }]);
  const request = { ...await selection(), destination };
  assert.equal((await call(request)).status, 502);
  assert.equal(target.agent_id, 'agy-cli');
  assert.equal(target.continue_goal, false);
  assert.deepEqual((await call()).handoff.destination, destination);
  assert.equal((await call({ ...request, destination: undefined })).status, 409);
  facts.laterTurn = true;
  assert.equal((await call(request)).status, 409);
  facts.laterTurn = false;
  assert.equal((await call(request)).status, 200);
  assert.deepEqual([facts.opens, facts.turns, facts.transfers, facts.enables], [1, 1, 1, 1]);
  assert.deepEqual(facts.conditions, ['new-stamp']);
});

for (const autoContinue of [false, true]) test('retry a committed transfer after Core restart, continue=' + autoContinue, async t => {
  const { facts, manager, call, selection, target } = await setup(t);
  Object.assign(facts, { transfer: true, guarded: true, paused: false, dropTransfer: true });
  t.mock.method(manager, 'listModels', async () => [{ id: 'carbon', efforts: ['medium'] }]);
  const request = { ...await selection(), destination, autoContinue };
  assert.equal((await call(request)).status, 502);
  Object.assign(target, { managed_permission: { required_mode: 'unrestricted_explicit', adapter_mode: null } });
  assert.equal((await call()).status, 200);
  assert.equal((await call({ ...request, autoContinue: !autoContinue })).status, 409);
  facts.laterTurn = true;
  assert.equal((await call(request)).status, 409);
  facts.laterTurn = false;
  facts.rejectReconnect = true;
  assert.equal((await call(request)).status, 409);
  assert.deepEqual([facts.transfers, facts.reconnects, facts.enables], [1, 0, 0]);
  facts.rejectReconnect = false;
  assert.equal((await call(request)).status, 200);
  assert.equal((await call(request)).status, 200);
  assert.deepEqual([facts.opens, facts.turns, facts.transfers, facts.reconnects, facts.enables], [1, 1, 1, 1, Number(autoContinue)]);
  assert.equal(target.continue_goal, autoContinue);
});

for (const failure of ['preflight', 'lost reply', 'enable']) {
  test(`new Pi content during an interrupted executor transfer recovers after restart: ${failure}`, async t => {
    const { facts, call, selection, target, deps, manager, thread, append, registryGoal } = await setup(t, 'pi');
    deps.adapters.set('agy', new AgyAdapter([process.execPath], {}));
    t.mock.method(manager, 'listModels', async () => [{ id: 'carbon', efforts: ['medium'] }]);
    const reader = failure === 'preflight';
    facts.guardReading = true;
    Object.assign(facts, { transfer: true, guarded: true, paused: false, dropTransfer: failure === 'lost reply',
      enableFailure: failure === 'enable' ? 503 : 0 });
    if (reader) facts.afterReleaseRead = () => { facts.denyTransfer = true; };
    const input = { ...await selection(), destination };
    assert.equal((await call(input)).status, reader ? 409 : 502);
    assert.equal(registryGoal().released, true);
    assert.equal(target.agent_id, reader ? 'codex' : 'agy-cli');
    assert.equal(target.continue_goal, false);
    facts.afterReleaseRead = undefined;
    facts.denyTransfer = facts.dropTransfer = false;
    facts.enableFailure = 0;
    append('Latest revision');

    const restarted = new LoopxService(deps);
    manager.loopx = restarted;
    const { handoffs, attached } = restarted;
    const id = thread.id;
    const preview = await handoffs.preview(manager, id);
    assert.notEqual(preview.revision, input.revision);
    assert.equal(preview.handoff?.autoContinue, reader);
    await assert.rejects(handoffs.apply(manager, id, input), /changed/);
    const fresh = { ...input, revision: preview.revision!, autoContinue: preview.handoff?.autoContinue };
    facts.laterTurn = true;
    await assert.rejects(handoffs.apply(manager, id, fresh), /receiver/);
    facts.laterTurn = false;
    assert.equal(handoffs.locked(id), true);
    facts.changedModel = true;
    await assert.rejects(handoffs.apply(manager, id, fresh), /receiver/);
    facts.changedModel = false;
    assert.equal(target.continue_goal, false);
    assert.equal(restarted.binding(id)?.handoff?.revision, input.revision);
    if (failure === 'enable') {
      target.updated_at = 'edited';
      await assert.rejects(handoffs.apply(manager, id, fresh), /receiver/);
      facts.paused = true;
    }
    facts.reread = reader;
    const { handoff } = await handoffs.apply(manager, id, fresh);
    assert.equal(handoff.phase, 'completed');
    assert.equal(handoff.sessionId, receiver);
    assert.equal(handoff.revision, reader ? fresh.revision : input.revision);
    assert.equal(handoff.autoContinue, reader);
    assert.equal(target.continue_goal, reader);
    assert.equal(target.agent_id, 'agy-cli');
    assert.deepEqual((await handoffs.apply(manager, id, fresh)).handoff, handoff);
    assert.deepEqual([facts.opens, facts.turns, facts.transfers, facts.enables], [1, reader ? 2 : 1, 1, Number(reader)]);
    assert.deepEqual(facts.conditions, failure === 'lost reply' ? [] : ['new-stamp']);
    assert.deepEqual(facts.readingConditions, reader ? ['verified', 'verified'] : ['verified']);
    const timeline = await attached.read(manager, id, { operation: 'timeline' });
    assert.equal(timeline.events, 3);
    const last = await attached.read(manager, id, { operation: 'read_slice', event: 3, revision: timeline.revision });
    assert.ok(last.operation === 'read_slice' && last.text === 'Latest revision');
  });
}

test('an edited receiver rejects the read before delivery when Core advertises the version guard', async t => {
  const { facts, call, selection, manager, target, registryGoal, service, thread } = await setup(t);
  Object.assign(facts, { transfer: true, guarded: true, paused: false, guardReading: true, changeReader: true });
  t.mock.method(manager, 'listModels', async () => [{ id: 'carbon', efforts: ['medium'] }]);
  const input = { ...await selection(), destination };
  const result = await call(input);
  assert.equal(result.code, 'handoff_changed');
  assert.deepEqual(facts.readingConditions, ['verified']);
  assert.deepEqual([facts.opens, facts.turns, facts.transfers, facts.enables], [1, 0, 0, 0]);
  assert.equal(target.continue_goal, false);
  assert.equal(registryGoal().released, undefined);
  assert.equal(service.binding(thread.id)?.handoff?.promptDigest, undefined);
});

for (const autoContinue of [false, true]) test('only the reviewed queued read may resume, continue=' + autoContinue, async t => {
  const { facts, manager, call, selection, target, registryGoal, messages, link } = await setup(t);
  Object.assign(facts, { transfer: true, guarded: true, guardReading: true, paused: false,
    codexQuotaError: 'usage_limit_exceeded', interruptReader: true });
  t.mock.method(manager, 'listModels', async () => [{ id: 'carbon', efforts: ['medium'] }]);
  const request = { ...await selection(), destination, autoContinue };
  assert.equal((await call({ ...request, resumeRead: 'a'.repeat(64) })).code, 'handoff_changed');
  assert.equal(facts.opens, 0);
  assert.equal((await call(request)).code, 'handoff_recheck');
  const queued = facts.queued!;
  const { resumeRead } = await call();
  assert.match(resumeRead, /^[a-f0-9]{64}$/);
  const confirm = { ...request, resumeRead };
  assert.equal((await call(confirm, 'agent-handoff', link)).status, 403);
  assert.equal((await call(request)).code, 'handoff_recheck');
  for (const change of [{ client_turn_id: 'another' }, { message: 'different' }, { first_event_at: 'started' },
    { delta_count: 1 }, { session_id: 'other' }, { status: 'running' }, { origin: 'other' }]) {
    facts.queued = { ...queued, ...change };
    assert.equal((await call()).resumeRead, undefined);
    assert.equal((await call(confirm)).status, 409);
  }
  facts.queued = queued;
  for (const change of [{ resumable: false }, { active_turn_id: 'other' }, { last_error_code: null },
    { adapter_kind: 'other' }, { continue_goal: true }]) {
    const original = { ...target };
    Object.assign(target, change);
    assert.equal((await call()).resumeRead, undefined);
    assert.equal((await call(confirm)).status, 409);
    Object.assign(target, original);
  }
  facts.laterTurn = true;
  assert.equal((await call()).resumeRead, undefined);
  assert.equal((await call(confirm)).status, 409);
  facts.laterTurn = false;
  target.updated_at = 'new-version';
  assert.equal((await call(confirm)).code, 'handoff_changed');
  assert.deepEqual(facts.readingConditions, ['verified', 'new-stamp']);
  const renewed = { ...request, resumeRead: (await call()).resumeRead };
  assert.notEqual(renewed.resumeRead, resumeRead);
  facts.wrongReceipt = true;
  assert.equal((await call(renewed)).code, 'handoff_receiver');
  assert.equal(registryGoal().released, undefined);
  assert.equal(facts.enables, 0);
  facts.wrongReceipt = false;
  const done = await call(renewed);
  assert.equal(done.status, 200, done.code);
  assert.equal(done.handoff.turnId, queued.turn_id);
  assert.equal((await call(renewed)).status, 409);
  assert.deepEqual(messages.map(m => m.role), ['user', 'error', 'user', 'agent']);
  assert.deepEqual([facts.opens, facts.turns, facts.transfers, facts.enables], [1, 2, 1, Number(autoContinue)]);
  assert.equal(registryGoal().released, true);
});

test('a second quota failure during preparation cannot authorize switching the reader', async t => {
  const { facts, manager, call, selection, messages, target, registryGoal } = await setup(t);
  Object.assign(facts, { transfer: true, guarded: true, paused: false, codexQuotaError: 'usage_limit_exceeded' });
  t.mock.method(manager, 'listModels', async () => [{ id: 'carbon', efforts: ['medium'] }]);
  const request = { ...await selection(), destination, autoContinue: true };
  facts.onPrepare = () => {
    const turn_id = randomUUID().replaceAll('-', '');
    messages.push({ role: 'user', turn_id, text: 'Check the new draft' }, { role: 'error', turn_id, text: 'Unavailable' });
    target.updated_at = 'later-quota-failure';
  };
  const first = await call(request);
  assert.equal(facts.transfers, 0);
  assert.equal(first.code, 'handoff_receiver');
  assert.equal((await call(request)).code, 'handoff_receiver');
  assert.equal(target.agent_id, 'codex');
  assert.equal(registryGoal().released, undefined);
  assert.deepEqual([facts.opens, facts.turns, facts.prepares, facts.transfers, facts.enables], [1, 1, 1, 0, 0]);
});

test('a lost quota transfer reply can only resume the original reader on the confirmed destination', async t => {
  const { facts, manager, call, selection, target, registryGoal, service, thread } = await setup(t);
  Object.assign(facts, { transfer: true, guarded: true, paused: false, codexQuotaError: 'usage_limit_exceeded', dropTransfer: true });
  t.mock.method(manager, 'listModels', async () => [{ id: 'carbon', efforts: ['medium'] }]);
  const request = { ...await selection(), destination, autoContinue: true };
  assert.equal((await call(request)).status, 502);
  assert.equal(registryGoal().released, undefined);
  assert.equal(target.agent_id, 'agy-cli');
  assert.equal(target.continue_goal, false);
  facts.dropTransfer = false;
  const pending = service.binding(thread.id)!.handoff!;
  facts.laterTurn = true;
  assert.equal((await call(request)).code, 'handoff_receiver');
  assert.deepEqual(service.binding(thread.id)!.handoff, pending);
  assert.equal(registryGoal().released, undefined);
  assert.deepEqual([facts.opens, facts.turns, facts.transfers, facts.enables], [1, 1, 1, 0]);
  facts.laterTurn = false;
  const result = await call(request);
  assert.equal(result.status, 200, JSON.stringify(result));
  assert.equal(result.handoff.phase, 'completed');
  assert.equal(result.handoff.autoContinue, true);
  assert.equal(registryGoal().released, true);
  assert.equal(target.agent_id, 'agy-cli');
  assert.equal(target.continue_goal, true);
  assert.deepEqual([facts.opens, facts.turns, facts.transfers, facts.enables], [1, 2, 1, 1]);
  assert.deepEqual(facts.conditions, ['agy-read-stamp']);
});

test('Codex-only handoff surfaces handoff_quota on usage_limit_exceeded and retires the failed turnId so later retry succeeds', async t => {
  const { facts, call, selection, target, registryGoal, service, thread } = await setup(t);
  facts.codexQuotaError = 'usage_limit_exceeded';
  const request = await selection();
  const blocked = await call(request);
  assert.equal(blocked.status, 409);
  assert.equal(blocked.code, 'handoff_quota');
  assert.equal(registryGoal().released, undefined);
  assert.equal(service.binding(thread.id)?.handoff?.turnId, undefined);
  assert.equal(service.binding(thread.id)?.handoff?.priorPreparationTurnIds?.length, 1);
  const reopened = await call();
  assert.equal(reopened.status, 200, JSON.stringify(reopened));
  assert.equal(reopened.handoff?.phase, 'reading');
  assert.equal(reopened.handoff?.destination, undefined);
  assert.deepEqual(reopened.destinations, []);
  assert.equal(reopened.handoff?.model, model);
  assert.equal(reopened.handoff?.effort, effort);
  facts.codexQuotaError = '';
  target.last_error_code = null;
  const recovered = await call(request);
  assert.equal(recovered.status, 200, JSON.stringify(recovered));
  assert.equal(recovered.handoff.phase, 'completed');
  assert.equal(recovered.handoff.sessionId, receiver);
  assert.equal(target.session_id, receiver);
  assert.equal(target.continue_goal, true);
  assert.deepEqual([facts.opens, facts.turns, facts.enables], [1, 2, 1]);
});

for (const autoContinue of [false, true]) test('cold retry of a quota-blocked reader, continue=' + autoContinue, async t => {
  const { facts, manager, call, selection, target, registryGoal } = await setup(t);
  Object.assign(facts, { transfer: true, guarded: true, paused: false, dropTransfer: true, codexQuotaError: 'usage_limit_exceeded' });
  t.mock.method(manager, 'listModels', async () => [{ id: 'carbon', efforts: ['medium'] }]);
  const request = { ...await selection(), destination, autoContinue };
  assert.equal((await call(request)).status, 502);
  Object.assign(target, { managed_permission: { required_mode: 'unrestricted_explicit', adapter_mode: null } });
  assert.equal((await call()).status, 200);
  assert.equal((await call({ ...request, autoContinue: !autoContinue })).status, 409);
  facts.laterTurn = true;
  assert.equal((await call(request)).status, 409);
  facts.laterTurn = false;
  facts.rejectReconnect = true;
  assert.equal((await call(request)).status, 409);
  assert.equal(registryGoal().released, undefined);
  assert.deepEqual([facts.turns, facts.transfers, facts.reconnects, facts.enables], [1, 1, 0, 0]);
  facts.rejectReconnect = false;
  assert.equal((await call(request)).status, 200);
  assert.equal((await call(request)).status, 200);
  assert.deepEqual([facts.opens, facts.turns, facts.transfers, facts.reconnects, facts.enables], [1, 2, 1, 1, Number(autoContinue)]);
  assert.equal(registryGoal().released, true);
  assert.equal(target.continue_goal, autoContinue);
});

for (const autoContinue of [false, true]) test('cold reader reconnect requires the latest reviewed transcript, continue=' + autoContinue, async t => {
  const { facts, manager, call, selection, append, target, registryGoal, service, thread } = await setup(t);
  Object.assign(facts, { transfer: true, guarded: true, paused: false, dropTransfer: true, codexQuotaError: 'usage_limit_exceeded' });
  let race = 0;
  t.mock.method(manager, 'listModels', async () => {
    if (race && --race === 0) append('Another correction');
    return [{ id: 'carbon', efforts: ['medium'] }];
  });
  const original = { ...await selection(), destination, autoContinue };
  assert.equal((await call(original)).status, 502);
  Object.assign(target, { managed_permission: { required_mode: 'unrestricted_explicit', adapter_mode: null } });
  const pending = service.binding(thread.id)!.handoff!;
  append('Revised chapter');
  assert.equal((await call(original)).code, 'handoff_changed');
  const fresh = { ...original, ...await selection() };
  assert.notEqual(fresh.revision, original.revision);
  let reviewed = fresh;
  if (autoContinue) {
    race = 2;
    assert.equal((await call(fresh)).code, 'handoff_changed');
    assert.equal(race, 0);
    reviewed = { ...original, ...await selection() };
    assert.notEqual(reviewed.revision, fresh.revision);
  }
  assert.equal(registryGoal().released, undefined);
  assert.deepEqual([facts.transfers, facts.reconnects, facts.turns, facts.enables], [1, 0, 1, 0]);
  const result = await call(reviewed);
  assert.equal(result.status, 200, JSON.stringify(result));
  assert.equal(result.handoff.sessionId, pending.sessionId);
  assert.equal(result.handoff.revision, reviewed.revision);
  assert.deepEqual(result.handoff.priorPreparationTurnIds, [pending.turnId]);
  assert.equal(result.handoff.phase, 'completed');
  assert.equal((await call(reviewed)).status, 200);
  assert.deepEqual([facts.opens, facts.turns, facts.transfers, facts.reconnects, facts.enables], [1, 2, 1, 1, Number(autoContinue)]);
  assert.equal(registryGoal().released, true);
});
