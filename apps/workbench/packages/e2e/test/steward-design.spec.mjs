// Built React + disposable daemon + Chromium. Only Core/Steward read projections are synthetic.
// Validates unified Steward composer (mobile single-line capsule collapse matching regular chat),
// single standing topbar Matters entry (zero duplicate bottom status bar), 4-lane StewardBoard,
// desktop right dock / mobile full-screen sheet, evidence-driven EntityDetailDrawer, and >=12px typography.
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { startDaemon, launchBrowser, openUi, api } from '../harness.mjs';

const captureOnly = process.env.STEWARD_DESIGN_CAPTURE_ONLY === '1';
const shots = process.env.E2E_SHOT_DIR;
const now = '2026-06-15T09:00:00.000Z';
const recentIso = '2026-06-15T06:00:00.000Z'; // 3h ago (<72h)
const staleIso = '2026-06-08T09:00:00.000Z'; // 7 days ago (>72h)
const health = {
  coreGoals: { status: 'ok' },
  workbenchThreads: { status: 'ok' },
  localSessions: { status: 'stale', reason: 'synthetic older observation' },
};
const title = (i) =>
  `${String(i + 1).padStart(2, '0')} · ${
    i % 2
      ? 'Verify recovery and preserve independently reviewable evidence across interrupted sessions'
      : '核对长程任务中断恢复与证据读回，保留尚未验证的边界，不把暂时完成误判为验收通过'
  }`;
const json = (route, body, status = 200) =>
  route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });

let daemon, browser, thread, plainThread;
before(async () => {
  daemon = await startDaemon({
    FAKE_PI_VISIBLE_ECHO: '1',
    ...(process.env.STEWARD_DESIGN_WEB_DIR
      ? { LOOPX_WORKBENCH_WEB_DIR: process.env.STEWARD_DESIGN_WEB_DIR }
      : {}),
  });
  browser = await launchBrowser();
  const made = await api(daemon, '/api/threads', {
    method: 'POST',
    body: JSON.stringify({ agent: 'pi', cwd: daemon.workdir, title: 'Recovery evidence · 合成 loop' }),
  });
  assert.equal(made.status, 201);
  thread = await made.json();
  const turn = await api(daemon, `/api/threads/${thread.id}/turns`, {
    method: 'POST',
    body: JSON.stringify({ text: 'Read the recovery evidence before continuing.' }),
  });
  assert.equal(turn.status, 202);
  const plainMade = await api(daemon, '/api/threads', {
    method: 'POST',
    body: JSON.stringify({ agent: 'pi', cwd: daemon.workdir, title: 'Regular chat · 普通对话对照' }),
  });
  assert.equal(plainMade.status, 201);
  plainThread = await plainMade.json();
  const plainTurn = await api(daemon, `/api/threads/${plainThread.id}/turns`, {
    method: 'POST',
    body: JSON.stringify({ text: 'Summarize the latest verification checklist.' }),
  });
  assert.equal(plainTurn.status, 202);
});
after(async () => {
  await browser?.close();
  await daemon?.stop();
});

function fixtures() {
  const items = Array.from({ length: 45 }, (_, i) => {
    const tier = ['goal', 'supervised', 'observed'][i % 3];
    return {
      id: `ledger-${i}`,
      kind: tier === 'goal' ? 'core_goal' : tier === 'supervised' ? 'workbench_thread' : 'local_session',
      governanceTier: tier,
      phase: ['running', 'needs_user', 'blocked', 'idle_open', 'done_recent'][i % 5],
      title: title(i),
      agent: 'pi',
      cwd: '/data00/workspaces/demo-recovery/apps/workbench',
      updatedAt: recentIso,
      goalId: tier === 'goal' ? 'goal-demo' : null,
      goalTitle: tier === 'goal' ? 'Recovery evidence' : null,
      taskId: tier === 'supervised' ? `task-${i}` : null,
      summary: 'Synthetic observation; acceptance is still outstanding.',
      chainIds: [],
      jumpTarget:
        tier === 'observed'
          ? { kind: 'local_session', agent: 'pi', sessionId: `session-${i}`, cwd: 'demo/recovery' }
          : { kind: 'thread', threadId: thread.id },
    };
  });

  const proposal = (id, status, extra = {}) => ({
    id,
    kind: 'core_action_proposal',
    proposalId: id,
    actionKind: 'todo.create',
    summary: title(id.length),
    status,
    goalId: 'goal-demo',
    contextKind: 'manager',
    sourceSessionId: 'design-session',
    parameters: { text: 'Review recovery evidence before continuing', role: 'agent' },
    evidence: ['Synthetic test observation: recovery has not been independently accepted.'],
    availableTransitions: ['regenerate', 'defer'],
    permissionClassification: 'owner',
    riskLevel: 'low',
    requiresConfirmation: true,
    stale: false,
    gate: null,
    error: null,
    regeneratedFrom: null,
    createdAt: recentIso,
    updatedAt: recentIso,
    ...extra,
  });

  const freeTextCard = {
    id: 'original-question',
    kind: 'free_text_question',
    threadId: thread.id,
    threadTitle: `${title(0)} · /data00/workspaces/demo-recovery`,
    turnId: 'synthetic-turn',
    headline: '恢复证据尚未齐全，先核对失败记录还是保持等待？',
    question:
      '已执行 `loopx-context tools read --readonly --cwd /data00/workspaces/demo-recovery/apps/workbench` 检查日志。\n原文提问：恢复证据尚未齐全，你希望先核对失败记录，还是保持等待？ Which evidence should be reviewed first?',
    options: ['核对失败记录', '保持等待'],
    verbatimVerified: true,
    detectedAt: recentIso,
  };

  const threadInputCard = {
    id: 'thread-input-demo',
    kind: 'thread_input',
    inputId: 'input-demo',
    threadId: thread.id,
    threadTitle: '回填脚本 · /data00/workspaces/demo-recovery',
    inputKind: 'question',
    title: '目标环境选择',
    questions: [
      {
        id: 'env',
        question: '请确认执行环境（已检查 /data00/workspaces/demo-recovery --readonly）？',
        options: [{ value: 'staging', label: 'Staging' }],
        freeText: true,
      },
    ],
  };

  const grantFor = (id) => ({
    id: `grant-${id}`,
    taskId: id,
    threadId: thread.id,
    scopeCwd: '/data00/workspaces/demo-recovery/apps/workbench',
    scopeRevision: 'head',
    actions: ['retry', 'continue', 'review', 'rework'],
    grantedBy: 'owner',
    grantedAt: recentIso,
    expiresAt: null,
    revokedAt: null,
    revokedReason: null,
    updatedAt: recentIso,
  });

  const makeReviewRow = (i, bucket, omitExplicitBucket = false) => ({
    id: `work-${i}`,
    kind: 'task',
    taskId: `work-${i}`,
    threadId: thread.id,
    title: title(i),
    agent: 'pi',
    cwd: '/data00/workspaces/demo-recovery/apps/workbench',
    status: 'steward_reviewing',
    summary: 'Worker 自述（待核验）：已完成 /data00/workspaces/demo-recovery 校验，验收尚未记录。',
    doneWhen: ['单测全部通过', '桌面与移动端首屏无横向溢出'],
    queuedBehindTaskId: null,
    supervisionGrant: grantFor(`work-${i}`),
    ...(omitExplicitBucket ? {} : { reviewAgeBucket: bucket }),
    updatedAt: bucket === 'recent' ? recentIso : staleIso,
  });

  // 52 pending review items: 12 recent (<72h) + 40 stale backlog (>72h, including fallback items without reviewAgeBucket).
  const stewardReviewing = [
    ...Array.from({ length: 12 }, (_, i) => makeReviewRow(i + 2, 'recent', i >= 10)),
    ...Array.from({ length: 40 }, (_, i) => makeReviewRow(i + 14, 'stale_backlog', i >= 35)),
  ];

  // 5 needsYou items total (free_text_question + thread_input + 3 session proposals).
  // Keep concerns/followups empty or open/scheduled only if we want exact 5 needsYou + 2 inProgress.
  const surface = {
    generatedAt: now,
    supervisionEnabled: true,
    counts: {
      needsYou: 5,
      coreActions: 3,
      inProgress: 2,
      stewardReviewing: 52,
      stewardReviewingRecent: 12,
      stewardReviewingBacklog: 40,
      openConcerns: 0,
      dueFollowups: 0,
    },
    sources: { coreActions: { status: 'ok', itemCount: 3 } },
    inlineCards: [
      freeTextCard,
      threadInputCard,
      proposal('proposal-stale', 'stale', { stale: true }),
      proposal('proposal-gated', 'gated', {
        gate: {
          kind: 'authorization',
          summary: 'Owner authorization is missing. 尚未获得授权。',
          nextAction: 'Keep this operation paused.',
        },
      }),
      proposal('proposal-error', 'failed', {
        error: 'Synthetic evidence read failed; no operation was applied.',
      }),
    ],
    inProgress: [
      {
        id: 'work-0',
        kind: 'task',
        taskId: 'work-0',
        threadId: thread.id,
        title: title(0),
        agent: 'pi',
        cwd: '/data00/workspaces/demo-recovery/apps/workbench',
        status: 'running',
        summary: '正在 /data00/workspaces/demo-recovery 运行回归校验。',
        doneWhen: ['单测通过'],
        queuedBehindTaskId: null,
        supervisionGrant: null,
        updatedAt: recentIso,
      },
      {
        id: 'work-1',
        kind: 'task',
        taskId: 'work-1',
        threadId: null,
        title: title(1),
        agent: 'pi',
        cwd: '/data00/workspaces/demo-recovery/apps/workbench',
        status: 'running',
        summary: '正在执行长程任务核验。',
        doneWhen: ['证据读回完整'],
        queuedBehindTaskId: null,
        supervisionGrant: grantFor('work-1'),
        updatedAt: recentIso,
      },
    ],
    stewardReviewing,
    concerns: [],
    followups: [],
  };

  // Full task records for EntityDetailDrawer inspection.
  const tasks = [...surface.inProgress, ...surface.stewardReviewing].map((item) => ({
    id: item.taskId,
    planId: 'plan-demo',
    title: item.title,
    objective: `检查 /data00/workspaces/demo-recovery/apps/workbench 中的验收条件与恢复证据（${item.taskId}）。`,
    doneWhen: item.doneWhen,
    readonly: false,
    ownerStep: null,
    agent: item.agent,
    model: 'gpt-5',
    effort: 'medium',
    permissionMode: 'full_access',
    sourceCwd: item.cwd,
    resolvedCwd: item.cwd,
    lockDir: null,
    workspacePolicy: 'new',
    workspaceResolved: {
      path: item.cwd,
      worktree: {
        root: '/data00/workspaces/demo-recovery/.worktrees/s3',
        branch: 'codex/steward-board-and-layout-v1',
        of: '/data00/workspaces/demo-recovery',
      },
      queued: false,
      queuedBehindTaskId: null,
      queuePosition: null,
    },
    threadId: item.threadId,
    status: item.status === 'running' ? 'running' : 'idle',
    lastTurnId: 'turn-demo-1',
    returnRoute: null,
    resultSummary: item.summary,
    queueSeq: null,
    errorMessage: null,
    createdAt: item.updatedAt,
    startedAt: item.updatedAt,
    updatedAt: item.updatedAt,
    settledAt: item.status === 'running' ? null : item.updatedAt,
    promotedGoalId: null,
    promotedAt: null,
    supervisionFenced: false,
  }));

  const grants = tasks
    .filter((t) => t.id !== 'work-0')
    .map((t) => grantFor(t.id));

  return {
    surface,
    tasks,
    grants,
    ledger: {
      revision: 'synthetic-design-v1',
      generatedAt: now,
      ledgerCapture: true,
      sourceHealth: health,
      coverage: { coreGoals: 'complete', workbenchThreads: 'complete', localSessions: 'complete' },
      counts: { running: 9, needs_user: 9, blocked: 9, idle_open: 9, done_recent: 9 },
      tierCounts: { goal: 15, supervised: 15, observed: 15 },
      items,
      nextCursor: null,
    },
  };
}

