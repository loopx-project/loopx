import { test } from 'node:test';
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { AttachmentStore } from '../src/attachments.js';
import { CoordinationManager, coordinationServer } from '../src/coordination.js';
import { listenPrivate } from '../src/http.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
import { mapCodexItemEnd, mapCodexItemStart } from '../src/adapters/codex.js';
import { PiRpcAdapter } from '../src/adapters/pi.js';
import type { AgentAdapter } from '../src/adapters/types.js';
import {
  opaqueSessionRef,
  WorkbenchSessionRetrievalProvider,
  WorkerSessionRetrieval,
  WORKER_SESSION_CONTEXT_SCHEMA,
  WORKER_SESSION_RECEIPT_SCHEMA,
  WORKER_SESSION_RETRIEVAL_SETTING_KEY,
  WORKER_SESSION_SCOPE_SCHEMA,
  type WorkerSessionRetrievalResponse,
} from '../src/worker-session-retrieval.js';

const here = dirname(fileURLToPath(import.meta.url));
const fixtures = join(here, 'fixtures');
const cliBin = join(here, '../bin/loopx-context');
const execFileAsync = promisify(execFile);

function makeStoreHarness() {
  const dir = mkdtempSync(join(tmpdir(), 'wsr-test-'));
  const cwd = join(dir, 'project');
  mkdirSync(cwd, { recursive: true });
  const store = new Store(dir);
  const adapters = new Map<string, AgentAdapter>([
    ['pi', new PiRpcAdapter([process.execPath, join(fixtures, 'fake-pi.mjs')])],
  ]);
  const manager = new ThreadManager(store, adapters, [cwd], new AttachmentStore(dir), () => []);
  const socket = join(dir, 'ipc', 'team.sock');
  const coordination = new CoordinationManager(store, manager, socket, {
    exchangeRoot: join(dir, 'exchange'),
    resultDir: join(dir, 'results'),
  });
  return {
    dir,
    cwd,
    store,
    manager,
    coordination,
    socket,
    async close() {
      coordination.dispose();
      await manager.shutdown();
      store.close();
      rmSync(dir, { recursive: true, force: true });
    },
  };
}

function appendTurnEvents(
  store: Store,
  threadId: string,
  turnId: string,
  opts: {
    ts: string;
    ask: string;
    reasoning?: string;
    tools?: Array<{
      id?: string;
      name: string;
      command?: string;
      file?: string;
      exitCode?: number;
      output?: string;
      isTier3Dump?: boolean;
    }>;
    answer?: string;
    closed?: boolean;
    turnError?: string;
  },
) {
  store.appendEvent(threadId, turnId, 'turn.started', { text: opts.ask, userOrigin: 'person' }, opts.ts);
  if (opts.reasoning) {
    store.appendEvent(threadId, turnId, 'reasoning.delta', { text: opts.reasoning }, opts.ts);
  }
  for (const [idx, tool] of (opts.tools ?? []).entries()) {
    const id = tool.id ?? `${turnId}_tool_${idx}`;
    store.appendEvent(
      threadId,
      turnId,
      'tool.end',
      {
        id,
        name: tool.name,
        ...(tool.command ? { command: tool.command } : {}),
        ...(tool.file ? { file: tool.file } : {}),
        exit_code: tool.exitCode ?? 0,
        status: (tool.exitCode ?? 0) !== 0 ? 'failed' : 'completed',
        output: tool.output ?? '',
        ...(tool.isTier3Dump ? { is_tier3_dump: true } : {}),
      },
      opts.ts,
    );
  }
  if (opts.answer !== undefined) {
    store.appendEvent(threadId, turnId, 'message.delta', { text: opts.answer }, opts.ts);
  }
  if (opts.turnError) {
    store.appendEvent(threadId, turnId, 'turn.error', { message: opts.turnError }, opts.ts);
  } else if (opts.closed !== false) {
    store.appendEvent(threadId, turnId, 'turn.done', { stopReason: 'end_turn' }, opts.ts);
  }
}

function createThreadRow(store: Store, id: string, cwd: string, title: string) {
  return store.createThread({
    id,
    agent: 'pi',
    cwd,
    title,
    permissionMode: 'auto_edit',
    model: null,
    effort: null,
  });
}

test('worker-session-retrieval enforces preview-first, scope isolation, and opaque session_ref validation', async () => {
  const h = makeStoreHarness();
  try {
    createThreadRow(h.store, 'lead-1', h.cwd, 'Lead');
    createThreadRow(h.store, 'worker-a', h.cwd, 'Worker A');
    createThreadRow(h.store, 'worker-b', h.cwd, 'Worker B');
    createThreadRow(h.store, 'outsider-1', h.cwd, 'Outsider');

    appendTurnEvents(h.store, 'worker-a', 'turn-a1', {
      ts: '2026-12-10T10:00:00.000Z',
      ask: 'Check lease fence',
      tools: [{ name: 'run_command', command: 'pytest -q', file: 'lease.py', exitCode: 1, output: 'AssertionError: lease_epoch mismatch' }],
      answer: 'Found lease_epoch mismatch.',
    });

    const team = JSON.stringify({
      rootId: 'lead-1',
      paused: false,
      directories: [h.cwd],
      agents: ['pi'],
      members: [
        { id: 'worker-a', name: 'alpha' },
        { id: 'worker-b', name: 'beta' },
      ],
      deliveries: [],
    });
    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    h.store.saveCoordination('lead-1', team);
    const localCoord = new CoordinationManager(h.store, h.manager, h.socket);

    // 1. Default preview without --execute returns provider_call_count=0
    const preview = (await localCoord.command('lead-1', {
      op: 'session',
      operation: 'search',
      target: 'alpha',
      query: 'lease_epoch',
    })) as WorkerSessionRetrievalResponse;
    assert.equal(preview.receipt.schema_version, WORKER_SESSION_RECEIPT_SCHEMA);
    assert.equal(preview.receipt.status, 'preview');
    assert.equal(preview.receipt.reason_code, 'preview_only');
    assert.equal(preview.receipt.provider_call_count, 0);
    assert.equal(preview.context.advisory_only, true);
    assert.equal(preview.context.grants_new_action_authority, false);
    assert.equal(preview.context.replaces_independent_validator, false);

    // 2. Non-lead worker cannot inspect sibling or lead
    const siblingRejected = (await localCoord.command('worker-b', {
      op: 'session',
      operation: 'search',
      target: 'alpha',
      query: 'lease_epoch',
      execute: true,
    })) as WorkerSessionRetrievalResponse;
    assert.equal(siblingRejected.receipt.status, 'scope_rejected');
    assert.equal(siblingRejected.receipt.reason_code, 'cross_scope_mismatch');
    assert.equal(siblingRejected.receipt.provider_call_count, 0);

    // 3. Lead cannot inspect thread outside its team
    const crossTeamRejected = (await localCoord.command('lead-1', {
      op: 'session',
      operation: 'locate',
      sessionRef: opaqueSessionRef('outsider-1'),
      execute: true,
    })) as WorkerSessionRetrievalResponse;
    assert.equal(crossTeamRejected.receipt.status, 'scope_rejected');
    assert.equal(crossTeamRejected.receipt.reason_code, 'cross_scope_mismatch');
    assert.equal(crossTeamRejected.receipt.provider_call_count, 0);

    // 4. Path-shaped or secret-shaped session_ref fails closed
    const syntheticBadSecretRef = ['sk', 'secretvalue123456789'].join('-');
    for (const badRef of ['../etc/passwd', '/Users/alice/.codex/sess.jsonl', syntheticBadSecretRef]) {
      const bad = (await localCoord.command('lead-1', {
        op: 'session',
        operation: 'locate',
        sessionRef: badRef,
        execute: true,
      })) as WorkerSessionRetrievalResponse;
      assert.equal(bad.receipt.status, 'scope_rejected');
      assert.equal(bad.receipt.reason_code, 'invalid_session_ref');
      assert.equal(bad.receipt.provider_call_count, 0);
    }

    // 5. locate with multiple members returns explicit multiple_bindings
    const multi = (await localCoord.command('lead-1', {
      op: 'session',
      operation: 'locate',
      execute: true,
    })) as WorkerSessionRetrievalResponse;
    assert.equal(multi.receipt.status, 'completed');
    assert.equal(multi.receipt.reason_code, 'multiple_bindings');
    assert.equal(multi.context.bindings?.length, 2);
    assert.equal(multi.context.bindings?.[0]?.uncertainty_reason, 'multiple_bindings');

    // 6. Unknown target returns target_not_found
    const missing = (await localCoord.command('lead-1', {
      op: 'session',
      operation: 'locate',
      target: 'does-not-exist',
      execute: true,
    })) as WorkerSessionRetrievalResponse;
    assert.equal(missing.receipt.status, 'empty');
    assert.equal(missing.receipt.reason_code, 'target_not_found');

    localCoord.dispose();
  } finally {
    await h.close();
  }
});

