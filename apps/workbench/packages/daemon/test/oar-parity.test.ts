import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import type { AddressInfo } from 'node:net';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test as nodeTest } from 'node:test';
import { scriptedRuntime } from '@botiverse/oar/testing';
import type { AccountUsageSnapshot, AvailableInstallation, InstallationSnapshot, Runtime, Session, SessionOptions, UpdateCheck, UtcInstant } from '@botiverse/oar/browser';
import {
  LocalOarBackend,
  OarAdapter,
  isSupportedOarNodeVersion,
  mapOarAccountUsage,
  mapOarCommands,
  mapOarMcpServers,
  mapOarSkills,
  mapOarUpdateCheck,
} from '../src/adapters/oar.js';
import { OarSessionDriver, assertOarAbortConfirmed, createOarTurnProjector } from '../src/adapters/oar-events.js';
import { McpManager } from '../src/mcp.js';
import { SkillsManager } from '../src/skills.js';
import { observeNativeOarSession } from '../src/adapters/oar-status.js';
import type { AgentAdapter, TurnHooks } from '../src/adapters/types.js';
import { AttachmentStore } from '../src/attachments.js';
import type { EmittedEvent } from '../src/events.js';
import { createHttpServer } from '../src/http.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { Workdirs } from '../src/workdirs.js';

const test = isSupportedOarNodeVersion(process.versions.node) ? nodeTest : nodeTest.skip;
const hooks = (events: EmittedEvent[] = []): TurnHooks => ({
  emit: event => events.push(event),
  requestApproval: async () => ({ cancelled: true }),
});

function executableInstall(command: string, version?: string): AvailableInstallation {
  return { kind: 'available', via: 'executable', command, ...(version ? { version } : {}) };
}

nodeTest('pure OAR mappers handle commands, skills, MCP servers, account usage, and update checks', () => {
  assert.deepEqual(
    mapOarCommands([
      { name: '/review', description: ' Review diff ', argumentHint: ' [base] ', source: 'prompt' },
      { name: 'review', description: 'duplicate ignored' },
      { name: 'deploy', description: 'Deploy skill', source: 'skill' },
      { name: 'help', description: 'Built-in help', source: 'builtin' },
      { name: 'custom', description: 'Custom command', source: 'unknown-origin' },
      { name: '   ', description: 'blank ignored' },
    ]),
    [
      { name: 'review', description: 'Review diff', hint: '[base]', kind: 'prompt' },
      { name: 'deploy', description: 'Deploy skill', kind: 'skill' },
      { name: 'help', description: 'Built-in help', kind: 'command' },
      { name: 'custom', description: 'Custom command' },
    ],
  );

  assert.deepEqual(
    mapOarSkills([
      { name: 'ship', description: ' Ship release ', path: '/tmp/skills/ship/SKILL.md', source: 'user', scope: 'user', userInvocable: true },
      { name: 'bundled-helper', description: 'Builtin helper', scope: 'builtin', plugin: 'core', enabled: true },
      { name: '   ' },
    ], '2026-12-05T00:00:00.000Z'),
    [
      {
        name: 'ship',
        description: 'Ship release',
        path: '/tmp/skills/ship/SKILL.md',
        source: 'user',
        scope: 'user',
        userInvocable: true,
        observedAt: '2026-12-05T00:00:00.000Z',
      },
      {
        name: 'bundled-helper',
        description: 'Builtin helper',
        scope: 'builtin',
        plugin: 'core',
        enabled: true,
        observedAt: '2026-12-05T00:00:00.000Z',
      },
    ],
  );

  assert.deepEqual(
    mapOarMcpServers([
      { id: 'srv-1', name: 'github', status: 'connected', authStatus: 'authenticated', enabled: true, source: 'user', toolCount: 12 },
      { id: 'linear', name: 'linear', source: 'project', error: 'auth expired' },
      { id: '', name: '  ' },
    ]),
    [
      {
        name: 'github',
        config: { id: 'srv-1', status: 'connected', authStatus: 'authenticated', enabled: true, source: 'user', toolCount: 12 },
        sourcePath: 'user',
        readOnly: true,
      },
      {
        name: 'linear',
        config: { source: 'project', error: 'auth expired' },
        sourcePath: 'project',
        readOnly: true,
      },
    ],
  );

  const checkedAt = '2026-12-05T12:00:00.000Z';
  assert.deepEqual(
    mapOarAccountUsage({
      kind: 'available',
      plan: 'Pro',
      rateLimited: false,
      windows: [
        { label: '5-hour', usedRatio: 0.425, resetsAt: '2026-12-05T15:00:00.000Z' as UtcInstant, scope: { kind: 'account' } },
        { label: 'Droid Core Weekly', usedRatio: 0.8, scope: { kind: 'models', name: 'Droid Core' } },
        { label: 'Extra Usage monthly limit', usedRatio: 0.25, scope: { kind: 'account' } },
      ],
      credits: { available: true, balance: '$14.50' },
    }, 'Factory Droid', checkedAt),
    {
      windows: [
        { label: '5H', usedPercent: 42.5, resetsAt: '2026-12-05T15:00:00.000Z' },
        { label: '7D', scope: 'Droid Core', usedPercent: 80 },
        { label: 'Extra Usage monthly limit', usedPercent: 25 },
      ],
      balances: [{ scope: 'Extra usage', amount: '$14.50' }],
      plan: { id: 'Pro', label: 'Pro' },
      checkedAt,
    },
  );

  assert.deepEqual(
    mapOarAccountUsage({ kind: 'available', rateLimited: true, windows: [], credits: { available: true, unlimited: true } }, 'Grok Build', checkedAt),
    { windows: [], note: 'Unlimited extra credits · Account is currently rate limited', checkedAt },
  );

  assert.deepEqual(
    mapOarAccountUsage({ kind: 'unsupported', reason: 'version_unsupported', installedVersion: '1.0.0', requiredVersion: '1.2.0' }, 'Kimi Code', checkedAt),
    { windows: [], note: 'Kimi Code 1.0.0 does not support plan usage (requires 1.2.0+).', checkedAt },
  );

  assert.deepEqual(
    mapOarAccountUsage({ kind: 'unavailable', reason: 'access_token_expired' }, 'Kimi Code', checkedAt),
    { windows: [], note: 'Kimi Code access token expired; sign in again to refresh usage.', checkedAt },
  );

  assert.throws(
    () => mapOarAccountUsage({ kind: 'reauth_required', reason: 'not_authenticated' }, 'Grok Build', checkedAt),
    (err: any) => err?.status === 409 && err?.details?.code === 'agent_login_required',
  );

  assert.deepEqual(
    mapOarUpdateCheck({ kind: 'ok', installed: '1.0.0', latest: '1.2.0', updateAvailable: true, channel: 'stable', source: 'cli' }),
    { status: 'available', installed: '1.0.0', latest: '1.2.0', channel: 'stable', source: 'cli' },
  );
  assert.deepEqual(
    mapOarUpdateCheck({ kind: 'ok', installed: '1.2.0', latest: '1.2.0', updateAvailable: false, source: 'cli' }),
    { status: 'current', installed: '1.2.0', latest: '1.2.0', source: 'cli' },
  );
  assert.deepEqual(
    mapOarUpdateCheck({ kind: 'unavailable', reason: 'package_manager', source: 'brew' }),
    { status: 'unavailable', reason: 'package_manager', source: 'brew' },
  );
});

nodeTest('shared OAR session driver and abort confirmation enforce unified lifecycle invariants', async () => {
  assert.doesNotThrow(() => assertOarAbortConfirmed({ kind: 'accepted' }));
  assert.doesNotThrow(() => assertOarAbortConfirmed({ kind: 'rejected', code: 'no_active_turn', reason: 'idle' }));
  assert.throws(() => assertOarAbortConfirmed({ kind: 'rejected', code: 'busy', reason: 'cannot cancel' }), /cannot cancel/);
  assert.throws(() => assertOarAbortConfirmed(null), /could not confirm cancellation/);

  const driver = new OarSessionDriver('root-1');
  const closedCalls: string[] = [];
  driver.onClosed(() => { throw new Error('listener bug must not break cleanup'); });
  driver.onClosed(() => { closedCalls.push('second'); });

  const gate = Promise.withResolvers<void>();
  const firstTurn = driver.runTurn({ text: 'one', images: [] }, hooks(), async () => {
    await gate.promise;
    return { kind: 'ended', outcome: { kind: 'completed' } };
  });
  await assert.rejects(
    driver.runTurn({ text: 'concurrent', images: [] }, hooks(), async () => ({ kind: 'ended', outcome: { kind: 'completed' } })),
    /already has an active turn/,
  );
  gate.resolve();
  assert.equal((await firstTurn).stopReason, 'end_turn');

  let closeRuns = 0;
  await Promise.all([
    driver.closeOnce(async () => { closeRuns += 1; }),
    driver.closeOnce(async () => { closeRuns += 1; }),
  ]);
  assert.equal(closeRuns, 1, 'concurrent closes must be deduplicated');
  assert.equal(driver.isClosed, true);
  assert.deepEqual(closedCalls, ['second']);
  let lateCalled = 0;
  driver.onClosed(() => { lateCalled += 1; });
  assert.equal(lateCalled, 1, 'listener registered after close must fire immediately');
  await assert.rejects(
    driver.runTurn({ text: 'after close', images: [] }, hooks(), async () => ({ kind: 'ended', outcome: { kind: 'completed' } })),
    /closed/,
  );
});