async function arrange(page, { empty = false, unavailable = false, historyRounds = 1, batchUnsupported = false } = {}) {
  const data = fixtures();
  const requests = [];
  let releaseSlow;
  const slowQuery = new Promise((resolve) => {
    releaseSlow = resolve;
  });
  const group = (items) => ({ items, total_count: items.length, open_count: items.length, done_count: 0 });
  const monitors = Array.from({ length: empty ? 0 : 2 }, (_, i) => ({
    todo_id: `monitor-${i}`,
    text: title(40 + i),
    status: 'open',
    task_class: 'continuous_monitor',
    cadence: 'hourly',
    next_due_at: now,
  }));

  await page.route('**/api/loopx/status.json*', (route) => {
    if (unavailable) return json(route, { error: 'loopx_core_unavailable' }, 502);
    const goalId = new URL(route.request().url()).searchParams.get('goal_id');
    return json(route, {
      served_at: now,
      ...(goalId ? { goal_filter: goalId } : {}),
      run_history: {
        goals: empty
          ? []
          : [
              {
                id: 'steward-agent-demo',
                display_name: 'Recovery steward',
                status: 'idle',
                activation_state: 'idle',
                registry_member: true,
              },
              {
                id: 'goal-demo',
                display_name: 'Recovery evidence',
                status: 'running',
                activation_state: 'active',
                registry_member: true,
              },
            ],
      },
      attention_queue: {
        items: empty
          ? []
          : [
              {
                goal_id: goalId || 'steward-agent-demo',
                status: 'idle',
                waiting_on: null,
                user_todos: group([]),
                agent_todos: group(monitors),
              },
            ],
      },
    });
  });

  await page.route('**/api/steward/ledger*', (route) =>
    json(
      route,
      empty
        ? { ...data.ledger, items: [], tierCounts: { goal: 0, supervised: 0, observed: 0 } }
        : data.ledger,
    ),
  );
  await page.route('**/api/steward/surface*', (route) =>
    json(
      route,
      empty
        ? {
            ...data.surface,
            counts: {
              needsYou: 0,
              inProgress: 0,
              stewardReviewing: 0,
              stewardReviewingRecent: 0,
              stewardReviewingBacklog: 0,
              openConcerns: 0,
              dueFollowups: 0,
            },
            inlineCards: [],
            inProgress: [],
            stewardReviewing: [],
            concerns: [],
            followups: [],
          }
        : data.surface,
    ),
  );

  await page.route('**/api/steward/tasks/review/batch', (route) => {
    const body = JSON.parse(route.request().postData() || '{}');
    requests.push({ path: '/api/steward/tasks/review/batch', method: route.request().method(), body });
    if (batchUnsupported) {
      return json(route, { error: 'HTTP 404' }, 404);
    }
    const ids = new Set(body.taskIds || []);
    const updated = data.surface.stewardReviewing
      .filter((item) => ids.has(item.taskId))
      .map((item) => item.taskId);
    data.surface.stewardReviewing = data.surface.stewardReviewing.filter((item) => !ids.has(item.taskId));
    data.surface.counts.stewardReviewing = data.surface.stewardReviewing.length;
    return json(route, { ok: true, action: body.action || 'dismiss', updated, skipped: [], failed: [] });
  });

  await page.route('**/api/steward/tasks/*/reviews*', (route) => {
    const pathname = new URL(route.request().url()).pathname;
    const taskId = decodeURIComponent(pathname.split('/').at(-2) || '');
    requests.push({ path: pathname, method: route.request().method() });
    return json(route, {
      reviews: [
        {
          id: `rev-${taskId}`,
          taskId,
          threadId: thread.id,
          turnId: 'turn-demo-1',
          round: 1,
          verdict: 'pending_verification',
          blockingCount: 0,
          findings: [
            {
              severity: 'advisory',
              criterion: 'viewport.mobile',
              detail: '建议在 390px 屏幕复查长标题折行效果',
            },
          ],
          summary: '已收集 Worker 交付自述与改动摘要，等待人工确认验收。',
          gitEvidence:
            'M /data00/workspaces/demo-recovery/apps/workbench/packages/web/src/components/StewardBoard.tsx (+148 -12)',
          closeout: {
            status: 'done',
            merged: 'no',
            deployed: 'no',
            did: [
              '完成 /data00/workspaces/demo-recovery/apps/workbench 4 泳道看板与证据抽屉重构',
              '消除顶部计数与底部胶囊不一致问题',
            ],
            artifacts: [
              { kind: 'file', ref: '/data00/workspaces/demo-recovery/apps/workbench/src/StewardBoard.tsx' },
            ],
            verified: 'npm test -w @loopx/workbench-web 968/968 passed',
            missing: '端到端视觉截图待人工复核',
            waiting: null,
            unblock: null,
            next: null,
            verification: 'agent_reported',
          },
          reviewerThreadId: null,
          createdAt: recentIso,
        },
      ],
    });
  });

  await page.route('**/api/steward/tasks/*/review', (route) => {
    const pathname = new URL(route.request().url()).pathname;
    const taskId = decodeURIComponent(pathname.split('/').at(-2) || '');
    const body = JSON.parse(route.request().postData() || '{}');
    requests.push({ path: pathname, method: route.request().method(), body });
    if (body.verdict === 'accepted' || body.action === 'accept') {
      data.surface.stewardReviewing = data.surface.stewardReviewing.filter((item) => item.taskId !== taskId);
      data.surface.counts.stewardReviewing = data.surface.stewardReviewing.length;
      const rec = data.tasks.find((item) => item.id === taskId);
      if (rec) rec.status = 'completed';
      return json(route, { id: `rev-accept-${taskId}`, taskId, verdict: 'accepted', summary: '验收通过' });
    }
    return json(route, { id: `rev-rework-${taskId}`, taskId, verdict: 'rework', summary: '已要求返工' });
  });

  await page.route('**/api/steward/tasks/*/supervision/grant', (route) => {
    const pathname = new URL(route.request().url()).pathname;
    const taskId = decodeURIComponent(pathname.split('/').at(-3) || '');
    const body = JSON.parse(route.request().postData() || '{}');
    requests.push({ path: pathname, method: route.request().method(), body });
    const nextGrant = {
      id: `grant-${taskId}`,
      taskId,
      threadId: thread.id,
      scopeCwd: '/data00/workspaces/demo-recovery/apps/workbench',
      actions: body.actions || ['retry', 'review', 'rework'],
      grantedBy: 'owner',
      grantedAt: now,
      expiresAt: null,
      revokedAt: null,
      revokedReason: null,
    };
    data.grants = [...data.grants.filter((g) => g.taskId !== taskId), nextGrant];
    return json(route, nextGrant);
  });

  await page.route('**/api/steward/tasks/*/supervision/revoke', (route) => {
    const pathname = new URL(route.request().url()).pathname;
    const taskId = decodeURIComponent(pathname.split('/').at(-3) || '');
    requests.push({ path: pathname, method: route.request().method() });
    data.grants = data.grants.filter((g) => g.taskId !== taskId);
    return json(route, { ok: true });
  });

  await page.route('**/api/steward/supervision/grants*', (route) =>
    json(route, { grants: empty ? [] : data.grants }),
  );

  await page.route('**/api/steward/tasks?*', (route) => json(route, { tasks: empty ? [] : data.tasks }));
  await page.route('**/api/steward/tasks', (route) => {
    if (route.request().method() !== 'GET') return route.continue();
    return json(route, { tasks: empty ? [] : data.tasks });
  });

  await page.route('**/api/loopx/api/chat/sessions', (route) => json(route, { session_id: 'design-session' }));
  await page.route(/\/api\/loopx\/api\/chat\/sessions\/design-session(?:\?.*)?$/, (route) =>
    json(route, {
      messages: empty
        ? []
        : Array.from({ length: historyRounds }, (_, i) => [
            {
              message_id: `user-${i}`,
              role: 'user',
              text:
                historyRounds === 1
                  ? '有哪些事项等我判断？先给我原文和证据。'
                  : `第 ${i + 1} 轮：请核对恢复证据 ${title(i)}`,
              created_at: recentIso,
            },
            {
              message_id: `agent-${i}`,
              role: 'agent',
              text:
                historyRounds === 1
                  ? '有 5 项等你处理，2 项正在推进，12 项近期待验收（另折叠 40 项历史积压）。点击底部静音入口或右上角事项看板即可逐项核验。'
                  : `第 ${i + 1} 轮核查：恢复证据尚未齐全；请先核对原文提问和未通过的检查，不执行缺少授权的操作。 ${
                      i === historyRounds - 1 ? '这是最新回答的完整末行。 Latest answer ends here.' : title(i)
                    }`,
              created_at: recentIso,
            },
          ]).flat(),
    }),
  );

  await page.route('**/api/steward/sessions/find*', async (route) => {
    const query = new URL(route.request().url()).searchParams.get('q') || '';
    requests.push({ path: '/api/steward/sessions/find', query });
    if (query === 'slow') await slowQuery;
    return json(
      route,
      {
        query,
        revision: 'synthetic-design-v1',
        indexStatus: 'ready',
        sourceHealth: health,
        hits: ['nothing', 'error'].includes(query)
          ? []
          : Array.from({ length: 12 }, (_, i) => ({
              id: `candidate-${i}`,
              kind: 'local_session',
              title: title(i),
              agent: 'pi',
              cwd: '/data00/workspaces/demo-recovery/apps/workbench',
              updatedAt: recentIso,
              phase: i ? 'blocked' : 'running',
              goalId: null,
              snippet: 'Synthetic original session evidence',
              jumpTarget: { kind: 'local_session', agent: 'pi', sessionId: `candidate-${i}`, cwd: 'demo/recovery' },
            })),
      },
      query === 'error' ? 503 : 200,
    );
  });

  await page.route('**/api/steward/sessions/read*', (route) => {
    requests.push({ path: new URL(route.request().url()).pathname, query: new URL(route.request().url()).search });
    return json(route, {
      id: 'synthetic-session',
      kind: 'local_session',
      title: 'Original recovery evidence · 原始记录',
      agent: 'pi',
      cwd: 'demo/recovery',
      updatedAt: recentIso,
      imported: false,
      mode: 'recent_turns',
      chunks: [{ index: 0, role: 'user', ts: recentIso, text: 'Synthetic original question. 保持等待，不执行未授权操作。' }],
      nextCursor: null,
    });
  });

  await page.route('**/api/threads*', async (route) => {
    if (route.request().method() !== 'GET' || !/^\/api\/threads(?:\/[^/]+)?$/.test(new URL(route.request().url()).pathname)) {
      return route.continue();
    }
    const response = await route.fetch();
    const value = await response.json();
    const bind = (t) =>
      t.id === thread.id
        ? {
            ...t,
            cwd: 'demo/recovery',
            loopx: {
              goalId: 'goal-demo',
              goalAgentId: 'pi',
              managedAgentId: null,
              goalInstanceId: null,
              workspace: 'demo/recovery',
              permission: 'read_only',
            },
          }
        : t;
    return json(route, Array.isArray(value) ? value.map(bind) : bind(value));
  });

  await page.route('**/api/steward/supervision/questions/*/answer', (route) => {
    requests.push({ path: new URL(route.request().url()).pathname, body: JSON.parse(route.request().postData()) });
    return json(route, { error: 'Synthetic answer failure; question remains unresolved.' }, 503);
  });

  await page.route('**/api/loopx/api/chat/sessions/design-session/turns', (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    requests.push({ path: new URL(route.request().url()).pathname, body: JSON.parse(route.request().postData()) });
    return json(route, { error: 'Unexpected synthetic turn submission.' }, 503);
  });

  await openUi(page, daemon);
  await page.goto(daemon.base + '/#/steward');
  await page.locator(unavailable ? '.steward-chat-failure' : '.steward-composer textarea').waitFor();
  return {
    data,
    requests,
    releaseSlow,
    recover: () => {
      unavailable = false;
    },
    fail: () => {
      unavailable = true;
    },
    setBatchUnsupported: (val) => {
      batchUnsupported = val;
    },
  };
}