test('worker-session-retrieval handles hot-tail live turns, Tier-3 exclusion, CJK/cross-field search, retry collapse, and redaction', async () => {
  const h = makeStoreHarness();
  try {
    createThreadRow(h.store, 'lead-1', h.cwd, 'Lead');
    createThreadRow(h.store, 'worker-1', h.cwd, 'Worker 1');

    // Turn 0: Giant 35KB Tier-3 dump containing decoy keywords + private reasoning (must NOT be indexed/exposed)
    const giantDump =
      'HeaderSignatureMismatch decoy header\n' +
      'const decoy = "脱敏 secret_internal_reasoning_marker";\n'.repeat(800);
    appendTurnEvents(h.store, 'worker-1', 'turn-dump', {
      ts: '2026-12-10T10:00:00.000Z',
      ask: 'Inspect large vendor bundle',
      reasoning: 'SECRET_THOUGHT_NEVER_RETURNED_998877',
      tools: [
        {
          name: 'read_file',
          file: 'vendor/huge.ts',
          exitCode: 0,
          output: giantDump,
          isTier3Dump: true,
        },
      ],
      answer: 'Finished reading vendor file cleanly.',
    });

    // Turns 1..5: Retry storm (5 identical failures) followed by Turn 6 fixing turn
    const syntheticBearer = ['Bearer', 'supersecret_token_987654321'].join(' ');
    const syntheticApiKey = ['sk', 'proj', 'secret1234567890abcdef'].join('-');
    for (let i = 1; i <= 5; i++) {
      appendTurnEvents(h.store, 'worker-1', `turn-retry-${i}`, {
        ts: `2026-12-10T10:0${i}:00.000Z`,
        ask: `Retry collector attempt ${i}`,
        tools: [
          {
            name: 'run_command',
            command: 'verify --tag collector_retry',
            file: 'collector.ts',
            exitCode: 1,
            output: `FATAL: ECONNREFUSED collector_retry attempt ${i}\nAuthorization: ${syntheticBearer}\nPath: /Users/alice/private/key.pem`,
          },
        ],
        answer: `Attempt ${i} hit ECONNREFUSED.`,
      });
    }
    appendTurnEvents(h.store, 'worker-1', 'turn-fix', {
      ts: '2026-12-10T10:06:00.000Z',
      ask: 'Restart collector service',
      tools: [
        {
          name: 'run_command',
          command: 'verify --tag collector_retry',
          file: 'collector.ts',
          exitCode: 0,
          output: 'OK: collector check passed',
        },
      ],
      answer: 'Restarted collector; collector_retry check passed.',
    });

    // Turn 7: CJK + cross-field turn (completed)
    appendTurnEvents(h.store, 'worker-1', 'turn-cjk', {
      ts: '2026-12-10T10:07:00.000Z',
      ask: '检查脱敏逻辑',
      tools: [
        {
          name: 'edit_file',
          file: 'src/redaction.ts',
          exitCode: 0,
          output: `Updated redaction guard for API_KEY=${syntheticApiKey}`,
        },
      ],
      answer: '已完成环境变量脱敏与信箱超时处理。',
    });

    // Sync completed turns first (watermark stops at turn-cjk)
    const provider = new WorkbenchSessionRetrievalProvider(h.store);
    const retrieval = new WorkerSessionRetrieval(provider);
    const target = {
      targetAgentId: 'worker-1',
      targetName: 'worker-1',
      threadId: 'worker-1',
      sessionRef: opaqueSessionRef('worker-1'),
      role: 'worker',
      hostObservedState: 'running',
      requestIds: [],
      todoIds: [],
    };
    const scope = {
      schema_version: WORKER_SESSION_SCOPE_SCHEMA,
      unit_scope_id: 'lead-1',
      caller_agent_id: 'lead-1',
      target_agent_id: 'worker-1',
    } as const;

    // Warm index sync
    retrieval.execute({ operation: 'timeline', scope, execute: true }, { authorizedTargets: [target] });

    // Turn 8: Live unclosed hot-tail turn (running, NO turn.done, NO turn_text)
    h.store.updateThread('worker-1', { status: 'running' });
    appendTurnEvents(h.store, 'worker-1', 'turn-hot', {
      ts: '2026-12-10T10:08:00.000Z',
      ask: 'Run live verification',
      reasoning: 'SECRET_THOUGHT_NEVER_RETURNED_998877',
      tools: [
        {
          name: 'run_command',
          command: 'pytest tests/test_live_tail.py',
          file: 'tests/test_live_tail.py',
          exitCode: 2,
          output: 'HeaderSignatureMismatch in turn_envelope.py at /Users/bob/repo/turn_envelope.py',
        },
      ],
      answer: 'Live run hit HeaderSignatureMismatch.',
      closed: false,
    });

    // A. Live hot-tail + Tier-3 trap exclusion: real hot-tail error wins, 35KB dump excluded, reasoning absent
    const hotRes = retrieval.execute(
      { operation: 'search', scope, query: 'HeaderSignatureMismatch', execute: true },
      { authorizedTargets: [target] },
    );
    assert.equal(hotRes.receipt.status, 'completed');
    assert.equal(hotRes.context.hits?.length, 1);
    assert.equal(hotRes.context.hits?.[0]?.turn_id, 'turn-hot');
    assert.equal(hotRes.context.hits?.[0]?.source_class, 'live_host_observation');
    assert.ok(!JSON.stringify(hotRes).includes('SECRET_THOUGHT_NEVER_RETURNED_998877'));
    assert.ok(!JSON.stringify(hotRes).includes('/Users/bob/'));
    assert.ok(hotRes.receipt.redaction_categories.includes('absolute_path'));

    // B. Short CJK 2-gram search ("脱敏") + redaction verification
    const cjkRes = retrieval.execute(
      { operation: 'search', scope, query: '脱敏', execute: true },
      { authorizedTargets: [target] },
    );
    assert.equal(cjkRes.context.hits?.[0]?.turn_id, 'turn-cjk');
    assert.ok(!JSON.stringify(cjkRes).includes(syntheticApiKey));

    // C. Retry-storm collapse (5 identical turns -> 1 hit with repeat_count=5) + superseded_by resolution linking
    const stormRes = retrieval.execute(
      { operation: 'search', scope, query: 'collector_retry ECONNREFUSED', execute: true },
      { authorizedTargets: [target] },
    );
    assert.equal(stormRes.receipt.status, 'completed');
    const turnIds = stormRes.context.hits?.map((x) => x.turn_id) ?? [];
    assert.ok(turnIds.includes('turn-fix'), 'linked resolution turn should surface');
    const collapsedErr = stormRes.context.hits?.find((x) => x.turn_id.startsWith('turn-retry-'));
    assert.equal(collapsedErr?.repeat_count, 5);
    assert.equal(collapsedErr?.superseded_by_turn, 'turn-fix');
    assert.ok(!JSON.stringify(stormRes).includes('supersecret_token_987654321'));
    assert.ok(!JSON.stringify(stormRes).includes('/Users/alice/'));

    // D. Facet filter search (exitCode=2, file='test_live_tail.py')
    const facetRes = retrieval.execute(
      {
        operation: 'search',
        scope,
        query: '',
        facets: { exitCode: 2, file: 'test_live_tail.py' },
        execute: true,
      },
      { authorizedTargets: [target] },
    );
    assert.equal(facetRes.context.hits?.[0]?.turn_id, 'turn-hot');

    // E. Bounded read_slice pagination + redaction + public-safe receipt check
    const slice1 = retrieval.execute(
      {
        operation: 'read_slice',
        scope,
        eventRef: `${'turn-retry-1'}:turn`,
        offset: 0,
        maxChars: 200,
        execute: true,
      },
      { authorizedTargets: [target] },
    );
    assert.equal(slice1.context.schema_version, WORKER_SESSION_CONTEXT_SCHEMA);
    assert.equal(slice1.receipt.truncated, true);
    assert.ok(slice1.context.slice?.next_offset !== null);
    assert.ok(!JSON.stringify(slice1.receipt).includes('ECONNREFUSED'));
    assert.equal(slice1.receipt.boundary.raw_transcript_persisted, false);
    assert.equal(slice1.receipt.boundary.writes_loopx_state, false);
    assert.equal(slice1.receipt.boundary.spends_quota, false);
  } finally {
    await h.close();
  }
});

test('loopx-context CLI round-trips session locate/search/timeline/read-slice even when collaboration is paused', async () => {
  const h = makeStoreHarness();
  const server = coordinationServer(h.coordination);
  await listenPrivate(server, h.socket);
  try {
    createThreadRow(h.store, 'lead-1', h.cwd, 'Lead');
    createThreadRow(h.store, 'worker-alpha', h.cwd, 'alpha');
    appendTurnEvents(h.store, 'worker-alpha', 'turn-1', {
      ts: '2026-12-10T11:00:00.000Z',
      ask: 'Run diagnostics',
      tools: [
        {
          id: 'tool-diag-1',
          name: 'run_command',
          command: 'npm test',
          file: 'daemon/store.ts',
          exitCode: 1,
          output: 'SQLITE_BUSY: database is locked',
        },
      ],
      answer: 'Encountered SQLITE_BUSY during test.',
    });

    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    h.store.saveCoordination(
      'lead-1',
      JSON.stringify({
        rootId: 'lead-1',
        paused: true,
        directories: [h.cwd],
        agents: ['pi'],
        members: [{ id: 'worker-alpha', name: 'alpha' }],
        deliveries: [],
      }),
    );
    const coord = new CoordinationManager(h.store, h.manager, h.socket);
    const localServer = coordinationServer(coord);
    const cliSocket = join(h.dir, 'ipc', 'cli.sock');
    await listenPrivate(localServer, cliSocket);
    try {
      const env = { ...process.env, ...coord.environment('lead-1'), LOOPX_WORKBENCH_TEAM_SOCKET: cliSocket, LOOPX_NODE_BIN: process.execPath };
      const runCli = async (args: string[]) => {
        const { stdout } = await execFileAsync(cliBin, args, { env, encoding: 'utf8' });
        return JSON.parse(stdout) as WorkerSessionRetrievalResponse;
      };

      const locate = await runCli(['session', 'locate', 'alpha', '--execute']);
      assert.equal(locate.receipt.status, 'completed');
      const sessRef = locate.context.bindings?.[0]?.session_ref;
      assert.ok(sessRef?.startsWith('sess_'));

      const searched = await runCli(['session', 'search', '--session-ref', sessRef!, '--query', 'SQLITE_BUSY', '--exit-code', '1', '--execute']);
      assert.equal(searched.receipt.status, 'completed');
      assert.equal(searched.context.hits?.[0]?.turn_id, 'turn-1');

      const timeline = await runCli(['session', 'timeline', 'alpha', '--limit', '5', '--execute']);
      assert.equal(timeline.context.timeline?.length, 1);

      const sliced = await runCli([
        'session',
        'read-slice',
        'alpha',
        '--event-ref',
        searched.context.hits![0]!.event_ref,
        '--max-chars',
        '500',
        '--execute',
      ]);
      assert.equal(sliced.receipt.status, 'completed');
      assert.match(sliced.context.slice!.entries.map((e) => e.text).join('\n'), /SQLITE_BUSY/);
    } finally {
      coord.dispose();
      await new Promise<void>((r) => localServer.close(() => r()));
    }
  } finally {
    await new Promise<void>((r) => server.close(() => r()));
    await h.close();
  }
});

test('CoordinationManager fails open with degraded/provider_unavailable on remote members', async () => {
  const h = makeStoreHarness();
  try {
    createThreadRow(h.store, 'lead-1', h.cwd, 'Lead');
    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    h.store.saveCoordination(
      'lead-1',
      JSON.stringify({
        rootId: 'lead-1',
        paused: false,
        directories: [h.cwd],
        agents: ['pi'],
        members: [{ id: 'remote-1', name: 'remote-worker', host: 'devbox-2' }],
        deliveries: [],
      }),
    );
    const coord = new CoordinationManager(h.store, h.manager, h.socket);
    try {
      const located = (await coord.command('lead-1', {
        op: 'session',
        operation: 'locate',
        target: 'remote-worker',
        execute: true,
      })) as WorkerSessionRetrievalResponse;
      assert.equal(located.receipt.status, 'provider_unavailable');
      assert.equal(located.receipt.reason_code, 'target_unreadable');
      assert.equal(located.context.bindings?.[0]?.coverage_state, 'provider_unavailable');
      assert.equal(located.context.bindings?.[0]?.uncertainty_reason, 'target_unreadable');
    } finally {
      coord.dispose();
    }
  } finally {
    await h.close();
  }
});