test('OarAdapter.commands passes cwd and sanitized env, and degrades gracefully on unsupported/unavailable', async () => {
  const seen: Array<{ cwd?: string; env?: SessionOptions['env'] }> = [];
  const base = scriptedRuntime({ id: 'grok', turn() {} });
  const okAdapter = new OarAdapter('grok', [], { CUSTOM_VAR: '1' }, async () => ({
    ...base,
    commands: async (_installation, opts) => {
      seen.push({ cwd: opts?.cwd, env: opts?.env });
      return {
        kind: 'ok',
        scope: { kind: 'workspace', cwd: opts?.cwd ?? '/tmp' },
        observedAt: '2026-12-05T00:00:00.000Z',
        view: 'discovered',
        partial: false,
        items: [{ name: '/plan', description: 'Draft a plan', argumentHint: '<goal>', source: 'command' }],
      };
    },
  }));
  assert.deepEqual(await okAdapter.commands('/workspace/proj'), [
    { name: 'plan', description: 'Draft a plan', hint: '<goal>', kind: 'command' },
  ]);
  assert.equal(seen[0]?.cwd, '/workspace/proj');
  assert.equal(seen[0]?.env?.CUSTOM_VAR, '1');
  assert.equal(seen[0]?.env?.LOOCHAT_HUB_TOKEN, null);

  for (const mode of ['unsupported', 'unavailable', 'throw'] as const) {
    const fallbackAdapter = new OarAdapter('grok', [], {}, async () => ({
      ...base,
      commands: async () => {
        if (mode === 'throw') throw new Error('boom');
        if (mode === 'unsupported') return { kind: 'unsupported', code: 'transport_unavailable', reason: 'not supported' };
        return { kind: 'unavailable', code: 'timeout', reason: 'timed out' };
      },
    }));
    assert.deepEqual(await fallbackAdapter.commands('/tmp'), []);
  }
});

test('real OAR runtime capability matrix matches quota, fork (v1 vs v2), and checkUpdate declarations', async () => {
  const expectedQuota = new Set(['factory', 'grok', 'kimi']);
  const expectedCheckUpdate = new Set(['devin', 'factory', 'grok', 'kimi']);
  const ids = ['cursor', 'codebuddy', 'devin', 'factory', 'grok', 'kimi', 'opencode', 'qoder', 'qwen'] as const;

  for (const id of ids) {
    const mod = await import(`@botiverse/oar/runtimes/${id}`);
    const runtime: Runtime = id === 'cursor'
      ? mod.createCursorRuntime({ execution: 'subprocess', sdkModule: '/tmp/cursor-sdk-placeholder.mjs', envBase: 'clean' })
      : mod[`${id}Runtime`];
    assert.equal(typeof runtime.commands, 'function', `${id} exposes commands`);
    assert.equal(typeof runtime.skills, 'function', `${id} exposes skills`);
    assert.equal(typeof runtime.mcpServers, 'function', `${id} exposes mcpServers`);
    assert.equal(typeof runtime.accountUsage === 'function', expectedQuota.has(id), `${id} accountUsage`);
    assert.equal(typeof runtime.checkUpdate === 'function', expectedCheckUpdate.has(id), `${id} checkUpdate`);

    const probeInstall: AvailableInstallation = id === 'cursor'
      ? { kind: 'available', via: 'bundled' }
      : executableInstall(`/usr/local/bin/${id}`, id === 'opencode' ? '2.2.0' : '1.0.0');
    const adapter = new OarAdapter(id, [], {}, async () => {
      const isolated = runtime.withPlacement('isolated');
      const mocked: Runtime = { ...isolated, installation: async () => probeInstall, withPlacement: () => mocked };
      return mocked;
    });
    assert.equal(await adapter.available(), true);
    assert.equal(adapter.capabilities.quota, expectedQuota.has(id), `${id} capabilities.quota`);
    assert.equal(adapter.capabilities.fork, id === 'opencode', `${id} capabilities.fork`);
    assert.equal(adapter.capabilities.forkAt, false, `${id} must never falsely advertise forkAt without history`);
    assert.equal(adapter.capabilities.forkInto, false, `${id} must not advertise forkInto`);
  }

  // OpenCode v1 must NOT advertise fork even though opencode v2 does.
  const { opencodeRuntime } = await import('@botiverse/oar/runtimes/opencode');
  const opencodeV1 = new OarAdapter('opencode', [], {}, async () => {
    const isolated = opencodeRuntime.withPlacement('isolated');
    const mocked: Runtime = { ...isolated, installation: async () => executableInstall('/usr/local/bin/opencode', '1.5.0'), withPlacement: () => mocked };
    return mocked;
  });
  assert.equal(await opencodeV1.available(), true);
  assert.equal(opencodeV1.capabilities.fork, false);
  assert.equal(opencodeV1.capabilities.forkAt, false);
});

