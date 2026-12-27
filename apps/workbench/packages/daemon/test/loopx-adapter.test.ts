import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { corePermission, fromCorePermission, goalAgentFor, goalThreadMode, LoopxBindings, permissionAvailable, type GoalAdapter, type LoopxBinding } from '../src/adapters/loopx/binding.js';
import { goalContextBlock } from '../src/adapters/loopx/context.js';
import { LoopxService } from '../src/adapters/loopx/service.js';
import { boundedVisibleText, defaultGoalTitle, goalCreateRequest, goalLocale, workspaceRef } from '../src/adapters/loopx/core.js';
import { cliFromEnv, cliSourceArgs, GoalStateCache, GoalStatusUnavailable, oarRuntimeForAdapter, previewControllerProfile, projectGoalState, readAuthoritySources, readControllerTurn, readGoalState, roleArguments } from '../src/adapters/loopx/status.js';

const payload = (over: Record<string, unknown> = {}) => ({
  goal_filter: 'g1',
  attention_queue: { items: [{
    goal_id: 'g1', status: 'connected_without_run', waiting_on: 'codex', activation_state: 'active', recommended_action: 'Start',
    goal_channel_projection: { display_name: 'My goal', source_refs: { active_state_updated_at: '2026-11-15T00:00:00Z' } },
    agent_todos: { total_count: 2, open_count: 2, items: [{ todo_id: 'a1', text: 'first', status: 'open' }, { todo_id: 'a2', text: 'second', status: 'open' }] },
    user_todos: { total_count: 1, open_count: 1, items: [] },
    ...over,
  }] },
});

test('status projection keeps what the core said and flags what it did not list', () => {
  const s = projectGoalState(payload(), 'g1');
  assert.equal(s.title, 'My goal');
  assert.equal(s.agentTodos.open, 2);
  assert.equal(s.agentTodos.complete, true);
  assert.equal(s.userTodos.complete, false);
  assert.equal(s.updatedAt, '2026-11-15T00:00:00Z');
  assert.throws(() => projectGoalState(payload(), 'other'), /invalid_status_scope/);
  assert.throws(() => projectGoalState({ goal_filter: 'g1', attention_queue: { items: [] } }, 'g1'), /goal_not_found/);
});

test('state reads are shared, remembered briefly and never cache a failure', async () => {
  let reads = 0, fail = false, clock = 0;
  const cache = new GoalStateCache(async () => { reads++; if (fail) throw new Error('down'); return projectGoalState(payload(), 'g1'); }, 1000, () => clock);
  await Promise.all([cache.get('g1'), cache.get('g1')]);
  assert.equal(reads, 1);
  await cache.get('g1');
  assert.equal(reads, 1);
  clock = 2000; fail = true;
  await assert.rejects(cache.get('g1'), /down/);
  fail = false;
  await cache.get('g1');
  assert.equal(reads, 3);
  await cache.get('g1', true);
  assert.equal(reads, 4);
});

test('refresh waits for a new observation and shares it across callers behind the same read', async () => {
  let reads = 0;
  const cache = new GoalStateCache(async () => {
    reads++;
    return projectGoalState(payload({ activation_state: reads === 1 ? 'active' : 'stopped' }), 'g1');
  });
  const older = cache.get('g1');
  const fresh = Array.from({ length: 10 }, () => cache.get('g1', true));
  const follower = cache.get('g1');
  assert.equal(reads, 1);
  assert.equal((await older).activation, 'active');
  for (const state of await Promise.all([...fresh, follower])) assert.equal(state.activation, 'stopped');
  assert.equal((await cache.get('g1')).activation, 'stopped');
  assert.equal(reads, 2);
});

