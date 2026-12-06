import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { createServer } from 'node:http';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { promisify } from 'node:util';
import {
  applyDispatchPresetPatch,
  buildBuiltinDispatchPresets,
  builtinPresetId,
  DISPATCH_PRESETS_SETTING_KEY,
  EMPTY_DISPATCH_PRESET_SETTINGS,
  hasRememberedAutoDispatchPreset,
  normalizeDispatchPermissionForAgent,
  orderDispatchPresets,
  readDispatchPresetSettings,
  resolvePersistedDispatchPreset,
  supportedDispatchPermissionModes,
} from '../src/dispatch-presets.js';
import { Store } from '../src/store.js';
import { StewardDispatchService } from '../src/steward-dispatch.js';
import type { ThreadManager } from '../src/threads.js';

const execFileAsync = promisify(execFile);

test('buildBuiltinDispatchPresets filters unavailable agents and derives models/efforts dynamically', () => {
  const builtins = buildBuiltinDispatchPresets(
    [
      { id: 'codex', label: 'Codex', adapter: 'codex', available: true, capabilities: { effortLevels: ['low', 'medium', 'high'], permissionModes: ['ask', 'auto_edit'] } },
      { id: 'agy', label: 'Agy', adapter: 'agy', available: true, capabilities: { effortLevels: ['medium', 'high'], permissionModes: ['auto_edit', 'full_access'] } },
      { id: 'claude', label: 'Claude Code', adapter: 'claude', available: true, capabilities: { effortLevels: ['low', 'medium', 'high'], permissionModes: ['ask', 'auto_edit'] } },
      { id: 'offline-agent', label: 'Offline', adapter: 'pi', available: false },
      { id: 'hidden-agent', label: 'Hidden', adapter: 'pi', available: true, hidden: true },
    ],
    {
      agy: [{ id: 'gemini-4-neon', label: 'Gemini 4 Neon', default: true, efforts: ['medium', 'high'] }],
      claude: [
        { id: 'claude-sonnet-latest', label: 'Sonnet', default: true },
        { id: 'claude-opus-latest', label: 'Opus', efforts: ['low', 'medium', 'high'] },
      ],
      codex: [],
    },
    { primaryModelFallback: '主力模型', effortLabel: (e) => (e === 'high' ? '高思考' : '中思考') },
  );

  assert.deepEqual(builtins.map((b) => b.agent), ['agy', 'claude', 'codex']);
  assert.equal(builtins[0]!.name, 'Agy · Gemini 4 Neon · 高思考');
  assert.equal(builtins[0]!.model, 'gemini-4-neon');
  assert.equal(builtins[0]!.effort, 'high');
  assert.equal(builtins[1]!.model, 'claude-opus-latest');
  assert.equal(builtins[1]!.effort, 'medium');
  assert.equal(builtins[2]!.name, 'Codex · 主力模型 · 中思考');
  assert.equal(builtins[2]!.model, null);
});

test('orderDispatchPresets pins [thread] 1st, [global] 2nd, [custom] 3rd, [builtin] 4th', () => {
  const builtins = [
    { id: builtinPresetId('agy'), name: 'Agy Rec', agent: 'agy', model: 'g4', effort: 'high', permissionMode: 'auto_edit' as const, builtin: true },
    { id: builtinPresetId('codex'), name: 'Codex Rec', agent: 'codex', model: null, effort: 'medium', permissionMode: 'auto_edit' as const, builtin: true },
  ];
  const custom = [
    { id: 'preset_c1', name: 'Fast Review', agent: 'claude', model: 'sonnet', effort: 'low', permissionMode: 'read_only' as const, builtin: false },
    { id: 'preset_c2', name: 'Deep Impl', agent: 'codex', model: 'gpt-5', effort: 'high', permissionMode: 'auto_edit' as const, builtin: false },
  ];

  const ordered = orderDispatchPresets(custom, builtins, {
    threadDefaultPresetId: builtinPresetId('codex'),
    globalDefaultPresetId: 'preset_c2',
  });

  assert.deepEqual(
    ordered.map((entry) => [entry.preset.id, entry.badges]),
    [
      [builtinPresetId('codex'), ['thread', 'builtin']],
      ['preset_c2', ['global', 'custom']],
      ['preset_c1', ['custom']],
      [builtinPresetId('agy'), ['builtin']],
    ],
  );
});