test('OAR read-only skills and MCP inventories integrate with Workbench HTTP routes without exposing write paths', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-oar-inventory-'));
  const writableSkillsDir = join(dir, 'writable-skills');
  const oarOnlySkillFile = join(dir, 'oar-only', 'SKILL.md');
  const workdir = join(dir, 'workspace');
  mkdirSync(join(writableSkillsDir, 'shared-skill'), { recursive: true });
  writeFileSync(join(writableSkillsDir, 'shared-skill', 'SKILL.md'), '---\nname: shared-skill\ndescription: Shared writable skill\n---\n# Shared\n');
  mkdirSync(join(writableSkillsDir, 'alias-target'));
  writeFileSync(join(writableSkillsDir, 'alias-target', 'SKILL.md'), '# Actual alias target');
  mkdirSync(join(dir, 'oar-only'), { recursive: true });
  writeFileSync(oarOnlySkillFile, '# OAR Skill\nRead-only instructions.\n');
  mkdirSync(workdir, { recursive: true });

  const base = scriptedRuntime({ id: 'grok', turn() {} });
  const observedCwds: string[] = [];

  const grokAdapter = new OarAdapter('grok', [], {}, async () => ({
    ...base,
    installation: async () => executableInstall('/usr/bin/grok', '1.0.90'),
    skills: async (_installation, opts) => {
      if (opts?.cwd) observedCwds.push(`skills:${opts.cwd}`);
      return {
        kind: 'ok',
        scope: { kind: 'workspace', cwd: opts?.cwd ?? workdir },
        observedAt: '2026-12-05T10:00:00.000Z',
        view: 'discovered',
        partial: true,
        items: [
          { name: 'shared-skill', description: 'Native alias for another folder', path: join(writableSkillsDir, 'alias-target', 'SKILL.md'), scope: 'user', source: 'user' },
          { name: 'oar-file-skill', description: 'File-backed read-only skill', path: oarOnlySkillFile, scope: 'project', source: 'project' },
          { name: 'oar-builtin', description: 'Bundled Grok helper', scope: 'builtin', source: 'bundled', plugin: 'grok-core' },
        ],
      };
    },
    mcpServers: async (_installation, opts) => {
      if (opts?.cwd) observedCwds.push(`mcp:${opts.cwd}`);
      return {
        kind: 'ok',
        scope: { kind: 'workspace', cwd: opts?.cwd ?? workdir },
        observedAt: '2026-12-05T10:00:00.000Z',
        view: 'discovered',
        partial: true,
        items: [
          { id: 'github', name: 'github', status: 'connected', source: 'user', toolCount: 8 },
        ],
      };
    },
  }));

  const unavailableOar = new OarAdapter('kimi', [], {}, async () => ({
    ...base,
    installation: async () => executableInstall('/usr/bin/kimi', '1.0.0'),
    skills: async () => ({ kind: 'unavailable', code: 'timeout', reason: 'kimi timed out' }),
    mcpServers: async () => ({ kind: 'unavailable', code: 'query_failed', reason: 'kimi mcp unavailable' }),
  }));

  const unsupportedOar = new OarAdapter('qwen', [], {}, async () => ({
    ...base,
    installation: async () => executableInstall('/usr/bin/qwen', '1.0.0'),
    skills: async () => ({ kind: 'unsupported', code: 'transport_unavailable', reason: 'none' }),
    mcpServers: async () => ({ kind: 'unsupported', code: 'transport_unavailable', reason: 'none' }),
  }));

  const writableAdapter: AgentAdapter = {
    id: 'local-writable',
    label: 'Writable Local',
    capabilities: {
      resume: false, approvals: false, permissionModes: [], effortLevels: [], images: false,
      deleteSession: false, history: false, quota: false, fork: false, forkAt: false, forkInto: false, multiAccount: false,
    },
    available: async () => true,
    models: async () => [],
    commands: async () => [],
    resumeCommand: () => '',
    skillDirs: () => [{ path: writableSkillsDir, scope: 'personal' }],
    mcpServers: () => [{ name: 'local-fs', config: { command: 'npx', args: ['-y', 'fs-mcp'] }, sourcePath: join(dir, 'mcp.json') }],
    start: async () => { throw new Error('unused'); },
  };

  assert.equal('skillDirs' in grokAdapter, false, 'OAR adapter must never fabricate writable skillDirs');
  assert.equal('mcpServers' in grokAdapter, false, 'OAR adapter must not implement sync writable mcpServers');
  assert.equal('mcpInstall' in grokAdapter, false, 'OAR adapter must not expose mcpInstall');
  assert.equal('mcpRemove' in grokAdapter, false, 'OAR adapter must not expose mcpRemove');

  const store = new Store(dir);
  const manager = new ThreadManager(
    store,
    new Map<string, AgentAdapter>([
      ['local-writable', writableAdapter],
      ['grok', grokAdapter],
      ['kimi', unavailableOar],
      ['qwen', unsupportedOar],
    ]),
    new Workdirs([workdir]),
    new AttachmentStore(dir),
  );
  const server = createHttpServer({ manager, token: 'test-token', webDir: null, version: 'test' });
  t.after(async () => {
    server.close();
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const baseUrl = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const req = (path: string, init: RequestInit = {}) =>
    fetch(baseUrl + path, { ...init, headers: { 'Content-Type': 'application/json', Authorization: 'Bearer test-token', ...(init.headers ?? {}) } });

  // Skills listing merges matching writable skill and adds read-only OAR skills without adding OAR to writable locations.
  const skillsRes = await req('/api/skills');
  assert.equal(skillsRes.status, 200);
  const skillsBody = await skillsRes.json();
  assert.deepEqual(skillsBody.locations, [{ path: writableSkillsDir, scope: 'personal', agents: ['local-writable'] }]);

  assert.deepEqual(skillsBody.issues, [{ agent: 'grok', partial: true }, { agent: 'kimi', error: 'kimi timed out' }]);
  const shared = skillsBody.skills.find((s: { name: string }) => s.name === 'shared-skill');
  assert.deepEqual(shared.agents, ['local-writable']);
  const aliasTarget = skillsBody.skills.find((s: { name: string }) => s.name === 'alias-target');
  assert.deepEqual([...aliasTarget.agents].sort(), ['grok', 'local-writable']);
  assert.equal(shared.locations.length, 1);
  assert.equal(shared.locations[0].readOnly, undefined);

  const fileSkill = skillsBody.skills.find((s: { name: string }) => s.name === 'oar-file-skill');
  assert.equal(fileSkill.readOnly, true);
  assert.deepEqual(fileSkill.agents, ['grok']);

  const builtinSkill = skillsBody.skills.find((s: { name: string }) => s.name === 'oar-builtin');
  assert.equal(builtinSkill.readOnly, true);
  assert.equal(builtinSkill.path, 'bundled:grok-core');

  // Detail works for both file-backed and virtual read-only skills.
  const fileDetail = await (await req('/api/skills/detail?name=oar-file-skill')).json();
  assert.match(fileDetail.skillMd, /Read-only instructions/);
  const builtinDetail = await (await req('/api/skills/detail?name=oar-builtin')).json();
  assert.equal(builtinDetail.skillMd, 'Bundled Grok helper');

  // Read-only skills cannot be exported, deleted, or installed into OAR.
  assert.equal((await req('/api/skills/export?name=oar-file-skill')).status, 404);
  assert.equal((await req(`/api/skills?name=oar-file-skill&path=${encodeURIComponent(oarOnlySkillFile)}`, { method: 'DELETE' })).status, 404);
  const installOutcomes = await (await req('/api/skills/install', {
    method: 'POST',
    body: JSON.stringify({ from: { name: 'shared-skill', path: writableSkillsDir }, targets: ['grok'] }),
  })).json();
  assert.equal(installOutcomes[0].status, 'no_dir');

  // MCP listing returns writable:false for OAR, skips unsupported, reports unavailable error without hiding others.
  const mcpRes = await req('/api/mcp');
  assert.equal(mcpRes.status, 200);
  const mcpBody = await mcpRes.json();
  assert.deepEqual(mcpBody.agents.map((a: { agent: string }) => a.agent), ['local-writable', 'grok', 'kimi']);
  const grokMcp = mcpBody.agents.find((a: { agent: string }) => a.agent === 'grok');
  assert.equal(grokMcp.writable, false);
  assert.equal(grokMcp.partial, true);
  assert.deepEqual(grokMcp.servers, [
    { name: 'github', config: { status: 'connected', source: 'user', toolCount: 8 }, sourcePath: 'user', readOnly: true },
  ]);
  const kimiMcp = mcpBody.agents.find((a: { agent: string }) => a.agent === 'kimi');
  assert.equal(kimiMcp.writable, false);
  assert.match(kimiMcp.error, /kimi mcp unavailable/);

  // MCP writes against OAR are strictly rejected.
  const mcpInstall = await (await req('/api/mcp/install', {
    method: 'POST',
    body: JSON.stringify({ targets: ['grok'], name: 'github', config: { command: 'npx', args: ['gh'] } }),
  })).json();
  assert.equal(mcpInstall[0].status, 'error');
  assert.equal((await req('/api/mcp?agent=grok&name=github', { method: 'DELETE' })).status, 400);

  // Default workdir was passed to read-only inventory readers, and disallowed ?cwd= is rejected.
  assert.ok(observedCwds.includes(`skills:${workdir}`));
  assert.ok(observedCwds.includes(`mcp:${workdir}`));
  assert.equal((await req('/api/skills?cwd=/nonexistent-outside-root')).status, 400);
  assert.equal((await req('/api/mcp?cwd=/nonexistent-outside-root')).status, 400);
});

test('OAR quota route works on cold start, refuses non-quota OAR runtimes, and maps AccountUsage', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-oar-quota-'));
  const base = scriptedRuntime({ id: 'factory', turn() {} });
  const factory = new OarAdapter('factory', [], {}, async () => ({
    ...base,
    installation: async () => executableInstall('/usr/bin/droid', '1.12.1'),
    accountUsage: async () => ({
      kind: 'available',
      plan: 'Enterprise',
      rateLimited: false,
      windows: [{ label: '5-hour', usedRatio: 0.3, resetsAt: '2026-12-06T00:00:00.000Z' as UtcInstant, scope: { kind: 'account' } }],
      credits: { available: true, balance: '$20.00' },
    }),
  }));
  const qwen = new OarAdapter('qwen', [], {}, async () => ({
    ...base,
    id: 'qwen',
    installation: async () => executableInstall('/usr/bin/qwen', '1.0.0'),
  }));

  const store = new Store(dir);
  const manager = new ThreadManager(store, new Map<string, AgentAdapter>([['factory', factory], ['qwen', qwen]]), [dir], new AttachmentStore(dir));
  const server = createHttpServer({ manager, token: 'test-token', webDir: null, version: 'test' });
  t.after(async () => {
    server.close();
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const baseUrl = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;

  // Cold start (before /api/agents): factory resolves capabilities.quota lazily and returns PlanQuota.
  const ok = await fetch(`${baseUrl}/api/agents/factory/quota`, { headers: { Authorization: 'Bearer test-token' } });
  assert.equal(ok.status, 200);
  const body = await ok.json();
  assert.equal(factory.capabilities.quota, true);
  assert.deepEqual(body.windows, [{ label: '5H', usedPercent: 30, resetsAt: '2026-12-06T00:00:00.000Z' }]);
  assert.deepEqual(body.balances, [{ scope: 'Extra usage', amount: '$20.00' }]);
  assert.deepEqual(body.plan, { id: 'Enterprise', label: 'Enterprise' });

  // Non-quota OAR runtime still returns 400.
  const unsupported = await fetch(`${baseUrl}/api/agents/qwen/quota`, { headers: { Authorization: 'Bearer test-token' } });
  assert.equal(unsupported.status, 400);
  assert.equal(qwen.capabilities.quota, false);
});

test('OAR forkSession copies via OAR session({ resume, fork }), disposes cleanly, and works with ThreadManager.forkThread', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-oar-fork-'));
  const base = scriptedRuntime({ id: 'opencode', turn(turn) { turn.say('reply:' + turn.input); } });
  const forkCalls: SessionOptions[] = [];
  let disposed = 0;

  const runtime: Runtime = {
    ...base,
    refusedSessionOptions: {},
    installation: async () => executableInstall('/usr/bin/opencode', '2.2.0'),
    session: async (installation, options) => {
      if (options.fork) {
        forkCalls.push(options);
        const native = await base.session(installation, { ...options, resume: 'forked-whole-1', fork: undefined });
        return {
          ...native,
          dispose: async () => { disposed += 1; await native.dispose(); },
        } as Session;
      }
      return base.session(installation, options);
    },
  };

  const adapter = new OarAdapter('opencode', [], {}, async () => runtime);
  assert.equal(await adapter.available(), true);
  assert.equal(adapter.capabilities.fork, true);
  assert.equal(adapter.capabilities.forkAt, false);

  // Whole-session fork disposes the temporary handle; ACP has no anchored fork.
  const wholeId = await adapter.forkSession('src-1', dir);
  assert.equal(wholeId, 'forked-whole-1');
  assert.deepEqual(forkCalls[0]?.fork, {});
  assert.equal(forkCalls[0]?.resume, 'src-1');
  assert.equal(disposed, 1);

  await assert.rejects(adapter.forkSession('src-1', dir, 'turn-anchor-42'), /whole conversation/);
  assert.equal(forkCalls.length, 1);

  // Directory change is refused since OAR does not support forkInto.
  await assert.rejects(adapter.forkSession('src-1', dir, undefined, join(dir, 'other')), /another directory/);

  // Runtime returning unchanged id rejects AND still disposes the temporary session.
  let badDisposed = 0;
  const badForkAdapter = new OarAdapter('opencode', [], {}, async () => ({
    ...runtime,
    session: async (installation, options) => {
      const native = await base.session(installation, { ...options, fork: undefined });
      return { ...native, dispose: async () => { badDisposed += 1; await native.dispose(); } } as Session;
    },
  }));
  await assert.rejects(badForkAdapter.forkSession('src-1', dir), /new session id/);
  assert.equal(badDisposed, 1);

  // End-to-end ThreadManager.forkThread works for whole-session fork.
  const store = new Store(dir);
  const manager = new ThreadManager(store, new Map<string, AgentAdapter>([['opencode', adapter]]), [dir], new AttachmentStore(dir));
  t.after(async () => {
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  });
  const thread = await manager.createThread({ agent: 'opencode', cwd: dir });
  await manager.startTurn(thread.id, { text: 'hello' });
  for (let i = 0; i < 100 && manager.threadView(thread.id).status === 'running'; i++) await new Promise(r => setTimeout(r, 10));
  await manager.startTurn(thread.id, { text: 'second' });
  for (let i = 0; i < 100 && manager.threadView(thread.id).status === 'running'; i++) await new Promise(r => setTimeout(r, 10));
  const firstTurnId = store.listTurns(thread.id)[0]?.turnId;
  assert.ok(firstTurnId);
  await assert.rejects(manager.forkThread(thread.id, { turnId: firstTurnId }), /can only fork a whole conversation/);
  const forked = await manager.forkThread(thread.id);
  assert.equal(forked.agent, 'opencode');
  assert.equal(forked.agentSessionId, 'forked-whole-1');
});

test('HTTP diagnostics cover unsupported-with-update, available-with-update, current, and missing states across refresh', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-oar-version-'));
  const runtime = scriptedRuntime({ id: 'grok', turn() {} });
  const oldCli = {
    kind: 'unsupported', code: 'version_unsupported', via: 'executable', command: 'grok',
    reason: 'Grok CLI requires version 1.0.89 or later', installedVersion: '1.0.0', requiredVersion: '1.0.89',
  } as const;
  let installation: InstallationSnapshot = oldCli;
  let probes = 0;
  let checks = 0;
  const adapter = new OarAdapter('grok', [], {}, async () => ({
    ...runtime, installation: async () => { probes++; return installation; },
    listModels: async () => ({ kind: 'ok', models: [{ id: 'grok-3', displayName: 'Grok 3' }] }),
    checkUpdate: async target => {
      assert.deepEqual(target, installation);
      const installed = target.kind === 'unsupported'
        ? target.installedVersion ?? '1.0.0'
        : target.via === 'executable'
          ? target.version ?? '1.0.95'
          : '1.0.95';
      checks++;
      return { kind: 'ok', installed, latest: '1.0.95', updateAvailable: installed !== '1.0.95', source: 'grok --check-update' };
    },
  }));
  const store = new Store(dir);
  const manager = new ThreadManager(store, new Map<string, AgentAdapter>([['grok', adapter]]), [dir], new AttachmentStore(dir));
  const server = createHttpServer({ manager, token: 'test-token', webDir: null, version: 'test' });
  t.after(async () => {
    server.close();
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const readDiagnostic = async (refresh = false) => {
    const response = await fetch(`http://127.0.0.1:${(server.address() as AddressInfo).port}/api/agents/grok/diagnostics${refresh ? '?refresh=1' : ''}`,
      { headers: { Authorization: 'Bearer test-token' } });
    assert.equal(response.status, 200);
    return response.json();
  };
  const old = await readDiagnostic();
  assert.equal(old.state, 'unsupported');
  assert.equal(old.message, oldCli.reason);
  assert.equal(old.version, oldCli.installedVersion);
  assert.equal(old.protocol, 'OAR');
  assert.equal(old.update?.status, 'available');
  assert.equal(old.update?.installed, '1.0.0');
  assert.equal(old.update?.latest, '1.0.95');
  assert.deepEqual(old.models, []);
  assert.equal(await adapter.available(), false);
  assert.equal(checks, 1);
  assert.equal(probes, 1);

  installation = executableInstall('grok', '1.0.89');
  assert.equal((await readDiagnostic()).state, 'unsupported');
  const updatable = await readDiagnostic(true);
  assert.equal(updatable.state, 'ready');
  assert.equal(updatable.version, '1.0.89');
  assert.equal(updatable.protocol, 'OAR');
  assert.equal(updatable.update?.status, 'available');
  assert.equal(updatable.update?.installed, '1.0.89');
  assert.equal(updatable.update?.latest, '1.0.95');
  assert.equal(updatable.models[0]?.id, 'grok-3');
  assert.equal(await adapter.available(), true);
  assert.equal(adapter.unsupportedVersion, undefined);
  assert.equal(checks, 2);
  assert.equal(probes, 2);

  installation = executableInstall('grok', '1.0.95');
  const upgraded = await readDiagnostic(true);
  assert.equal(upgraded.state, 'ready');
  assert.equal(upgraded.version, '1.0.95');
  assert.equal(upgraded.update?.status, 'current');
  assert.equal(adapter.unsupportedVersion, undefined);
  assert.equal(checks, 3);
  assert.equal(probes, 3);

  installation = { kind: 'not_found' };
  const absent = await readDiagnostic(true);
  assert.equal(absent.state, 'missing');
  assert.equal(absent.version, null);
  assert.equal(absent.protocol, null);
  assert.equal(absent.update, undefined);
  assert.equal(checks, 3);
  assert.equal(probes, 4);

  installation = executableInstall('grok', '1.0.95');
  assert.equal((await manager.listModels('grok', true))[0]?.id, 'grok-3');
  assert.equal(probes, 5);
  assert.deepEqual(await Promise.all([adapter.available(true), adapter.available(true)]), [true, true]);
  assert.equal(probes, 6);
});

test('OAR diagnose reports version, protocol, and read-only checkUpdate without ever invoking upgrade', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-oar-diag-'));
  const base = scriptedRuntime({ id: 'grok', turn() {} });
  let upgradeCalls = 0;

  const updatable = new OarAdapter('grok', [], {}, async () => ({
    ...base,
    installation: async () => executableInstall('/usr/bin/grok', '1.0.89'),
    listModels: async () => ({ kind: 'ok', models: [{ id: 'grok-3', displayName: 'Grok 3' }] }),
    checkUpdate: async () => ({ kind: 'ok', installed: '1.0.89', latest: '1.0.95', updateAvailable: true, channel: 'stable', source: 'grok --check-update' }),
    upgrade: async () => { upgradeCalls += 1; return { kind: 'upgraded', from: '1.0.89', to: '1.0.95', output: '' }; },
  }));

  const failingCheck = new OarAdapter('factory', [], {}, async () => ({
    ...base,
    id: 'factory',
    installation: async () => executableInstall('/usr/bin/droid', '1.12.1'),
    checkUpdate: async () => { throw new Error('offline'); },
  }));

  const bundled = new OarAdapter('cursor', [], {}, async () => ({
    ...base,
    id: 'cursor',
    installation: async () => ({ kind: 'available', via: 'bundled' }),
  }));

  assert.deepEqual(await updatable.diagnose(), {
    protocol: 'OAR',
    version: '1.0.89',
    update: { status: 'available', installed: '1.0.89', latest: '1.0.95', channel: 'stable', source: 'grok --check-update' },
  });
  assert.equal(upgradeCalls, 0, 'diagnose must never call mutating upgrade');

  assert.deepEqual(await failingCheck.diagnose(), {
    protocol: 'OAR',
    version: '1.12.1',
    update: { status: 'unavailable', reason: 'lookup_failed' },
  });

  assert.deepEqual(await bundled.diagnose(), {
    protocol: 'OAR (SDK)',
    version: null,
  });

  // End-to-end ThreadManager.agentDiagnostic surfaces version, protocol, and update.
  const store = new Store(dir);
  const manager = new ThreadManager(store, new Map<string, AgentAdapter>([['grok', updatable]]), [dir], new AttachmentStore(dir));
  t.after(async () => {
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  });
  const diag = await manager.agentDiagnostic('grok') as any;
  assert.equal(diag.state, 'ready');
  assert.equal(diag.protocol, 'OAR');
  assert.equal(diag.version, '1.0.89');
  assert.equal(diag.update?.status, 'available');
  assert.equal(diag.update?.latest, '1.0.95');
  assert.equal(upgradeCalls, 0);
});

test('standalone OarSession shares lifecycle guarantees: idempotent close, eviction on exit, status observation, and strict abort check', async () => {
  let exitRuntime!: () => void;
  let enteredWait!: () => void;
  let disposeCount = 0;
  let lifecycleUnsubCalls = 0;
  let rejectAbort = false;
  const waitingStarted = new Promise<void>(resolve => { enteredWait = resolve; });
  const base = scriptedRuntime({
    id: 'grok',
    async turn(turn) {
      exitRuntime = () => turn.exit(1);
      if (turn.input === 'wait') {
        enteredWait();
        await new Promise<void>(resolve => turn.signal.addEventListener('abort', () => resolve(), { once: true }));
        return;
      }
      turn.say('hi');
    },
  });
  const adapter = new OarAdapter('grok', [], {}, async () => ({
    ...base,
    session: async (installation, options) => {
      const native = await base.session(installation, options);
      let firstSubscription = true;
      return {
        ...native,
        events: (cb, opts) => {
          const unsub = native.events(cb, opts);
          if (firstSubscription) {
            firstSubscription = false;
            return () => { lifecycleUnsubCalls += 1; unsub(); };
          }
          return unsub;
        },
        abort: async () => rejectAbort ? ({ kind: 'rejected', code: 'busy', reason: 'abort refused' } as any) : native.abort(),
        dispose: async () => { disposeCount += 1; await native.dispose(); },
      } as Session;
    },
  }));

  const session = await adapter.start({ cwd: '/tmp', permissionMode: 'full_access' }) as Awaited<ReturnType<OarAdapter['start']>> & {
    onClosed(cb: () => void): () => void;
    isClosed: boolean;
  };
  let closedEvents = 0;
  session.onClosed(() => { closedEvents += 1; });

  assert.equal((await session.prompt({ text: 'hello', images: [] }, hooks())).stopReason, 'end_turn');
  assert.equal(session.oarStatus?.()?.kind, 'idle');

  // Calling cancel while idle is an idempotent no-op (matches CoreOarSession.cancel).
  rejectAbort = true;
  await session.cancel();

  // Calling cancel during an active sent turn enforces strict abort confirmation.
  const activeTurn = session.prompt({ text: 'wait', images: [] }, hooks());
  await waitingStarted;
  await assert.rejects(session.cancel(), /abort refused/);
  rejectAbort = false;
  await session.cancel();
  assert.equal((await activeTurn).stopReason, 'cancelled');

  exitRuntime();
  assert.equal(closedEvents, 1, 'runtime exit must notify onClosed for ThreadManager eviction');
  assert.equal(lifecycleUnsubCalls, 1, 'runtime exit must detach lifecycle watcher immediately');
  assert.equal(session.oarStatus?.(), null);

  // Calling cancel after exit or close never throws (matches CoreOarSession.cancel).
  await session.cancel();

  await Promise.all([session.close(), session.close()]);
  assert.equal(disposeCount, 1, 'idempotent close must dispose native session once');
  assert.equal(lifecycleUnsubCalls, 1, 'close after exit must not double-unsubscribe lifecycle watcher');
  assert.equal(session.isClosed, true);
  await session.cancel();

  // observeNativeOarSession returns null for released idle sessions and projects active fields cleanly.
  assert.equal(
    observeNativeOarSession({
      status: () => ({ value: { kind: 'idle', released: true }, seq: 1 }),
      contextUsage: () => ({ value: null, seq: 1 }),
      model: () => ({ value: null, seq: 1 }),
      effort: () => ({ value: null, seq: 1 }),
    } as any),
    null,
  );
  assert.deepEqual(
    observeNativeOarSession({
      status: () => ({ value: { kind: 'running', phase: { tool: 'bash' } }, seq: 2 }),
      contextUsage: () => ({ value: { tokens: 500, contextWindow: 1000, percent: 50 }, seq: 2 }),
      model: () => ({ value: 'grok-3', seq: 2 }),
      effort: () => ({ value: 'high', seq: 2 }),
    } as any),
    { kind: 'running', phase: 'tool', context_percent: 50, model: 'grok-3', effort: 'high' },
  );
});

test('diagnostics state matrix covers installation x checkUpdate x listModels x refresh over HTTP without hanging or calling upgrade', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-oar-diag-matrix-'));
  const base = scriptedRuntime({ id: 'grok', turn() {} });
  let snap: InstallationSnapshot | 'throw' | 'hang' = executableInstall('/usr/bin/grok', '1.0.95');
  let updateMode: UpdateCheck | 'throw' | 'hang' = { kind: 'ok', installed: '1.0.95', latest: '1.0.95', updateAvailable: false, source: 'cli' };
  let modelsMode: 'ok' | 'empty' | 'unauthenticated' | 'unsupported' | 'hang' = 'ok';
  let upgradeCalls = 0;
  let updateCalls = 0;

  const adapter = new OarAdapter('grok', [], {}, async () => ({
    ...base,
    installation: async () => {
      if (snap === 'throw') throw new Error('probe crashed');
      if (snap === 'hang') return new Promise(() => {});
      return snap;
    },
    accountUsage: async () => ({ kind: 'available', rateLimited: false, windows: [] }),
    listModels: async () => {
      if (modelsMode === 'hang') return new Promise(() => {});
      if (modelsMode === 'unauthenticated') return { kind: 'unauthenticated' };
      if (modelsMode === 'unsupported') return { kind: 'unsupported', reason: 'CLI 1.0.88 requires 1.0.89+' };
      if (modelsMode === 'empty') return { kind: 'ok', models: [] };
      return { kind: 'ok', models: [{ id: 'grok-3', displayName: 'Grok 3' }] };
    },
    checkUpdate: async () => {
      updateCalls += 1;
      if (updateMode === 'throw') throw new Error('offline');
      if (updateMode === 'hang') return new Promise(() => {});
      return updateMode;
    },
    upgrade: async () => {
      upgradeCalls += 1;
      return { kind: 'upgraded', from: '1.0.0', to: '1.0.95', output: '' };
    },
  }), undefined, { installationMs: 40, modelsMs: 40, checkUpdateMs: 40 });

  const store = new Store(dir);
  const manager = new ThreadManager(store, new Map<string, AgentAdapter>([['grok', adapter]]), [dir], new AttachmentStore(dir));
  const server = createHttpServer({ manager, token: 'test-token', webDir: null, version: 'test' });
  t.after(async () => {
    server.close();
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const baseUrl = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const getDiag = async (refresh = true) => {
    const res = await fetch(`${baseUrl}/api/agents/grok/diagnostics${refresh ? '?refresh=1' : ''}`, {
      headers: { Authorization: 'Bearer test-token' },
    });
    assert.equal(res.status, 200);
    return res.json() as Promise<any>;
  };

  // Snapshot capabilities immutably before transitioning to not_found.
  const readyDiag = await getDiag(false);
  assert.equal(readyDiag.state, 'ready');
  assert.equal(readyDiag.capabilities.quota, true);
  assert.equal(readyDiag.update?.status, 'current');
  const directSnap = await manager.agentDiagnostic('grok', false) as any;
  assert.equal(directSnap.capabilities.quota, true);

  // Installation transitions: not_found, readiness_failed, unrecognized_executable, host_unsupported, version_unsupported, throw, hang.
  const installCases: Array<{
    name: string;
    snapshot: InstallationSnapshot | 'throw' | 'hang';
    expectedState: string;
    expectedMessage?: RegExp;
    expectsUpdateCheck: boolean;
  }> = [
    { name: 'not_found', snapshot: { kind: 'not_found' }, expectedState: 'missing', expectsUpdateCheck: false },
    {
      name: 'readiness_failed',
      snapshot: { kind: 'unsupported', code: 'readiness_failed', via: 'executable', command: '/usr/bin/grok', reason: 'Grok CLI readiness failed' },
      expectedState: 'unsupported', expectedMessage: /readiness failed/, expectsUpdateCheck: false,
    },
    {
      name: 'unrecognized_executable',
      snapshot: { kind: 'unsupported', code: 'unrecognized_executable', via: 'executable', command: '/usr/bin/grok', reason: 'Unexpected binary banner' },
      expectedState: 'unsupported', expectedMessage: /Unexpected binary banner/, expectsUpdateCheck: false,
    },
    {
      name: 'host_unsupported',
      snapshot: { kind: 'unsupported', code: 'unsupported_platform', reason: 'Unsupported OS architecture' },
      expectedState: 'unsupported', expectedMessage: /Unsupported OS/, expectsUpdateCheck: false,
    },
    {
      name: 'version_unsupported',
      snapshot: { kind: 'unsupported', code: 'version_unsupported', via: 'executable', command: '/usr/bin/grok', reason: 'Needs 1.0.89+', installedVersion: '1.0.0', requiredVersion: '1.0.89' },
      expectedState: 'unsupported', expectedMessage: /Needs 1\.0\.89\+/, expectsUpdateCheck: true,
    },
    { name: 'thrown_probe', snapshot: 'throw', expectedState: 'unsupported', expectedMessage: /probe crashed/, expectsUpdateCheck: false },
    { name: 'hanging_probe', snapshot: 'hang', expectedState: 'timeout', expectedMessage: /timed out/, expectsUpdateCheck: false },
  ];

  for (const tc of installCases) {
    snap = tc.snapshot;
    updateMode = { kind: 'ok', installed: '1.0.0', latest: '1.0.95', updateAvailable: true, source: 'cli' };
    const beforeUpdates = updateCalls;
    const d = await getDiag(true);
    assert.equal(d.state, tc.expectedState, tc.name);
    if (tc.expectedMessage) assert.match(d.message, tc.expectedMessage, tc.name);
    assert.equal(updateCalls - beforeUpdates, tc.expectsUpdateCheck ? 1 : 0, `${tc.name} checkUpdate count`);
    assert.equal(d.capabilities.quota, false, `${tc.name} must clear capabilities.quota`);
  }
  // Earlier diagnostic snapshot's capabilities remained immutable after unavailable transitions.
  assert.equal(directSnap.capabilities.quota, true);

  // Recover cleanly immediately after a hanging installation probe (timeout must not poison probe cache).
  snap = executableInstall('/usr/bin/grok', '1.0.95');
  assert.equal(await adapter.available(), true);

  // checkUpdate matrix while available: available, current, unavailable, throw, hang (must bound deadline).
  const updateCases: Array<{ name: string; mode: UpdateCheck | 'throw' | 'hang'; status: string; reason?: string }> = [
    { name: 'available', mode: { kind: 'ok', installed: '1.0.89', latest: '1.0.95', updateAvailable: true, channel: 'stable', source: 'cli' }, status: 'available' },
    { name: 'current', mode: { kind: 'ok', installed: '1.0.95', latest: '1.0.95', updateAvailable: false, source: 'cli' }, status: 'current' },
    { name: 'package_manager', mode: { kind: 'unavailable', reason: 'package_manager', source: 'brew' }, status: 'unavailable', reason: 'package_manager' },
    { name: 'throw', mode: 'throw', status: 'unavailable', reason: 'lookup_failed' },
    { name: 'hang_timeout', mode: 'hang', status: 'unavailable', reason: 'timeout' },
  ];
  for (const tc of updateCases) {
    updateMode = tc.mode;
    modelsMode = 'ok';
    const d = await getDiag(true);
    assert.equal(d.state, 'ready', `update ${tc.name}`);
    assert.equal(d.update?.status, tc.status, `update ${tc.name} status`);
    if (tc.reason) assert.equal(d.update?.reason, tc.reason, `update ${tc.name} reason`);
  }

  // listModels matrix while available: empty, unauthenticated -> authentication, unsupported -> unsupported, hang -> timeout.
  updateMode = { kind: 'ok', installed: '1.0.95', latest: '1.0.95', updateAvailable: false, source: 'cli' };
  for (const [mode, expectedState] of [
    ['empty', 'empty'],
    ['unauthenticated', 'authentication'],
    ['unsupported', 'unsupported'],
    ['hang', 'timeout'],
  ] as const) {
    modelsMode = mode;
    const d = await getDiag(true);
    assert.equal(d.state, expectedState, `listModels=${mode}`);
  }

  assert.equal(upgradeCalls, 0, 'diagnostics matrix must NEVER invoke runtime.upgrade');
});

test('inventory outcome matrix covers skills collisions, symlink/size safety, MCP fallbacks, and commands over HTTP', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-oar-inv-matrix-'));
  const workdir = join(dir, 'workspace');
  const writableSkillsDir = join(dir, 'writable-skills');
  mkdirSync(join(writableSkillsDir, 'overlap'), { recursive: true });
  writeFileSync(join(writableSkillsDir, 'overlap', 'SKILL.md'), '---\nname: overlap\ndescription: Writable overlap guide\n---\n# Writable Overlap\n');
  mkdirSync(workdir, { recursive: true });

  // Symlink escape targets and oversized regular file (>256 KiB).
  const secretFile = join(dir, 'outside-secret.txt');
  writeFileSync(secretFile, 'OUTSIDE-SECRET-MUST-NEVER-LEAK');
  const symlinkFileDir = join(dir, 'symlink-file-skill');
  mkdirSync(symlinkFileDir, { recursive: true });
  const symlinkFile = join(symlinkFileDir, 'SKILL.md');
  symlinkSync(secretFile, symlinkFile);

  const outsideDir = join(dir, 'outside-skill-dir');
  mkdirSync(outsideDir, { recursive: true });
  writeFileSync(join(outsideDir, 'SKILL.md'), 'OUTSIDE-DIR-SECRET');
  const symlinkDir = join(dir, 'symlink-dir-skill');
  symlinkSync(outsideDir, symlinkDir);

  const dirWithSymlinkMd = join(dir, 'dir-with-symlink-md');
  mkdirSync(dirWithSymlinkMd, { recursive: true });
  symlinkSync(secretFile, join(dirWithSymlinkMd, 'SKILL.md'));

  const hugeDir = join(dir, 'huge-skill');
  mkdirSync(hugeDir, { recursive: true });
  const hugeFile = join(hugeDir, 'SKILL.md');
  writeFileSync(hugeFile, 'A'.repeat(400 * 1024));

  const base = scriptedRuntime({ id: 'grok', turn() {} });
  const sameTs = '2026-12-05T12:00:00.000Z';

  const makeInventoryAdapter = (
    id: 'grok' | 'kimi' | 'qwen' | 'devin' | 'qoder',
    mode: 'ok_alpha' | 'ok_beta_partial' | 'unsupported' | 'unavailable' | 'throw' | 'timeout',
  ) => new OarAdapter(id, [], {}, async () => ({
    ...base,
    id,
    installation: async () => executableInstall(`/usr/bin/${id}`, '1.0.95'),
    commands: async () => {
      if (mode === 'timeout') return new Promise(() => {});
      if (mode === 'throw') throw new Error(`${id} commands crash`);
      if (mode === 'unsupported') return { kind: 'unsupported', code: 'transport_unavailable', reason: 'no commands' };
      if (mode === 'unavailable') return { kind: 'unavailable', code: 'query_failed', reason: 'commands down' };
      return {
        kind: 'ok', scope: { kind: 'workspace', cwd: workdir }, observedAt: sameTs, view: 'discovered',
        partial: mode === 'ok_beta_partial',
        items: [
          { name: '  /review ', description: 'Review changes', source: 'prompt' },
          { name: 'review', description: 'duplicate' },
        ],
      };
    },
    skills: async () => {
      if (mode === 'timeout') return new Promise(() => {});
      if (mode === 'throw') throw new Error(`${id} skills crash`);
      if (mode === 'unsupported') return { kind: 'unsupported', code: 'native_query_unavailable', reason: 'no skills' };
      if (mode === 'unavailable') return { kind: 'unavailable', code: 'timeout', reason: `${id} skills unavailable` };
      if (mode === 'ok_alpha') {
        return {
          kind: 'ok', scope: { kind: 'workspace', cwd: workdir }, observedAt: '2026-12-05T10:00:00.000Z',
          view: 'discovered', partial: false,
          items: [
            { name: 'release', description: 'Alpha release guide', scope: 'builtin', source: 'bundled', plugin: 'alpha' },
            { name: 'deploy', description: 'Legacy plugin deploy', scope: 'user', source: 'bundled', plugin: 'legacy-plugin', enabled: false },
            { name: 'deploy-flipped', description: 'Bare local flipped deploy', path: 'local-only-flipped' },
            { name: 'tied', description: 'Zeta tied desc', scope: 'builtin', source: 'bundled', plugin: 'zeta' },
            { name: 'tied', description: 'Alpha tied desc', scope: 'builtin', source: 'bundled', plugin: 'alpha' },
            { name: 'symlink-file', description: 'Safe symlink-file fallback', path: symlinkFile, scope: 'project', source: 'project' },
            { name: 'symlink-dir', description: 'Safe symlink-dir fallback', path: symlinkDir, scope: 'project', source: 'project' },
            { name: 'dir-symlink-md', description: 'Safe dir-symlink-md fallback', path: dirWithSymlinkMd, scope: 'project', source: 'project' },
            { name: 'huge-doc', description: 'Huge fallback', path: hugeFile, scope: 'project', source: 'project' },
          ],
        };
      }
      return {
        kind: 'ok', scope: { kind: 'workspace', cwd: workdir }, observedAt: '2026-12-05T11:00:00.000Z',
        view: 'discovered', partial: true,
        items: [
          { name: 'release', description: 'Beta release guide', scope: 'builtin', source: 'bundled', plugin: 'beta' },
          { name: 'deploy', description: 'Bare local deploy', path: 'local-only' },
          { name: 'deploy-flipped', description: 'Newer plugin flipped deploy', scope: 'user', source: 'bundled', plugin: 'legacy-plugin', enabled: false },
          { name: 'overlap', description: 'Read-only overlap guide', scope: 'builtin', source: 'bundled', plugin: 'ro-plugin' },
          { name: 'overlap', description: '', scope: 'builtin', source: 'bundled', plugin: 'ro-empty' },
        ],
      };
    },
    mcpServers: async () => {
      if (mode === 'timeout') return new Promise(() => {});
      if (mode === 'throw') throw new Error(`${id} mcp crash`);
      if (mode === 'unsupported') return { kind: 'unsupported', code: 'transport_unavailable', reason: 'no mcp' };
      if (mode === 'unavailable') return { kind: 'unavailable', code: 'query_failed', reason: `${id} mcp unavailable` };
      return {
        kind: 'ok', scope: { kind: 'workspace', cwd: workdir }, observedAt: sameTs, view: 'discovered',
        partial: mode === 'ok_beta_partial',
        items: mode === 'ok_alpha'
          ? [{ id: 'fallback-id', name: '   ', status: 'connected', source: 'user' }]
          : [{ id: 'beta-srv', name: 'beta-srv', status: 'connected', source: 'project' }],
      };
    },
  }), undefined, { inventoryMs: 40 });

  const writableAdapter: AgentAdapter = {
    id: 'local-w', label: 'Local Writable',
    capabilities: {
      resume: false, approvals: false, permissionModes: [], effortLevels: [], images: false,
      deleteSession: false, history: false, quota: false, fork: false, forkAt: false, forkInto: false, multiAccount: false,
    },
    available: async () => true, models: async () => [], commands: async () => [], resumeCommand: () => '',
    skillDirs: () => [{ path: writableSkillsDir, scope: 'personal' }],
    start: async () => { throw new Error('unused'); },
  };

  const adapters = new Map<string, AgentAdapter>([
    ['local-w', writableAdapter],
    ['grok', makeInventoryAdapter('grok', 'ok_alpha')],
    ['kimi', makeInventoryAdapter('kimi', 'ok_beta_partial')],
    ['qwen', makeInventoryAdapter('qwen', 'unsupported')],
    ['devin', makeInventoryAdapter('devin', 'unavailable')],
    ['qoder', makeInventoryAdapter('qoder', 'timeout')],
  ]);
  const store = new Store(dir);
  const manager = new ThreadManager(store, adapters, new Workdirs([workdir]), new AttachmentStore(dir));
  const server = createHttpServer({ manager, token: 'test-token', webDir: null, version: 'test' });
  t.after(async () => {
    server.close();
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const baseUrl = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const req = (path: string, init: RequestInit = {}) =>
    fetch(baseUrl + path, { ...init, headers: { 'Content-Type': 'application/json', Authorization: 'Bearer test-token', ...(init.headers ?? {}) } });

  // 1. Skills listing matrix: ok, ok+partial, unsupported (silent), unavailable (issue), timeout (issue).
  const skillsRes = await req('/api/skills');
  assert.equal(skillsRes.status, 200);
  const skillsBody = await skillsRes.json();
  assert.deepEqual(skillsBody.issues.map((i: any) => i.agent), ['kimi', 'devin', 'qoder']);
  assert.equal(skillsBody.issues.find((i: any) => i.agent === 'kimi').partial, true);
  assert.match(skillsBody.issues.find((i: any) => i.agent === 'devin').error, /devin skills unavailable/);
  assert.match(skillsBody.issues.find((i: any) => i.agent === 'qoder').error, /timed out/);

  // 2. Per-location descriptions & optional metadata isolation across same-name virtual skills & writable/read-only collision.
  const release = skillsBody.skills.find((s: any) => s.name === 'release');
  assert.equal(release.path, 'bundled:beta');
  assert.equal(release.description, 'Beta release guide');
  assert.equal((await (await req('/api/skills/detail?name=release&path=bundled:beta')).json()).skillMd, 'Beta release guide');
  assert.equal((await (await req('/api/skills/detail?name=release&path=bundled:alpha')).json()).skillMd, 'Alpha release guide');

  // Promoting a newer bare read-only location must never retain stale plugin/scope/source/enabled from an older location.
  const deploy = skillsBody.skills.find((s: any) => s.name === 'deploy');
  assert.equal(deploy.path, 'local-only');
  assert.equal(deploy.description, 'Bare local deploy');
  assert.equal('plugin' in deploy, false);
  assert.equal('scope' in deploy, false);
  assert.equal('source' in deploy, false);
  assert.equal('enabled' in deploy, false);
  const deployLegacyDetail = await (await req('/api/skills/detail?name=deploy&path=bundled:legacy-plugin')).json();
  assert.equal(deployLegacyDetail.plugin, 'legacy-plugin');
  assert.equal(deployLegacyDetail.scope, 'user');
  assert.equal(deployLegacyDetail.source, 'bundled');
  assert.equal(deployLegacyDetail.enabled, false);
  assert.equal(deployLegacyDetail.skillMd, 'Legacy plugin deploy');

  // Selecting an older bare secondary location via detail(name, path) must never leak the primary plugin's metadata.
  const deployFlipped = skillsBody.skills.find((s: any) => s.name === 'deploy-flipped');
  assert.equal(deployFlipped.path, 'bundled:legacy-plugin');
  assert.equal(deployFlipped.plugin, 'legacy-plugin');
  const deployFlippedBareDetail = await (await req('/api/skills/detail?name=deploy-flipped&path=local-only-flipped')).json();
  assert.equal(deployFlippedBareDetail.path, 'local-only-flipped');
  assert.equal(deployFlippedBareDetail.skillMd, 'Bare local flipped deploy');
  assert.equal('plugin' in deployFlippedBareDetail, false);
  assert.equal('scope' in deployFlippedBareDetail, false);
  assert.equal('source' in deployFlippedBareDetail, false);
  assert.equal('enabled' in deployFlippedBareDetail, false);

  const overlap = skillsBody.skills.find((s: any) => s.name === 'overlap');
  assert.equal(overlap.readOnly, undefined);
  assert.equal(overlap.description, 'Writable overlap guide');
  assert.equal((await (await req('/api/skills/detail?name=overlap&path=bundled:ro-plugin')).json()).skillMd, 'Read-only overlap guide');
  assert.equal((await (await req('/api/skills/detail?name=overlap&path=bundled:ro-empty')).json()).skillMd, '');

  // Deterministic strict weak ordering when mtimes tie (same observedAt).
  const tied = skillsBody.skills.find((s: any) => s.name === 'tied');
  assert.deepEqual(tied.locations.map((l: any) => l.path), ['bundled:alpha', 'bundled:zeta']);
  assert.equal(tied.description, 'Alpha tied desc');

  // 3. Symlink safety & bounded read over HTTP detail.
  for (const [name, fallback] of [
    ['symlink-file', 'Safe symlink-file fallback'],
    ['symlink-dir', 'Safe symlink-dir fallback'],
    ['dir-symlink-md', 'Safe dir-symlink-md fallback'],
  ]) {
    const detail = await (await req(`/api/skills/detail?name=${name}`)).json();
    assert.equal(detail.skillMd, fallback, `${name} must never read symlink target`);
  }
  const hugeDetail = await (await req('/api/skills/detail?name=huge-doc')).json();
  assert.equal(Buffer.byteLength(hugeDetail.skillMd, 'utf8'), 256 * 1024, 'readReadOnlyDoc must bound reads to MAX_SKILL_MD');

  // Read-only skill cannot be used as install source either.
  assert.equal((await req('/api/skills/install', {
    method: 'POST',
    body: JSON.stringify({ from: { name: 'huge-doc', path: hugeFile }, targets: ['local-w'] }),
  })).status, 404);

  // 4. MCP listing matrix: whitespace-only name falls back to id, unsupported omitted, unavailable & timeout surfaced.
  const mcpBody = await (await req('/api/mcp')).json();
  assert.deepEqual(mcpBody.agents.map((a: any) => a.agent), ['grok', 'kimi', 'devin', 'qoder']);
  assert.equal(mcpBody.agents.find((a: any) => a.agent === 'grok').servers[0].name, 'fallback-id');
  assert.equal(mcpBody.agents.find((a: any) => a.agent === 'kimi').partial, true);
  assert.match(mcpBody.agents.find((a: any) => a.agent === 'devin').error, /devin mcp unavailable/);
  assert.match(mcpBody.agents.find((a: any) => a.agent === 'qoder').error, /timed out/);
  for (const entry of mcpBody.agents) assert.equal(entry.writable, false);

  // 5. Commands matrix over HTTP: leading-space slash normalized, unsupported/unavailable/throw/timeout degrade to [].
  assert.deepEqual(await (await req('/api/agents/grok/commands')).json(), [{ name: 'review', description: 'Review changes', kind: 'prompt' }]);
  assert.deepEqual(await (await req('/api/agents/kimi/commands')).json(), [{ name: 'review', description: 'Review changes', kind: 'prompt' }]);
  assert.deepEqual(await (await req('/api/agents/qwen/commands')).json(), []);
  assert.deepEqual(await (await req('/api/agents/devin/commands')).json(), []);
  assert.deepEqual(await (await req('/api/agents/qoder/commands')).json(), []);
  const throwingAdapter = makeInventoryAdapter('grok', 'throw');
  assert.deepEqual(await throwingAdapter.commands(workdir), []);
});

test('accountUsage outcome matrix and forkSession edge-case matrix enforce all error, timeout, and disposal invariants', async t => {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-oar-quota-fork-matrix-'));
  const base = scriptedRuntime({ id: 'factory', turn() {} });
  let snap: InstallationSnapshot = { kind: 'not_found' };
  let usageMode: AccountUsageSnapshot | 'throw' | 'hang' = {
    kind: 'available', rateLimited: false,
    windows: [
      { label: '5-hour', usedRatio: -0.25, resetsAt: 'invalid-date' as UtcInstant, scope: { kind: 'account' } },
      { label: '7-day', usedRatio: 1.4, resetsAt: '2026-12-10T00:00:00.000Z' as UtcInstant, scope: { kind: 'account' } },
      { label: 'nan-win', usedRatio: Number.NaN, scope: { kind: 'account' } },
      { label: 'inf-win', usedRatio: Number.POSITIVE_INFINITY, scope: { kind: 'account' } },
    ],
    credits: { available: false, balance: '$999.00' },
  };
  const factory = new OarAdapter('factory', [], {}, async () => ({
    ...base,
    installation: async () => snap,
    accountUsage: async () => {
      if (usageMode === 'throw') throw new Error('quota boom');
      if (usageMode === 'hang') return new Promise(() => {});
      return usageMode;
    },
  }), undefined, { quotaMs: 40 });

  const store = new Store(dir);
  const manager = new ThreadManager(store, new Map<string, AgentAdapter>([['factory', factory]]), [dir], new AttachmentStore(dir));
  const server = createHttpServer({ manager, token: 'test-token', webDir: null, version: 'test' });
  t.after(async () => {
    server.close();
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const baseUrl = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const getQuota = (refresh = true) =>
    fetch(`${baseUrl}/api/agents/factory/quota${refresh ? '?refresh=1' : ''}`, { headers: { Authorization: 'Bearer test-token' } });

  // Negative probe cached, then CLI appears -> ?refresh=1 recovers instead of returning 400.
  assert.equal(await factory.available(), false);
  assert.equal((await getQuota(false)).status, 400);
  snap = executableInstall('/usr/bin/droid', '1.12.1');
  const clampedRes = await getQuota(true);
  assert.equal(clampedRes.status, 200);
  const clamped = await clampedRes.json();
  assert.deepEqual(clamped.windows, [
    { label: '5H', usedPercent: 0 },
    { label: '7D', usedPercent: 100, resetsAt: '2026-12-10T00:00:00.000Z' },
  ]);
  assert.equal(clamped.balances, undefined, 'unavailable credits must not appear in balances');
  assert.equal(Number.isNaN(Date.parse(clamped.checkedAt)), false);

  // Invalid checkedAt falls back to a valid ISO timestamp.
  const invalidCheckedAt = mapOarAccountUsage({ kind: 'available', rateLimited: false, windows: [] }, 'Factory', 'not-a-date');
  assert.equal(Number.isNaN(Date.parse(invalidCheckedAt.checkedAt)), false);
  assert.equal(invalidCheckedAt.note, 'No active quota windows reported');

  // reauth_required -> 409 agent_login_required.
  usageMode = { kind: 'reauth_required', reason: 'not_authenticated' };
  const reauthRes = await getQuota(true);
  assert.equal(reauthRes.status, 409);
  assert.equal((await reauthRes.json()).code, 'agent_login_required');

  // unsupported & unavailable -> 200 with explanatory note.
  for (const mode of [
    { kind: 'unsupported', reason: 'unsupported_auth_mode' } as AccountUsageSnapshot,
    { kind: 'unsupported', reason: 'quota_unavailable' } as AccountUsageSnapshot,
    { kind: 'unavailable', reason: 'access_token_expired' } as AccountUsageSnapshot,
  ]) {
    usageMode = mode;
    const res = await getQuota(true);
    assert.equal(res.status, 200);
    const body = await res.json();
    assert.deepEqual(body.windows, []);
    assert.ok(body.note && body.note.length > 0);
  }

  // throw & timeout -> 500 and NOT cached (next valid read succeeds without refresh).
  for (const mode of ['throw', 'hang'] as const) {
    usageMode = mode;
    assert.equal((await getQuota(true)).status, 500);
  }
  usageMode = { kind: 'available', rateLimited: false, windows: [{ label: '5-hour', usedRatio: 0.5, scope: { kind: 'account' } }] };
  const recovered = await getQuota(false);
  assert.equal(recovered.status, 200);
  assert.equal((await recovered.json()).windows[0].usedPercent, 50);

  // forkSession edge cases: whitespace id, dispose-on-error without masking primary error, refused fork, ctor throw disposal.
  const ocBase = scriptedRuntime({ id: 'opencode', turn() {} });
  let whitespaceDisposed = 0;
  const whitespaceFork = new OarAdapter('opencode', [], {}, async () => ({
    ...ocBase, refusedSessionOptions: {},
    installation: async () => executableInstall('/usr/bin/opencode', '2.2.0'),
    session: async (inst, opts) => {
      const native = await ocBase.session(inst, { ...opts, fork: undefined });
      return { ...native, id: '   ', events: () => () => {}, dispose: async () => { whitespaceDisposed += 1; await native.dispose(); } } as unknown as Session;
    },
  }));
  await assert.rejects(whitespaceFork.forkSession('   ', dir), /session id is required/);
  await assert.rejects(whitespaceFork.forkSession('src-1', dir), /new session id/);
  assert.equal(whitespaceDisposed, 1, 'whitespace returned fork id must still dispose session');

  let throwingDisposed = 0;
  const throwingDisposeFork = new OarAdapter('opencode', [], {}, async () => ({
    ...ocBase, refusedSessionOptions: {},
    installation: async () => executableInstall('/usr/bin/opencode', '2.2.0'),
    session: async (inst, opts) => {
      const native = await ocBase.session(inst, { ...opts, fork: undefined });
      return { ...native, id: 'src-1', dispose: async () => { throwingDisposed += 1; throw new Error('dispose boom'); } } as Session;
    },
  }));
  await assert.rejects(throwingDisposeFork.forkSession('src-1', dir), /new session id/);
  assert.equal(throwingDisposed, 1, 'primary fork validation error must not be masked by dispose failure');

  let refusedOpens = 0;
  const refusedFork = new OarAdapter('opencode', [], {}, async () => ({
    ...ocBase, refusedSessionOptions: { fork: 'OpenCode v1 refuses fork' },
    installation: async () => executableInstall('/usr/bin/opencode', '1.5.0'),
    session: async () => { refusedOpens += 1; throw new Error('must not open'); },
  }));
  await assert.rejects(refusedFork.forkSession('src-1', dir), /OpenCode v1 refuses fork/);
  assert.equal(refusedOpens, 0);

  let ctorLeakDisposed = 0;
  const ctorFailBackend = new LocalOarBackend(async () => ({
    ...ocBase,
    session: async (inst, opts) => {
      const native = await ocBase.session(inst, opts);
      return {
        ...native,
        events: () => { throw new Error('subscribe failed'); },
        dispose: async () => { ctorLeakDisposed += 1; await native.dispose(); },
      } as unknown as Session;
    },
  }), executableInstall('/usr/bin/opencode', '2.2.0'));
  await assert.rejects(
    ctorFailBackend.openSession({ runtimeId: 'opencode', cwd: dir, permissionMode: 'unrestricted_explicit', env: {} }),
    /subscribe failed/,
  );
  assert.equal(ctorLeakDisposed, 1, 'LocalOarBackend must dispose native session if OarSession construction throws');
});

nodeTest('OAR projector preserves streamed tool output across empty progress snapshots, tolerates malformed events, and avoids partial JSON crashes', () => {
  const events: EmittedEvent[] = [];
  const projector = createOarTurnProjector(hooks(events), 'root-proj');

  // Chunked tool_call_input_delta + empty progress snapshot must not wipe prior progress output.
  projector.project({ kind: 'tool_call_started', sessionId: 'root-proj', callId: 'tc-1', tool: 'bash', input: '' });
  projector.project({ kind: 'tool_call_input_delta', sessionId: 'root-proj', callId: 'tc-1', delta: '{"cmd":' });
  projector.project({ kind: 'tool_call_input_delta', sessionId: 'root-proj', callId: 'tc-1', delta: '"echo ok"}' });
  projector.project({ kind: 'tool_call_progress', sessionId: 'root-proj', callId: 'tc-1', outputDelta: 'line1\n' });
  projector.project({ kind: 'tool_call_progress', sessionId: 'root-proj', callId: 'tc-1', output: '', outputDelta: 'line2\n' });
  projector.project({ kind: 'tool_call_ended', sessionId: 'root-proj', callId: 'tc-1', result: 'ok', content: [{ type: 'text', text: '' }] });

  const updates = events.filter(e => e.type === 'tool.update');
  assert.deepEqual(updates.find(u => u.data.input)?.data.input, { cmd: 'echo ok' });
  const progressUpdates = updates.filter(u => typeof u.data.output === 'string');
  assert.equal(progressUpdates.at(-1)?.data.output, 'line1\nline2\n', 'empty output snapshot must preserve prior delta output');
  const ended = events.find(e => e.type === 'tool.end');
  assert.equal(ended?.data.output, '');

  // Malformed wire events (wrong field types, missing ids) must be silently ignored instead of throwing.
  assert.doesNotThrow(() => {
    projector.project({ kind: 'text_delta', sessionId: 'root-proj', text: null });
    projector.project({ kind: 'tool_call_started', sessionId: 'root-proj', callId: 'bad', input: { not: 'a string' } });
    projector.project({ kind: 'tool_call_input', sessionId: 'root-proj', callId: 'bad', input: 42 });
    projector.project({ kind: 'tool_call_input_delta', sessionId: 'root-proj', delta: null });
    projector.project({ kind: 'tool_call_ended', sessionId: 'root-proj', result: 'ok' });
    projector.project(null);
    projector.project('invalid');
  });
});

test('SkillsManager blocks symlink-parent read-only escapes, coalesces concurrent listings, and OarAdapter caches models + cold-start checkImages', async (t) => {
  const dir = mkdtempSync(join(tmpdir(), 'loochat-parity-hardening-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));

  // 1. Symlink-parent escape in readReadOnlyDoc must fall back to description instead of reading outside files.
  const secretDir = join(dir, 'outside');
  mkdirSync(secretDir, { recursive: true });
  writeFileSync(join(secretDir, 'SKILL.md'), 'TOP_SECRET_EXTERNAL_CONTENT');
  writeFileSync(join(secretDir, 'notes.txt'), 'NOT_MARKDOWN_SECRET');
  const linkDir = join(dir, 'linked-skill');
  symlinkSync(secretDir, linkDir);

  let skillProbeCalls = 0;
  let mcpProbeCalls = 0;
  let modelProbeCalls = 0;
  const gate = Promise.withResolvers<void>();
  const base = scriptedRuntime({ id: 'grok', turn() {} });
  const adapter = new OarAdapter('grok', [], {}, async () => ({
    ...base,
    installation: async () => executableInstall('/usr/bin/grok', '1.0.0'),
    listModels: async () => {
      modelProbeCalls += 1;
      return { kind: 'ok', models: [{ id: 'grok-1', displayName: 'Grok 1', default: true }] };
    },
    skills: async () => {
      skillProbeCalls += 1;
      await gate.promise;
      return {
        kind: 'ok',
        scope: { kind: 'workspace', cwd: dir },
        observedAt: '2026-12-06T00:00:00.000Z',
        view: 'discovered',
        partial: false,
        items: [
          { name: 'sym-dir', description: 'Fallback safe desc', path: join(linkDir, 'SKILL.md') },
          { name: 'non-md', description: 'Non-markdown fallback', path: join(secretDir, 'notes.txt') },
        ],
      };
    },
    mcpServers: async () => {
      mcpProbeCalls += 1;
      return {
        kind: 'ok',
        scope: { kind: 'workspace', cwd: dir },
        observedAt: '2026-12-06T00:00:00.000Z',
        view: 'discovered',
        partial: false,
        items: [{ id: 'srv-1', name: 'demo', status: 'connected' }],
      };
    },
  }));

  const adapters = new Map<string, AgentAdapter>([['grok', adapter]]);
  const skillsMgr = new SkillsManager(adapters);
  // Concurrent listing calls must coalesce into ONE in-flight probe.
  const [listA, listB] = [skillsMgr.listing(dir), skillsMgr.listing(dir)];
  gate.resolve();
  await Promise.all([listA, listB]);
  assert.equal(skillProbeCalls, 1, 'concurrent SkillsManager.listing calls must share one in-flight probe');

  const symDetail = await skillsMgr.detail('sym-dir', join(linkDir, 'SKILL.md'), dir);
  assert.equal(symDetail.skillMd, 'Fallback safe desc', 'symlink-parent read-only path must not leak outside file');
  const nonMdDetail = await skillsMgr.detail('non-md', join(secretDir, 'notes.txt'), dir);
  assert.equal(nonMdDetail.skillMd, 'Non-markdown fallback', 'non-.md read-only path must not be read off disk');

  // 2. McpManager caches concurrent listings.
  const store = new Store(join(dir, 'wb.sqlite'));
  t.after(() => store.close());
  const mcpMgr = new McpManager(adapters, store.mcpEntries);
  await Promise.all([mcpMgr.listing(dir), mcpMgr.listing(dir)]);
  assert.equal(mcpProbeCalls, 1, 'concurrent McpManager.listing calls must share one in-flight probe');

  // 3. OarAdapter.models() caches repeated calls (30s TTL) & cold-start checkImages() lazily probes capabilities.
  const [m1, m2] = await Promise.all([adapter.models(), adapter.models()]);
  assert.equal(m1.length, 1);
  assert.equal(m2.length, 1);
  assert.equal(modelProbeCalls, 1, 'OarAdapter.models() must coalesce and cache probe results');

  // Cold-start adapter (available() never called yet) with images capability must not fail checkImages with 400.
  const coldAdapter = new OarAdapter('grok', [], {}, async () => ({
    ...base,
    installation: async () => executableInstall('/usr/bin/grok', '1.0.0'),
  }));
  const workdirs = new Workdirs(dir);
  const attachments = new AttachmentStore(join(dir, 'att'));
  const threads = new ThreadManager(store, new Map<string, AgentAdapter>([['grok', coldAdapter]]), workdirs, attachments);
  assert.equal(coldAdapter.capabilities.images, false, 'cold adapter starts unprobed before available()');
  // Calling checkImages on a cold-start OAR adapter must lazily probe available() instead of rejecting with HTTP 400.
  await threads.checkImages('grok', null, [{ name: 'pic.png', mimeType: 'image/png', data: 'iVBORw0KGgo=' }]);
  assert.equal(coldAdapter.capabilities.images, true, 'checkImages must lazily probe available() on cold start');

  // 4. Managed skill with contained SKILL.md -> guide.md symlink preserves description & detail,
  //    while escaping SKILL.md -> ../outside/SKILL.md stays rejected.
  const writableRoot = join(dir, 'managed-skills');
  const containedDir = join(writableRoot, 'contained-link');
  const escapingDir = join(writableRoot, 'escaping-link');
  mkdirSync(containedDir, { recursive: true });
  mkdirSync(escapingDir, { recursive: true });
  writeFileSync(
    join(containedDir, 'guide.md'),
    '---\nname: contained-link\ndescription: Contained symlink description\n---\n# Contained Body\n',
  );
  symlinkSync('guide.md', join(containedDir, 'SKILL.md'));
  symlinkSync(join(secretDir, 'SKILL.md'), join(escapingDir, 'SKILL.md'));

  const writableAdapter = {
    id: 'local',
    label: 'Local',
    icon: 'bot',
    capabilities: coldAdapter.capabilities,
    available: async () => true,
    models: async () => [],
    start: async () => { throw new Error('unused'); },
    skillDirs: () => [{ path: writableRoot, scope: 'personal' as const }],
  } as unknown as AgentAdapter;
  const managedSkills = new SkillsManager(new Map<string, AgentAdapter>([['local', writableAdapter]]));
  const managedList = await managedSkills.listing();
  const containedSummary = managedList.skills.find((s) => s.name === 'contained-link');
  assert.equal(containedSummary?.description, 'Contained symlink description');
  const containedDetail = await managedSkills.detail('contained-link', writableRoot);
  assert.match(containedDetail.skillMd, /# Contained Body/);
  const escapingSummary = managedList.skills.find((s) => s.name === 'escaping-link');
  assert.equal(escapingSummary?.description ?? '', '');
  if (escapingSummary) {
    const escapingDetail = await managedSkills.detail('escaping-link', writableRoot);
    assert.equal(escapingDetail.skillMd, '');
  }

  // 5. OarAdapter.models() cache is bound to the installation probe: after missing -> available(true),
  //    ordinary models() immediately returns recovered models instead of stale cached [].
  let installedNow = false;
  let recoveryModelCalls = 0;
  const recoveringAdapter = new OarAdapter('grok', [], {}, async () => ({
    ...base,
    installation: async () =>
      installedNow
        ? executableInstall('/usr/bin/grok', '1.0.0')
        : { kind: 'missing', reason: 'not installed' },
    listModels: async () => {
      recoveryModelCalls += 1;
      return { kind: 'ok', models: [{ id: 'recovered', displayName: 'Recovered Model', default: true }] };
    },
  }));
  assert.deepEqual(await recoveringAdapter.models(), []);
  assert.equal(recoveryModelCalls, 0);
  installedNow = true;
  assert.equal(await recoveringAdapter.available(true), true);
  const [rec1, rec2] = await Promise.all([recoveringAdapter.models(), recoveringAdapter.models()]);
  assert.equal(rec1.map((m) => m.id).join(','), 'recovered');
  assert.equal(rec2.map((m) => m.id).join(','), 'recovered');
  assert.equal(recoveryModelCalls, 1, 'fresh installation probe must invalidate empty modelsCache while preserving coalescing');
});