test('an earlier failure cannot veto a queued refresh and a failed refresh drops the cache', async () => {
  let reads = 0;
  const cache = new GoalStateCache(async () => {
    if (++reads % 2) throw new Error('unavailable');
    return projectGoalState(payload(), 'g1');
  });
  const previous = cache.get('g1');
  const current = cache.get('g1', true);
  await assert.rejects(previous, /unavailable/);
  assert.equal((await current).activation, 'active');
  const failed = cache.get('g1', true);
  await assert.rejects(failed, /unavailable/);
  assert.equal((await cache.get('g1')).activation, 'active');
  assert.equal(reads, 4);
});

test('every Goal agent may write; read only needs an agent that asks first', () => {
  const agent = (id: string, permissionModes: string[]) => ({ id, capabilities: { permissionModes } }) as unknown as GoalAdapter;
  const codex = agent('codex', ['ask', 'auto_edit', 'full_access']);
  const claude = agent('claude', ['ask', 'auto_edit', 'full_access']);
  const agy = agent('agy', ['auto_edit', 'full_access']);
  const dsh = agent('dsh', []);
  for (const a of [codex, claude, agy, dsh]) assert.equal(permissionAvailable(a, 'workspace_auto').ok, true, a.id);
  for (const a of [codex, claude, agy]) assert.equal(permissionAvailable(a, 'full_access').ok, true);
  assert.equal(permissionAvailable(dsh, 'full_access').ok, false);
  assert.equal(corePermission('full_access'), 'workspace_write_on_confirmation');
  assert.equal(fromCorePermission(corePermission('full_access')), 'workspace_auto');
  assert.equal(permissionAvailable(claude, 'read_only').ok, true);
  assert.equal(permissionAvailable(agy, 'read_only').ok, false, 'it cannot ask, so read only would not hold');
  assert.equal(goalThreadMode(codex, 'workspace_auto'), 'ask', 'codex keeps its sandbox policy');
  assert.equal(goalThreadMode(claude, 'read_only'), 'ask');
  assert.equal(goalThreadMode(claude, 'workspace_auto'), 'full_access');
  assert.equal(goalThreadMode(agy, 'workspace_auto'), 'full_access');
  assert.equal(goalThreadMode(dsh, 'workspace_auto'), undefined);
  assert.deepEqual(['codex', 'claude', 'agy', 'dsh', 'traex', 'pi', 'opencode'].map(goalAgentFor),
    ['codex', 'claude-code', 'agy-cli', 'dsh', null, 'pi', 'opencode']);
  assert.equal(corePermission('workspace_auto'), 'workspace_write_on_confirmation');
  assert.equal(fromCorePermission('read_only'), 'read_only');
  assert.equal(fromCorePermission('workspace_auto'), null);
});

test('bindings survive a restart and are found again by the proposal that made them', () => {
  const file = join(mkdtempSync(join(tmpdir(), 'loopx-b-')), 'b.json');
  const binding: LoopxBinding = { goalId: 'g1', goalAgentId: 'codex', managedAgentId: 'm1', goalInstanceId: null, workspace: '/w', permission: 'read_only', proposalId: 'p1' };
  new LoopxBindings(file).set('t1', binding);
  const again = new LoopxBindings(file);
  assert.deepEqual(again.get('t1'), binding);
  assert.equal(again.byProposal('p1'), 't1');
  assert.deepEqual(again.threadsOf('g1'), ['t1']);
  again.delete('t1');
  assert.equal(new LoopxBindings(file).get('t1'), null);
  assert.equal(JSON.parse(readFileSync(file, 'utf8')).t1, undefined);
});

test('the Goal context names the boundary and says so when the state could not be read', () => {
  const binding: LoopxBinding = { goalId: 'g1', goalAgentId: 'codex', managedAgentId: null, goalInstanceId: null, workspace: '/w', permission: 'workspace_auto' };
  const withState = goalContextBlock(binding, projectGoalState(payload(), 'g1'));
  assert.match(withState, /<loopx-context kind="loop">/);
  assert.match(withState, /工作区内自动/);
  for (const permission of ['read_only', 'workspace_auto', 'full_access'] as const) {
    const context = goalContextBlock({ ...binding, permission }, null);
    assert.doesNotMatch(context, /main-dispatch|main-tasks|派工|督办|closeout/);
    if (permission === 'full_access') assert.match(context, /完全访问（无沙箱）/);
  }
  assert.match(withState, /- first/);
  const without = goalContextBlock(binding, null, 'loopx_unavailable');
  assert.match(without, /读不到（loopx_unavailable）/);
  assert.doesNotMatch(without, /Agent 待办/);
});