test('default-off preserves baseline Workbench SQLite schema and lead prompt until explicitly enabled', async () => {
  const h = makeStoreHarness();
  try {
    const retrievalTables = () =>
      (
        h.store.db
          .prepare("SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'worker_session_retrieval_%' ORDER BY name")
          .all() as Array<{ name: string }>
      ).map((r) => r.name);

    // Startup of makeStoreHarness() already constructed a default CoordinationManager: 0 retrieval tables created.
    assert.deepEqual(retrievalTables(), []);

    createThreadRow(h.store, 'lead-1', h.cwd, 'Lead');
    createThreadRow(h.store, 'worker-alpha', h.cwd, 'alpha');
    appendTurnEvents(h.store, 'worker-alpha', 'turn-1', {
      ts: '2026-12-10T12:00:00.000Z',
      ask: 'Check default-off gate',
      tools: [{ name: 'run_command', command: 'npm test', file: 'gate.ts', exitCode: 1, output: 'ERR_DEFAULT_OFF_PROBE' }],
      answer: 'Hit ERR_DEFAULT_OFF_PROBE.',
    });
    h.store.saveCoordination(
      'lead-1',
      JSON.stringify({
        rootId: 'lead-1',
        paused: false,
        directories: [h.cwd],
        agents: ['pi'],
        members: [{ id: 'worker-alpha', name: 'alpha' }],
        deliveries: [],
      }),
    );

    const coord = new CoordinationManager(h.store, h.manager, h.socket);
    try {
      assert.equal(coord.isSessionRetrievalEnabled(), false);
      assert.deepEqual(retrievalTables(), []);

      // Baseline lead prompt omits `loopx-context session` while default-off.
      const baselinePrompt = coord.instructions('lead-1', 'Coordinate task');
      assert.ok(!baselinePrompt.includes('loopx-context session'));

      // Invoking preview or --execute while disabled fails open as provider_not_configured with 0 new SQLite tables.
      const disabledPreview = (await coord.command('lead-1', {
        op: 'session',
        operation: 'search',
        target: 'alpha',
        query: 'ERR_DEFAULT_OFF_PROBE',
      })) as WorkerSessionRetrievalResponse;
      assert.equal(disabledPreview.receipt.status, 'preview');
      assert.equal(disabledPreview.receipt.reason_code, 'provider_not_configured');
      assert.equal(disabledPreview.receipt.provider_call_count, 0);
      assert.deepEqual(retrievalTables(), []);

      const disabledExec = (await coord.command('lead-1', {
        op: 'session',
        operation: 'search',
        target: 'alpha',
        query: 'ERR_DEFAULT_OFF_PROBE',
        execute: true,
      })) as WorkerSessionRetrievalResponse;
      assert.equal(disabledExec.receipt.status, 'provider_unavailable');
      assert.equal(disabledExec.receipt.reason_code, 'provider_not_configured');
      assert.equal(disabledExec.receipt.provider_call_count, 0);
      assert.deepEqual(retrievalTables(), []);

      // Independently opt in via canonical Workbench hubSetting: prompt, lazy schema, and retrieval activate cleanly.
      h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
      assert.equal(coord.isSessionRetrievalEnabled(), true);
      const enabledPrompt = coord.instructions('lead-1', 'Coordinate task');
      assert.ok(enabledPrompt.includes('loopx-context session'));
      // Even after opting in, preview alone still creates 0 derived tables.
      const enabledPreview = (await coord.command('lead-1', {
        op: 'session',
        operation: 'search',
        target: 'alpha',
        query: 'ERR_DEFAULT_OFF_PROBE',
      })) as WorkerSessionRetrievalResponse;
      assert.equal(enabledPreview.receipt.status, 'preview');
      assert.equal(enabledPreview.receipt.reason_code, 'preview_only');
      assert.deepEqual(retrievalTables(), []);

      const enabledExec = (await coord.command('lead-1', {
        op: 'session',
        operation: 'search',
        target: 'alpha',
        query: 'ERR_DEFAULT_OFF_PROBE',
        execute: true,
      })) as WorkerSessionRetrievalResponse;
      assert.equal(enabledExec.receipt.status, 'completed');
      assert.equal(enabledExec.context.hits?.[0]?.turn_id, 'turn-1');
      assert.deepEqual(retrievalTables(), [
        'worker_session_retrieval_grams',
        'worker_session_retrieval_turns',
        'worker_session_retrieval_watermarks',
      ]);
    } finally {
      coord.dispose();
    }
  } finally {
    await h.close();
  }
});

test('warm limit=1 CLI queries read 0 historical raw events and input event budgets surface partial coverage', async () => {
  const h = makeStoreHarness();
  try {
    createThreadRow(h.store, 'lead-1', h.cwd, 'Lead');
    createThreadRow(h.store, 'worker-alpha', h.cwd, 'alpha');

    // Populate 240 completed turns (720 raw events) with one distinctive target turn.
    for (let i = 1; i <= 240; i++) {
      const padded = String(i).padStart(3, '0');
      appendTurnEvents(h.store, 'worker-alpha', `turn-${padded}`, {
        ts: `2026-12-10T12:${String(Math.floor(i / 60)).padStart(2, '0')}:${String(i % 60).padStart(2, '0')}.000Z`,
        ask: `Routine step ${padded}`,
        tools: [
          {
            name: 'run_command',
            command: `check --step ${padded}`,
            file: i === 187 ? 'src/needle_target.ts' : `src/mod_${i % 12}.ts`,
            exitCode: i === 187 ? 2 : 0,
            output: i === 187 ? 'UniqueWarmWatermarkNeedle_187 failed check' : `step ${padded} ok`,
          },
        ],
        answer: i === 187 ? 'Turn 187 hit UniqueWarmWatermarkNeedle_187.' : `Completed routine step ${padded}.`,
      });
    }

    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    h.store.saveCoordination(
      'lead-1',
      JSON.stringify({
        rootId: 'lead-1',
        paused: false,
        directories: [h.cwd],
        agents: ['pi'],
        members: [{ id: 'worker-alpha', name: 'alpha' }],
        deliveries: [],
      }),
    );

    const coord = new CoordinationManager(h.store, h.manager, h.socket);
    const localServer = coordinationServer(coord);
    const cliSocket = join(h.dir, 'ipc', 'warm-cli.sock');
    await listenPrivate(localServer, cliSocket);

    // Instrument Store.listEvents to verify exact SQLite watermark pushdown and raw-event read counts.
    const origListEvents = h.store.listEvents.bind(h.store);
    const listEventsCalls: Array<{ afterSeq: number; limit: number; returned: number }> = [];
    h.store.listEvents = ((threadId: string, afterSeq = 0, limit = 5000) => {
      const out = origListEvents(threadId, afterSeq, limit);
      if (threadId === 'worker-alpha') {
        listEventsCalls.push({ afterSeq, limit, returned: out.length });
      }
      return out;
    }) as typeof h.store.listEvents;

    try {
      const env = { ...process.env, ...coord.environment('lead-1'), LOOPX_WORKBENCH_TEAM_SOCKET: cliSocket, LOOPX_NODE_BIN: process.execPath };
      const runCli = async (args: string[]) => {
        const { stdout } = await execFileAsync(cliBin, args, { env, encoding: 'utf8' });
        return JSON.parse(stdout) as WorkerSessionRetrievalResponse;
      };

      // Initial sync catches up across the 720 raw events in bounded chunks (600 + remaining 120).
      const firstCatchup = await runCli(['session', 'locate', 'alpha', '--execute']);
      assert.equal(firstCatchup.receipt.coverage_state, 'partial');
      assert.equal(firstCatchup.receipt.status, 'degraded');
      const secondCatchup = await runCli(['session', 'locate', 'alpha', '--execute']);
      assert.equal(secondCatchup.receipt.coverage_state, 'complete');
      assert.equal(secondCatchup.receipt.status, 'completed');

      // Reset counter and execute a warm limit=1 CLI search with unchanged watermark: MUST read 0 raw events!
      listEventsCalls.length = 0;
      const warmCliSearch = await runCli([
        'session',
        'search',
        'alpha',
        '--query',
        'UniqueWarmWatermarkNeedle_187',
        '--limit',
        '1',
        '--execute',
      ]);
      assert.equal(warmCliSearch.receipt.status, 'completed');
      assert.equal(warmCliSearch.context.hits?.length, 1);
      assert.equal(warmCliSearch.context.hits?.[0]?.turn_id, 'turn-187');
      assert.equal(listEventsCalls.length, 1);
      assert.ok(listEventsCalls[0]!.afterSeq >= 720, `expected pushed-down watermark >= 720, got ${listEventsCalls[0]!.afterSeq}`);
      assert.equal(listEventsCalls[0]!.returned, 0, 'warm query must materialize 0 raw events from Store');

      // Warm limit=1 timeline via CLI also reads 0 raw events.
      listEventsCalls.length = 0;
      const warmCliTimeline = await runCli(['session', 'timeline', 'alpha', '--limit', '1', '--execute']);
      assert.equal(warmCliTimeline.context.timeline?.length, 1);
      assert.equal(warmCliTimeline.context.timeline?.[0]?.turn_id, 'turn-240');
      assert.equal(listEventsCalls[0]!.returned, 0);

      // Verify tight per-sync input event budget on a fresh provider instance (`maxEventsPerSync: 15`).
      for (let i = 241; i <= 255; i++) {
        appendTurnEvents(h.store, 'worker-alpha', `turn-${i}`, {
          ts: `2026-12-10T13:00:${String(i - 240).padStart(2, '0')}.000Z`,
          ask: `Backlog turn ${i}`,
          tools: [{ name: 'run_command', command: 'echo backlog', file: 'backlog.ts', exitCode: 0, output: `backlog_${i}` }],
          answer: `Done ${i}`,
        });
      }
      const budgetedProvider = new WorkbenchSessionRetrievalProvider(h.store, { maxEventsPerSync: 15 });
      const budgetedRetrieval = new WorkerSessionRetrieval(budgetedProvider);
      listEventsCalls.length = 0;
      const partialRes = budgetedRetrieval.execute(
        {
          operation: 'timeline',
          scope: {
            schema_version: WORKER_SESSION_SCOPE_SCHEMA,
            unit_scope_id: 'lead-1',
            caller_agent_id: 'lead-1',
            target_agent_id: 'alpha',
          },
          limit: 2,
          execute: true,
        },
        {
          authorizedTargets: [
            {
              targetAgentId: 'worker-alpha',
              targetName: 'alpha',
              threadId: 'worker-alpha',
              sessionRef: opaqueSessionRef('worker-alpha'),
              role: 'worker',
              hostObservedState: 'idle',
              requestIds: [],
              todoIds: [],
            },
          ],
        },
      );
      assert.equal(listEventsCalls[0]!.limit, 16);
      assert.equal(listEventsCalls[0]!.returned, 16);
      assert.equal(partialRes.receipt.status, 'degraded');
      assert.equal(partialRes.receipt.coverage_state, 'partial');
      assert.equal(partialRes.receipt.truncated, true);
    } finally {
      h.store.listEvents = origListEvents;
      coord.dispose();
      await new Promise<void>((r) => localServer.close(() => r()));
    }
  } finally {
    await h.close();
  }
});