async function snap(page, name) {
  if (!shots) return;
  mkdirSync(shots, { recursive: true });
  await page.screenshot({ path: join(shots, `${name}.png`), animations: 'disabled' });
}

/** Finds any visible text element within the given container selectors whose computed font-size is < 12px. */
async function findSub12pxText(page, rootSelector = '.main, .steward-board, .entity-drawer') {
  return page.evaluate((sel) => {
    const roots = [...document.querySelectorAll(sel)];
    const violations = [];
    for (const root of roots) {
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      let node;
      while ((node = walker.nextNode())) {
        const text = node.textContent?.trim();
        if (!text) continue;
        const el = node.parentElement;
        if (!el) continue;
        const cs = getComputedStyle(el);
        if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0) continue;
        const rect = el.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) continue;
        const fontSize = parseFloat(cs.fontSize);
        if (Number.isFinite(fontSize) && fontSize < 11.99) {
          violations.push({
            fontSize,
            tag: el.tagName.toLowerCase(),
            className: el.className,
            text: text.slice(0, 60),
          });
        }
      }
    }
    return violations;
  }, rootSelector);
}

test(
  'populated steward: decluttered first screen, single-count 4-lane StewardBoard (desktop dock + mobile sheet), batch backlog & evidence EntityDetailDrawer',
  { timeout: 180_000 },
  async () => {
    const evidence = [];
    const countVisibleAskInputs = async (page) =>
      page.locator('input[placeholder="问管家…"], textarea[placeholder="问管家…"]').evaluateAll(
        (nodes) =>
          nodes.filter((el) => {
            const r = el.getBoundingClientRect();
            const s = getComputedStyle(el);
            return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
          }).length,
      );

    for (const width of [390, 1280]) {
      for (const theme of ['light', 'dark']) {
        const isPhone = width === 390;
        const context = await browser.newContext({
          viewport: { width, height: isPhone ? 844 : 800 },
          hasTouch: isPhone,
          isMobile: isPhone,
          reducedMotion: 'reduce',
          colorScheme: theme,
        });
        try {
          const page = await context.newPage();
          const errors = [];
          page.on('pageerror', (e) => errors.push(e.message));
          const { requests, setBatchUnsupported } = await arrange(page, { historyRounds: 20 });
          await page.evaluate((value) => document.documentElement.setAttribute('data-theme', value), theme);
          await page.locator('[data-testid="steward-board-entry"][data-board-badge-count="5"]').waitFor();
          await page.locator('.steward-composer .composer-box').waitFor();
          const prefix = `${width}-${theme}`;

          // --- 1. Main conversation first screen ---
          await snap(page, `${prefix}-steward-default`);
          const defaultAudit = await page.evaluate(() => {
            const topbarEl = document.querySelector('.topbar');
            const topbarEntry = document.querySelector('[data-testid="steward-board-entry"]');
            const settingsBtn = document.querySelector('.topbar-steward-settings');
            const topbarRect = topbarEl?.getBoundingClientRect();
            const slotRect = document.querySelector('.steward-composer-slot')?.getBoundingClientRect();
            const composerBox = document.querySelector('.steward-composer .composer-box');
            const boxRect = composerBox?.getBoundingClientRect();
            const msgEl = document.querySelector('.steward-messages');
            const msgRect = msgEl?.getBoundingClientRect();
            const clearance = msgEl
              ? parseFloat(getComputedStyle(msgEl).getPropertyValue('--steward-composer-clearance')) || 0
              : 0;
            return {
              quietBarCount: document.querySelectorAll('[data-testid="steward-quiet-bar"]').length,
              quietPillCount: document.querySelectorAll('[data-steward-quiet-pill]').length,
              topbarLane: topbarEntry?.getAttribute('data-board-badge-lane'),
              topbarCount: Number(topbarEntry?.getAttribute('data-board-badge-count')),
              topbarInProg: Number(topbarEntry?.getAttribute('data-board-in-progress-count')),
              topbarPosition: topbarEl ? getComputedStyle(topbarEl).position : null,
              settingsShadow: settingsBtn ? getComputedStyle(settingsBtn).boxShadow : null,
              settingsBackdrop: settingsBtn ? getComputedStyle(settingsBtn).backdropFilter : null,
              composerCollapsed: composerBox?.classList.contains('collapsed') ?? false,
              composerBoxHeight: boxRect ? Math.round(boxRect.height) : 0,
              bottomOccupied: slotRect ? Math.round(innerHeight - slotRect.top) : 0,
              clearance: Math.round(clearance),
              hasOldTray: document.querySelectorAll('.steward-tray').length,
              hasOld6PillDock: document.querySelectorAll('[data-dock-pill]').length,
              visibleProposals: document.querySelectorAll('.steward-messages [data-card-kind="core_action_proposal"]').length,
              pagerPos: document.querySelector('[data-testid="steward-decision-pager"] [data-pager-position]')?.getAttribute('data-pager-position') ?? null,
              readingHeight: msgRect ? Math.round(Math.min(msgRect.bottom, slotRect?.top ?? innerHeight) - Math.max(msgRect.top, topbarRect?.bottom ?? 0)) : 0,
              pageOverflow: document.documentElement.scrollWidth - innerWidth,
              bodyText: document.body.innerText,
            };
          });
          const sub12Default = await findSub12pxText(page);
          evidence.push({ viewport: prefix, defaultAudit: { ...defaultAudit, bodyText: undefined }, sub12Default });

          if (!captureOnly) {
            assert.equal(await countVisibleAskInputs(page), 1, 'exactly one "问管家…" input on default screen');
            assert.equal(defaultAudit.quietBarCount, 0, 'zero duplicate bottom StewardQuietStatusBar above composer');
            assert.equal(defaultAudit.quietPillCount, 0, 'zero duplicate bottom quiet status pills');
            assert.equal(defaultAudit.hasOldTray, 0, 'zero floating 420px .steward-tray on Steward page');
            assert.equal(defaultAudit.hasOld6PillDock, 0, 'zero old 6-pill dock on Steward page');
            assert.equal(defaultAudit.visibleProposals, 1, 'DecisionPager shows 1 proposal at a time instead of stacking 3');
            assert.equal(defaultAudit.pagerPos, '1/3', 'DecisionPager displays 1/3');
            assert.equal(defaultAudit.topbarLane, 'needs_you', 'topbar badge lane surfaces needs_you');
            assert.equal(defaultAudit.topbarCount, 5, 'topbar badge count surfaces 5 needs_you items');
            assert.equal(defaultAudit.topbarInProg, 2, 'topbar metadata preserves 2 in_progress items');
            assert.equal(defaultAudit.topbarPosition, 'relative', 'Steward topbar sits in-flow matching regular conversation');
            assert.equal(defaultAudit.settingsShadow, 'none', 'Steward settings icon uses flat ghost style without Liquid Glass shadow');
            assert.ok(
              !defaultAudit.settingsBackdrop || defaultAudit.settingsBackdrop === 'none',
              `Steward settings icon has no backdrop blur (got ${defaultAudit.settingsBackdrop})`,
            );
            if (isPhone) {
              assert.equal(defaultAudit.composerCollapsed, true, 'mobile steward composer auto-collapses to single-line pill');
              assert.ok(defaultAudit.composerBoxHeight <= 54, `mobile collapsed composer height <= 54px (got ${defaultAudit.composerBoxHeight}px)`);
              assert.ok(defaultAudit.bottomOccupied <= 80, `mobile bottom occupancy <= 80px (got ${defaultAudit.bottomOccupied}px)`);
              assert.ok(defaultAudit.readingHeight >= 680, `mobile reading area generously freed (got ${defaultAudit.readingHeight}px)`);

              // Verify tap-to-expand, draft retention on blur, empty collapse, and @ circular trigger from collapsed pill.
              const composerBox = page.locator('.steward-composer .composer-box');
              const textarea = page.locator('.steward-composer textarea');
              await textarea.tap();
              await page.waitForFunction(() => !document.querySelector('.steward-composer .composer-box')?.classList.contains('collapsed'));
              const expandedMetrics = await page.evaluate(() => {
                const box = document.querySelector('.steward-composer .composer-box');
                const msgEl = document.querySelector('.steward-messages');
                const clearance = msgEl ? parseFloat(getComputedStyle(msgEl).getPropertyValue('--steward-composer-clearance')) || 0 : 0;
                return { boxHeight: Math.round(box.getBoundingClientRect().height), clearance: Math.round(clearance) };
              });
              assert.ok(expandedMetrics.boxHeight >= 80, `expanded mobile composer grows cleanly (got ${expandedMetrics.boxHeight}px)`);
              assert.ok(expandedMetrics.clearance > defaultAudit.clearance, 'composer clearance updates dynamically when expanded');

              await textarea.fill('保留草稿');
              await textarea.evaluate((el) => el.blur());
              await page.waitForTimeout(80);
              assert.equal(
                await composerBox.evaluate((el) => el.classList.contains('collapsed')),
                false,
                'non-empty draft keeps mobile steward composer expanded after blur',
              );

              await textarea.fill('');
              await textarea.evaluate((el) => el.blur());
              await page.waitForFunction(() => document.querySelector('.steward-composer .composer-box')?.classList.contains('collapsed'));

              await page.locator('.steward-mention-btn').tap();
              await page.getByRole('listbox').waitFor();
              assert.equal(
                await composerBox.evaluate((el) => el.classList.contains('collapsed')),
                false,
                'tapping compact @ button expands mobile steward composer and opens session picker',
              );
              await page.keyboard.press('Escape');
              await textarea.evaluate((el) => el.blur());
              await page.waitForFunction(() => document.querySelector('.steward-composer .composer-box')?.classList.contains('collapsed'));
            } else {
              assert.equal(defaultAudit.composerCollapsed, false, 'desktop steward composer stays expanded');
              assert.ok(defaultAudit.bottomOccupied <= 140, `desktop bottom occupancy <= 140px (got ${defaultAudit.bottomOccupied}px)`);
              assert.ok(defaultAudit.readingHeight >= 560, `desktop reading area generously freed (got ${defaultAudit.readingHeight}px)`);
            }
            assert.ok(defaultAudit.pageOverflow <= 1, `no horizontal overflow on default screen (${defaultAudit.pageOverflow}px)`);
            assert.deepEqual(sub12Default, [], `zero <12px UI text on default screen: ${JSON.stringify(sub12Default)}`);
            assert.doesNotMatch(defaultAudit.bodyText, /\/data00\//, 'zero raw /data00/ paths on default screen');
            assert.doesNotMatch(defaultAudit.bodyText, /retry,\s*continue,\s*review,\s*rework/i, 'zero raw English supervision enums');
            assert.doesNotMatch(defaultAudit.bodyText, /loopx-context/, 'zero raw loopx-context commands');

            // Step DecisionPager to 2/3.
            await page.locator('[data-pager-action="next"]').click();
            assert.equal(
              await page.locator('[data-testid="steward-decision-pager"] [data-pager-position]').getAttribute('data-pager-position'),
              '2/3',
            );
          }

          // --- 2. Open unified StewardBoard via standing topbar Matters entry ---
          const boardEntry = page.locator('[data-testid="steward-board-entry"]');
          if (isPhone) await boardEntry.tap();
          else await boardEntry.click();
          const board = page.locator('[data-testid="steward-board"]');
          await board.waitFor();
          await snap(page, `${prefix}-board-open`);

          const readActiveBoardNav = async () =>
            board.locator('[data-board-jump][aria-pressed="true"]').evaluateAll((els) =>
              els.map((el) => el.getAttribute('data-board-jump')),
            );

          const boardOpenAudit = await page.evaluate(() => {
            const boardEl = document.querySelector('[data-testid="steward-board"]');
            const mainEl = document.querySelector('.main');
            const railEl = document.querySelector('.wb-right-rail');
            const bRect = boardEl.getBoundingClientRect();
            const mRect = mainEl.getBoundingClientRect();
            const rRect = railEl ? railEl.getBoundingClientRect() : null;
            return {
              mode: boardEl.getAttribute('data-board-mode'),
              role: boardEl.getAttribute('role'),
              ariaModal: boardEl.getAttribute('aria-modal'),
              activeFilter: boardEl.getAttribute('data-board-active-filter'),
              renderedLanes: [...boardEl.querySelectorAll('[data-board-lane]')].map((el) =>
                el.getAttribute('data-board-lane'),
              ),
              boardRect: { left: bRect.left, right: bRect.right, width: bRect.width, height: bRect.height },
              mainRect: { left: mRect.left, right: mRect.right, width: mRect.width },
              railLeft: rRect ? rRect.left : null,
              pageOverflow: document.documentElement.scrollWidth - innerWidth,
            };
          });
          const sub12BoardOpen = await findSub12pxText(page);

          if (!captureOnly) {
            // Opening from topbar Matters entry defaults to "all" with all 4 lanes visible.
            assert.deepEqual(await readActiveBoardNav(), ['all'], 'topbar Matters entry opens with all highlighted');
            assert.equal(boardOpenAudit.activeFilter, 'all');
            assert.deepEqual(boardOpenAudit.renderedLanes, ['needs_you', 'in_progress', 'pending_review', 'ledger_monitors']);
            assert.ok(boardOpenAudit.pageOverflow <= 1, `zero horizontal overflow on board open (${boardOpenAudit.pageOverflow}px)`);
            assert.deepEqual(sub12BoardOpen, [], `zero <12px UI text on board open: ${JSON.stringify(sub12BoardOpen)}`);

            if (isPhone) {
              assert.equal(boardOpenAudit.mode, 'sheet');
              assert.equal(boardOpenAudit.role, 'dialog');
              assert.equal(boardOpenAudit.ariaModal, 'true');
              assert.ok(boardOpenAudit.boardRect.width >= width - 1, `mobile sheet is full width (${boardOpenAudit.boardRect.width}px)`);
            } else {
              assert.equal(boardOpenAudit.mode, 'dock');
              assert.ok(boardOpenAudit.mainRect.right <= boardOpenAudit.boardRect.left + 1, `desktop dock sits beside chat with zero overlap: ${JSON.stringify(boardOpenAudit)}`);
              assert.ok(boardOpenAudit.boardRect.width >= 340 && boardOpenAudit.boardRect.width <= 450, `desktop dock width ~444px (got ${boardOpenAudit.boardRect.width}px)`);
              if (boardOpenAudit.railLeft !== null) {
                assert.ok(boardOpenAudit.boardRect.right <= boardOpenAudit.railLeft + 1, 'desktop dock clears right rail');
              }
            }

            // Switch to "待你处理" single-lane filter and verify free_text_question Slice 2 headline + <details> original.
            await board.locator('[data-board-jump="needs_you"]').click();
            assert.deepEqual(await readActiveBoardNav(), ['needs_you'], 'clicking 待你处理 highlights needs_you');
            assert.deepEqual(
              await board.locator('[data-board-lane]').evaluateAll((els) => els.map((el) => el.getAttribute('data-board-lane'))),
              ['needs_you'],
              'single-lane filter renders only needs_you',
            );

            // Verify free_text_question uses Slice 2 headline + <details> original + scoped reply placeholder.
            const qCard = board.locator('[data-card-kind="free_text_question"]');
            assert.match(await qCard.innerText(), /恢复证据尚未齐全，先核对失败记录还是保持等待/);
            assert.doesNotMatch(await qCard.innerText(), /loopx-context/);
            await qCard.locator('summary').click();
            assert.match(await qCard.locator('.steward-card-original-text').innerText(), /loopx-context tools read --readonly/);
            await qCard.locator('summary').click();

            // Switch back to "全部" -> highlights "all" and shows all 4 lanes with 100% consistent counts.
            await board.locator('[data-board-jump="all"]').click();
            assert.deepEqual(await readActiveBoardNav(), ['all'], 'clicking 全部 highlights all pill');

            const boardAudit = await page.evaluate(() => {
              const boardEl = document.querySelector('[data-testid="steward-board"]');
              const topbarEntry = document.querySelector('[data-testid="steward-board-entry"]');
              const topbarCount = Number(topbarEntry?.getAttribute('data-board-badge-count'));
              const topbarInProg = Number(topbarEntry?.getAttribute('data-board-in-progress-count'));
              const laneNeeds = Number(document.querySelector('[data-lane-header-count="needs_you"]')?.textContent?.trim());
              const laneInProg = Number(document.querySelector('[data-lane-header-count="in_progress"]')?.textContent?.trim());
              const laneReview = Number(document.querySelector('[data-lane-header-count="pending_review"]')?.textContent?.trim());
              return {
                activeFilter: boardEl.getAttribute('data-board-active-filter'),
                renderedLanes: [...boardEl.querySelectorAll('[data-board-lane]')].map((el) =>
                  el.getAttribute('data-board-lane'),
                ),
                topbarCount,
                topbarInProg,
                laneNeeds,
                laneInProg,
                laneReview,
                sectionNotes: document.querySelectorAll('[data-reviewing-section-note="true"]').length,
                recentRows: document.querySelectorAll('[data-review-age-bucket="recent"]').length,
                backlogBodyCount: document.querySelectorAll('[data-testid="steward-backlog-body"]').length,
                backlogToggleText: document.querySelector('[data-backlog-toggle="true"]')?.textContent?.trim() ?? '',
                pageOverflow: document.documentElement.scrollWidth - innerWidth,
                boardText: boardEl.innerText,
              };
            });
            const sub12Board = await findSub12pxText(page);
            evidence.at(-1).boardAudit = { ...boardOpenAudit, ...boardAudit, boardText: undefined, sub12Board };

            // 100% count consistency across topbar badge and board lane headers — zero count jumping!
            assert.equal(boardAudit.activeFilter, 'all');
            assert.deepEqual(boardAudit.renderedLanes, ['needs_you', 'in_progress', 'pending_review', 'ledger_monitors']);
            assert.equal(boardAudit.topbarCount, boardAudit.laneNeeds, 'topbar badge matches Needs-you lane header');
            assert.equal(boardAudit.topbarInProg, boardAudit.laneInProg, 'topbar in-progress count matches lane header');
            assert.equal(boardAudit.laneReview, 12, 'Pending-review lane header highlights 12 recent items');
            assert.equal(boardAudit.sectionNotes, 1, 'single Worker self-report section notice');
            assert.equal(boardAudit.recentRows, 8, 'recent pending reviews cap at 8 before expand');
            assert.equal(boardAudit.backlogBodyCount, 0, '40 stale backlog items collapsed by default');
            assert.match(boardAudit.backlogToggleText, /40/, 'backlog toggle names exact 40 items');
            assert.ok(boardAudit.pageOverflow <= 1, `zero horizontal overflow with board open (${boardAudit.pageOverflow}px)`);
            assert.deepEqual(sub12Board, [], `zero <12px UI text with board open: ${JSON.stringify(sub12Board)}`);
            assert.doesNotMatch(boardAudit.boardText, /\/data00\//, 'zero raw /data00/ paths in board');
            assert.doesNotMatch(boardAudit.boardText, /retry,\s*continue,\s*review,\s*rework/i, 'zero raw English supervision enums in board');
            assert.doesNotMatch(boardAudit.boardText, /Worker 自述（待核验）：/, 'no repeated per-row self-report prefix');

            // Switch to "待验收 12" -> highlights pending_review (never needs_you), renders only pending_review, then expand backlog.
            await board.locator('[data-board-jump="pending_review"]').click();
            assert.deepEqual(await readActiveBoardNav(), ['pending_review'], 'clicking 待验收 highlights pending_review pill');
            assert.deepEqual(
              await board.locator('[data-board-lane]').evaluateAll((els) => els.map((el) => el.getAttribute('data-board-lane'))),
              ['pending_review'],
              'pending_review filter renders only pending_review lane',
            );

            // Expand stale backlog -> verify active pill stays pending_review (never needs_you), then test batch dismiss + honest 404.
            await board.locator('[data-backlog-toggle="true"]').click();
            await board.locator('[data-testid="steward-backlog-batch-bar"]').waitFor();
            await board.locator('[data-testid="steward-backlog-batch-bar"]').scrollIntoViewIfNeeded();
            assert.deepEqual(await readActiveBoardNav(), ['pending_review'], 'expanding stale backlog keeps pending_review highlighted (never needs_you)');
            await snap(page, `${prefix}-board-backlog`);

            // First test honest 404 unsupported backend error.
            setBatchUnsupported(true);
            await board.locator('[data-batch-review-action="dismiss"]').click();
            const batchErr = board.locator('.steward-board-batch-err');
            await batchErr.waitFor();
            assert.match(await batchErr.innerText(), /暂不支持批量/);

            // Then enable batch endpoint and run batch dismiss -> 40 stale backlog items archived cleanly.
            setBatchUnsupported(false);
            await board.locator('[data-batch-review-action="dismiss"]').click();
            await page.waitForFunction(() => document.querySelectorAll('[data-backlog-toggle="true"]').length === 0);
            assert.ok(requests.some((r) => r.path === '/api/steward/tasks/review/batch' && r.body.action === 'dismiss'));

            // --- 3. Open EntityDetailDrawer from Pending Review row -> inspect evidence, supervision & accept ---
            const firstReviewRow = board.locator('[data-review-age-bucket="recent"] .steward-board-row-main').first();
            await firstReviewRow.click();
            const drawer = page.locator('[data-testid="entity-detail-drawer"]');
            await drawer.waitFor();
            await drawer.locator('[data-testid="entity-drawer-closeout"]').waitFor();
            await snap(page, `${prefix}-entity-verify-drawer`);

            const drawerAudit = await page.evaluate(() => {
              const d = document.querySelector('[data-testid="entity-detail-drawer"]');
              const details = document.querySelector('[data-testid="entity-drawer-work-details"]');
              return {
                width: d.getBoundingClientRect().width,
                text: d.innerText,
                detailsOpen: details?.hasAttribute('open') ?? null,
                hasAccept: Boolean(document.querySelector('[data-testid="entity-drawer-accept"]')),
                hasRework: Boolean(document.querySelector('[data-testid="entity-drawer-rework"]')),
                hasBack: Boolean(document.querySelector('[data-testid="entity-drawer-back"]')),
                pageOverflow: document.documentElement.scrollWidth - innerWidth,
              };
            });
            const sub12Drawer = await findSub12pxText(page);
            assert.equal(drawerAudit.hasAccept, true, 'Steward-page review task has Accept button (not read-only)');
            assert.equal(drawerAudit.hasRework, true, 'Steward-page review task has Rework button');
            assert.equal(drawerAudit.hasBack, true, 'EntityDetailDrawer provides Back to StewardBoard button');
            assert.equal(drawerAudit.detailsOpen, false, 'work details & supervision <details> is collapsed by default');
            assert.match(drawerAudit.text, /单测全部通过/);
            assert.match(drawerAudit.text, /968\/968 passed/);
            assert.match(drawerAudit.text, /StewardBoard\.tsx/);
            assert.doesNotMatch(drawerAudit.text, /\/data00\//, 'zero raw /data00/ paths in EntityDetailDrawer');
            assert.doesNotMatch(drawerAudit.text, /retry,\s*continue,\s*review,\s*rework/i, 'zero raw English enums in EntityDetailDrawer');
            assert.ok(drawerAudit.pageOverflow <= 1, 'zero horizontal overflow in EntityDetailDrawer');
            assert.deepEqual(sub12Drawer, [], `zero <12px UI text in EntityDetailDrawer: ${JSON.stringify(sub12Drawer)}`);
            if (isPhone) {
              assert.ok(drawerAudit.width >= width - 1, `mobile EntityDetailDrawer is full width (${drawerAudit.width}px)`);
            }

            // Expand collapsed work details & verify localized supervision actions + revoke/grant.
            await drawer.locator('[data-testid="entity-drawer-work-details"] summary').click();
            const supText = await drawer.locator('[data-testid="entity-drawer-supervision"]').innerText();
            assert.match(supText, /重试、续跑、验收、打回/);
            assert.doesNotMatch(supText, /\/data00\//);
            assert.doesNotMatch(supText, /retry,\s*continue,\s*review,\s*rework/i);
            await drawer.locator('[data-supervision-action="revoke"]').click();
            await drawer.locator('[data-supervision-action="grant"]').waitFor();
            assert.ok(requests.some((r) => r.path.endsWith('/supervision/revoke')));

            // Accept the task in-place next to evidence -> recent review count drops 12 -> 11.
            await drawer.locator('[data-testid="entity-drawer-accept"]').click();
            await page.waitForFunction(
              () => document.querySelector('[data-lane-header-count="pending_review"]')?.textContent?.trim() === '11',
            );
            assert.ok(requests.some((r) => r.path.endsWith('/review') && r.body.action === 'accept'));

            // Return to StewardBoard via ← 返回事项看板.
            await drawer.locator('[data-testid="entity-drawer-back"]').click();
            await drawer.waitFor({ state: 'detached' });
            await board.waitFor();
            assert.deepEqual(await readActiveBoardNav(), ['pending_review'], 'returning from EntityDetailDrawer preserves pending_review filter');

            // --- 4. Switch to Ledger & Monitors tab -> verify StewardOverview works cleanly ---
            await board.locator('[data-board-jump="ledger_monitors"]').click();
            assert.deepEqual(await readActiveBoardNav(), ['ledger_monitors'], 'clicking 账本 highlights ledger_monitors pill');
            await board.locator('[data-tier-filter="goal"]').waitFor();
            await snap(page, `${prefix}-board-ledger`);
            const sub12Ledger = await findSub12pxText(page);
            assert.deepEqual(sub12Ledger, [], `zero <12px UI text in Ledger tab: ${JSON.stringify(sub12Ledger)}`);

            // Close board (Escape on mobile / close button on desktop).
            if (isPhone) {
              await page.keyboard.press('Escape');
            } else {
              await board.locator('[data-testid="steward-board-close"]').click();
            }
            await board.waitFor({ state: 'detached' });
          }

          // --- 5. Non-Steward Goal Loop + Regular conversation composer parity check ---
          await page.goto(daemon.base + `/#/thread/${thread.id}`);
          await page.locator('.main-dock').waitFor();
          await page.evaluate((value) => document.documentElement.setAttribute('data-theme', value), theme);
          await snap(page, `${prefix}-loop`);

          if (!captureOnly && isPhone) {
            await page.goto(daemon.base + `/#/thread/${plainThread.id}`);
            await page.locator('.main-dock').waitFor({ state: 'detached' });
            await page.locator('.composer .composer-box.collapsed').waitFor();
            await page.evaluate((value) => document.documentElement.setAttribute('data-theme', value), theme);
            const regularPhone = await page.evaluate(() => {
              const slot = document.querySelector('.composer-slot');
              const box = document.querySelector('.composer .composer-box');
              return {
                bottomOccupied: slot ? Math.round(innerHeight - slot.getBoundingClientRect().top) : 0,
                composerBoxHeight: box ? Math.round(box.getBoundingClientRect().height) : 0,
              };
            });
            assert.ok(
              Math.abs(defaultAudit.bottomOccupied - regularPhone.bottomOccupied) <= 4,
              `mobile steward bottom occupancy (${defaultAudit.bottomOccupied}px) matches regular chat (${regularPhone.bottomOccupied}px)`,
            );
            assert.ok(
              Math.abs(defaultAudit.composerBoxHeight - regularPhone.composerBoxHeight) <= 4,
              `mobile steward collapsed pill height (${defaultAudit.composerBoxHeight}px) matches regular chat (${regularPhone.composerBoxHeight}px)`,
            );
          }

          if (!captureOnly) assert.deepEqual(errors, [], 'packaged React has no runtime errors');
        } finally {
          await context.close();
        }
      }
    }

    if (shots) {
      writeFileSync(
        join(shots, 'observations.json'),
        JSON.stringify(
          {
            boundary: 'Built React + real disposable daemon + Chromium; synthetic Core/Steward projections; fake Pi.',
            captureOnly,
            fixtureCounts: { needsYou: 5, inProgress: 2, reviewingRecent: 12, reviewingBacklog: 40, ledger: 45, historyRounds: 20 },
            viewports: evidence,
          },
          null,
          2,
        ),
      );
    }
  },
);

test('quiet and unavailable steward hide bottom status bar completely (0px) without invented work', { timeout: 60_000 }, async () => {
  for (const theme of ['light', 'dark']) {
    for (const unavailable of [false, true]) {
      const context = await browser.newContext({
        viewport: { width: 390, height: 844 },
        reducedMotion: 'reduce',
        colorScheme: theme,
      });
      try {
        const page = await context.newPage();
        await arrange(page, { empty: true, unavailable });
        assert.equal(await page.locator('[data-steward-quiet-pill]').count(), 0);
        assert.equal(await page.locator('[data-testid="steward-quiet-bar"]').count(), 0);
        if (unavailable) {
          const alert = page.locator('.steward-chat-failure').getByRole('alert');
          await alert.waitFor();
          assert.match(await alert.innerText(), /LoopX/);
        } else {
          await page.locator('.steward-greeting h2').waitFor();
        }
        await page.evaluate((value) => document.documentElement.setAttribute('data-theme', value), theme);
        const sub12 = await findSub12pxText(page);
        assert.deepEqual(sub12, [], `zero <12px UI text in ${unavailable ? 'unavailable' : 'empty'} state`);
        await snap(page, `390-${theme}-${unavailable ? 'unavailable' : 'empty'}`);
      } finally {
        await context.close();
      }
    }
  }
});

test('steward @ mention peeks original session without submitting draft', { timeout: 60_000 }, async () => {
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 }, reducedMotion: 'reduce' });
  try {
    const page = await context.newPage();
    const { requests, releaseSlow } = await arrange(page);
    const box = page.locator('.steward-composer textarea');
    await box.fill('保留我的草稿 @');
    const picker = page.getByRole('listbox');
    await picker.getByRole('option').first().waitFor();
    const pickerText = await picker.innerText();
    assert.doesNotMatch(pickerText, /\/data00\//, '@ mention picker redacts raw /data00/ paths');
    await box.press('ArrowDown');
    await box.press('Enter');
    await page.getByText('Synthetic original question. 保持等待，不执行未授权操作。', { exact: true }).waitFor();
    assert.ok(requests.some((r) => r.path.endsWith('/sessions/read') && r.query.includes('candidate-1')));
    await page.keyboard.press('Escape');
    assert.equal(await box.inputValue(), '保留我的草稿 ');
    await box.fill('keep @slow');
    await picker.locator('.steward-mention-empty').waitFor();
    releaseSlow();
    await picker.getByRole('option').first().waitFor();
    await box.press('Escape');
    assert.equal(requests.filter((r) => r.path.endsWith('/turns')).length, 0);
  } finally {
    await context.close();
  }
});

test(
  'escalation approval (Slice 4B): renders cross-dir & privilege cards without overflow or <12px text on 390/1280 light/dark, expands objective & full path, approves with dispatched session readback, and surfaces 409 expired recovery',
  { timeout: 180_000 },
  async () => {
    const escalationAudit = [];
    for (const width of [390, 1280]) {
      for (const theme of ['light', 'dark']) {
        const isPhone = width === 390;
        const context = await browser.newContext({
          viewport: { width, height: isPhone ? 844 : 800 },
          hasTouch: isPhone,
          isMobile: isPhone,
          reducedMotion: 'reduce',
          colorScheme: theme,
        });
        try {
          const page = await context.newPage();
          const errors = [];
          page.on('pageerror', (e) => errors.push(e.message));
          const { data, requests } = await arrange(page, { historyRounds: 2 });

          const activeEscalationCard = {
            kind: 'escalation_approval',
            id: 'esc:esc-demo-approve',
            proposalId: 'esc-demo-approve',
            goalId: 'goal-demo',
            parentThreadId: thread.id,
            reason: 'cwd_outside_goal_workspace',
            title: '跨目录重启演示服务并校验健康接口',
            goalWorkspace: '/workspaces/goal-alpha',
            requestedCwd: '/workspaces/demo-deploy/service',
            requestedPermissionMode: 'full_access',
            impactSummary: '将重启 :18980 并暂断活跃会话',
            objective:
              '1. 切换到 /workspaces/demo-deploy/service 目录\n2. 重启本地演示服务并验证 /health 返回 200 OK',
            agent: 'codex',
            model: 'gpt-5',
            expiresAt: new Date(Date.now() + 30 * 60_000).toISOString(),
            createdAt: new Date().toISOString(),
          };

          const expiredEscalationCard = {
            kind: 'escalation_approval',
            id: 'esc:esc-demo-expired',
            proposalId: 'esc-demo-expired',
            goalId: 'goal-demo',
            parentThreadId: thread.id,
            reason: 'permission_escalation',
            title: '临时提权执行回滚核查脚本',
            goalWorkspace: '/workspaces/demo-deploy',
            requestedCwd: '/workspaces/demo-deploy',
            requestedPermissionMode: 'full_access',
            impactSummary: '临时放开写权限用于校验与回滚',
            objective: '在 /workspaces/demo-deploy 运行 rollback-verify.sh 并输出校验摘要',
            agent: 'codex',
            model: null,
            expiresAt: new Date(Date.now() - 5 * 60_000).toISOString(),
            createdAt: new Date(Date.now() - 35 * 60_000).toISOString(),
          };

          // Replace surface inlineCards with the two synthetic escalation cards (clean focus for Slice 4B).
          data.surface.inlineCards = [activeEscalationCard, expiredEscalationCard];
          data.surface.counts.needsYou = 2;
          data.surface.counts.coreActions = 0;

          await page.route('**/api/steward/escalations/*/decide', (route) => {
            const pathname = new URL(route.request().url()).pathname;
            const proposalId = decodeURIComponent(pathname.split('/').at(-2) || '');
            const body = JSON.parse(route.request().postData() || '{}');
            requests.push({ path: pathname, method: route.request().method(), body });
            if (proposalId === 'esc-demo-expired') {
              return json(route, { error: 'escalation_expired' }, 409);
            }
            const card = data.surface.inlineCards.find(
              (c) => c.kind === 'escalation_approval' && c.proposalId === proposalId,
            );
            data.surface.inlineCards = data.surface.inlineCards.filter(
              (c) => !(c.kind === 'escalation_approval' && c.proposalId === proposalId),
            );
            data.surface.counts.needsYou = data.surface.inlineCards.length;
            const approved = body.decision === 'approve';
            return json(route, {
              ok: true,
              proposal: {
                ...(card ?? activeEscalationCard),
                id: proposalId,
                status: approved ? 'consumed' : 'rejected',
              },
              ...(approved
                ? { task: { id: 'task-esc-dispatched', threadId: thread.id }, threadId: thread.id }
                : {}),
            });
          });

          // Reload steward view so it picks up the escalation surface immediately.
          await page.reload();
          await page.locator('.steward-messages [data-card-kind="escalation_approval"]').waitFor();
          await page.evaluate((value) => document.documentElement.setAttribute('data-theme', value), theme);
          const prefix = `${width}-${theme}`;

          const chatCard = page.locator('.steward-messages [data-card-kind="escalation_approval"]').first();
          const chatText = await chatCard.innerText();
          assert.match(chatText, /单次跨目录授权/);
          assert.match(chatText, /30 分钟内有效/);
          assert.match(chatText, /demo-deploy\/service/);
          assert.equal(await chatCard.locator('[data-escalation-permission]').innerText(), '完全访问（无沙盒）');
          assert.doesNotMatch(chatText, /\bfull_access\b/, 'never leak raw permission enum');
          assert.match(chatText, /将重启 :18980 并暂断活跃会话/);
          assert.equal(await chatCard.locator('[data-escalation-full-path="true"]').count(), 0);
          assert.equal(await chatCard.locator('[data-escalation-objective-body="true"]').count(), 0);

          const chatDefaultOverflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
          const chatDefaultSub12 = await findSub12pxText(page);
          assert.ok(chatDefaultOverflow <= 1, `no horizontal overflow on chat card (${chatDefaultOverflow}px)`);
          assert.deepEqual(chatDefaultSub12, [], `no <12px text on chat escalation card: ${JSON.stringify(chatDefaultSub12)}`);

          // Expand full path & full task objective <details>.
          await chatCard.locator('[data-escalation-path-toggle="true"]').click();
          await chatCard.locator('[data-escalation-full-path="true"]').waitFor();
          assert.match(
            await chatCard.locator('[data-escalation-full-path="true"]').innerText(),
            /\/workspaces\/demo-deploy\/service/,
          );
          await chatCard.locator('[data-escalation-objective-toggle="true"]').click();
          await chatCard.locator('[data-escalation-objective-body="true"]').waitFor();
          assert.match(
            await chatCard.locator('[data-escalation-objective-body="true"]').innerText(),
            /验证 \/health 返回 200 OK/,
          );
          await snap(page, `${prefix}-escalation-chat-expanded`);
          const chatExpandedOverflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
          const chatExpandedSub12 = await findSub12pxText(page);
          assert.ok(chatExpandedOverflow <= 1, `no horizontal overflow with path & objective expanded (${chatExpandedOverflow}px)`);
          assert.deepEqual(chatExpandedSub12, [], `no <12px text with path & objective expanded: ${JSON.stringify(chatExpandedSub12)}`);

          // Open StewardBoard via standing topbar Matters entry, switch to needs_you lane, and verify count === 2.
          assert.equal(await page.locator('[data-testid="steward-quiet-bar"]').count(), 0);
          const boardEntry = page.locator('[data-testid="steward-board-entry"]');
          assert.equal(await boardEntry.getAttribute('data-board-badge-lane'), 'needs_you');
          assert.equal(await boardEntry.getAttribute('data-board-badge-count'), '2');
          if (isPhone) await boardEntry.tap();
          else await boardEntry.click();
          const board = page.locator('[data-testid="steward-board"]');
          await board.waitFor();
          await board.locator('[data-board-jump="needs_you"]').click();
          await board.locator('[data-card-kind="escalation_approval"]').nth(1).waitFor();
          assert.equal(
            (await board.locator('[data-lane-header-count="needs_you"]').innerText()).trim(),
            '2',
          );
          await snap(page, `${prefix}-escalation-board-needs-you`);

          const boardOverflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
          const boardSub12 = await findSub12pxText(page);
          assert.ok(boardOverflow <= 1, `no horizontal overflow on StewardBoard (${boardOverflow}px)`);
          assert.deepEqual(boardSub12, [], `no <12px text on StewardBoard: ${JSON.stringify(boardSub12)}`);

          // 1) Trigger 409 escalation_expired on the second card -> verify clear error + disabled actions + refresh button.
          const expiredCardEl = board.locator('[data-card-kind="escalation_approval"][data-proposal-id="esc-demo-expired"]');
          await expiredCardEl.locator('[data-escalation-action="approve"]').click();
          const expiredErr = expiredCardEl.locator('[data-escalation-error="expired"]');
          await expiredErr.waitFor();
          assert.match(await expiredErr.innerText(), /已过期/);
          assert.equal(await expiredCardEl.locator('[data-escalation-action="approve"]').isDisabled(), true);
          assert.equal(await expiredCardEl.locator('[data-escalation-refresh="true"]').count(), 1);
          await expiredCardEl.scrollIntoViewIfNeeded();
          await snap(page, `${prefix}-escalation-board-409-expired`);

          // 2) Approve the active escalation card -> verify POST request, retained readback bar, and session jump button!
          const approveCardEl = board.locator('[data-card-kind="escalation_approval"][data-proposal-id="esc-demo-approve"]');
          await approveCardEl.locator('[data-escalation-action="approve"]').click();
          const receiptEl = board.locator('[data-testid="escalation-approved-receipt"]');
          await receiptEl.waitFor();
          assert.match(await receiptEl.innerText(), /已批准本次并派发执行/);
          const openSessionBtn = receiptEl.locator(`[data-escalation-open-thread="${thread.id}"]`);
          assert.equal(await openSessionBtn.count(), 1);
          assert.match(await openSessionBtn.innerText(), /查看派发会话/);
          assert.ok(
            requests.some(
              (r) =>
                r.path === '/api/steward/escalations/esc-demo-approve/decide' &&
                r.method === 'POST' &&
                r.body.decision === 'approve',
            ),
          );
          await snap(page, `${prefix}-escalation-board-approved-readback`);

          const approvedSub12 = await findSub12pxText(page);
          assert.deepEqual(approvedSub12, [], `no <12px text in approved receipt: ${JSON.stringify(approvedSub12)}`);

          // Click "查看派发会话" -> peeks the dispatched session.
          await openSessionBtn.click();
          await page.locator('.thread-peek, [data-testid="thread-peek"], .dock-panel').first().waitFor({ timeout: 5000 }).catch(() => undefined);

          // 3) Goal Main Conversation entry (MainConversationDock) -> restore active card and verify in-place approval!
          data.surface.inlineCards = [activeEscalationCard];
          data.surface.counts.needsYou = 1;
          await page.goto(daemon.base + `/#/thread/${thread.id}`);
          await page.evaluate((value) => document.documentElement.setAttribute('data-theme', value), theme);
          const dockCard = page.locator('.main-dock [data-card-kind="escalation_approval"]');
          await dockCard.waitFor();
          const dockOverflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
          const dockSub12 = await findSub12pxText(page, '.main-dock [data-card-kind="escalation_approval"]');
          assert.ok(dockOverflow <= 1, `no horizontal overflow in Goal MainConversationDock (${dockOverflow}px)`);
          assert.deepEqual(dockSub12, [], `no <12px text in Goal MainConversationDock escalation card: ${JSON.stringify(dockSub12)}`);
          await snap(page, `${prefix}-escalation-goal-main-dock`);

          await dockCard.locator('[data-escalation-action="approve"]').click();
          const dockReceipt = page.locator('.main-dock [data-testid="escalation-approved-receipt"]');
          await dockReceipt.waitFor();
          assert.match(await dockReceipt.innerText(), /已批准本次并派发执行/);
          assert.equal(await dockReceipt.locator(`[data-escalation-open-thread="${thread.id}"]`).count(), 1);
          const dockReceiptSub12 = await findSub12pxText(page, '.main-dock [data-testid="escalation-approved-receipt"]');
          assert.deepEqual(dockReceiptSub12, [], `no <12px text in Goal MainConversationDock receipt: ${JSON.stringify(dockReceiptSub12)}`);

          assert.deepEqual(errors, [], `zero pageerror on ${prefix}`);
          escalationAudit.push({
            viewport: prefix,
            chatDefaultOverflow,
            chatExpandedOverflow,
            boardOverflow,
            dockOverflow,
          });
        } finally {
          await context.close();
        }
      }
    }
    if (shots) {
      writeFileSync(
        join(shots, 'escalation-observations.json'),
        JSON.stringify(
          {
            slice: '4B',
            boundary: 'Built React + disposable daemon + Chromium; synthetic escalation_approval projection; public-safe paths (/workspaces/...).',
            viewports: escalationAudit,
          },
          null,
          2,
        ),
      );
    }
  },
);