test('the core review request opens no session and uses the dashboard\'s workspace token', () => {
  assert.equal(workspaceRef('/srv/projects/loopx'), 'workspace-19ef65bf33a8');
  const request = goalCreateRequest({ goalId: 'goal-1', title: 'T', objective: ' do   it ', completion: 'tests pass', boundary: '', goalAgentId: 'codex', workspaceRef: 'workspace-x', permission: 'read_only', operationId: 'op' });
  assert.equal(request.action_kind, 'goal.create');
  assert.equal(request.normalized_parameters.open_session, false);
  assert.equal(request.normalized_parameters.completion_criteria, 'tests pass');
  assert.match(request.normalized_parameters.objective, /^do it 完成条件：tests pass$/);
  assert.equal(request.idempotency_key, 'workbench-goal.create-op');
});

test('the Goal\'s own words follow the reader: Chinese for zh, English otherwise', () => {
  assert.equal(goalLocale('zh-CN,zh;q=0.9'), 'zh');
  assert.equal(goalLocale('en-US'), 'en');
  assert.equal(goalLocale(undefined), 'en');
  const draft = { goalId: 'goal-1', title: 'T', objective: 'do it', completion: 'tests pass', boundary: 'docs only', goalAgentId: 'codex', workspaceRef: 'workspace-x', permission: 'read_only', operationId: 'op' };
  const en = goalCreateRequest({ ...draft, locale: 'en' });
  assert.equal(en.normalized_parameters.objective, 'do it\nCompletion: tests pass\nBoundary: docs only'.replace(/\n/g, ' '));
  assert.deepEqual(en.normalized_parameters.initial_todos, ['Advance the goal until it is met: tests pass']);
  assert.equal(en.summary, 'Create Goal: T');
  assert.deepEqual(goalCreateRequest({ ...draft, locale: 'zh' }).normalized_parameters.initial_todos, ['推进目标直到满足：tests pass']);
});

test('boundedVisibleText strips control characters and lone surrogates while keeping truncation surrogate-safe', () => {
  assert.equal(boundedVisibleText('  第一行\r\n第二行\t第三行\u0007\u0000\u007f第四行  ', 100), '第一行 第二行 第三行第四行');
  assert.equal(boundedVisibleText('\u0000\u0007\r\n\t\u001b\u007f', 100), '');
  const withLoneSurrogate = `开头\uD83D中间🚀结尾\uDC00`;
  const cleaned = boundedVisibleText(withLoneSurrogate, 100);
  assert.equal(cleaned, '开头中间🚀结尾');
  assert.equal(cleaned.isWellFormed(), true);

  // Truncating right across a surrogate pair (2 UTF-16 code units) must never split the emoji.
  const atBoundary = `${'a'.repeat(398)}🚀末尾`;
  const cut = boundedVisibleText(atBoundary, 400);
  assert.ok(cut.length <= 400, `expected length <= 400, got ${cut.length}`);
  assert.equal(cut.isWellFormed(), true);
  assert.equal(cut, `${'a'.repeat(398)}…`);

  const emojiHeavy = '🚀'.repeat(250);
  const emojiCut = boundedVisibleText(emojiHeavy, 200);
  assert.ok(emojiCut.length <= 200);
  assert.ok(Array.from(emojiCut).length <= 200);
  assert.equal(emojiCut.isWellFormed(), true);
  assert.ok(emojiCut.endsWith('…'));
});

