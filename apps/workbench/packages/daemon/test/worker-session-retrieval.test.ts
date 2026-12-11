import { test } from 'node:test';
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { mkdtempSync, mkdirSync, rmSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { AttachmentStore } from '../src/attachments.js';
import { CoordinationManager, coordinationServer } from '../src/coordination.js';
import { listenPrivate } from '../src/http.js';
import { Store } from '../src/store.js';
import { ThreadManager } from '../src/threads.js';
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
