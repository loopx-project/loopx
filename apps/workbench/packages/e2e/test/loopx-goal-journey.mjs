import assert from 'node:assert/strict';
import { spawn, execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, writeFileSync, readFileSync } from 'node:fs';
import { createInterface } from 'node:readline';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { setTimeout as pause } from 'node:timers/promises';
import { crc32, deflateSync } from 'node:zlib';
import { startDaemon, api } from '../harness.mjs';

const initialText = 'journey-staged-in-core';
const firstText = 'journey-first-request';
const secondText = 'journey-second-request';
const firstAnswer = 'Initial result recorded.';
const retryAnswer = 'Retried result recorded.';
const self = fileURLToPath(import.meta.url);
const fakeCodex = fileURLToPath(new URL('../../daemon/test/fixtures/fake-codex.mjs', import.meta.url));

/** A 1×1 PNG as the composer sends a picture: bare base64. */
const picture = () => {
  const chunk = (type, data) => {
    const body = Buffer.concat([Buffer.from(type), data]);
    const size = Buffer.alloc(4); size.writeUInt32BE(data.length);
    const sum = Buffer.alloc(4); sum.writeUInt32BE(crc32(body));
    return Buffer.concat([size, body, sum]);
  };
  const head = Buffer.alloc(13); head.writeUInt32BE(1); head.writeUInt32BE(1, 4); head[8] = 8; head[9] = 2;
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk('IHDR', head),
    chunk('IDAT', deflateSync(Buffer.from([0, 232, 98, 44]))), chunk('IEND', Buffer.alloc(0))]).toString('base64');
};

