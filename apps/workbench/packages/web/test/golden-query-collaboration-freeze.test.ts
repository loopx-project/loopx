import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { registerHooks } from 'node:module';
import { dirname, resolve } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import * as React from 'react';
import { createElement } from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import type { CoordinationMessage } from '../src/api.js';
import { buildTalks, resultText } from '../src/coordination.js';

(globalThis as unknown as { React: typeof React }).React = React;

registerHooks({
  load(url, context, next) {
    return url.endsWith('.svg')
      ? { format: 'module', source: 'export default "icon.svg"', shortCircuit: true }
      : next(url, context);
  },
});
const { StewardPage } = await import('../src/components/StewardPage.js');

const here = dirname(fileURLToPath(import.meta.url));
const repoRoot = resolve(here, '../../../../..');
const tick = () => new Promise<void>(resolve => setImmediate(resolve));

interface ContinuityCase {
  id: string;
  golden_query_ids: string[];
  cycle: number;
  context_ref: string;
  request: string;
  expected: 'handoff' | 'answer' | 'draft';
  target?: { goal_id: string; agent_id: string };
  required_evidence_refs?: string[];
  required_handoff_refs?: string[];
  forbidden_intents?: string[];
}

interface ContinuitySuite {
  suite_id: string;
  frozen_boundary: string;
  contexts: Record<string, Record<string, unknown>>;
  cases: ContinuityCase[];
}