test('goalCreateRequest keeps long multiline prompts within Core limits with zero control chars or broken surrogates', () => {
  const controlChars = /[\u0000-\u001F\u007F-\u009F]/;
  const checkCoreBounded = (value: string, limit: number, label: string) => {
    assert.ok(value.length > 0, `${label} must be non-empty`);
    assert.ok(value.length <= limit, `${label} UTF-16 length ${value.length} > ${limit}`);
    assert.ok(Array.from(value).length <= limit, `${label} code-point length > ${limit}`);
    assert.equal(controlChars.test(value), false, `${label} must not contain control characters`);
    assert.equal(value.isWellFormed(), true, `${label} must not contain broken surrogate pairs`);
    assert.equal(value, value.replace(/\s+/g, ' ').trim(), `${label} must be single-line normalized`);
  };

  const makeMultilinePrompt = (targetChars: number) => {
    const chunk = '请帮我梳理本次移动端发布回归清单🚀\r\n\t包含接口兼容性、埋点字段\u0007与异常兜底检查；';
    let text = '';
    while (Array.from(text).length < targetChars) text += chunk;
    return text;
  };

  for (const [size, locale] of [[500, 'zh'], [1500, 'zh'], [1500, 'en']] as const) {
    const prompt = makeMultilinePrompt(size);
    const request = goalCreateRequest({
      goalId: `goal-${size}-${locale}`,
      title: makeMultilinePrompt(300),
      objective: prompt,
      completion: size === 1500 ? makeMultilinePrompt(1200) : '',
      boundary: size === 1500 ? makeMultilinePrompt(1200) : '',
      goalAgentId: 'codex',
      workspaceRef: 'workspace-x',
      permission: 'workspace_write_on_confirmation',
      operationId: `op-${size}-${locale}`,
      locale,
    });
    const params = request.normalized_parameters;
    checkCoreBounded(request.summary, 200, `summary(${size},${locale})`);
    checkCoreBounded(params.title, 200, `title(${size},${locale})`);
    checkCoreBounded(params.objective, 1000, `objective(${size},${locale})`);
    if (params.completion_criteria) checkCoreBounded(params.completion_criteria, 1000, `completion_criteria(${size},${locale})`);
    if (params.execution_boundary) checkCoreBounded(params.execution_boundary, 1000, `execution_boundary(${size},${locale})`);
    assert.equal(params.initial_todos.length, 1);
    checkCoreBounded(params.initial_todos[0]!, 400, `initial_todos[0](${size},${locale})`);
  }
});

test('a CLI that is missing is reported as unavailable, never as an empty Goal', async () => {
  await assert.rejects(readGoalState('g1', { command: ['/nonexistent/loopx-binary'] }, 5000), /loopx_unavailable/);
});

test('Controller Turn read requires Core to confirm the original session and limits the payload', async () => {
  const fixture = {
    ok: true, schema_version: 'loopx_turn_journal_inspection_v1', journal_consistent: true, journal_status: 'in_progress',
    codex_role_configuration: { host: 'codex-cli', execution_mode: 'isolated-headless',
      iteration_context: 'resume', operator_input: true, native_profile: 'private-profile' },
    codex_role_preview: { attempt: 1, observed_roles: ['controller'], native_calls: {
      controller: { sequence: 1, returned: false, input_sha256: 'private-input-digest' },
    } },
  };
  const cli = { registry: 'fixture-registry.json', command: [process.execPath, '-e',
    `if (process.argv.at(-2) !== '--match-codex-controller-session' || process.argv.at(-1) !== 'original') process.exit(1);
     if (process.env.CODEX_HOME !== 'fixture-native-profile') process.exit(2);
     console.log(JSON.stringify(${JSON.stringify(fixture)}));`, '--'] };
  const turnKey = 'sha256:' + 'a'.repeat(64);
  const subject = { goalId: 'g1', agentId: 'codex', turnKey };
  assert.deepEqual(await readControllerTurn(cli, 'original', subject, 'fixture-native-profile'), {
    ...subject, status: 'in_progress', attempt: 1, calls: [{ role: 'controller', sequence: 1, returned: false }],
    configuration: { iterationContext: 'resume', operatorInput: true },
  });
  await assert.rejects(readControllerTurn(cli, 'replacement', subject, 'fixture-native-profile'), /original_turn_unavailable/);
});