if (process.argv[2] === '--model') {
  // Only the model is scripted: hold the first attempt at the second request;
  // the same request succeeds after interruption and daemon restart.
  const marker = process.argv[3];
  // A new native session gets a new id; only thread/resume can keep the old id.
  const model = spawn(process.execPath, [fakeCodex, ...process.argv.slice(4)], {
    stdio: ['pipe', 'pipe', 'inherit'],
    env: { ...process.env, FAKE_CODEX_THREAD: `journey-session-${process.pid}`,
      FAKE_CODEX_FINAL_REPLY: existsSync(marker) ? retryAnswer : firstAnswer },
  });
  model.stdout.pipe(process.stdout);
  const lines = createInterface({ input: process.stdin });
  lines.on('line', (line) => {
    const message = JSON.parse(line);
    if (message.method === 'turn/start' && message.params.input.some((part) => part.text?.includes(secondText)) && !existsSync(marker)) {
      writeFileSync(marker, 'accepted');
      message.params.input.push({ type: 'text', text: ' livecommand slow' });
    }
    model.stdin.write(JSON.stringify(message) + '\n');
  });
  lines.on('close', () => model.stdin.end());
  model.on('exit', (code) => process.exit(code ?? 1));
  process.on('SIGTERM', () => model.kill('SIGTERM'));
} else {
  let input = '';
  for await (const chunk of process.stdin) input += chunk;
  const options = JSON.parse(input);
  // With a picture, the Goal starts the way the composer sends one: the picture rides on its launch.
  const withPicture = Boolean(options.withPicture);
  // Remove enclosing agent-session wiring before the harness constructs its own environment.
  for (const key of Object.keys(process.env)) if (/^(LOOCHAT_|CALLI_|RAH_|LIMI_|ANTHROPIC_|CLAUDE_CODE_)/.test(key)) delete process.env[key];
  const dataDir = join(options.root, 'workbench');
  mkdirSync(dataDir);
  const rpcLog = join(dataDir, 'model-rpc.jsonl');
  const env = {
    FAKE_CODEX_RPC_LOG: rpcLog,
    HOME: options.home, CODEX_HOME: join(options.home, '.codex'),
    LOOPX_WORKBENCH_DATA_DIR: dataDir, LOOPX_WORKBENCH_SOCKET: join(dataDir, 'daemon.sock'),
    LOOPX_WORKBENCH_WORKDIRS: options.project, LOOPX_WORKBENCH_ENV_FILE: join(options.root, 'no-env-file'),
    LOOPX_WORKBENCH_LOOPX_CORE_URL: options.core, LOOPX_WORKBENCH_LOOPX_REGISTRY: options.registry,
    LOOPX_WORKBENCH_LOOPX_CMD: `${options.python} -m loopx.cli`, LOOPX_WORKBENCH_LOOPX_CWD: options.repository,
    LOOPX_WORKBENCH_AGENTS_JSON: JSON.stringify({ agents: [{ id: 'codex', adapter: 'codex',
      command: [process.execPath, self, '--model', join(dataDir, 'model-second-attempt')] }] }),
  };
  let daemon;
  const json = async (path, body, expected = 200) => {
    const response = await api(daemon, path, body === undefined ? {} : { method: 'POST', body: JSON.stringify(body) });
    const value = await response.json();
    assert.equal(response.status, expected, JSON.stringify({ path, value }));
    return value;
  };
  // Poll a concrete persisted state; never use elapsed time as evidence of success.
  const until = async (read, predicate) => {
    const deadline = Date.now() + 20_000;
    let value;
    do {
      value = await read();
      if (predicate(value)) return value;
      await pause(25);
    } while (Date.now() < deadline);
    assert.fail(`State was not reached within the harness budget: ${JSON.stringify(value)}`);
  };
  const core = (...args) => JSON.parse(execFileSync(options.python,
    ['-m', 'loopx.cli', '--registry', options.registry, '--format', 'json', ...args],
    { cwd: options.repository, encoding: 'utf8', timeout: 20_000, maxBuffer: 8 * 1024 * 1024 }));
  const answer = (page, turn) => page.events.filter((event) => event.turnId === turn && event.type === 'message.delta')
    .map((event) => event.data.text).join('');
  const done = (page, turn) => page.events.some((event) => event.turnId === turn && event.type === 'turn.done' && event.data.stopReason !== 'cancelled');
  try {
    daemon = await startDaemon(env);
    const page = await fetch(daemon.base);
    assert.equal(page.status, 200);
    assert.equal(await page.text(), readFileSync(new URL('../../web/dist/index.html', import.meta.url), 'utf8'));
    assert.equal(core('registry').goals.length, 0);
    const preview = await json('/api/loopx/launch/preview', {
      agent: 'codex', cwd: options.project, permission: 'read_only', title: 'Goal journey', continueGoal: false,
      objective: 'Record two answers', completion: 'Both answers remain readable after a restart',
    });
    assert.equal(preview.status, 'preview_ready');
    assert.equal(core('registry').goals.length, 0, 'preview must not create a Goal');
    const images = withPicture ? [{ data: picture(), mimeType: 'image/png' }] : [];
    const launched = await json('/api/loopx/launch/apply', {
      proposalId: preview.proposalId, continueGoal: false, text: initialText, images,
    });
    const { goalId, threadId: managedId } = launched;
    assert.equal(goalId, preview.goalId);
    assert.ok(managedId);
    assert.equal(launched.delivery, undefined);
    assert.equal(launched.turnId, undefined);
    const managed = await json(`/api/threads/${managedId}`);
    assert.equal(managed.loopx.goalId, goalId);
    assert.equal(managed.loopx.permission, 'read_only');
    assert.equal(managed.loopx.managedLaunch.confirmed, true);
    const managedSessionId = managed.loopx.managedLaunch.sessionId;
    assert.ok(managedSessionId);
    const registered = core('registry').goals.filter((goal) => goal.id === goalId);
    assert.equal(registered.length, 1);
    assert.equal(registered[0].repo, options.project);
    assert.equal(core('status', '--goal-id', goalId, '--limit', '1').run_history.goals[0].id, goalId);
    // Launch now stages the initial input in Core. A joined thread owns local model turns.
    const { threadId } = await json('/api/loopx/launch/join', {
      goalId, agent: 'codex', permission: 'read_only', cwd: options.project,
    });
    assert.ok(threadId && threadId !== managedId);
    const { turnId: firstTurn } = await json(`/api/threads/${threadId}/turns`, { text: firstText, images }, 202);
    assert.ok(firstTurn);
    const history = () => json(`/api/threads/${threadId}/history`);
    const first = await until(history, (value) => done(value, firstTurn));
    // With a picture the model names it before it answers; the answer itself is the same.
    if (withPicture) assert.ok(answer(first, firstTurn).endsWith(firstAnswer), answer(first, firstTurn));
    else assert.equal(answer(first, firstTurn), firstAnswer);
    const session = await json(`/api/threads/${threadId}`);
    assert.ok(session.agentSessionId);
    assert.equal(session.loopx.goalId, goalId);
    assert.equal(session.loopx.permission, 'read_only');
    const second = await json(`/api/threads/${threadId}/turns`, { text: secondText }, 202);
    await until(() => json(`/api/threads/${threadId}/events?stream=0`), (events) =>
      events.some((event) => event.turnId === second.turnId && event.type === 'tool.start' && event.data.id === 'live-command'));
    await json(`/api/threads/${threadId}/cancel`, {});
    const interrupted = await until(history, (value) => value.events.some((event) =>
      event.turnId === second.turnId && event.type === 'turn.done' && event.data.stopReason === 'cancelled'));
    assert.equal(answer(interrupted, second.turnId), '');
    await daemon.stop(); daemon = null;
    daemon = await startDaemon(env);
    const retained = await json(`/api/threads/${threadId}`);
    assert.equal(retained.agentSessionId, session.agentSessionId);
    assert.deepEqual(retained.loopx, session.loopx);
    assert.equal(answer(await history(), firstTurn), answer(first, firstTurn));
    const retry = await json(`/api/threads/${threadId}/turns`, { text: secondText }, 202);
    assert.notEqual(retry.turnId, second.turnId);
    const retried = await until(history, (value) => done(value, retry.turnId));
    assert.equal(answer(retried, retry.turnId), retryAnswer);
    // A second restart proves the retry's completed result is durable as well.
    await daemon.stop(); daemon = null;
    daemon = await startDaemon(env);
    const final = await history();
    assert.equal(answer(final, firstTurn), answer(first, firstTurn));
    assert.equal(answer(final, retry.turnId), answer(retried, retry.turnId));
    assert.equal(answer(final, second.turnId), '');
    assert.deepEqual(final.events.filter((event) => event.type === 'turn.started').map((event) => event.turnId), [firstTurn, second.turnId, retry.turnId]);
    assert.deepEqual(final.events.filter(event => event.type === 'turn.done').map(event => [event.turnId, event.data.stopReason]),
      [[firstTurn, 'end_turn'], [second.turnId, 'cancelled'], [retry.turnId, 'end_turn']]);
    assert.equal(final.hasOlder, false);
    assert.equal(new Set(final.events.map((event) => event.seq)).size, final.events.length);
    const threads = await json('/api/threads');
    assert.deepEqual(threads.filter((thread) => thread.loopx?.goalId === goalId).map(t => t.id).sort(),
      [managedId, threadId].sort());
    assert.deepEqual(threads.find(t => t.id === managedId).loopx.managedLaunch, managed.loopx.managedLaunch);
    const finalSession = await json(`/api/threads/${threadId}`);
    assert.equal(finalSession.agentSessionId, session.agentSessionId);
    assert.deepEqual(finalSession.loopx, session.loopx);
    const state = await json(`/api/loopx/goal/${threadId}?refresh=1`);
    assert.equal(state.freshness, 'fresh');
    assert.equal(state.binding.goalId, goalId);
    assert.equal(state.state.goalId, goalId);
    // Plan against the registered Goal agent from the restored Chat binding.
    // A read-only preview on the managed route must not start another model turn.
    const plan = core('turn', 'plan', '--goal-id', state.binding.goalId, '--agent-id', state.binding.goalAgentId,
      '--host', 'codex-cli', '--execution-mode', 'isolated-headless', '--scheduler-owner', 'outer_controller');
    assert.equal(plan.work_contract.goal_id, goalId);
    assert.equal(plan.work_contract.agent_identity.agent_id, 'codex');
    assert.equal(plan.work_contract.agent_identity.registered, true);
    assert.equal(plan.route.selected_todo.claimed_by, state.binding.goalAgentId);
    assert.equal(plan.boundary.read_only, true);
    assert.deepEqual(plan.effects, { host_invoked: false, state_written: false, scheduler_acknowledged: false, quota_spent: false });
    // Check dispatch at the model boundary as well: history can coalesce repeated events.
    const starts = readFileSync(rpcLog, 'utf8').trim().split('\n').map(line => JSON.parse(line))
      .filter(message => message.method === 'turn/start');
    assert.deepEqual(starts.map(message => message.params.threadId), Array(3).fill(session.agentSessionId));
    for (const [index, request] of [firstText, secondText, secondText].entries()) {
      assert.ok(starts[index].params.input.some(part => part.type === 'text' && part.text.includes(request)));
    }
    if (withPicture) {
      // The joined thread's picture was stored with the conversation and reached the model as a file of its own.
      const image = starts[0].params.input.find(part => part.type === 'localImage');
      assert.ok(image && image.path.startsWith(join(dataDir, 'attachments')) && existsSync(image.path), JSON.stringify(starts[0].params.input));
      assert.equal(readFileSync(image.path).toString('base64'), images[0].data);
      assert.ok(answer(first, firstTurn).startsWith(`images:${image.path}`), answer(first, firstTurn));
    }
    const finalGoal = core('status', '--goal-id', goalId, '--limit', '1').run_history.goals[0];
    assert.equal(finalGoal.id, goalId);
    assert.equal(finalGoal.registry_member, true);
    process.stdout.write(JSON.stringify({ goalId, threadId, sessionId: session.agentSessionId,
      managedSessionId, initialText, imageData: images[0]?.data,
      completedResults: 2, interruptedTurns: 1, restarts: 2, withPicture }));
  } catch (error) {
    console.error(daemon?.log());
    throw error;
  } finally {
    await daemon?.stop();
  }
}