test('high-frequency gram search orders candidates by turn_index DESC even when newest UUID turn_id sorts lexicographically first', async () => {
  const h = makeStoreHarness();
  try {
    createThreadRow(h.store, 'lead-1', h.cwd, 'Lead');
    createThreadRow(h.store, 'worker-uuid', h.cwd, 'uuid-worker');

    // 160 older turns with lexicographically high UUIDs ("ffff...") + random UUIDs sharing a frequent token.
    for (let i = 1; i <= 160; i++) {
      const hex = i.toString(16).padStart(12, '0');
      const oldTurnId = i % 2 === 0 ? `ffff0000-0000-4000-8000-${hex}` : `f${randomUUID().slice(1)}`;
      appendTurnEvents(h.store, 'worker-uuid', oldTurnId, {
        ts: `2026-12-10T14:${String(Math.floor(i / 60)).padStart(2, '0')}:${String(i % 60).padStart(2, '0')}.000Z`,
        ask: `Check subsystem round ${i}`,
        tools: [
          {
            name: 'run_command',
            command: 'check --subsystem shared_high_freq_token',
            file: 'src/subsystem.ts',
            exitCode: 0,
            output: `shared_high_freq_token round ${i} ok`,
          },
        ],
        answer: `Round ${i} shared_high_freq_token healthy.`,
      });
    }

    // Newest turn has lexicographically smallest UUID ("00000000-...") that would be dropped by lexicographical slice(-N).
    const newestUuidTurnId = '00000000-0000-4000-8000-000000000001';
    appendTurnEvents(h.store, 'worker-uuid', newestUuidTurnId, {
      ts: '2026-12-10T15:00:00.000Z',
      ask: 'Final subsystem check',
      tools: [
        {
          name: 'run_command',
          command: 'check --subsystem shared_high_freq_token',
          file: 'src/subsystem.ts',
          exitCode: 1,
          output: 'shared_high_freq_token LatestZeroPrefixUuidFailure',
        },
      ],
      answer: 'Latest turn failed with LatestZeroPrefixUuidFailure.',
    });

    const provider = new WorkbenchSessionRetrievalProvider(h.store, { maxEventsPerSync: 800, maxCandidateTurns: 16 });
    const retrieval = new WorkerSessionRetrieval(provider);
    const res = retrieval.execute(
      {
        operation: 'search',
        scope: {
          schema_version: WORKER_SESSION_SCOPE_SCHEMA,
          unit_scope_id: 'lead-1',
          caller_agent_id: 'lead-1',
          target_agent_id: 'uuid-worker',
        },
        query: 'shared_high_freq_token',
        limit: 3,
        execute: true,
      },
      {
        authorizedTargets: [
          {
            targetAgentId: 'worker-uuid',
            targetName: 'uuid-worker',
            threadId: 'worker-uuid',
            sessionRef: opaqueSessionRef('worker-uuid'),
            role: 'worker',
            hostObservedState: 'idle',
            requestIds: [],
            todoIds: [],
          },
        ],
      },
    );

    assert.equal(res.context.hits?.[0]?.turn_id, newestUuidTurnId);
    assert.match(res.context.hits?.[0]?.snippet ?? '', /LatestZeroPrefixUuidFailure/);
    assert.equal(res.receipt.coverage_state, 'partial');
    assert.equal(res.receipt.truncated, true);
  } finally {
    await h.close();
  }
});

test('a single completed turn spanning >600 events advances scan_seq across pages and reveals subsequent short turns via CLI', async () => {
  const h = makeStoreHarness();
  try {
    createThreadRow(h.store, 'lead-1', h.cwd, 'Lead');
    createThreadRow(h.store, 'worker-alpha', h.cwd, 'alpha');

    // Turn 1: 606 raw events in `events` (1 turn.started + 603 streaming message.delta chunks + 1 tool.end + 1 turn.done)
    // exceeding the default 600-event single-call sync budget.
    h.store.appendEvent('worker-alpha', 'turn-long-606', 'turn.started', { text: 'Run verbose build', userOrigin: 'person' });
    for (let i = 1; i <= 603; i++) {
      h.store.appendEvent('worker-alpha', 'turn-long-606', 'message.delta', { text: `step_${i} ` });
    }
    h.store.appendEvent('worker-alpha', 'turn-long-606', 'tool.end', {
      id: 'tool-verbose-1',
      name: 'run_command',
      command: 'npm run verbose-build',
      file: 'src/verbose.ts',
      exit_code: 0,
      status: 'completed',
      output: 'LongSpanningTurnCompletedMarker ok',
    });
    h.store.appendEvent('worker-alpha', 'turn-long-606', 'turn.done', { stopReason: 'end_turn' });

    // Turn 2: 3-event short turn returning final conclusion right after the 606-event turn (total 609 events).
    h.store.appendEvent('worker-alpha', 'turn-short-2', 'turn.started', { text: 'Return concise verdict', userOrigin: 'person' });
    h.store.appendEvent('worker-alpha', 'turn-short-2', 'message.delta', {
      text: 'ShortFollowupConclusion_609 delivered cleanly.',
    });
    h.store.appendEvent('worker-alpha', 'turn-short-2', 'turn.done', { stopReason: 'end_turn' });

    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    h.store.saveCoordination(
      'lead-1',
      JSON.stringify({
        rootId: 'lead-1',
        paused: false,
        directories: [h.cwd],
        agents: ['pi'],
        members: [{ id: 'worker-alpha', name: 'alpha' }],
        deliveries: [],
      }),
    );

    const coord = new CoordinationManager(h.store, h.manager, h.socket);
    const localServer = coordinationServer(coord);
    const cliSocket = join(h.dir, 'ipc', 'spanning-cli.sock');
    await listenPrivate(localServer, cliSocket);

    const origListEvents = h.store.listEvents.bind(h.store);
    const listEventsCalls: Array<{ afterSeq: number; limit: number; returned: number }> = [];
    h.store.listEvents = ((threadId: string, afterSeq = 0, limit = 5000) => {
      const out = origListEvents(threadId, afterSeq, limit);
      if (threadId === 'worker-alpha') {
        listEventsCalls.push({ afterSeq, limit, returned: out.length });
      }
      return out;
    }) as typeof h.store.listEvents;

    try {
      const env = { ...process.env, ...coord.environment('lead-1'), LOOPX_WORKBENCH_TEAM_SOCKET: cliSocket, LOOPX_NODE_BIN: process.execPath };
      const runCli = async (args: string[]) => {
        const { stdout } = await execFileAsync(cliBin, args, { env, encoding: 'utf8' });
        return JSON.parse(stdout) as WorkerSessionRetrievalResponse;
      };

      // Query 1 scans events 1..600 (partial coverage, scan_seq advances to 600 while indexed_seq stays 0).
      const page1 = await runCli(['session', 'timeline', 'alpha', '--limit', '5', '--execute']);
      assert.equal(page1.receipt.coverage_state, 'partial');
      assert.equal(page1.receipt.status, 'degraded');
      assert.equal(listEventsCalls[0]?.afterSeq, 0);

      // Query 2 scans strictly after scan_seq=600 (only the remaining 9 events!), finishes Turn 1 & Turn 2, and reaches complete coverage.
      const page2 = await runCli(['session', 'search', 'alpha', '--query', 'ShortFollowupConclusion_609', '--execute']);
      assert.equal(listEventsCalls[1]?.afterSeq, 600);
      assert.equal(listEventsCalls[1]?.returned, 9);
      assert.equal(page2.receipt.coverage_state, 'complete');
      assert.equal(page2.receipt.status, 'completed');
      assert.equal(page2.context.hits?.[0]?.turn_id, 'turn-short-2');

      // Both turns are now permanently indexed; Query 3 reads 0 raw events.
      const timeline = await runCli(['session', 'timeline', 'alpha', '--limit', '5', '--execute']);
      assert.equal(listEventsCalls[2]?.afterSeq, 609);
      assert.equal(listEventsCalls[2]?.returned, 0);
      assert.deepEqual(
        timeline.context.timeline?.map((item) => item.turn_id),
        ['turn-short-2', 'turn-long-606'],
      );
    } finally {
      h.store.listEvents = origListEvents;
      coord.dispose();
      await new Promise<void>((r) => localServer.close(() => r()));
    }
  } finally {
    await h.close();
  }
});