test('applyDispatchPresetPatch persists custom presets, defaults, builtin snapshots, and cleans deleted refs', () => {
  let settings = readDispatchPresetSettings(null);
  settings = applyDispatchPresetPatch(settings, {
    upsertPreset: { id: 'p_fast', name: 'Fast', agent: 'codex', model: 'gpt-5', effort: 'low', permissionMode: 'auto_edit' },
    globalDefaultPresetId: 'p_fast',
    threadDefault: { threadId: 'th-1', presetId: builtinPresetId('agy') },
    builtinSnapshot: { id: builtinPresetId('agy'), agent: 'agy', model: 'gemini-4-neon', effort: 'high', permissionMode: 'auto_edit' },
    autoDispatchWithPreset: true,
  });

  assert.equal(settings.autoDispatchWithPreset, true);
  const forTh1 = resolvePersistedDispatchPreset(settings, 'th-1');
  assert.equal(forTh1?.agent, 'agy');
  assert.equal(forTh1?.model, 'gemini-4-neon');
  assert.equal(forTh1?.effort, 'high');

  const forTh2 = resolvePersistedDispatchPreset(settings, 'th-2');
  assert.equal(forTh2?.agent, 'codex');
  assert.equal(forTh2?.model, 'gpt-5');

  settings = applyDispatchPresetPatch(settings, { deletePresetId: 'p_fast' });
  assert.equal(settings.customPresets.length, 0);
  assert.equal(settings.globalDefaultPresetId, null);
});

test('supportedDispatchPermissionModes and normalizeDispatchPermissionForAgent align with adapter capabilities', () => {
  const claude = { capabilities: { permissionModes: ['ask', 'auto_edit', 'full_access'] } };
  const traex = { capabilities: { permissionModes: ['auto_edit', 'full_access'] } };
  const oar = { capabilities: { permissionModes: ['full_access'], defaultPermissionMode: 'full_access' } };
  const pi = { capabilities: { permissionModes: [] } };

  assert.deepEqual(supportedDispatchPermissionModes(claude), ['auto_edit', 'ask', 'full_access', 'read_only']);
  assert.deepEqual(supportedDispatchPermissionModes(traex), ['auto_edit', 'full_access']);
  assert.deepEqual(supportedDispatchPermissionModes(oar), ['full_access']);
  assert.deepEqual(supportedDispatchPermissionModes(pi), ['auto_edit']);

  assert.equal(normalizeDispatchPermissionForAgent('read_only', claude), 'read_only');
  assert.equal(normalizeDispatchPermissionForAgent('read_only', traex), 'auto_edit');
  assert.equal(normalizeDispatchPermissionForAgent('ask', traex), 'auto_edit');
  assert.equal(normalizeDispatchPermissionForAgent('auto_edit', oar), 'full_access');
  assert.equal(normalizeDispatchPermissionForAgent('full_access', pi), 'auto_edit');
  assert.equal(normalizeDispatchPermissionForAgent('read_only', pi), 'auto_edit');
});