test('ordinary Codex stays writable with a legacy catalog, while a supported reader failure stays unavailable', async () => {
  const catalog = { ok: true, schema_version: 'loopx_command_reference_v0', groups: [] };
  const failingReader = (response: unknown) => ({ registry: 'fixture-registry.json', command: [process.execPath, '-e',
    `if (process.argv.at(-1) !== 'commands') process.exit(2);
     console.log(JSON.stringify(${JSON.stringify(response)}));`, '--'] });
  const legacy = failingReader(catalog);
  assert.equal(await readControllerTurn(legacy, 'ordinary'), null);
  await assert.rejects(readControllerTurn(legacy, 'original', {
    goalId: 'g1', agentId: 'codex', turnKey: 'sha256:' + 'a'.repeat(64),
  }), /original_turn_unavailable/);
  for (const response of [
    { ...catalog, features: { codex_controller_session_readback: true } },
    { ...catalog, features: { codex_controller_session_readback: 'unknown' } },
    { ...catalog, schema_version: 'unrecognized_catalog' },
  ]) {
    await assert.rejects(readControllerTurn(failingReader(response), 'unknown'), /original_turn_unavailable/);
  }
});

test('registry membership keeps a stopped or unreadable Goal distinct from a deleted Goal', () => {
  const registered = { id: 'g1', display_name: 'Release review', registry_member: true, status: 'active', activation_state: 'stopped' };
  for (const items of [[], [{ goal_id: 'g1', status: 'status_collection_failed' }]]) {
    assert.throws(() => projectGoalState({ goal_filter: 'g1', run_history: { goals: [registered] }, attention_queue: { items } }, 'g1'),
      error => error instanceof GoalStatusUnavailable && error.goalTitle === 'Release review');
  }
  assert.throws(() => projectGoalState({ goal_filter: 'g1', attention_queue: { items: [{ goal_id: 'g1', status: 'status_collection_failed' }] } }, 'g1'),
    error => error instanceof GoalStatusUnavailable && error.goalTitle === undefined);
  const removed = { ...registered, registry_member: false, status: 'legacy-runtime' };
  assert.throws(() => projectGoalState({ ...payload(), run_history: { goals: [removed] } }, 'g1'), /goal_not_found/);
});