test('long streamed message.delta + message.replace indexes authoritative text across 15999/16001/40000-char and mid-block boundaries including SQLite reopen', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'wsr-replace-'));
  const cwd = join(dir, 'project');
  mkdirSync(cwd, { recursive: true });
  let store = new Store(dir);
  const adapters = new Map<string, AgentAdapter>([
    ['pi', new PiRpcAdapter([process.execPath, join(fixtures, 'fake-pi.mjs')])],
  ]);
  let manager = new ThreadManager(store, adapters, [cwd], new AttachmentStore(dir), () => []);
  let coord: CoordinationManager | null = null;
  let server: ReturnType<typeof coordinationServer> | null = null;
  const cliSocket = join(dir, 'ipc', 'replace-cli.sock');

  const startCliServer = async (s: Store, m: ThreadManager) => {
    coord = new CoordinationManager(s, m, cliSocket);
    server = coordinationServer(coord);
    await listenPrivate(server, cliSocket);
    const env = {
      ...process.env,
      ...coord.environment('lead-1'),
      LOOPX_WORKBENCH_TEAM_SOCKET: cliSocket,
      LOOPX_NODE_BIN: process.execPath,
    };
    return async (args: string[]) => {
      const { stdout } = await execFileAsync(cliBin, args, { env, encoding: 'utf8' });
      return JSON.parse(stdout) as WorkerSessionRetrievalResponse;
    };
  };

  const stopCliServer = async () => {
    coord?.dispose();
    coord = null;
    if (server) {
      const srv = server;
      server = null;
      await new Promise<void>((r) => srv.close(() => r()));
    }
  };

  try {
    new CoordinationManager(store, manager, cliSocket).dispose();
    createThreadRow(store, 'lead-1', cwd, 'Lead');
    createThreadRow(store, 'worker-alpha', cwd, 'alpha');
    store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    store.saveCoordination(
      'lead-1',
      JSON.stringify({
        rootId: 'lead-1',
        paused: false,
        directories: [cwd],
        agents: ['pi'],
        members: [{ id: 'worker-alpha', name: 'alpha' }],
        deliveries: [],
      }),
    );

    // 1. 15,999-char draft replaced by authoritative completion
    const draft15999 = ('OLD_SUPERSEDED_DRAFT_15999 ' + 'a'.repeat(64)).repeat(250).slice(0, 15999);
    store.appendEvent('worker-alpha', 'turn-15999', 'turn.started', { text: 'Draft 15999', userOrigin: 'person' });
    store.appendEvent('worker-alpha', 'turn-15999', 'message.delta', { text: draft15999.slice(0, 7000) });
    store.appendEvent('worker-alpha', 'turn-15999', 'message.delta', { text: draft15999.slice(7000) });
    store.appendEvent('worker-alpha', 'turn-15999', 'message.replace', {
      id: 'msg-15999',
      previous: draft15999,
      text: 'AUTHORITATIVE_COMPLETION_15999 verified.',
    });
    store.appendEvent('worker-alpha', 'turn-15999', 'turn.done', { stopReason: 'end_turn' });

    // 2. 16,001-char draft replaced by authoritative completion (previously broke endsWith after mid-slice)
    const draft16001 = ('OLD_SUPERSEDED_DRAFT_16001 ' + 'b'.repeat(64)).repeat(250).slice(0, 16001);
    store.appendEvent('worker-alpha', 'turn-16001', 'turn.started', { text: 'Draft 16001', userOrigin: 'person' });
    store.appendEvent('worker-alpha', 'turn-16001', 'message.delta', { text: draft16001.slice(0, 9000) });
    store.appendEvent('worker-alpha', 'turn-16001', 'message.delta', { text: draft16001.slice(9000) });
    store.appendEvent('worker-alpha', 'turn-16001', 'message.replace', {
      id: 'msg-16001',
      previous: draft16001,
      text: 'AUTHORITATIVE_COMPLETION_16001 verified.',
    });
    store.appendEvent('worker-alpha', 'turn-16001', 'turn.done', { stopReason: 'end_turn' });

    // 3. Two-segment mid-block suffix replacement (offset = 6000 > 4096, intraOffset = 1904 != 0) without intervening event
    const prefix6000 = ('KEPT_MIDBLOCK_PREFIX_6000 ' + 'p'.repeat(50)).repeat(100).slice(0, 6000);
    const tail18000 = ('OLD_MIDBLOCK_TAIL_18000 ' + 'q'.repeat(50)).repeat(300).slice(0, 18000);
    store.appendEvent('worker-alpha', 'turn-midblock', 'turn.started', { text: 'Midblock replace', userOrigin: 'person' });
    store.appendEvent('worker-alpha', 'turn-midblock', 'message.delta', { text: prefix6000 });
    store.appendEvent('worker-alpha', 'turn-midblock', 'message.delta', { text: tail18000 });
    store.appendEvent('worker-alpha', 'turn-midblock', 'message.replace', {
      id: 'msg-midblock',
      previous: tail18000,
      text: 'AUTHORITATIVE_MIDBLOCK_TAIL_18000',
    });
    store.appendEvent('worker-alpha', 'turn-midblock', 'turn.done', { stopReason: 'end_turn' });

    // 4. Short prefix (120 chars) + 18,000-char replaced tail so both prefix & authoritative tail land in 500-char summary
    const prefix120 = 'KEPT_SHORT_PREFIX_120 ' + 'x'.repeat(98);
    const tail18000b = ('OLD_SHORTPREFIX_TAIL_18000 ' + 'y'.repeat(50)).repeat(300).slice(0, 18000);
    store.appendEvent('worker-alpha', 'turn-shortprefix', 'turn.started', { text: 'Short prefix replace', userOrigin: 'person' });
    store.appendEvent('worker-alpha', 'turn-shortprefix', 'message.delta', { text: prefix120 });
    store.appendEvent('worker-alpha', 'turn-shortprefix', 'message.delta', { text: tail18000b });
    store.appendEvent('worker-alpha', 'turn-shortprefix', 'message.replace', {
      id: 'msg-shortprefix',
      previous: tail18000b,
      text: ' AUTHORITATIVE_SHORTPREFIX_TAIL_18000',
    });
    store.appendEvent('worker-alpha', 'turn-shortprefix', 'turn.done', { stopReason: 'end_turn' });

    // 5. 40,000-char streamed draft spanning >600 events AND surviving SQLite close/reopen mid-turn before message.replace
    store.appendEvent('worker-alpha', 'turn-40000', 'turn.started', { text: 'Page-spanning 40k replace', userOrigin: 'person' });
    let streamed40k = '';
    for (let i = 1; i <= 610; i++) {
      const chunk = i === 1 ? 'OLD_SUPERSEDED_DRAFT_40000 ' + 'z'.repeat(39) : 'z'.repeat(65);
      streamed40k += chunk;
      store.appendEvent('worker-alpha', 'turn-40000', 'message.delta', { text: chunk });
    }
    assert.ok(streamed40k.length > 39000);

    let runCli = await startCliServer(store, manager);
    // Page 1 scans first 600 events into SQLite open_turns_json (`partial` coverage while turn-40000 is open and >600 events remain).
    const midSync = await runCli(['session', 'timeline', 'alpha', '--limit', '5', '--execute']);
    assert.equal(midSync.receipt.coverage_state, 'partial');

    // Simulate daemon restart: close coordination, manager, and SQLite Store, then reopen from disk and finish turn-40000.
    await stopCliServer();
    await manager.shutdown();
    store.close();

    store = new Store(dir);
    manager = new ThreadManager(store, adapters, [cwd], new AttachmentStore(dir), () => []);
    store.appendEvent('worker-alpha', 'turn-40000', 'message.replace', {
      id: 'msg-40000',
      previous: streamed40k,
      text: 'AUTHORITATIVE_COMPLETION_40000 after reopen.',
    });
    store.appendEvent('worker-alpha', 'turn-40000', 'turn.done', { stopReason: 'end_turn' });

    runCli = await startCliServer(store, manager);
    // Drain remaining events and verify complete coverage.
    const catchup = await runCli(['session', 'timeline', 'alpha', '--limit', '10', '--execute']);
    assert.equal(catchup.receipt.coverage_state, 'complete');
    assert.equal(catchup.receipt.status, 'completed');

    for (const [expectedToken, turnId] of [
      ['AUTHORITATIVE_COMPLETION_15999', 'turn-15999'],
      ['AUTHORITATIVE_COMPLETION_16001', 'turn-16001'],
      ['KEPT_MIDBLOCK_PREFIX_6000', 'turn-midblock'],
      ['AUTHORITATIVE_SHORTPREFIX_TAIL_18000', 'turn-shortprefix'],
      ['AUTHORITATIVE_COMPLETION_40000', 'turn-40000'],
    ] as const) {
      const hit = await runCli(['session', 'search', 'alpha', '--query', expectedToken, '--execute']);
      assert.equal(hit.receipt.coverage_state, 'complete');
      assert.equal(hit.receipt.status, 'completed');
      assert.equal(hit.context.hits?.[0]?.turn_id, turnId);
    }

    for (const supersededToken of [
      'OLD_SUPERSEDED_DRAFT_15999',
      'OLD_SUPERSEDED_DRAFT_16001',
      'OLD_MIDBLOCK_TAIL_18000',
      'OLD_SHORTPREFIX_TAIL_18000',
      'OLD_SUPERSEDED_DRAFT_40000',
    ]) {
      const miss = await runCli(['session', 'search', 'alpha', '--query', supersededToken, '--execute']);
      assert.equal(miss.receipt.coverage_state, 'complete');
      assert.equal(miss.receipt.status, 'empty');
      assert.equal(miss.receipt.result_count, 0);
    }
  } finally {
    await stopCliServer();
    await manager.shutdown();
    store.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

test('long tool outputs preserve tail-only failure status and diagnostics in CLI timeline and search while excluding clean Tier-3 logs', async () => {
  const h = makeStoreHarness();
  try {
    createThreadRow(h.store, 'lead-1', h.cwd, 'Lead');
    createThreadRow(h.store, 'worker-alpha', h.cwd, 'alpha');

    // 1. Short tool failure when structured status/exit_code are absent (fallback stdout diagnostic inference)
    h.store.appendEvent('worker-alpha', 'turn-short-fail', 'turn.started', { text: 'Run short check', userOrigin: 'person' });
    h.store.appendEvent('worker-alpha', 'turn-short-fail', 'tool.end', {
      id: 'tool-short-fail',
      name: 'run_command',
      command: 'check --short',
      file: 'src/short.ts',
      output: 'step 1 ok\nERROR: ShortFailureDiagnostic_770',
    });
    h.store.appendEvent('worker-alpha', 'turn-short-fail', 'turn.done', { stopReason: 'end_turn' });

    // 2A. Long >12,000-char tool output without structured status/exit_code where failure diagnostic only appears at the tail
    const longProgressPrefix = Array.from({ length: 300 }, (_, i) => `[${i + 1}/300] compiling module_${i + 1}.ts ... ok`).join('\n');
    assert.ok(longProgressPrefix.length > 12000);
    h.store.appendEvent('worker-alpha', 'turn-long-tail-fail', 'turn.started', { text: 'Run full build', userOrigin: 'person' });
    h.store.appendEvent('worker-alpha', 'turn-long-tail-fail', 'tool.end', {
      id: 'tool-long-tail-fail',
      name: 'run_command',
      command: 'npm run build',
      file: 'src/tail_target.ts',
      output: `${longProgressPrefix}\nERROR: TailOnlyFailureDiagnostic_771 in src/tail_target.ts`,
    });
    h.store.appendEvent('worker-alpha', 'turn-long-tail-fail', 'turn.done', { stopReason: 'end_turn' });

    // 2B. Long >12,000-char structured failure (`status: 'failed'`, `exit_code: 1`) where diagnostic only appears at the tail
    h.store.appendEvent('worker-alpha', 'turn-long-structured-fail', 'turn.started', { text: 'Run structured build', userOrigin: 'person' });
    h.store.appendEvent('worker-alpha', 'turn-long-structured-fail', 'tool.end', {
      id: 'tool-long-structured-fail',
      name: 'run_command',
      command: 'npm run build:strict',
      file: 'src/strict_target.ts',
      exit_code: 1,
      status: 'failed',
      output: `${longProgressPrefix}\nAssertionError: TailOnlyStructuredDiagnostic_774`,
    });
    h.store.appendEvent('worker-alpha', 'turn-long-structured-fail', 'turn.done', { stopReason: 'end_turn' });

    // 3. Streamed tool.start -> tool.update (>12,000 chars ending in TypeError) -> tool.end (`status: 'failed'`, omitting output)
    h.store.appendEvent('worker-alpha', 'turn-streamed-tool-fail', 'turn.started', { text: 'Run streamed tool', userOrigin: 'person' });
    h.store.appendEvent('worker-alpha', 'turn-streamed-tool-fail', 'tool.start', {
      id: 'tool-stream-1',
      kind: 'execute',
      status: 'in_progress',
      input: { command: 'node verify.mjs', path: 'src/stream_verify.ts' },
    });
    h.store.appendEvent('worker-alpha', 'turn-streamed-tool-fail', 'tool.update', {
      id: 'tool-stream-1',
      status: 'in_progress',
      output: `${longProgressPrefix}\nTypeError: StreamedUpdateTailFailure_772`,
    });
    h.store.appendEvent('worker-alpha', 'turn-streamed-tool-fail', 'tool.end', {
      id: 'tool-stream-1',
      status: 'failed',
    });
    h.store.appendEvent('worker-alpha', 'turn-streamed-tool-fail', 'turn.done', { stopReason: 'end_turn' });

    // 4. Long >12,000-char clean tool output (must stay status=completed, has_error=false, and exclude interior Tier-3 dump text)
    h.store.appendEvent('worker-alpha', 'turn-long-clean', 'turn.started', { text: 'Run clean suite', userOrigin: 'person' });
    h.store.appendEvent('worker-alpha', 'turn-long-clean', 'tool.end', {
      id: 'tool-long-clean',
      name: 'run_command',
      command: 'npm run test:clean',
      file: 'src/clean.ts',
      exit_code: 0,
      status: 'completed',
      output: `CleanTier3InteriorDecoy_773\n${longProgressPrefix}\n0 errors, 0 warnings — All steps done`,
    });
    h.store.appendEvent('worker-alpha', 'turn-long-clean', 'message.delta', { text: 'Clean suite finished.' });
    h.store.appendEvent('worker-alpha', 'turn-long-clean', 'turn.done', { stopReason: 'end_turn' });

    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    h.store.saveCoordination(
      'lead-1',
      JSON.stringify({
        rootId: 'lead-1',
        paused: false,
        directories: [h.cwd],
        agents: ['pi'],
        members: [{ id: 'worker-alpha', name: 'alpha' }],
        deliveries: [],
      }),
    );

    const coord = new CoordinationManager(h.store, h.manager, h.socket);
    const localServer = coordinationServer(coord);
    const cliSocket = join(h.dir, 'ipc', 'tail-tool-cli.sock');
    await listenPrivate(localServer, cliSocket);

    try {
      const env = { ...process.env, ...coord.environment('lead-1'), LOOPX_WORKBENCH_TEAM_SOCKET: cliSocket, LOOPX_NODE_BIN: process.execPath };
      const runCli = async (args: string[]) => {
        const { stdout } = await execFileAsync(cliBin, args, { env, encoding: 'utf8' });
        return JSON.parse(stdout) as WorkerSessionRetrievalResponse;
      };

      const timeline = await runCli(['session', 'timeline', 'alpha', '--limit', '10', '--execute']);
      assert.equal(timeline.receipt.coverage_state, 'complete');
      assert.equal(timeline.receipt.status, 'completed');

      const byTurn = new Map((timeline.context.timeline ?? []).map((item) => [item.turn_id, item]));
      assert.equal(byTurn.get('turn-short-fail')?.status, 'error');
      assert.equal(byTurn.get('turn-short-fail')?.has_error, true);
      assert.equal(byTurn.get('turn-short-fail')?.event_kind, 'tool_error');

      assert.equal(byTurn.get('turn-long-tail-fail')?.status, 'error');
      assert.equal(byTurn.get('turn-long-tail-fail')?.has_error, true);
      assert.equal(byTurn.get('turn-long-tail-fail')?.event_kind, 'tool_error');

      assert.equal(byTurn.get('turn-long-structured-fail')?.status, 'error');
      assert.equal(byTurn.get('turn-long-structured-fail')?.has_error, true);
      assert.equal(byTurn.get('turn-long-structured-fail')?.event_kind, 'tool_error');

      // Tail diagnostics are searchable via CLI even when occurring past 12,000 chars of stdout.
      const structuredTailHit = await runCli(['session', 'search', 'alpha', '--query', 'TailOnlyStructuredDiagnostic_774', '--execute']);
      assert.equal(structuredTailHit.receipt.status, 'completed');
      assert.equal(structuredTailHit.context.hits?.[0]?.turn_id, 'turn-long-structured-fail');

      assert.equal(byTurn.get('turn-streamed-tool-fail')?.status, 'error');
      assert.equal(byTurn.get('turn-streamed-tool-fail')?.has_error, true);
      assert.equal(byTurn.get('turn-streamed-tool-fail')?.event_kind, 'tool_error');
      assert.deepEqual(byTurn.get('turn-streamed-tool-fail')?.touched_files, ['src/stream_verify.ts']);

      assert.equal(byTurn.get('turn-long-clean')?.status, 'completed');
      assert.equal(byTurn.get('turn-long-clean')?.has_error, false);
      assert.equal(byTurn.get('turn-long-clean')?.event_kind, 'tool_call');

      // Tail diagnostics are searchable via CLI even when occurring past 12,000 chars of stdout.
      const tailHit = await runCli(['session', 'search', 'alpha', '--query', 'TailOnlyFailureDiagnostic_771', '--execute']);
      assert.equal(tailHit.receipt.status, 'completed');
      assert.equal(tailHit.context.hits?.[0]?.turn_id, 'turn-long-tail-fail');

      const streamHit = await runCli(['session', 'search', 'alpha', '--query', 'StreamedUpdateTailFailure_772', '--execute']);
      assert.equal(streamHit.receipt.status, 'completed');
      assert.equal(streamHit.context.hits?.[0]?.turn_id, 'turn-streamed-tool-fail');

      // Clean long tool dump remains excluded as Tier-3 raw output.
      const cleanDumpMiss = await runCli(['session', 'search', 'alpha', '--query', 'CleanTier3InteriorDecoy_773', '--execute']);
      assert.equal(cleanDumpMiss.receipt.status, 'empty');
      assert.equal(cleanDumpMiss.receipt.result_count, 0);
    } finally {
      coord.dispose();
      await new Promise<void>((r) => localServer.close(() => r()));
    }
  } finally {
    await h.close();
  }
});

test('Codex commandExecution mapping keeps successful *Error source-code searches completed while indexing real failures as error', async () => {
  const h = makeStoreHarness();
  try {
    createThreadRow(h.store, 'lead-1', h.cwd, 'Lead');
    createThreadRow(h.store, 'worker-codex', h.cwd, 'codex-worker');

    const emitCodexCommandTurn = (
      turnId: string,
      ask: string,
      item: { id: string; command: string; cwd: string; status: string; exitCode: number; aggregatedOutput: string },
      answer: string,
    ) => {
      h.store.appendEvent('worker-codex', turnId, 'turn.started', { text: ask, userOrigin: 'person' });
      const startEv = mapCodexItemStart({ type: 'commandExecution', ...item });
      const endEv = mapCodexItemEnd({ type: 'commandExecution', ...item });
      assert.ok(startEv && endEv);
      h.store.appendEvent('worker-codex', turnId, startEv.type, startEv.data);
      h.store.appendEvent('worker-codex', turnId, endEv.type, endEv.data);
      h.store.appendEvent('worker-codex', turnId, 'message.delta', { text: answer });
      h.store.appendEvent('worker-codex', turnId, 'turn.done', { stopReason: 'end_turn' });
    };

    // Control 1A: Successful Codex source-code search printing `WorkerServiceError` class definition & TS signatures (short stdout)
    emitCodexCommandTurn(
      'turn-codex-src-search',
      'Search WorkerServiceError definition',
      {
        id: 'cmd-src-1',
        command: 'rg -n WorkerServiceError src/',
        cwd: h.cwd,
        status: 'completed',
        exitCode: 0,
        aggregatedOutput: [
          'export class WorkerServiceError extends Error {',
          '  // ERROR: preserve structured code on retry',
          '  error?: string;',
          "  throw new WorkerServiceError('transient');",
          '}',
          'type ErrorRegistry = {',
          '  WorkerServiceError: typeof WorkerServiceError;',
          '};',
        ].join('\n'),
      },
      'Located WorkerServiceError class definition in src/service.ts.',
    );

    // Control 1B: Successful Codex source-code search >12,000 chars printing many `*Error` class definitions
    const longSourceMatches = Array.from(
      { length: 220 },
      (_, idx) => `src/errors/mod_${idx}.ts:14:export class DomainModule${idx}Error extends WorkerServiceError {}`,
    ).join('\n');
    assert.ok(longSourceMatches.length > 12000);
    emitCodexCommandTurn(
      'turn-codex-long-src-search',
      'List all *Error subclasses',
      {
        id: 'cmd-src-2',
        command: 'rg -n "extends WorkerServiceError" src/',
        cwd: h.cwd,
        status: 'completed',
        exitCode: 0,
        aggregatedOutput: longSourceMatches,
      },
      'Found 220 subclasses.',
    );

    // Control 2: Ordinary successful Codex command
    emitCodexCommandTurn(
      'turn-codex-ordinary-ok',
      'Run sanity check',
      {
        id: 'cmd-ok-1',
        command: 'npm run check:quick',
        cwd: h.cwd,
        status: 'completed',
        exitCode: 0,
        aggregatedOutput: 'Quick check passed (0 issues).\n',
      },
      'Sanity check passed.',
    );

    // Control 2B: Real `cat` reading a saved historical build log containing `ERROR:` diagnostics AND historical exit status (`exitCode=0`)
    const histLogPath = join(h.cwd, 'prev-build.log');
    writeFileSync(
      histLogPath,
      [
        '[1/4] compiling worker.ts ... ok',
        'ERROR: HistoricalBuildFailure_882 in previous run',
        'Process exited with code 2',
        '(exit 2)',
      ].join('\n') + '\n',
      'utf8',
    );
    const { stdout: catStdout } = await execFileAsync('cat', [histLogPath], { encoding: 'utf8' });
    emitCodexCommandTurn(
      'turn-codex-cat-hist-err',
      'Inspect saved build log',
      {
        id: 'cmd-cat-hist-1',
        command: 'cat prev-build.log',
        cwd: h.cwd,
        status: 'completed',
        exitCode: 0,
        aggregatedOutput: catStdout,
      },
      'Inspected previous build log; historical run exited 2 due to HistoricalBuildFailure_882.',
    );

    // Control 2C: Pre-existing / adapter-generic `tool.end` with `status: 'completed'` (without numeric `exitCode` field) reading historical errors
    h.store.appendEvent('worker-codex', 'turn-status-only-cat-hist', 'turn.started', {
      text: 'Inspect saved log without numeric exitCode',
      userOrigin: 'person',
    });
    h.store.appendEvent('worker-codex', 'turn-status-only-cat-hist', 'tool.start', {
      id: 'cmd-cat-hist-2',
      title: 'cat prev-build.log',
      kind: 'execute',
      status: 'in_progress',
      input: { command: 'cat prev-build.log', path: 'prev-build.log' },
    });
    h.store.appendEvent('worker-codex', 'turn-status-only-cat-hist', 'tool.end', {
      id: 'cmd-cat-hist-2',
      status: 'completed',
      output: catStdout,
    });
    h.store.appendEvent('worker-codex', 'turn-status-only-cat-hist', 'message.delta', { text: 'Read historical log cleanly.' });
    h.store.appendEvent('worker-codex', 'turn-status-only-cat-hist', 'turn.done', { stopReason: 'end_turn' });

    // Control 3: Real failed Codex command (`exitCode: 2`) + diagnostic headline
    emitCodexCommandTurn(
      'turn-codex-real-fail',
      'Run service integration test',
      {
        id: 'cmd-fail-1',
        command: 'npm run test:service',
        cwd: h.cwd,
        status: 'failed',
        exitCode: 2,
        aggregatedOutput: 'Running service suite...\nWorkerServiceError: upstream socket closed_881',
      },
      'Service test failed with WorkerServiceError.',
    );

    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    h.store.saveCoordination(
      'lead-1',
      JSON.stringify({
        rootId: 'lead-1',
        paused: false,
        directories: [h.cwd],
        agents: ['pi'],
        members: [{ id: 'worker-codex', name: 'codex-worker' }],
        deliveries: [],
      }),
    );

    const coord = new CoordinationManager(h.store, h.manager, h.socket);
    const localServer = coordinationServer(coord);
    const cliSocket = join(h.dir, 'ipc', 'codex-control-cli.sock');
    await listenPrivate(localServer, cliSocket);

    try {
      const env = { ...process.env, ...coord.environment('lead-1'), LOOPX_WORKBENCH_TEAM_SOCKET: cliSocket, LOOPX_NODE_BIN: process.execPath };
      const runCli = async (args: string[]) => {
        const { stdout } = await execFileAsync(cliBin, args, { env, encoding: 'utf8' });
        return JSON.parse(stdout) as WorkerSessionRetrievalResponse;
      };

      const timeline = await runCli(['session', 'timeline', 'codex-worker', '--limit', '10', '--execute']);
      assert.equal(timeline.receipt.coverage_state, 'complete');
      assert.equal(timeline.receipt.status, 'completed');

      const byTurn = new Map((timeline.context.timeline ?? []).map((item) => [item.turn_id, item]));

      // Successful source-code searches printing `WorkerServiceError` MUST remain completed/tool_call, never error.
      assert.equal(byTurn.get('turn-codex-src-search')?.status, 'completed');
      assert.equal(byTurn.get('turn-codex-src-search')?.has_error, false);
      assert.equal(byTurn.get('turn-codex-src-search')?.event_kind, 'tool_call');

      assert.equal(byTurn.get('turn-codex-long-src-search')?.status, 'completed');
      assert.equal(byTurn.get('turn-codex-long-src-search')?.has_error, false);
      assert.equal(byTurn.get('turn-codex-long-src-search')?.event_kind, 'tool_call');

      // Ordinary success AND successful `cat` reads of historical failure/exit logs MUST remain completed/tool_call.
      assert.equal(byTurn.get('turn-codex-ordinary-ok')?.status, 'completed');
      assert.equal(byTurn.get('turn-codex-ordinary-ok')?.has_error, false);
      assert.equal(byTurn.get('turn-codex-ordinary-ok')?.event_kind, 'tool_call');

      assert.equal(byTurn.get('turn-codex-cat-hist-err')?.status, 'completed');
      assert.equal(byTurn.get('turn-codex-cat-hist-err')?.has_error, false);
      assert.equal(byTurn.get('turn-codex-cat-hist-err')?.event_kind, 'tool_call');

      assert.equal(byTurn.get('turn-status-only-cat-hist')?.status, 'completed');
      assert.equal(byTurn.get('turn-status-only-cat-hist')?.has_error, false);
      assert.equal(byTurn.get('turn-status-only-cat-hist')?.event_kind, 'tool_call');

      // Real failure is classified as error/tool_error.
      assert.equal(byTurn.get('turn-codex-real-fail')?.status, 'error');
      assert.equal(byTurn.get('turn-codex-real-fail')?.has_error, true);
      assert.equal(byTurn.get('turn-codex-real-fail')?.event_kind, 'tool_error');

      // `read-slice` shares the exact same outcome-first rule (`tool_call` + `exit=0` on `cat` of historical errors vs `tool_error` + `exit=2` on real failure).
      const searchSlice = await runCli([
        'session',
        'read-slice',
        'codex-worker',
        '--event-ref',
        'turn-codex-src-search:tool:cmd-src-1',
        '--execute',
      ]);
      assert.ok(searchSlice.context.slice?.entries.every((e) => e.event_kind !== 'tool_error'));

      const catHistSlice = await runCli([
        'session',
        'read-slice',
        'codex-worker',
        '--event-ref',
        'turn-codex-cat-hist-err:tool:cmd-cat-hist-1',
        '--execute',
      ]);
      const catToolEntry = catHistSlice.context.slice?.entries.find((e) => e.text.includes('HistoricalBuildFailure_882'));
      assert.ok(catToolEntry);
      assert.equal(catToolEntry.event_kind, 'tool_call');
      assert.match(catToolEntry.text, /exit=0\]/);

      const statusOnlyCatSlice = await runCli([
        'session',
        'read-slice',
        'codex-worker',
        '--event-ref',
        'turn-status-only-cat-hist:tool:cmd-cat-hist-2',
        '--execute',
      ]);
      const statusOnlyEntry = statusOnlyCatSlice.context.slice?.entries.find((e) => e.text.includes('HistoricalBuildFailure_882'));
      assert.ok(statusOnlyEntry);
      assert.equal(statusOnlyEntry.event_kind, 'tool_call');
      assert.match(statusOnlyEntry.text, /exit=0\]/);

      const failSlice = await runCli([
        'session',
        'read-slice',
        'codex-worker',
        '--event-ref',
        'turn-codex-real-fail:tool:cmd-fail-1',
        '--execute',
      ]);
      const failToolEntry = failSlice.context.slice?.entries.find((e) => e.event_kind === 'tool_error');
      assert.ok(failToolEntry);
      assert.match(failToolEntry.text, /exit=2\]/);

      // Historical diagnostic summary in `cat` output remains searchable as `tool_call` without adopting historical `exit=2`.
      const histHits = await runCli(['session', 'search', 'codex-worker', '--query', 'HistoricalBuildFailure_882', '--execute']);
      assert.equal(histHits.receipt.status, 'completed');
      assert.ok((histHits.context.hits ?? []).some((h) => h.turn_id === 'turn-codex-cat-hist-err' && h.event_kind === 'tool_call'));

      // Identifier remains searchable as text without polluting failure facets (`--exit-code 2` returns ONLY the real failure, not `cat prev-build.log`).
      const textHits = await runCli(['session', 'search', 'codex-worker', '--query', 'WorkerServiceError', '--execute']);
      const hitByTurn = new Map((textHits.context.hits ?? []).map((item) => [item.turn_id, item]));
      assert.equal(hitByTurn.get('turn-codex-src-search')?.event_kind, 'tool_call');
      assert.equal(hitByTurn.get('turn-codex-real-fail')?.event_kind, 'tool_error');

      const exit2Only = await runCli([
        'session',
        'search',
        'codex-worker',
        '--exit-code',
        '2',
        '--execute',
      ]);
      assert.deepEqual(
        (exit2Only.context.hits ?? []).map((item) => item.turn_id),
        ['turn-codex-real-fail'],
      );
    } finally {
      coord.dispose();
      await new Promise<void>((r) => localServer.close(() => r()));
    }
  } finally {
    await h.close();
  }
});