test('first-time writable main-dispatch without preset pauses on awaiting_approval, rememberScope enables direct dispatch, and high-risk ownerStep still blocks', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'dispatch-auto-remember-'));
  const store = new Store(join(dir, 'hub.db'));
  try {
    const createdThreads: Array<Record<string, unknown>> = [];
    const fakeManager = {
      allowedWorkdirs: [dir],
      workdirsConfig: () => ({ workdirs: [dir] }),
      subscribe: () => () => undefined,
      listAgents: async () => [
        { id: 'claude', label: 'Claude', adapter: 'claude', available: true, hidden: false },
        { id: 'codex', label: 'Codex', adapter: 'codex', available: true, hidden: false },
        { id: 'agy', label: 'Agy', adapter: 'agy', available: true, hidden: false },
      ],
      createThread: async (opts: Record<string, unknown>) => {
        createdThreads.push(opts);
        return {
          id: `th_${createdThreads.length}`,
          agent: opts.agent,
          cwd: opts.cwd,
          title: opts.title,
          model: opts.model ?? null,
          effort: opts.effort ?? null,
          status: 'idle',
        };
      },
      startTurn: async () => ({ turnId: `turn_${createdThreads.length}` }),
      notifyCoordination: () => undefined,
    } as unknown as ThreadManager;

    const dispatch = new StewardDispatchService({ store, manager: fakeManager });
    store.createThread({ id: 'main-A', agent: 'claude', cwd: dir, title: 'Main A', permissionMode: 'auto_edit', model: null, effort: null });
    store.createThread({ id: 'main-B', agent: 'claude', cwd: dir, title: 'Main B', permissionMode: 'auto_edit', model: null, effort: null });
    store.createThread({ id: 'main-C', agent: 'claude', cwd: dir, title: 'Main C', permissionMode: 'auto_edit', model: null, effort: null });

    const routeA = { channel: 'main_conversation', goalId: 'g1', parentThreadId: 'main-A', originId: 'main-A' };
    const routeB = { channel: 'main_conversation', goalId: 'g2', parentThreadId: 'main-B', originId: 'main-B' };
    const routeC = { channel: 'main_conversation', goalId: 'g3', parentThreadId: 'main-C', originId: 'main-C' };

    // 1. Fresh thread with NO remembered preset, no explicit --agent, writable -> auto awaiting_approval plan card!
    const firstA = await dispatch.sessionHandoff({
      mode: 'spawn',
      cwd: dir,
      title: 'First writable dispatch',
      objective: 'Implement feature',
      doneWhen: ['Tests pass'],
      returnRoute: routeA,
    });
    assert.equal(firstA.task.status, 'awaiting_approval');
    assert.equal(firstA.threadId, null);
    assert.ok(firstA.task.planId);
    assert.equal(createdThreads.length, 0);

    // 2. Readonly dispatch on fresh thread starts directly without plan card.
    const roFresh = await dispatch.sessionHandoff({
      mode: 'spawn',
      cwd: dir,
      title: 'Readonly inspect',
      objective: 'Audit files',
      readonly: true,
      returnRoute: routeB,
    });
    assert.equal(roFresh.task.status, 'running');
    assert.ok(roFresh.threadId);

    // 3. Explicit --agent on fresh thread starts directly without plan card.
    const explicitFresh = await dispatch.sessionHandoff({
      mode: 'spawn',
      cwd: dir,
      agent: 'codex',
      title: 'Explicit agent task',
      objective: 'Run directly',
      doneWhen: ['Done'],
      returnRoute: routeB,
    });
    assert.equal(explicitFresh.task.status, 'running');
    assert.equal(explicitFresh.task.agent, 'codex');
    dispatch.markTaskCompleted(explicitFresh.task.id);

    // 4. Explicit requireApproval: false starts directly without plan card (unless ownerStep is set).
    const explicitBypass = await dispatch.sessionHandoff({
      mode: 'spawn',
      cwd: dir,
      title: 'Explicit no approval',
      objective: 'Skip card explicitly',
      doneWhen: ['Done'],
      requireApproval: false,
      returnRoute: routeB,
    });
    assert.equal(explicitBypass.task.status, 'running');
    dispatch.markTaskCompleted(explicitBypass.task.id);

    // 5. Approve firstA with overrides + rememberScope: 'thread' -> launches & enables autoDispatchByThread['main-A'].
    const approvedA = await dispatch.approvePlan(
      firstA.task.planId!,
      [
        {
          taskId: firstA.task.id,
          agent: 'agy',
          model: 'gemini-4-neon',
          effort: 'high',
          permissionMode: 'auto_edit',
        },
      ],
      { rememberScope: 'thread' },
    );
    assert.equal(approvedA.tasks[0]!.status, 'running');
    assert.equal(approvedA.tasks[0]!.agent, 'agy');
    assert.equal(approvedA.tasks[0]!.model, 'gemini-4-neon');
    assert.equal(approvedA.tasks[0]!.effort, 'high');
    assert.equal(approvedA.dispatchPresets?.autoDispatchByThread?.['main-A'], true);
    assert.equal(approvedA.dispatchPresets?.autoDispatchWithPreset, false);
    dispatch.markTaskCompleted(approvedA.tasks[0]!.id);

    const checkA = hasRememberedAutoDispatchPreset(approvedA.dispatchPresets!, 'main-A');
    assert.equal(checkA.autoDispatch, true);
    assert.equal(checkA.scope, 'thread');
    assert.equal(checkA.preset?.agent, 'agy');

    // 6. Second main-dispatch on main-A without --agent now starts directly using remembered thread preset!
    const secondA = await dispatch.sessionHandoff({
      mode: 'spawn',
      cwd: dir,
      title: 'Second writable dispatch on A',
      objective: 'Follow-up implementation',
      doneWhen: ['Verified'],
      returnRoute: routeA,
    });
    assert.equal(secondA.task.status, 'running');
    assert.ok(secondA.threadId);
    assert.equal(secondA.task.agent, 'agy');
    assert.equal(secondA.task.model, 'gemini-4-neon');
    assert.equal(secondA.task.effort, 'high');
    dispatch.markTaskCompleted(secondA.task.id);

    // 7. High-risk ownerStep (money/outward/irreversible) MUST still require approval even with remembered auto-dispatch!
    for (const step of ['money', 'outward', 'irreversible'] as const) {
      const risky = await dispatch.sessionHandoff({
        mode: 'spawn',
        cwd: dir,
        title: `Risky ${step}`,
        objective: `Execute ${step} operation`,
        doneWhen: ['Confirmed'],
        ownerStep: step,
        returnRoute: routeA,
      });
      assert.equal(risky.task.status, 'awaiting_approval', `ownerStep=${step} must never be bypassed`);
      assert.equal(risky.threadId, null);
    }

    // 8. Another thread (main-B) without thread or global remember STILL pauses on awaiting_approval.
    const firstB = await dispatch.sessionHandoff({
      mode: 'spawn',
      cwd: dir,
      title: 'First writable dispatch on B',
      objective: 'Wait for B preset',
      doneWhen: ['Done'],
      returnRoute: routeB,
    });
    assert.equal(firstB.task.status, 'awaiting_approval');

    // 9. Approve firstB with rememberScope: 'global' -> opens global autoDispatchWithPreset & launches directly on main-C!
    const approvedB = await dispatch.approvePlan(
      firstB.task.planId!,
      [
        {
          taskId: firstB.task.id,
          agent: 'codex',
          model: 'gpt-5.4',
          effort: 'medium',
          permissionMode: 'auto_edit',
        },
      ],
      { rememberScope: 'global' },
    );
    assert.equal(approvedB.dispatchPresets?.autoDispatchWithPreset, true);
    assert.ok(approvedB.dispatchPresets?.globalDefaultPresetId);
    dispatch.markTaskCompleted(approvedB.tasks[0]!.id);

    const directC = await dispatch.sessionHandoff({
      mode: 'spawn',
      cwd: dir,
      title: 'First writable dispatch on C after global remember',
      objective: 'Should launch directly via global default',
      doneWhen: ['Done'],
      returnRoute: routeC,
    });
    assert.equal(directC.task.status, 'running');
    assert.equal(directC.task.agent, 'codex');
    assert.equal(directC.task.model, 'gpt-5.4');
    assert.equal(directC.task.effort, 'medium');
  } finally {
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

test('StewardDispatchService resolves thread preset -> global preset -> fallback and respects explicit args', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'dispatch-presets-test-'));
  const store = new Store(join(dir, 'hub.db'));
  try {
    const fakeManager = {
      allowedWorkdirs: [dir],
      workdirsConfig: () => ({ workdirs: [dir] }),
      subscribe: () => () => undefined,
      listAgents: async () => [
        { id: 'claude', label: 'Claude', adapter: 'claude', available: true, hidden: false },
        { id: 'codex', label: 'Codex', adapter: 'codex', available: true, hidden: false },
        { id: 'agy', label: 'Agy', adapter: 'agy', available: true, hidden: false },
      ],
      createThread: async (opts: Record<string, unknown>) => ({
        id: `th_${Math.random().toString(36).slice(2, 8)}`,
        agent: opts.agent,
        cwd: opts.cwd,
        title: opts.title,
        model: opts.model ?? null,
        effort: opts.effort ?? null,
        status: 'idle',
      }),
      startTurn: async () => ({ turnId: 'turn_1' }),
      notifyCoordination: () => undefined,
    } as unknown as ThreadManager;

    const dispatch = new StewardDispatchService({ store, manager: fakeManager });
    store.createThread({ id: 'parent-A', agent: 'claude', cwd: dir, title: 'Main A', permissionMode: 'auto_edit', model: null, effort: null });
    store.createThread({ id: 'parent-B', agent: 'claude', cwd: dir, title: 'Main B', permissionMode: 'auto_edit', model: null, effort: null });

    const saved = applyDispatchPresetPatch(
      applyDispatchPresetPatch(EMPTY_DISPATCH_PRESET_SETTINGS, {
        upsertPreset: { id: 'p_global', name: 'Global Codex', agent: 'codex', model: 'codex-pro', effort: 'medium', permissionMode: 'auto_edit' },
        globalDefaultPresetId: 'p_global',
      }),
      {
        upsertPreset: { id: 'p_thread', name: 'Thread Agy', agent: 'agy', model: 'gemini-4-neon', effort: 'high', permissionMode: 'auto_edit' },
        threadDefault: { threadId: 'parent-A', presetId: 'p_thread' },
      },
    );
    store.saveHubSetting(DISPATCH_PRESETS_SETTING_KEY, saved);

    // 1. Thread preset wins for parent-A
    const resA = await dispatch.sessionHandoff({
      mode: 'spawn',
      cwd: dir,
      title: 'Task on thread A',
      objective: 'Verify thread preset',
      doneWhen: ['Checked'],
      returnRoute: { channel: 'main_conversation', goalId: 'g1', parentThreadId: 'parent-A' },
    });
    assert.equal(resA.task.agent, 'agy');
    assert.equal(resA.task.model, 'gemini-4-neon');
    assert.equal(resA.task.effort, 'high');

    // 2. Global preset wins for parent-B (no thread override)
    const resB = await dispatch.sessionHandoff({
      mode: 'spawn',
      cwd: dir,
      title: 'Task on thread B',
      objective: 'Verify global preset',
      doneWhen: ['Checked'],
      returnRoute: { channel: 'main_conversation', goalId: 'g1', parentThreadId: 'parent-B' },
    });
    assert.equal(resB.task.agent, 'codex');
    assert.equal(resB.task.model, 'codex-pro');
    assert.equal(resB.task.effort, 'medium');

    // 3. Explicit --agent claude overrides preset AND does not leak agy's model/effort
    const resExplicit = await dispatch.sessionHandoff({
      mode: 'spawn',
      cwd: dir,
      agent: 'claude',
      effort: 'low',
      title: 'Explicit Claude task',
      objective: 'Verify explicit override',
      doneWhen: ['Checked'],
      returnRoute: { channel: 'main_conversation', goalId: 'g1', parentThreadId: 'parent-A' },
    });
    assert.equal(resExplicit.task.agent, 'claude');
    assert.equal(resExplicit.task.model, null);
    assert.equal(resExplicit.task.effort, 'low');
  } finally {
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

test('bin/loopx-context main-dispatch forwards --effort to steward_session_handoff RPC', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'loopx-cli-effort-'));
  const sockPath = join(dir, 'main.sock');
  let captured: Record<string, unknown> | null = null;
  const server = createServer((req, res) => {
    let raw = '';
    req.setEncoding('utf8');
    req.on('data', (chunk) => { raw += chunk; });
    req.on('end', () => {
      captured = JSON.parse(raw) as Record<string, unknown>;
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true }));
    });
  });

  await new Promise<void>((res) => server.listen(sockPath, res));
  try {
    const cliPath = resolve(process.cwd(), 'bin/loopx-context');
    const { stdout } = await execFileAsync(
      process.execPath,
      [cliPath, 'main-dispatch', '--agent', 'agy', '--model', 'gemini-4-neon', '--effort', 'high', '--title', 'Effort test', '--message', 'Run check'],
      {
        env: {
          ...process.env,
          LOOPX_WORKBENCH_MAIN_SOCKET: sockPath,
          LOOPX_WORKBENCH_MAIN_TOKEN: 'tok-test',
        },
      },
    );
    assert.ok(stdout.includes('"ok":true'));
    assert.equal(captured?.method, 'steward_session_handoff');
    const params = captured?.params as Record<string, unknown>;
    assert.equal(params.agent, 'agy');
    assert.equal(params.model, 'gemini-4-neon');
    assert.equal(params.effort, 'high');
    assert.equal(params.objective, 'Run check');
  } finally {
    await new Promise<void>((res) => server.close(() => res()));
    rmSync(dir, { recursive: true, force: true });
  }
});
