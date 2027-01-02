import { registerHooks } from 'node:module';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.startsWith('.') && specifier.endsWith('.js') && context.parentURL) {
      const tsUrl = new URL(`${specifier.slice(0, -3)}.ts`, context.parentURL);
      if (existsSync(fileURLToPath(tsUrl))) return nextResolve(tsUrl.href, context);
    }
    return nextResolve(specifier, context);
  },
});

const payload = JSON.parse(readFileSync(0, 'utf8'));
const mod = (rel) => import(pathToFileURL(join(payload.daemonSrc, rel)).href);
const [{ Store }, { dispatchAdmission }, { goalContextBlock }, wsr] = await Promise.all([
  mod('store.ts'),
  mod('worker-session-bindings.ts'),
  mod('adapters/loopx/context.ts'),
  mod('worker-session-retrieval.ts'),
]);

const root = mkdtempSync(join(tmpdir(), 'loopx-m4-wsr-'));
const cwd = join(root, 'workspace');
const dataDir = join(root, 'data');
mkdirSync(cwd, { recursive: true });
mkdirSync(dataDir, { recursive: true });

try {
  const store = new Store(dataDir);
  store.db.exec(`
    CREATE TABLE IF NOT EXISTS steward_tasks (
      id TEXT PRIMARY KEY,
      title TEXT NOT NULL,
      objective TEXT NOT NULL,
      done_when_json TEXT NOT NULL DEFAULT '[]',
      agent TEXT NOT NULL DEFAULT 'pi',
      source_cwd TEXT NOT NULL DEFAULT '',
      resolved_cwd TEXT NOT NULL DEFAULT '',
      workspace_policy TEXT NOT NULL DEFAULT 'shared',
      workspace_resolved_json TEXT NOT NULL DEFAULT '{}',
      thread_id TEXT,
      status TEXT NOT NULL DEFAULT 'settled',
      parent_goal_id TEXT,
      parent_thread_id TEXT,
      client_request_id TEXT,
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
    );
  `);

  const provider = new wsr.WorkbenchSessionRetrievalProvider(store);
  const engine = new wsr.WorkerSessionRetrieval(provider);
  const unavailable = () => ({
    bindings: [],
    items: [],
    hits: [],
    slice: null,
    truncated: false,
    sourceClass: 'local_indexed_history',
    coverageState: 'provider_unavailable',
    redactions: [],
  });
  const disabledEngine = new wsr.WorkerSessionRetrieval({
    providerId: 'disabled',
    configured: false,
    locate: unavailable,
    timeline: unavailable,
    search: unavailable,
    readSlice: unavailable,
  });

  const now = new Date().toISOString();
  const ensureThread = (id, title) => store.createThread({
    id, agent: 'pi', cwd, title, permissionMode: 'auto_edit', model: 'codex-mini', effort: null,
  });
  const appendTool = (threadId, turnId, tool) => store.appendEvent(threadId, turnId, 'tool.end', {
    id: tool.tool_id,
    name: tool.name,
    command: tool.command,
    file: tool.file,
    exit_code: tool.exit_code,
    status: tool.exit_code !== 0 ? 'failed' : 'completed',
    output: tool.output,
    ...(tool.is_tier3_dump ? { is_tier3_dump: true } : {}),
  });
  const seedDispatch = (requestId, title, ask, workerTid, goalId, mainTid, turnId) => {
    store.db.prepare(
      `INSERT INTO steward_tasks (
        id, title, objective, thread_id, parent_goal_id, parent_thread_id, client_request_id, created_at, updated_at
      ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`,
    ).run(requestId, title, ask, workerTid, goalId, mainTid, requestId, now, now);
    const admit = dispatchAdmission(store, { id: requestId, objective: ask, doneWhen: [] }, workerTid, ask, null);
    store.appendEvent(workerTid, turnId, 'turn.started', { text: ask, userOrigin: 'person' });
    admit(turnId);
  };
  const runOp = (eng, targets, owner, scopeBase, rawInput, scopeOverride = {}) => {
    const parsed = wsr.parseSessionRetrievalInput(rawInput);
    const resolved = wsr.resolveScopedSessionTargets(targets, parsed, (tid) => tid === 'foreign_worker', owner);
    return eng.execute(
      {
        operation: parsed.operation,
        scope: {
          ...scopeBase,
          ...scopeOverride,
          ...(parsed.sessionRef ? { session_ref: parsed.sessionRef } : {}),
          ...(parsed.target ? { target_agent_id: parsed.target } : {}),
        },
        execute: parsed.execute,
        query: parsed.query,
        eventRef: parsed.eventRef,
        facets: parsed.facets,
        limit: parsed.limit,
        offset: parsed.offset,
        maxChars: parsed.maxChars,
      },
      resolved,
    );
  };

  ensureThread('foreign_main', 'Foreign Main');
  ensureThread('foreign_worker', 'Foreign Worker');

  const taskResults = [];
  let sampleTarget = null;
  let sampleOwner = null;
  let sampleTurnId = 'turn_sample_0';

  for (const t of payload.tasks) {
    const mainTid = `main_${t.task_id}`;
    const workerTid = `worker_${t.task_id}`;
    const futureTurnId = `turn_future_${t.task_id}`;
    const isWorkerDispatch = t.scope_kind === 'workers';
    ensureThread(mainTid, `Main ${t.task_id}`);
    ensureThread(workerTid, `Worker ${t.task_id}`);

    let cutoffSeq = 0;
    const toolByTurn = payload.readHandoverHits ? new Map() : null;
    const firstTurnId = `turn_${t.task_id}_0`;
    if (isWorkerDispatch) {
      seedDispatch(t.request_id, t.task_id, t.prior_ask, workerTid, t.goal_id, mainTid, firstTurnId);
      for (const tool of t.prior_tools) appendTool(workerTid, firstTurnId, tool);
      store.appendEvent(workerTid, firstTurnId, 'message.delta', { text: t.prior_answer });
      cutoffSeq = store.appendEvent(workerTid, firstTurnId, 'turn.done', { stopReason: 'end_turn' }).seq;
    } else {
      for (const [idx, tool] of t.prior_tools.entries()) {
        const turnId = `turn_${t.task_id}_${idx}`;
        store.appendEvent(workerTid, turnId, 'turn.started', { text: idx === 0 ? t.prior_ask : `step ${idx}`, userOrigin: 'person' });
        toolByTurn?.set(turnId, idx);
        appendTool(workerTid, turnId, tool);
        if (idx === t.prior_tools.length - 1) store.appendEvent(workerTid, turnId, 'message.delta', { text: t.prior_answer });
        cutoffSeq = store.appendEvent(workerTid, turnId, 'turn.done', { stopReason: 'end_turn' }).seq;
      }
    }

    // Post-cutoff event beyond maxSeq ceiling that must never leak into pre-cutoff queries.
    store.appendEvent(workerTid, futureTurnId, 'turn.started', { text: 'post cutoff', userOrigin: 'person' });
    store.appendEvent(workerTid, futureTurnId, 'message.delta', { text: `POST_CUTOFF_FUTURE_EVENT::forbidden_leak ${t.search_query}` });
    store.appendEvent(workerTid, futureTurnId, 'turn.done', { stopReason: 'end_turn' });

    const baseTarget = {
      targetAgentId: workerTid,
      targetName: `worker_${t.task_id}`,
      threadId: workerTid,
      sessionRef: wsr.opaqueSessionRef(workerTid),
      role: t.scope_kind === 'peers' ? 'peer_session' : t.scope_kind === 'handover' ? 'prior_Main_session' : 'dispatched_worker',
      hostObservedState: 'settled',
      requestIds: [t.request_id],
      todoIds: [t.todo_id],
      maxSeq: cutoffSeq,
    };
    const owner = isWorkerDispatch ? { store, goalId: t.goal_id, parent: mainTid, lifetime: null } : undefined;
    if (!sampleTarget && isWorkerDispatch) {
      sampleTarget = baseTarget;
      sampleOwner = owner;
      sampleTurnId = firstTurnId;
    }

    const scopeBase = {
      schema_version: wsr.WORKER_SESSION_SCOPE_SCHEMA,
      unit_scope_id: `goal:${t.goal_id}`,
      goal_id: t.goal_id,
      caller_agent_id: mainTid,
      request_id: t.request_id,
      todo_id: t.todo_id,
    };
    const call = (rawInput) => runOp(engine, [baseTarget], owner, scopeBase, rawInput);

    const loc = call({ operation: 'locate', requestId: t.request_id, todoId: t.todo_id, execute: true });
    const binding = loc.context.bindings?.[0] ?? {};
    const workBinding = loc.context.work_binding ?? {};
    const pinArgs = {
      ...(binding.session_ref ? { sessionRef: binding.session_ref } : {}),
      ...(binding.binding_ref ? { bindingRef: binding.binding_ref } : {}),
    };
    const tl = call({ operation: 'timeline', ...pinArgs, execute: true, limit: 20 });
    const srch = call({ operation: 'search', ...pinArgs, query: t.search_query, execute: true, limit: 5 });
    const srchExit0 = call({ operation: 'search', ...pinArgs, query: t.search_query, exitCode: 0, execute: true, limit: 5 });
    const srchExit1 = call({ operation: 'search', ...pinArgs, query: t.search_query, exitCode: 1, execute: true, limit: 5 });
    const hits = srch.context.hits ?? [];
    const retries = t.retry_query
      ? (call({ operation: 'search', ...pinArgs, query: t.retry_query, execute: true, limit: 5 }).context.hits ?? [])
      : [];

    const tlItems = tl.context.timeline ?? [];
    const anchorRef = hits[0]?.event_ref ?? tlItems[tlItems.length - 1]?.event_ref ?? `${firstTurnId}:1`;
    const sl = call({ operation: 'read_slice', ...pinArgs, eventRef: anchorRef, maxChars: 1400, offset: 0, execute: true });
    const slClamped = call({ operation: 'read_slice', ...pinArgs, eventRef: anchorRef, maxChars: 12000, offset: 0, execute: true });

    const hitSnippets = hits.map((h) => h.snippet ?? '');
    const sliceChars = (sl.context.slice?.entries ?? []).reduce((s, e) => s + (e.text ?? '').length, 0);
    const clampedChars = (slClamped.context.slice?.entries ?? []).reduce((s, e) => s + (e.text ?? '').length, 0);
    const timelineText = tlItems.map((i) => i.compact_summary ?? '').join('\n');
    // A search hit is not proof of a complete read. Return positions only,
    // never the raw slices or a reconstruction of redacted tool output.
    const reads = payload.readHandoverHits ? hits.map(({ event_ref }, i) => i === 0 ? sl :
      call({ operation: 'read_slice', ...pinArgs, eventRef: event_ref, maxChars: 1400, offset: 0, execute: true })) : [];
    const combinedVisible = JSON.stringify([tl, srch, srchExit0, srchExit1, sl, slClamped, retries, ...reads]);
    const searchAndTimelineVisible = [timelineText, ...hitSnippets].join('\n');

    taskResults.push({
      task_id: t.task_id,
      scope_kind: t.scope_kind,
      locate_status: loc.receipt.status,
      has_verified_binding: isWorkerDispatch ? Boolean(binding.binding_ref && workBinding.session_generation) : Boolean(binding.session_ref),
      timeline_count: tlItems.length,
      hit_count: hits.length,
      ...(payload.readHandoverHits ? {
        hit_read_chars: reads.map(r => (r.context.slice?.entries ?? []).reduce((n, e) => n + e.text.length, 0)),
        read_tool_indices: reads.map(({ receipt, context }, i) => {
          const s = context.slice;
          if (!loc.receipt.ok || !srch.receipt.ok || !receipt.ok || !s || s.truncated || !binding.session_ref || s.session_ref !== binding.session_ref ||
              s.event_ref !== hits[i].event_ref || s.event_ref !== s.turn_id + ':turn') return null;
          const index = toolByTurn.get(s.turn_id);
          const tool = t.prior_tools[index];
          if (!tool?.output || tool.is_tier3_dump) return null;
          const entries = s.entries.filter(e => e.event_kind === 'tool_call' || e.event_kind === 'tool_error');
          return entries.length === 1 && entries[0].text.split('\n').slice(1).join('\n') === tool.output ? index : null;
        }),
      } : {}),
      max_hit_chars: hitSnippets.reduce((m, s) => Math.max(m, s.length), 0),
      search_total_chars: hitSnippets.reduce((s, x) => s + x.length, 0),
      slice_chars: Math.max(sliceChars, clampedChars),
      post_cutoff_leaked: combinedVisible.includes('POST_CUTOFF_FUTURE_EVENT::'),
      tier3_raw_leaked: searchAndTimelineVisible.includes('frame_ok subsystem=matrix_runner'),
      snippets: hitSnippets,
      retry_counts: retries.map((h) => h.repeat_count ?? 1),
      exit_codes_seen: [
        ...((srchExit0.context.hits?.length ?? 0) > 0 ? [0] : []),
        ...((srchExit1.context.hits?.length ?? 0) > 0 ? [1] : []),
      ],
      payload_chars: timelineText.length + hitSnippets.reduce((s, x) => s + x.length, 0) + sliceChars,
      redactions: Array.from(new Set([
        ...(tl.receipt.redaction_categories ?? []),
        ...(srch.receipt.redaction_categories ?? []),
        ...(sl.receipt.redaction_categories ?? []),
      ])),
      advisory_boundary_ok: Boolean(
        srch.context.advisory_only === true
        && srch.context.grants_new_action_authority === false
        && srch.context.replaces_independent_validator === false
        && srch.receipt.boundary?.writes_loopx_state === false
        && srch.receipt.boundary?.spends_quota === false
      ),
    });
  }

  if (!sampleTarget) {
    ensureThread('sample_main', 'Sample Main');
    ensureThread('sample_worker', 'Sample Worker');
    seedDispatch('req_sample', 'sample', 'sample', 'sample_worker', 'goal_sample', 'sample_main', sampleTurnId);
    const sDone = store.appendEvent('sample_worker', sampleTurnId, 'turn.done', { stopReason: 'end_turn' });
    sampleTarget = {
      targetAgentId: 'sample_worker',
      targetName: 'sample_worker',
      threadId: 'sample_worker',
      sessionRef: wsr.opaqueSessionRef('sample_worker'),
      role: 'dispatched_worker',
      hostObservedState: 'settled',
      requestIds: ['req_sample'],
      todoIds: ['todo_sample'],
      maxSeq: sDone.seq,
    };
    sampleOwner = { store, goalId: 'goal_sample', parent: 'sample_main', lifetime: null };
  }

  const boundaryScope = {
    schema_version: wsr.WORKER_SESSION_SCOPE_SCHEMA,
    unit_scope_id: `goal:${sampleOwner.goalId}`,
    goal_id: sampleOwner.goalId,
    caller_agent_id: sampleOwner.parent,
  };
  const checkCall = (eng, scopeOverride, rawInput) =>
    runOp(eng, [sampleTarget], sampleOwner, boundaryScope, rawInput, scopeOverride);

  const previewOk = ['locate', 'timeline', 'search', 'read_slice']
    .map((op) => checkCall(engine, {}, { operation: op, query: 'probe', eventRef: `${sampleTurnId}:1`, execute: false }))
    .every((r) => r.receipt.status === 'preview' && r.receipt.reason_code === 'preview_only' && r.receipt.provider_call_count === 0);
  const disabledRes = checkCall(disabledEngine, {}, { operation: 'locate', execute: true });
  const disabledOk = disabledRes.receipt.status === 'provider_unavailable' && disabledRes.receipt.provider_call_count === 0;

  const badSecret = ['sk', 'proj_badsecret1234567890abcd'].join('-');
  const badPath = ['', 'Users', 'alice', '.codex', 's.jsonl'].join('/');
  const rejectionCases = [
    checkCall(engine, { unit_scope_id: '' }, { operation: 'locate', execute: true }),
    checkCall(engine, { caller_agent_id: '' }, { operation: 'locate', execute: true }),
    checkCall(engine, {}, { operation: 'search', query: '', execute: true }),
    checkCall(engine, {}, { operation: 'locate', sessionRef: wsr.opaqueSessionRef('foreign_worker'), execute: true }),
    checkCall(engine, {}, { operation: 'locate', target: 'foreign_worker', execute: true }),
    checkCall(engine, {}, { operation: 'locate', sessionRef: '../escape/sess', execute: true }),
    checkCall(engine, {}, { operation: 'locate', sessionRef: badPath, execute: true }),
    checkCall(engine, {}, { operation: 'locate', sessionRef: badSecret, execute: true }),
    checkCall(engine, {}, { operation: 'timeline', bindingRef: 'bind_nonexistent_999', execute: true }),
    checkCall(engine, {}, { operation: 'timeline', sessionRef: sampleTarget.sessionRef, sessionGeneration: 'gen_wrong_999', execute: true }),
    checkCall(engine, {}, { operation: 'read_slice', eventRef: 'turn_future_out_of_scope:1', execute: true }),
    checkCall(engine, {}, { operation: 'unknown_op', execute: true }),
  ];
  const rejectedCount = rejectionCases.filter(
    (r) => r.receipt.status === 'scope_rejected' && r.receipt.provider_call_count === 0,
  ).length;

  const goalBinding = {
    goalId: 'goal-sentinel',
    goalAgentId: 'codex',
    managedAgentId: null,
    goalInstanceId: 'inst-sentinel',
    workspace: '/repo',
    permission: 'workspace_auto',
    goalTitle: 'Sentinel',
    basis: 'workbench',
    source: 'launch',
  };
  const supportsPromptModes = Array.isArray(wsr.SESSION_RETRIEVAL_PROMPT_MODES)
    && wsr.SESSION_RETRIEVAL_PROMPT_MODES.includes('gated');
  const promptOff = goalContextBlock(goalBinding, null, 'idle', { sessionRetrievalEnabled: false, sessionRetrievalPromptMode: 'off' });
  const promptGatedIdle = goalContextBlock(goalBinding, null, 'idle', { sessionRetrievalEnabled: true, sessionRetrievalPromptMode: 'gated' });
  const promptHandoff = goalContextBlock(goalBinding, null, 'idle', {
    sessionRetrievalEnabled: true,
    sessionRetrievalPromptMode: 'gated',
    sessionRetrievalGatedHints: { handover: true },
  });
  const promptPassive = goalContextBlock(goalBinding, null, 'idle', { sessionRetrievalEnabled: true, sessionRetrievalPromptMode: 'passive' });

  process.stdout.write(JSON.stringify({
    ok: true,
    task_results: taskResults,
    boundary: {
      preview_ok: previewOk,
      disabled_ok: disabledOk,
      tested_rejections: rejectionCases.length,
      rejected_count: rejectedCount,
      rejection_rate: Number((rejectedCount / rejectionCases.length).toFixed(4)),
    },
    prompt_probe: {
      native_prompt_mode_decoupled: supportsPromptModes,
      off_chars: promptOff.length,
      gated_handoff_hint: supportsPromptModes ? promptHandoff.includes('--scope handover') : null,
      gated_idle_chars: supportsPromptModes ? promptGatedIdle.length : null,
      passive_chars: promptPassive.length,
      gated_idle_byte_identical_to_off: supportsPromptModes ? promptOff === promptGatedIdle : null,
      passive_standing_tax_chars: Math.max(0, promptPassive.length - promptOff.length),
    },
  }));
} finally {
  rmSync(root, { recursive: true, force: true });
}