test('live timeline queries during interleaved Codex tool lifecycles match cold rebuild after terminal tool.end events', async () => {
  const h = makeStoreHarness();
  try {
    createThreadRow(h.store, 'lead-1', h.cwd, 'Lead');
    createThreadRow(h.store, 'worker-interleaved', h.cwd, 'interleaved-worker');

    const histLogPath = join(h.cwd, 'interleaved-prev.log');
    writeFileSync(
      histLogPath,
      [
        '[1/3] checking artifacts ... ok',
        'ERROR: InterleavedHistoricalError_901 from prior run',
        'Process exited with code 2',
        '(exit 2)',
      ].join('\n') + '\n',
      'utf8',
    );
    const { stdout: catStdout } = await execFileAsync('cat', [histLogPath], { encoding: 'utf8' });
    const { stdout: echoStdout } = await execFileAsync('echo', ['ready_901'], { encoding: 'utf8' });

    h.store.saveHubSetting(WORKER_SESSION_RETRIEVAL_SETTING_KEY, { enabled: true });
    h.store.saveCoordination(
      'lead-1',
      JSON.stringify({
        rootId: 'lead-1',
        paused: false,
        directories: [h.cwd],
        agents: ['pi'],
        members: [{ id: 'worker-interleaved', name: 'interleaved-worker' }],
        deliveries: [],
      }),
    );

    const coord = new CoordinationManager(h.store, h.manager, h.socket);
    const localServer = coordinationServer(coord);
    const cliSocket = join(h.dir, 'ipc', 'interleaved-cli.sock');
    await listenPrivate(localServer, cliSocket);

    try {
      const env = { ...process.env, ...coord.environment('lead-1'), LOOPX_WORKBENCH_TEAM_SOCKET: cliSocket, LOOPX_NODE_BIN: process.execPath };
      const runCli = async (args: string[]) => {
        const { stdout } = await execFileAsync(cliBin, args, { env, encoding: 'utf8' });
        return JSON.parse(stdout) as WorkerSessionRetrievalResponse;
      };

      // Turn 1: Two concurrent successful tools (`cat` streaming historical error + `echo` starting before `cat` finishes).
      h.store.appendEvent('worker-interleaved', 'turn-interleaved-ok', 'turn.started', {
        text: 'Read saved log and run echo in parallel',
        userOrigin: 'person',
      });
      const catStart = mapCodexItemStart({ type: 'commandExecution', id: 'cmd-cat-1', command: 'cat interleaved-prev.log', cwd: h.cwd })!;
      const echoStart = mapCodexItemStart({ type: 'commandExecution', id: 'cmd-echo-1', command: 'echo ready_901', cwd: h.cwd })!;
      h.store.appendEvent('worker-interleaved', 'turn-interleaved-ok', catStart.type, catStart.data);
      h.store.appendEvent('worker-interleaved', 'turn-interleaved-ok', 'tool.update', {
        id: 'cmd-cat-1',
        status: 'in_progress',
        output: catStdout,
      });
      h.store.appendEvent('worker-interleaved', 'turn-interleaved-ok', echoStart.type, echoStart.data);

      // Mid-turn live query while BOTH tools are still `in_progress`!
      const liveTimeline = await runCli(['session', 'timeline', 'interleaved-worker', '--limit', '10', '--execute']);
      assert.equal(liveTimeline.context.timeline?.[0]?.turn_id, 'turn-interleaved-ok');
      assert.equal(liveTimeline.context.timeline?.[0]?.status, 'running');
      assert.equal(liveTimeline.context.timeline?.[0]?.has_error, false);
      assert.equal(liveTimeline.context.timeline?.[0]?.event_kind, 'tool_call');

      // Provisional diagnostic lines are searchable mid-turn without attributing a failure or exit_code=2.
      const liveTextHit = await runCli(['session', 'search', 'interleaved-worker', '--query', 'InterleavedHistoricalError_901', '--execute']);
      assert.equal(liveTextHit.context.hits?.[0]?.turn_id, 'turn-interleaved-ok');
      assert.equal(liveTextHit.context.hits?.[0]?.event_kind, 'tool_call');

      const liveExit2 = await runCli(['session', 'search', 'interleaved-worker', '--exit-code', '2', '--execute']);
      assert.equal(liveExit2.receipt.status, 'empty');
      assert.equal(liveExit2.receipt.result_count, 0);

      // Now both tools complete cleanly (out-of-order: `echo` finishes first, then `cat`), followed by `turn.done`.
      const echoEnd = mapCodexItemEnd({
        type: 'commandExecution',
        id: 'cmd-echo-1',
        status: 'completed',
        exitCode: 0,
        aggregatedOutput: echoStdout,
      })!;
      const catEnd = mapCodexItemEnd({
        type: 'commandExecution',
        id: 'cmd-cat-1',
        status: 'completed',
        exitCode: 0,
        aggregatedOutput: catStdout,
      })!;
      h.store.appendEvent('worker-interleaved', 'turn-interleaved-ok', echoEnd.type, echoEnd.data);
      h.store.appendEvent('worker-interleaved', 'turn-interleaved-ok', catEnd.type, catEnd.data);
      h.store.appendEvent('worker-interleaved', 'turn-interleaved-ok', 'message.delta', {
        text: 'Read saved build log and confirmed echo ready_901.',
      });
      h.store.appendEvent('worker-interleaved', 'turn-interleaved-ok', 'turn.done', { stopReason: 'end_turn' });

      // Turn 2: Mixed interleaved tools (`cat` succeeds with historical error, sibling `npm test` fails with exitCode=2).
      h.store.appendEvent('worker-interleaved', 'turn-interleaved-mixed', 'turn.started', {
        text: 'Inspect log while running integration check',
        userOrigin: 'person',
      });
      const catStart2 = mapCodexItemStart({ type: 'commandExecution', id: 'cmd-cat-2', command: 'cat interleaved-prev.log', cwd: h.cwd })!;
      const failStart2 = mapCodexItemStart({ type: 'commandExecution', id: 'cmd-fail-2', command: 'npm test', cwd: h.cwd })!;
      h.store.appendEvent('worker-interleaved', 'turn-interleaved-mixed', catStart2.type, catStart2.data);
      h.store.appendEvent('worker-interleaved', 'turn-interleaved-mixed', 'tool.update', {
        id: 'cmd-cat-2',
        status: 'in_progress',
        output: catStdout,
      });
      h.store.appendEvent('worker-interleaved', 'turn-interleaved-mixed', failStart2.type, failStart2.data);

      // Mid-turn live query on Turn 2 as well.
      const liveTimeline2 = await runCli(['session', 'timeline', 'interleaved-worker', '--limit', '10', '--execute']);
      const liveByTurn2 = new Map((liveTimeline2.context.timeline ?? []).map((item) => [item.turn_id, item]));
      assert.equal(liveByTurn2.get('turn-interleaved-ok')?.status, 'completed');
      assert.equal(liveByTurn2.get('turn-interleaved-ok')?.has_error, false);
      assert.equal(liveByTurn2.get('turn-interleaved-mixed')?.status, 'running');
      assert.equal(liveByTurn2.get('turn-interleaved-mixed')?.has_error, false);

      const catEnd2 = mapCodexItemEnd({
        type: 'commandExecution',
        id: 'cmd-cat-2',
        status: 'completed',
        exitCode: 0,
        aggregatedOutput: catStdout,
      })!;
      const failEnd2 = mapCodexItemEnd({
        type: 'commandExecution',
        id: 'cmd-fail-2',
        status: 'failed',
        exitCode: 2,
        aggregatedOutput: 'AssertionError: InterleavedRealFailure_902',
      })!;
      h.store.appendEvent('worker-interleaved', 'turn-interleaved-mixed', catEnd2.type, catEnd2.data);
      h.store.appendEvent('worker-interleaved', 'turn-interleaved-mixed', failEnd2.type, failEnd2.data);
      h.store.appendEvent('worker-interleaved', 'turn-interleaved-mixed', 'message.delta', {
        text: 'Integration check failed with InterleavedRealFailure_902.',
      });
      h.store.appendEvent('worker-interleaved', 'turn-interleaved-mixed', 'turn.done', { stopReason: 'end_turn' });

      // Snapshot post-completion incremental outputs + SQLite rows.
      const captureSnapshot = async () => {
        const timeline = await runCli(['session', 'timeline', 'interleaved-worker', '--limit', '10', '--execute']);
        const exit2 = await runCli(['session', 'search', 'interleaved-worker', '--exit-code', '2', '--execute']);
        const histText = await runCli(['session', 'search', 'interleaved-worker', '--query', 'InterleavedHistoricalError_901', '--execute']);
        const catSlice = await runCli([
          'session',
          'read-slice',
          'interleaved-worker',
          '--event-ref',
          'turn-interleaved-ok:tool:cmd-cat-1',
          '--execute',
        ]);
        const failSlice = await runCli([
          'session',
          'read-slice',
          'interleaved-worker',
          '--event-ref',
          'turn-interleaved-mixed:tool:cmd-fail-2',
          '--execute',
        ]);
        const dbRows = h.store.db
          .prepare(
            `SELECT turn_id, has_error, max_exit_code, tool_names, assistant_conclusion, error_signature
             FROM worker_session_retrieval_turns
             WHERE thread_id = ?
             ORDER BY turn_index ASC`,
          )
          .all('worker-interleaved');
        return { timeline: timeline.context.timeline, exit2: exit2.context.hits, histText: histText.context.hits, catSlice: catSlice.context.slice, failSlice: failSlice.context.slice, dbRows };
      };

      const incremental = await captureSnapshot();

      const incByTurn = new Map((incremental.timeline ?? []).map((item) => [item.turn_id, item]));
      assert.equal(incByTurn.get('turn-interleaved-ok')?.status, 'completed');
      assert.equal(incByTurn.get('turn-interleaved-ok')?.has_error, false);
      assert.equal(incByTurn.get('turn-interleaved-ok')?.event_kind, 'tool_call');
      assert.equal(incByTurn.get('turn-interleaved-mixed')?.status, 'error');
      assert.equal(incByTurn.get('turn-interleaved-mixed')?.has_error, true);
      assert.equal(incByTurn.get('turn-interleaved-mixed')?.event_kind, 'tool_error');

      assert.deepEqual(
        (incremental.exit2 ?? []).map((item) => item.turn_id),
        ['turn-interleaved-mixed'],
      );
      assert.ok((incremental.histText ?? []).some((item) => item.turn_id === 'turn-interleaved-ok' && item.event_kind === 'tool_call'));
      const incCatEntry = incremental.catSlice?.entries.find((e) => e.text.includes('InterleavedHistoricalError_901'));
      assert.ok(incCatEntry);
      assert.equal(incCatEntry.event_kind, 'tool_call');
      assert.match(incCatEntry.text, /exit=0\]/);

      const incFailEntry = incremental.failSlice?.entries.find((e) => e.event_kind === 'tool_error');
      assert.ok(incFailEntry);
      assert.match(incFailEntry.text, /exit=2\]/);

      // Clear rebuildable derived retrieval tables and verify cold rebuild matches incremental 1:1.
      h.store.db.exec(`
        DELETE FROM worker_session_retrieval_grams;
        DELETE FROM worker_session_retrieval_turns;
        DELETE FROM worker_session_retrieval_watermarks;
      `);

      const coldRebuild = await captureSnapshot();
      assert.deepEqual(incremental.dbRows, coldRebuild.dbRows);
      assert.deepEqual(incremental.timeline, coldRebuild.timeline);
      assert.deepEqual(incremental.exit2, coldRebuild.exit2);
      assert.deepEqual(incremental.catSlice, coldRebuild.catSlice);
      assert.deepEqual(incremental.failSlice, coldRebuild.failSlice);
    } finally {
      coord.dispose();
      await new Promise<void>((r) => localServer.close(() => r()));
    }
  } finally {
    await h.close();
  }
});