test('OAR-managed Workbench runtimes map to --host oar --oar-runtime <runtime> with named agent_id', async () => {
  assert.equal(oarRuntimeForAdapter('pi'), 'pi');
  assert.equal(oarRuntimeForAdapter('opencode'), 'opencode');
  assert.equal(oarRuntimeForAdapter('agy'), 'antigravity');
  assert.equal(oarRuntimeForAdapter('codex'), null);

  const oarArgs = roleArguments({
    goalId: 'sample-project-maintenance',
    agentId: 'sample-validation-agent',
    project: 'sample-project-maintenance',
    workspace: '/w',
    deadline: 1800,
    validator: 'true',
    oarRuntime: 'pi',
  });
  assert.deepEqual(oarArgs.slice(0, 10), [
    '--goal-id', 'sample-project-maintenance',
    '--agent-id', 'sample-validation-agent',
    '--project', 'sample-project-maintenance',
    '--host', 'oar',
    '--oar-runtime', 'pi',
  ]);
  assert.equal(oarArgs.includes('--codex-controller-worker-preview'), false);

  const previewFixture = {
    ok: true,
    schema_version: 'loopx_turn_execution_v0',
    mode: 'run_once',
    dry_run: true,
    status: 'preview',
    host: { executable: 'built-in', kind: 'oar' },
    effects: { host_invoked: false, state_written: false, quota_spent: false, scheduler_acknowledged: false },
    route: { kind: 'ready_for_host', would_invoke_host: true, selected_todo_id: 'todo_1' },
  };
  const cli = {
    registry: 'fixture-registry.json',
    command: [
      process.execPath,
      '-e',
      `const args = process.argv.slice(2);
       if (!args.includes('--host') || args[args.indexOf('--host') + 1] !== 'oar') process.exit(1);
       if (!args.includes('--oar-runtime') || args[args.indexOf('--oar-runtime') + 1] !== 'pi') process.exit(2);
       if (!args.includes('--agent-id') || args[args.indexOf('--agent-id') + 1] !== 'sample-validation-agent') process.exit(3);
       console.log(JSON.stringify(${JSON.stringify(previewFixture)}));`,
      '--',
    ],
  };
  const preview = await previewControllerProfile(cli, {
    goalId: 'sample-project-maintenance',
    agentId: 'sample-validation-agent',
    project: 'sample-project-maintenance',
    workspace: '/w',
    deadline: 1800,
    todoId: 'todo_1',
    instance: 'turn-1',
    oarRuntime: 'pi',
  });
  assert.deepEqual(preview, { iterationContext: 'fresh', operatorInput: false, workSelected: true });

  await assert.rejects(
    () => previewControllerProfile(cli, {
      goalId: 'sample-project-maintenance',
      agentId: 'sample-validation-agent',
      project: 'sample-project-maintenance',
      workspace: '/w',
      deadline: 1800,
      todoId: 'todo_other',
      instance: 'turn-2',
      oarRuntime: 'pi',
    }),
    /controller_profile_unavailable/,
  );
});

test('default titles use the local calendar, basename paths and one clean date prefix', () => {
  const now = new Date(2026, 1, 3, 0, 5);
  assert.equal(defaultGoalTitle('[P0] 推进目标直到满足：检查 /workspace/demo/SPEC.md', now), '02-03 | 检查 SPEC.md');
  assert.equal(defaultGoalTitle('推进目标：/workspace/demo/SPEC.md', now), '02-03 | SPEC.md');
  assert.equal(defaultGoalTitle('Advance the goal until it is met: Check C:\\Samples\\docs\\HANDOFF.md', now), '02-03 | Check HANDOFF.md');
  assert.equal(defaultGoalTitle(' [P4] Advance the goal:\n 12-01|   Review\x00\t export ', now), '12-01 | Review export');
  assert.equal(defaultGoalTitle('2025-01-02 | /workspace/demo/SPEC.md', now), '2025-01-02 | SPEC.md');
  assert.equal(defaultGoalTitle('/plan check /healthz and /workspace/demo/SPEC.md', now), '02-03 | /plan check /healthz and SPEC.md');
  assert.equal(defaultGoalTitle('x'.repeat(120), now).length, 80);
});

test('a rename updates every matching binding, announces once and survives late state reads', async () => {
  const dataDir = mkdtempSync(join(tmpdir(), 'loopx-titles-'));
  const service = new LoopxService({ dataDir, adapters: new Map(), dirs: { all: () => [] } as never,
    cli: { command: [process.execPath, '-e', `require('node:fs').writeFileSync(1, ${JSON.stringify(JSON.stringify(payload()))})`, '--'] } });
  const announced: string[] = [];
  service.attach({ announceLoopx: (id: string) => announced.push(id) } as never);
  for (const id of ['one', 'two', 'other']) service.bindings.set(id, {
    goalId: id === 'other' ? 'g2' : 'g1', goalAgentId: 'codex', managedAgentId: null,
    goalInstanceId: null, workspace: dataDir, permission: 'read_only', goalTitle: 'My goal',
  });
  const pending = service.goal('one', false);
  service.syncGoalTitle('g1', 'Updated');
  assert.equal((await pending).state?.title, 'Updated');
  assert.equal((await service.goal('two', false)).state?.title, 'Updated');
  assert.equal(service.binding('other')?.goalTitle, 'My goal');
  assert.deepEqual(announced, ['one', 'two']);
  assert.equal(new LoopxBindings(join(dataDir, 'loopx-threads.json')).get('two')?.goalTitle, 'Updated');
  assert.equal((await service.goal('two', true)).binding.goalTitle, 'My goal');
  assert.deepEqual(announced, ['one', 'two', 'one', 'two']);
});

