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
  orderDispatchPresets,
  readDispatchPresetSettings,
  resolvePersistedDispatchPreset,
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

test('approvePlan persists per-task preset/workspace/permission overrides before dispatching', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'loopx-plan-override-'));
  const store = new Store(join(dir, 'wb.sqlite'));
  try {
    const launched: Array<{ agent: string; model?: string; effort?: string; permissionMode?: string }> = [];
    const manager = {
      allowedWorkdirs: [dir],
      workdirsConfig: () => ({ workdirs: [dir] }),
      subscribe: () => () => undefined,
      listAgents: async () => [
        { id: 'codex', label: 'Codex', adapter: 'codex', available: true, hidden: false },
        { id: 'agy', label: 'Agy', adapter: 'agy', available: true, hidden: false },
      ],
      createThread: async (opts: { agent: string; cwd: string; title: string; model?: string; effort?: string; permissionMode?: string }) => {
        launched.push({
          agent: opts.agent,
          model: opts.model,
          effort: opts.effort,
          permissionMode: opts.permissionMode,
        });
        return {
          id: `th-${launched.length}`,
          agent: opts.agent,
          cwd: opts.cwd,
          cwdReal: opts.cwd,
          title: opts.title,
          status: 'idle',
          model: opts.model ?? null,
          effort: opts.effort ?? null,
          permissionMode: opts.permissionMode ?? 'auto_edit',
        };
      },
      startTurn: async () => ({ turnId: 'turn-1' }),
      notifyCoordination: () => undefined,
    } as unknown as ThreadManager;

    const dispatch = new StewardDispatchService({ store, manager });

    const plan = await dispatch.taskPlan({
      requireApproval: true,
      tasks: [
        {
          title: 'Fix mobile gallery layout',
          objective: 'Turn stacked images into a compact single-row strip',
          cwd: dir,
          agent: 'codex',
          doneWhen: ['0px overflow on 390px'],
          workspace: 'existing',
        },
      ],
    });
    assert.equal(plan.status, 'awaiting_approval');
    const pendingTask = plan.tasks[0]!;
    assert.equal(pendingTask.agent, 'codex');

    const approved = await dispatch.approvePlan(plan.planId, [
      {
        taskId: pendingTask.id,
        agent: 'agy',
        model: 'gemini-4-neon',
        effort: 'high',
        permissionMode: 'ask',
        workspacePolicy: 'existing_queue',
      },
    ]);
    assert.equal(approved.tasks.length, 1);
    assert.equal(approved.tasks[0]!.agent, 'agy');
    assert.equal(approved.tasks[0]!.model, 'gemini-4-neon');
    assert.equal(approved.tasks[0]!.effort, 'high');
    assert.equal(approved.tasks[0]!.permissionMode, 'ask');
    assert.equal(approved.tasks[0]!.readonly, false);
    assert.equal(approved.tasks[0]!.workspacePolicy, 'existing_queue');
    assert.equal(launched[0]?.agent, 'agy');
    assert.equal(launched[0]?.model, 'gemini-4-neon');
    assert.equal(launched[0]?.effort, 'high');
  } finally {
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});