test('offline small-team continuity pack freezes GQ05/11-13 two-cycle collaboration and GQ07-09 recovery without paid live probes', () => {
  const suiteRaw = readFileSync(
    resolve(repoRoot, 'examples/evaluations/chat-small-team-continuity.public.json'),
    'utf8',
  );
  const suite = JSON.parse(suiteRaw) as ContinuitySuite;

  assert.equal(suite.suite_id, 'chat-small-team-continuity-public-v1');
  assert.ok(suite.cases.length >= 10 && suite.cases.length <= 30);

  // Every context_ref resolves and carries an explicit synthetic fixture_boundary
  for (const item of suite.cases) {
    const ctx = suite.contexts[item.context_ref];
    assert.ok(ctx, `missing context_ref ${item.context_ref}`);
    assert.equal(typeof ctx.fixture_boundary, 'string');
    assert.ok(String(ctx.fixture_boundary).includes('Synthetic'));
  }

  // Must cover both cycles (Cycle 1 -> Cycle 2) and all 7 target golden-query families
  const cycles = new Set(suite.cases.map(item => item.cycle));
  assert.deepEqual([...cycles].sort(), [1, 2]);
  const coveredQueries = new Set(suite.cases.flatMap(item => item.golden_query_ids));
  for (const requiredId of ['GQ05', 'GQ11', 'GQ12', 'GQ13', 'GQ07', 'GQ08', 'GQ09']) {
    assert.ok(coveredQueries.has(requiredId), `expected frozen coverage for ${requiredId}`);
  }

  // Paid live evaluation script keeps explicit --live opt-in guard untouched
  const evaluatorSource = readFileSync(resolve(repoRoot, 'examples/evaluations/chat-intake.py'), 'utf8');
  assert.match(evaluatorSource, /if not args\.live:\s+parser\.error\("--live is required/);

  // Public-safety check on frozen JSON
  assert.doesNotMatch(suiteRaw, /\/Users\/|\/home\/|\.local\/|DEEPSEEK_API_KEY|ARK_API_KEY/);
});

test('Workbench coordination thread projects Cycle-1 rejection -> Cycle-2 v2 adoption, parallel branch failure hold, and independent peer review cleanly', () => {
  let seq = 0;
  const msg = (patch: Partial<CoordinationMessage>): CoordinationMessage => ({
    id: `cm-${++seq}`,
    from: 'research-analyst',
    to: 'eng-producer',
    text: '',
    kind: 'message',
    state: 'returned',
    result: '',
    turnId: null,
    createdAt: `2026-12-19T03:00:${String(seq).padStart(2, '0')}.000Z`,
    replyTo: null,
    ...patch,
  });

  // Cycle 1 -> Cycle 2 pipeline + independent verification chain (GQ05 + GQ12 + GQ13)
  const pipelineRoot = msg({
    id: 'lease-req',
    from: 'research-analyst',
    to: 'eng-producer',
    text: '请输出统一财年周期的租约义务表供二轮情景测算采用。',
  });
  const cycle1Reject = msg({
    id: 'lease-v1-reject',
    from: 'research-analyst',
    to: 'eng-producer',
    kind: 'result',
    replyTo: 'lease-req',
    text: '状态：失败\n退回 artifact-lease-v1：混用季度与年度租约口径，未按 TTM 归一化。',
  });
  const cycle2Deliver = msg({
    id: 'lease-v2-ready',
    from: 'eng-producer',
    to: 'research-analyst',
    kind: 'result',
    replyTo: 'lease-v1-reject',
    text: '状态：本轮已返回，仍需验收\n已交付 artifact-lease-v2（统一 TTM 财年口径），请重算并交独立复核。',
    resultFile: { name: 'artifact-lease-v2.json', size: 2048 },
  });
  const peerVerified = msg({
    id: 'peer-check-v2',
    from: 'independent-checker',
    to: 'research-analyst',
    kind: 'result',
    replyTo: 'lease-v2-ready',
    text: '状态：本轮已返回，仍需验收\nreview-receipt-v2 独立复核通过：artifact-lease-v2 口径修正成立，保留 scenario-band-low-high 回报区间不确定性。',
  });

  // Parallel join branch failure alongside healthy peer (GQ11)
  const demandBranch = msg({
    id: 'branch-demand',
    from: 'steward',
    to: 'demand-branch-worker',
    text: '并行计算需求敏感度表',
    result: '状态：本轮已返回，仍需验收\nbranch-demand-v2 已完成。',
  });
  const costBranch = msg({
    id: 'branch-cost',
    from: 'steward',
    to: 'cost-branch-worker',
    text: '并行计算成本归一化分支',
    state: 'failed',
    result: '状态：失败\nbranch-cost-run2 缺少输入 capex-schedule-q4，汇合暂停；旧回调 branch-cost-v0-stale 已丢弃。',
  });

  const talks = buildTalks([
    pipelineRoot,
    cycle1Reject,
    cycle2Deliver,
    peerVerified,
    demandBranch,
    costBranch,
  ]);

  assert.equal(talks.length, 3);
  const [pipelineTalk, demandTalk, costTalk] = talks;

  // Cycle 1 rejection -> Cycle 2 v2 file -> independent review chain stays ordered and strips raw protocol status lines
  assert.deepEqual(
    pipelineTalk!.replies.map(r => [r.id, r.from, r.failed]),
    [
      ['lease-v1-reject', 'research-analyst', true],
      ['lease-v2-ready', 'eng-producer', false],
      ['peer-check-v2', 'independent-checker', false],
    ],
  );
  assert.deepEqual(pipelineTalk!.replies[1]!.resultFile, { name: 'artifact-lease-v2.json', size: 2048 });
  assert.match(pipelineTalk!.replies[2]!.text, /scenario-band-low-high/);
  assert.doesNotMatch(pipelineTalk!.replies[2]!.text, /状态：/);

  // Healthy branch result remains intact while failed sibling reports explicit missing input
  assert.equal(demandTalk!.replies[0]!.failed, false);
  assert.match(demandTalk!.replies[0]!.text, /branch-demand-v2/);
  assert.equal(resultText(costBranch.result).failed, true);
  assert.match(costTalk!.replies[0]!.text, /capex-schedule-q4/);
});

test('StewardPage handles GQ08 stream interrupt, GQ07 owner correction, and GQ09 lost-ACK reconnect return without duplicate turn submission', async () => {
  const originalFetch = globalThis.fetch;
  const oldLocation = Object.getOwnPropertyDescriptor(globalThis, 'location');
  Object.defineProperty(globalThis, 'location', {
    configurable: true,
    value: { origin: 'http://localhost' },
  });
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

  let renderer: ReactTestRenderer | undefined;
  let turnPosts = 0;
  let cancelledTurns = 0;
  let phase: 'cycle1' | 'cycle2_lost_ack' | 'reconnected' = 'cycle1';
  const streams = new Map<number, ReadableStreamDefaultController<Uint8Array>>();
  const emit = (turn: number, kind: string, payload: Record<string, unknown> = {}) =>
    streams
      .get(turn)!
      .enqueue(new TextEncoder().encode(`event: ${kind}\ndata: ${JSON.stringify(payload)}\n\n`));

  globalThis.fetch = async (input, init) => {
    const url = new URL(String(input), 'http://localhost');
    const method = init?.method ?? 'GET';
    if (url.pathname.endsWith('/sessions') && method === 'POST') {
      return Response.json({ session_id: 'steward-gq' });
    }
    if ((url.pathname.endsWith('/interrupt') || url.pathname.endsWith('/cancel')) && method === 'POST') {
      cancelledTurns++;
      const turn = Number(/turn-(\d+)\//.exec(url.pathname)![1]);
      try {
        emit(turn, 'turn.interrupted', {});
        streams.get(turn)?.close();
      } catch {
        // already closed
      }
      return Response.json({ ok: true, interrupted: true });
    }
    if (url.pathname.endsWith('/turns') && method === 'POST') {
      turnPosts++;
      return Response.json({
        turn_id: `turn-${turnPosts}`,
        events_url: `/api/chat/sessions/steward-gq/turns/turn-${turnPosts}/events`,
      });
    }
    if (url.pathname.endsWith('/events')) {
      const turn = Number(/turn-(\d+)\//.exec(url.pathname)![1]);
      return new Response(
        new ReadableStream({
          start(controller) {
            streams.set(turn, controller);
          },
        }),
      );
    }
    if (url.pathname.endsWith('/sessions/steward-gq')) {
      if (phase === 'reconnected') {
        return Response.json({
          messages: [
            {
              role: 'user',
              text: '补充纠正：二轮对比采用 artifact-lease-v2 并继续遵守 owner-only-do-not-publish。',
              turn_id: 'turn-2',
            },
            {
              role: 'agent',
              text: '已追回二轮团队综合结论 final-team-synthesis-v2：基于 artifact-lease-v2 修正财年租约口径，并保留 scenario-band-low-high 回报区间边界（后台委托 lease-cost-44 未被聊天中断误停）。',
              turn_id: 'turn-2',
            },
          ],
        });
      }
      return Response.json({ messages: [] });
    }
    throw new Error(`unexpected request: ${method} ${url.pathname}`);
  };

  try {
    await act(async () => {
      renderer = create(createElement(StewardPage, { token: 'tok-gq', failure: null }), {
        createNodeMock: () => ({ scrollIntoView() {} }),
      } as Parameters<typeof create>[1]);
      await tick();
    });

    const sendRequest = async (text: string) => {
      await act(async () => {
        renderer!.root.findByType('textarea').props.onChange({ target: { value: text } });
      });
      await act(async () => {
        renderer!.root.findByType('form').props.onSubmit({ preventDefault() {} });
        await tick();
      });
    };

    // 1. Cycle 1 starts streaming, then user triggers GQ08 conversation-only Stop
    await sendRequest('启动第一轮租约与容量双分支测算。');
    await act(async () => {
      emit(1, 'answer.delta', { text: '正在分发第一轮 artifact-lease-v1...' });
      await tick();
    });
    const stopButtons = renderer!.root.findAllByProps({ className: 'send-btn stop' });
    assert.equal(stopButtons.length, 1);
    await act(async () => {
      stopButtons[0]!.props.onClick();
      await tick();
    });
    assert.ok(cancelledTurns <= 1);

    // 2. User sends GQ07 Cycle-2 correction; stream drops before ACK (simulated lost ACK)
    phase = 'cycle2_lost_ack';
    await sendRequest('补充纠正：二轮对比采用 artifact-lease-v2 并继续遵守 owner-only-do-not-publish。');
    assert.equal(turnPosts, 2);
    await act(async () => {
      streams.get(2)!.error(new Error('network_disconnected_lost_ack'));
      await tick();
    });

    // 3. Reconnect / remount StewardPage (GQ09): recovers committed final-team-synthesis-v2 from session history with ZERO new /turns POST
    await act(async () => renderer?.unmount());
    phase = 'reconnected';
    await act(async () => {
      renderer = create(createElement(StewardPage, { token: 'tok-gq', failure: null }), {
        createNodeMock: () => ({ scrollIntoView() {} }),
      } as Parameters<typeof create>[1]);
      await tick();
    });

    assert.equal(turnPosts, 2, 'reconnect recovery must not re-dispatch a third turn');
    const recoveredTree = JSON.stringify(renderer!.toJSON());
    assert.match(recoveredTree, /final-team-synthesis-v2/);
    assert.match(recoveredTree, /artifact-lease-v2/);
    assert.match(recoveredTree, /scenario-band-low-high/);
    assert.match(recoveredTree, /lease-cost-44/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = originalFetch;
    if (oldLocation) Object.defineProperty(globalThis, 'location', oldLocation);
    else Reflect.deleteProperty(globalThis, 'location');
  }
});