test('cliFromEnv and readGoalState preserve explicit LOOPX_WORKBENCH_LOOPX_RUNTIME_ROOT override', async () => {
  const cli = cliFromEnv({
    LOOPX_WORKBENCH_LOOPX_CMD: `${process.execPath}`,
    LOOPX_WORKBENCH_LOOPX_REGISTRY: '/custom/reg.json',
    LOOPX_WORKBENCH_LOOPX_RUNTIME_ROOT: '/custom/runtime-a',
  });
  assert.equal(cli.registry, '/custom/reg.json');
  assert.equal(cli.runtimeRoot, '/custom/runtime-a');
  assert.deepEqual(cliSourceArgs(cli), ['--registry', '/custom/reg.json', '--runtime-root', '/custom/runtime-a']);
  assert.deepEqual(cliSourceArgs({ command: ['loopx'], registry: '-reg.json', runtimeRoot: '-rt' }), [
    '--registry=-reg.json',
    '--runtime-root=-rt',
  ]);

  const legacyCli = cliFromEnv({
    LOOCHAT_LOOPX_REGISTRY: '/legacy/reg.json',
    LOOCHAT_LOOPX_RUNTIME_ROOT: '/legacy/runtime',
  });
  assert.equal(legacyCli.runtimeRoot, '/legacy/runtime');

  const state = await readGoalState('g1', {
    registry: '/custom/reg.json',
    runtimeRoot: '/custom/runtime-a',
    command: [
      process.execPath,
      '-e',
      `const args = process.argv.slice(1);
       if (args[0] !== '--registry' || args[1] !== '/custom/reg.json') process.exit(2);
       if (args[2] !== '--runtime-root' || args[3] !== '/custom/runtime-a') process.exit(3);
       console.log(JSON.stringify(${JSON.stringify(payload())}));`,
      '--',
    ],
  });
  assert.equal(state.title, 'My goal');
});

test('projectGoalState skips empty authority arrays and merges fallback layers without short-circuiting', () => {
  const state = projectGoalState({
    goal_filter: 'g1',
    run_history: {
      goals: [{
        id: 'g1',
        authority_sources: [],
        doc_registry: { items: [] },
        external_evidence: [],
      }],
    },
    attention_queue: {
      items: [{
        goal_id: 'g1',
        status: 'active',
        authority_sources: [{ id: 'row-1', title: 'Row Doc' }],
        doc_registry: { items: [{ id: 'reg-1', title: 'Registry Doc' }] },
        external_evidence: { items: [{ id: 'ext-1', title: 'External Doc' }] },
        goal_channel_projection: {
          display_name: 'My goal',
          authority_sources: [{ id: 'ch-1', title: 'Channel Doc' }],
        },
      }],
    },
  }, 'g1');
  assert.deepEqual(
    (state.authoritySources as Array<{ id: string }>).map(item => item.id),
    ['row-1', 'ch-1'],
  );
  assert.deepEqual((state.docRegistry as Array<{ id: string }>).map(item => item.id), ['reg-1']);
  assert.deepEqual((state.externalEvidence as Array<{ id: string }>).map(item => item.id), ['ext-1']);
});

test('readAuthoritySources validates ok, goal_id, exit code, and forwards deprecated_sources', async () => {
  const runFake = (script: string) => readAuthoritySources('g1', {
    command: [process.execPath, '-e', script, '--'],
  });
  await assert.rejects(
    runFake(`console.log(JSON.stringify({ ok: false, goal_id: 'g1', sources: [] }))`),
    /invalid_authority_sources/,
  );
  await assert.rejects(
    runFake(`console.log(JSON.stringify({ ok: true, goal_id: 'other', sources: [] }))`),
    /invalid_authority_sources/,
  );
  await assert.rejects(
    runFake(`console.log(JSON.stringify({ ok: true, goal_id: 'g1', sources: [] })); process.exit(1)`),
    /invalid_authority_sources/,
  );
  const items = await runFake(
    `console.log(JSON.stringify({ ok: true, goal_id: 'g1', sources: [{ id: 'spec-1' }], deprecated_sources: ['old-1'] }))`,
  );
  assert.deepEqual(items, [{ id: 'spec-1' }, { id: 'old-1', deprecated: true }]);
  const empty = await runFake(`console.log(JSON.stringify({ ok: true, goal_id: 'g1', sources: [] }))`);
  assert.equal(empty, undefined);
});

test('joinDefaults stays order-independent across multi-Agent bindings and fails closed on conflicting scope', () => {
  const mk = (entries: Array<[string, LoopxBinding]>) => {
    const file = join(mkdtempSync(join(tmpdir(), 'loopx-multi-')), 'b.json');
    const store = new LoopxBindings(file);
    for (const [id, binding] of entries) store.set(id, binding);
    return store;
  };
  const codexWorkerA: LoopxBinding = {
    goalId: 'g-multi', goalAgentId: 'codex', managedAgentId: 'worker-a',
    goalInstanceId: 'inst-1', workspace: '/srv/ws', permission: 'full_access',
  };
  const codexWorkerB: LoopxBinding = {
    goalId: 'g-multi', goalAgentId: 'codex', managedAgentId: 'worker-b',
    goalInstanceId: 'inst-1', workspace: '/srv/ws', permission: 'workspace_auto',
  };
  const claudeWorkerB: LoopxBinding = {
    goalId: 'g-multi', goalAgentId: 'claude-code', managedAgentId: 'worker-b',
    goalInstanceId: 'inst-1', workspace: '/srv/ws', permission: 'read_only',
  };

  // Same executor + different managed agents: keeps goalAgentId, clears managedAgentId, lowers permission.
  const sameExecAB = mk([['t1', codexWorkerA], ['t2', codexWorkerB]]).joinDefaults('g-multi');
  const sameExecBA = mk([['t2', codexWorkerB], ['t1', codexWorkerA]]).joinDefaults('g-multi');
  assert.deepEqual(sameExecAB, {
    workspace: '/srv/ws', goalInstanceId: 'inst-1', permission: 'workspace_auto',
    goalAgentId: 'codex', managedAgentId: null,
  });
  assert.deepEqual(sameExecBA, sameExecAB);

  // Different executors: insertion order must never pick goalAgentId or managedAgentId.
  const mixedAB = mk([['t1', codexWorkerA], ['t2', claudeWorkerB]]).joinDefaults('g-multi');
  const mixedBA = mk([['t2', claudeWorkerB], ['t1', codexWorkerA]]).joinDefaults('g-multi');
  assert.deepEqual(mixedAB, {
    workspace: '/srv/ws', goalInstanceId: 'inst-1', permission: 'read_only',
    goalAgentId: null, managedAgentId: null,
  });
  assert.deepEqual(mixedBA, mixedAB);

  // Conflicting workspace or goalInstanceId fails closed to undefined.
  assert.equal(
    mk([['t1', codexWorkerA], ['t2', { ...codexWorkerB, workspace: '/srv/other' }]]).joinDefaults('g-multi'),
    undefined,
  );
  assert.equal(
    mk([['t1', codexWorkerA], ['t2', { ...codexWorkerB, goalInstanceId: 'inst-2' }]]).joinDefaults('g-multi'),
    undefined,
  );
});
