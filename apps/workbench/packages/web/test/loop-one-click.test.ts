import { test } from 'node:test';
import assert from 'node:assert/strict';
import { Api } from '../src/api';
import { canLaunchManagedGoal, canLaunchManagedGoalPermission, launchGoalCapability, uploadLaunchFiles, type GoalAgentCapability } from '../src/loopx/launch';
import { setLocale, t } from '../src/i18n';
import type { LoopDiscoveryCandidate, LoopSuggestedSchedule } from '../src/loopx/discovery';
import { goalDraftInput, type GoalDraftInput, type GoalDraftResult } from '../src/loopx/goal-draft';
import { createGoalFromComposer, createLoopOneClick, OneClickError } from '../src/loopx/one-click';
import { boundedSchedule, cadenceLabel, cronLabel, defaultMaxRuns, starterTemplates } from '../src/loopx/starter-templates';

// Synthetic contract fixture, never a fallback for the production endpoints.
const candidate: LoopDiscoveryCandidate = {
  id: 'candidate-test', category: 'launch', source: 'git-activity',
  title: 'Synthetic launch task', summary: 'Fixture summary', evidence: 'Fixture evidence: synthetic issue #1',
  objective: 'Review the launch', completion: 'Link each finding to its evidence', boundary: 'Do not publish',
  suggestedPermission: 'read_only', cwd: '/candidate-workspace',
  schedule: { cron: '0 10 * * mon-fri', prompt: 'Review the launch', maxRuns: null },
};
const modelReply = (patch: Partial<GoalDraftResult> = {}): GoalDraftResult => ({
  title: 'Synthetic launch task', objective: 'Concrete objective for the project', completion: 'Concrete completion', boundary: 'Concrete boundary',
  schedule: { cron: '0 9 * * 1-5', prompt: 'Model prompt', maxRuns: 5, endAt: null }, generatedBy: 'model', ...patch,
});

test('cron shapes of starters and candidates are worded in each language; others show the expression', () => {
  try {
    setLocale('zh');
    assert.equal(cronLabel('0 10 * * *'), '每天 10:00');
    assert.equal(cronLabel('0 10 * * 1-5'), '每个工作日 10:00');
    assert.equal(cronLabel('0 10 * * mon-fri'), '每个工作日 10:00');
    assert.equal(cronLabel('0 10 * * 1'), '每周一 10:00');
    assert.equal(cronLabel('0 10 * * mon'), '每周一 10:00');
    assert.equal(cronLabel('30 15 * * 2,5'), '每周二、周五 15:30');
    assert.equal(cronLabel('0 10 * * 1-5,7'), '每周一、周二、周三、周四、周五、周日 10:00');
    for (const other of ['*/5 * * * *', '0 10,15 * * *', '0 10 1 * *', '0 10 * * 1-8', '60 10 * * *', '0 10 * *', 'nope']) assert.equal(cronLabel(other), null, other);
    assert.equal(cadenceLabel({ cron: '0 10 * * 1-5', maxRuns: 20, endAt: null }), '每个工作日 10:00 · 最多 20 次');
    assert.equal(cadenceLabel({ cron: '*/5 * * * *', maxRuns: null, endAt: '2027-01-01T00:00:00.000Z' }), '*/5 * * * * · 到 2027/1/1');
    // A cadence without any stop condition says so: the dialog shows this note for the schedule it will create.
    assert.equal(cadenceLabel({ cron: '0 10 * * *', maxRuns: null, endAt: null }), '每天 10:00 · 不自动停止');
    setLocale('en');
    assert.equal(cronLabel('0 10 * * 1-5'), 'Weekdays at 10:00');
    assert.equal(cronLabel('0 10 * * 1'), 'Mondays at 10:00');
    assert.equal(cronLabel('30 15 * * 2,5'), 'Tuesdays, Fridays at 15:30');
    assert.equal(cadenceLabel({ cron: '0 10 * * 1-5', maxRuns: 20, endAt: null }), 'Weekdays at 10:00 · up to 20 runs');
    assert.equal(cadenceLabel({ cron: '0 10 * * 1', maxRuns: null, endAt: null }), 'Mondays at 10:00 · no automatic stop');
    setLocale('ja');
    assert.equal(cronLabel('0 10 * * 1'), '毎週月曜日 10:00');
    assert.equal(cadenceLabel({ cron: '0 10 * * 1', maxRuns: 8, endAt: null }), '毎週月曜日 10:00 · 最大 8 回');
    assert.equal(cadenceLabel({ cron: '0 10 * * 1', maxRuns: null, endAt: null }), '毎週月曜日 10:00 · 自動停止なし');
  } finally { setLocale('zh'); }
});

test('every cadence ends by itself: daily and weekday work gets 20 runs, weekly 8; a stop condition that is there stays', () => {
  assert.equal(defaultMaxRuns('0 10 * * *'), 20);
  assert.equal(defaultMaxRuns('0 10 * * 1-5'), 20);
  assert.equal(defaultMaxRuns('0 10 * * mon-fri'), 20);
  assert.equal(defaultMaxRuns('0 10 * * 1'), 8);
  assert.equal(defaultMaxRuns('30 15 * * 2,5'), 8);
  const weekly: LoopSuggestedSchedule = { cron: '0 10 * * 1', prompt: 'Weekly', maxRuns: null };
  assert.deepEqual(boundedSchedule(weekly), { ...weekly, maxRuns: 8 });
  assert.deepEqual(boundedSchedule({ ...weekly, endAt: '2027-01-01T00:00:00.000Z' }), { ...weekly, endAt: '2027-01-01T00:00:00.000Z' });
  const bounded = { ...weekly, maxRuns: 3 };
  assert.equal(boundedSchedule(bounded), bounded);
  assert.equal(boundedSchedule(null), null);
  assert.equal(boundedSchedule(undefined), null);
  for (const row of starterTemplates()) assert.ok(boundedSchedule(row.schedule)!.maxRuns != null);
});

test('the draft request carries the static draft, the cadence as the card shows it, and the source, with the evidence line and nothing else', () => {
  const input = goalDraftInput(candidate, '/draft-workspace');
  assert.deepEqual(input, {
    cwd: '/candidate-workspace',
    draft: { title: candidate.title, objective: candidate.objective, completion: candidate.completion, boundary: candidate.boundary },
    schedule: { cron: '0 10 * * mon-fri', prompt: 'Review the launch', maxRuns: 20, endAt: null },
    source: { candidate: { id: 'candidate-test', category: 'launch', evidence: 'Fixture evidence: synthetic issue #1' } },
  });
  // A cadence that arrived without a stop is sent with the cap the card shows (8 for a weekly one), so the daemon never substitutes its own default.
  const unbounded = { cron: '0 18 * * 4', prompt: 'Prepare the weekly report', maxRuns: null };
  assert.equal(cadenceLabel(boundedSchedule(unbounded)!), '每周四 18:00 · 最多 8 次', 'what the card shows');
  const weekly = goalDraftInput({ ...candidate, id: 'candidate-weekly', category: 'meeting', schedule: unbounded }, '/draft-workspace');
  assert.deepEqual(weekly.schedule, { cron: '0 18 * * 4', prompt: 'Prepare the weekly report', maxRuns: 8, endAt: null });
  assert.deepEqual(goalDraftInput({ ...candidate, schedule: { cron: '0 18 * * 4', prompt: 'Until March', maxRuns: null, endAt: '2027-03-01T00:00:00.000Z' } }, '/draft-workspace').schedule,
    { cron: '0 18 * * 4', prompt: 'Until March', maxRuns: null, endAt: '2027-03-01T00:00:00.000Z' }, 'an end time is a stop condition and stays the only one');
  assert.equal(goalDraftInput({ ...candidate, cwd: null }, '/draft-workspace').cwd, '/draft-workspace');
  assert.equal(goalDraftInput({ ...candidate, evidence: 'e'.repeat(400) }, '/draft-workspace').source.candidate?.evidence?.length, 300);
  const template = starterTemplates()[0];
  assert.deepEqual(goalDraftInput(template, '/draft-workspace', template.id), {
    cwd: '/draft-workspace', draft: { title: template.title, objective: template.objective, completion: template.completion, boundary: template.boundary },
    schedule: { cron: '0 10 * * 1-5', prompt: template.schedule!.prompt, maxRuns: 20, endAt: null }, source: { template: 'feedback' },
  });
});

test('the goal-draft API posts the draft with the hub token and passes cancellation through', async context => {
  const calls: Array<{ url: string; init?: RequestInit }> = [];
  context.mock.method(globalThis, 'fetch', async (input: unknown, init?: RequestInit) => { calls.push({ url: String(input), init }); return Response.json(modelReply()); });
  const controller = new AbortController();
  const result = await new Api('test-token').goalDraft(goalDraftInput(candidate, '/draft'), controller.signal);
  assert.equal(result.generatedBy, 'model');
  assert.equal(calls[0].url, '/api/loopx/goal-draft');
  assert.equal(calls[0].init?.method, 'POST');
  assert.equal(calls[0].init?.signal, controller.signal);
  assert.equal(new Headers(calls[0].init?.headers).get('Authorization'), 'Bearer test-token');
  assert.deepEqual(JSON.parse(String(calls[0].init?.body)), goalDraftInput(candidate, '/draft'));
});

function core(draft: (input: unknown) => Promise<GoalDraftResult> | GoalDraftResult, options: { apply?: 'ok' | 'denied'; schedule?: 'ok' | 'denied' | 'unbounded' } = {}) {
  const calls: Array<{ url: string; body: Record<string, unknown> | undefined }> = [];
  let schedule: Record<string, unknown>;
  const fetch_ = async (input: unknown, init?: RequestInit) => {
    const url = String(input);
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : undefined;
    calls.push({ url, body });
    if (url.includes('/api/loopx/launch/uploads/')) return Response.json({ id: 'staged-media-1' });
    if (url.endsWith('/api/loopx/goal-draft')) return Response.json(await draft(body));
    if (url.endsWith('/launch/preview')) {
      return Response.json({
        executionOwner: body?.executionOwner ?? 'core_turn',
        ...(body?.continueGoal === false ? { continueGoal: false } : {}),
        proposalId: `proposal-${String(body?.objective).length}`,
        title: `Title: ${String(body?.title)}`,
      });
    }
    if (url.endsWith('/launch/apply')) return options.apply === 'denied' ? Response.json({ error: 'Apply denied' }, { status: 403 }) : Response.json({ threadId: 'thread-test', goalId: 'goal-test' });
    if (url.endsWith('/api/threads/thread-test')) return Response.json({ agent: 'actual-agent', cwd: '/actual-workspace', permissionMode: 'default' });
    if (url.endsWith('/api/schedules')) {
      if (options.schedule === 'denied') return Response.json({ error: 'Schedule unavailable' }, { status: 503 });
      schedule = { ...body, id: 'schedule-test' };
      if (options.schedule === 'unbounded') delete schedule.maxRuns;
      return Response.json(schedule);
    }
    if (url.endsWith('/api/schedules/schedule-test')) return Response.json({ ...schedule, enabled: true });
    throw new Error(`Unexpected URL: ${url}`);
  };
  return { calls, fetch_, api: new Api('test-token'), drafts: () => calls.filter(call => call.url.endsWith('/goal-draft')).map(call => call.body) };
}
const input = { agent: 'draft-agent', permission: 'read_only' as const, model: 'model-x', effort: 'high', source: { row: candidate, cwd: '/draft' } };

test('one click asks the model first, then creates the Goal with its texts and its bounded cadence, without another question', async context => {
  const h = core(() => modelReply());
  context.mock.method(globalThis, 'fetch', h.fetch_);
  const phases: string[] = [];
  const created = await createLoopOneClick({ ...input, api: h.api, token: 'test-token', onPhase: phase => phases.push(phase) });
  assert.deepEqual(phases, ['drafting', 'creating']);
  assert.equal(created.threadId, 'thread-test');
  assert.equal(created.goalId, 'goal-test');
  assert.equal(created.title, 'Title: Synthetic launch task');
  assert.equal(created.generatedBy, 'model');
  assert.equal(created.cadence, '每个工作日 09:00 · 最多 5 次');
  assert.equal(created.scheduleId, 'schedule-test');
  assert.equal(created.scheduleError, undefined);
  assert.deepEqual(h.calls.map(call => call.url), ['/api/loopx/goal-draft', '/api/loopx/launch/preview', '/api/loopx/launch/apply', '/api/threads/thread-test', '/api/schedules', '/api/schedules/schedule-test']);
  assert.deepEqual(h.drafts()[0], goalDraftInput(candidate, '/draft'));
  assert.deepEqual(h.calls[1].body, {
    agent: 'draft-agent',
    cwd: '/candidate-workspace',
    permission: 'read_only',
    executionOwner: 'core_turn',
    continueGoal: false,
    objective: 'Concrete objective for the project',
    title: 'Synthetic launch task',
    completion: 'Concrete completion',
    boundary: 'Concrete boundary',
  });
  assert.deepEqual(h.calls[2].body, {
    proposalId: 'proposal-34',
    agent: 'draft-agent',
    permission: 'read_only',
    executionOwner: 'core_turn',
    continueGoal: false,
    model: 'model-x',
    effort: 'high',
  });
  assert.deepEqual(h.calls[4].body, { name: 'Title: Synthetic launch task', agent: 'actual-agent', cwd: '/actual-workspace', permissionMode: 'default', mode: 'same', threadId: 'thread-test',
    enabled: false, prompt: 'Model prompt', cron: '0 9 * * 1-5', maxRuns: 5, endAt: null });
  assert.deepEqual(h.calls[5].body, { enabled: true });
});

test('when the model is unavailable, fails or answers unusably, the static draft is created with its own bounded cadence', async context => {
  for (const draft of [() => Promise.reject(new Error('goal draft unavailable')), () => Response.json({ error: 'no agent' }, { status: 503 }),
    () => ({ objective: '' }), () => ({ objective: 'x', schedule: null }), () => 'not an object'] as const) {
    let h: ReturnType<typeof core>;
    const fetch_ = async (input: unknown, init?: RequestInit) => {
      const url = String(input);
      if (!url.endsWith('/api/loopx/goal-draft')) return h.fetch_(input as never, init);
      calls.push(url);
      try { const value = await draft(); return value instanceof Response ? value : Response.json(value); } catch (error) { return Response.json({ error: (error as Error).message }, { status: 503 }); }
    };
    const calls: string[] = [];
    h = core(() => modelReply());
    context.mock.method(globalThis, 'fetch', fetch_);
    const created = await createLoopOneClick({ ...input, api: h.api, token: 'test-token' });
    assert.equal(created.generatedBy, 'rules', String(draft));
    assert.equal(created.title, `Title: ${candidate.title}`);
    assert.equal(created.cadence, '每个工作日 10:00 · 最多 20 次');
    assert.equal(created.scheduleError, undefined);
    assert.deepEqual(h.calls[0].body, {
      agent: 'draft-agent',
      cwd: '/candidate-workspace',
      permission: 'read_only',
      executionOwner: 'core_turn',
      continueGoal: false,
      objective: candidate.objective,
      title: candidate.title,
      completion: candidate.completion,
      boundary: candidate.boundary,
    });
    assert.deepEqual(h.calls[3].body, { name: `Title: ${candidate.title}`, agent: 'actual-agent', cwd: '/actual-workspace', permissionMode: 'default', mode: 'same', threadId: 'thread-test',
      enabled: false, prompt: candidate.schedule!.prompt, cron: '0 10 * * mon-fri', maxRuns: 20, endAt: null });
    assert.equal(calls.length, 1);
  }
});

test('without a configured model, the cap the card shows is the cap that is enabled: the weekly candidate', async context => {
  // A weekly meeting candidate arrives without a stop condition; the card shows it bounded to 8.
  const weekly: LoopDiscoveryCandidate = { ...candidate, id: 'candidate-weekly', category: 'meeting', title: 'Synthetic weekly review', schedule: { cron: '0 18 * * 4', prompt: 'Prepare the weekly report', maxRuns: null } };
  const card = cadenceLabel(boundedSchedule(weekly.schedule)!);
  assert.equal(card, '每周四 18:00 · 最多 8 次');
  // The daemon without a draft agent: the static draft comes back as sent, bounded only when nothing was sent.
  const daemon = (input: unknown): GoalDraftResult => {
    const body = input as GoalDraftInput;
    return { ...body.draft, schedule: { ...body.schedule, maxRuns: body.schedule.maxRuns ?? 20 }, generatedBy: 'rules' };
  };
  const h = core(daemon);
  context.mock.method(globalThis, 'fetch', h.fetch_);
  const created = await createLoopOneClick({ ...input, api: h.api, token: 'test-token', source: { row: weekly, cwd: '/draft' } });
  assert.equal(created.generatedBy, 'rules');
  assert.equal((h.drafts()[0] as GoalDraftInput | undefined)?.schedule.maxRuns, 8, 'the draft request carries the cap the card showed');
  assert.equal(h.calls[4]?.body?.maxRuns, 8, 'the schedule is created with the cap the card showed');
  assert.equal(h.calls[4]?.body?.cron, '0 18 * * 4');
  assert.equal(created.cadence, card, 'the row names the cadence the card showed');
  // The daemon's own default would have been 20: with the cap sent, there is nothing left for it to bound.
  assert.notEqual(created.cadence, cadenceLabel({ cron: '0 18 * * 4', maxRuns: 20, endAt: null }));
});

test('a Goal that cannot be created fails the click; a Goal whose schedule cannot be confirmed is reported with a remedy, never hidden', async context => {
  let h = core(() => modelReply(), { apply: 'denied' });
  context.mock.method(globalThis, 'fetch', h.fetch_);
  const refused = await createLoopOneClick({ ...input, api: h.api, token: 'test-token' }).catch((error: unknown) => error);
  assert.ok(refused instanceof OneClickError && /Apply denied/.test(refused.message));
  assert.equal(refused.attempt, undefined, 'a refusal ends the attempt: the next click reviews anew');
  assert.deepEqual(h.calls.map(call => call.url), ['/api/loopx/goal-draft', '/api/loopx/launch/preview', '/api/loopx/launch/apply']);
  for (const schedule of ['denied', 'unbounded'] as const) {
    h = core(() => modelReply(), { schedule });
    context.mock.method(globalThis, 'fetch', h.fetch_);
    const created = await createLoopOneClick({ ...input, api: h.api, token: 'test-token' });
    assert.equal(created.threadId, 'thread-test', schedule);
    assert.ok(created.scheduleError, schedule);
    assert.equal(created.scheduleId, undefined, schedule);
    assert.equal(created.cadence, '每个工作日 09:00 · 最多 5 次', schedule);
    assert.ok(t('loopStarter.createdScheduleFailed', created.title, created.scheduleError!).includes(created.title));
    assert.ok(t('loopStarter.createdScheduleFailed', created.title, created.scheduleError!).includes(created.scheduleError!));
  }
  // Without a model and without the composer's model preference, the Goal is still created with the agent's default.
  h = core(() => { throw new Error('offline'); });
  context.mock.method(globalThis, 'fetch', async (input: unknown, init?: RequestInit) => String(input).endsWith('/goal-draft') ? Response.json({ error: 'offline' }, { status: 503 }) : h.fetch_(input as never, init));
  const created = await createLoopOneClick({ ...input, api: h.api, token: 'test-token', model: null, effort: null });
  assert.equal(created.generatedBy, 'rules');
  assert.deepEqual(h.calls[1].body, {
    proposalId: `proposal-${candidate.objective.length}`,
    agent: 'draft-agent',
    permission: 'read_only',
    executionOwner: 'core_turn',
    continueGoal: false,
  });
});

test('a click whose confirmation did not finish keeps its proposal: the next click confirms the same one, so one Goal and one schedule', async context => {
  const h = core(() => modelReply());
  const applies: Array<Record<string, unknown>> = [];
  const fetch_ = async (input: unknown, init?: RequestInit) => {
    const url = String(input);
    if (!url.endsWith('/launch/apply')) return h.fetch_(input as never, init);
    const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
    h.calls.push({ url, body });
    applies.push(body);
    // The daemon confirmed the first proposal; its reply was lost on the way back.
    if (applies.length === 1) throw new TypeError('Failed to fetch');
    return Response.json({ threadId: 'thread-test', goalId: 'goal-test', reused: true });
  };
  context.mock.method(globalThis, 'fetch', fetch_);
  const phases: string[] = [];
  const first = await createLoopOneClick({ ...input, api: h.api, token: 'test-token', onPhase: phase => phases.push(phase) }).catch((error: unknown) => error);
  assert.ok(first instanceof OneClickError, 'the click fails');
  assert.equal(first.message, 'Failed to fetch');
  assert.ok(first.attempt, 'the proposal is kept for the next click');
  assert.deepEqual(phases, ['drafting', 'creating']);
  assert.deepEqual(h.calls.map(call => call.url), ['/api/loopx/goal-draft', '/api/loopx/launch/preview', '/api/loopx/launch/apply']);
  phases.length = 0;
  const second = await createLoopOneClick({ ...input, api: h.api, token: 'test-token', retry: first.attempt, onPhase: phase => phases.push(phase) });
  assert.deepEqual(phases, ['creating'], 'nothing is drafted again');
  assert.equal(second.title, 'Title: Synthetic launch task');
  assert.equal(second.generatedBy, 'model');
  assert.equal(second.cadence, '每个工作日 09:00 · 最多 5 次');
  assert.equal(second.scheduleId, 'schedule-test');
  assert.equal(second.scheduleError, undefined);
  assert.deepEqual(h.calls.slice(3).map(call => call.url), ['/api/loopx/launch/apply', '/api/threads/thread-test', '/api/schedules', '/api/schedules/schedule-test'], 'no second draft, no second review, one schedule');
  assert.deepEqual(applies.map(call => call.proposalId), ['proposal-34', 'proposal-34'], 'the same proposal is confirmed');
  assert.deepEqual(applies[1], {
    proposalId: 'proposal-34',
    agent: 'draft-agent',
    permission: 'read_only',
    executionOwner: 'core_turn',
    continueGoal: false,
    model: 'model-x',
    effort: 'high',
  });
  assert.deepEqual(h.calls[5].body, { name: 'Title: Synthetic launch task', agent: 'actual-agent', cwd: '/actual-workspace', permissionMode: 'default', mode: 'same', threadId: 'thread-test',
    enabled: false, prompt: 'Model prompt', cron: '0 9 * * 1-5', maxRuns: 5, endAt: null }, 'the schedule is the one of the first click');
});

test('a kept proposal the daemon no longer knows is reviewed again from the same texts, and that one is confirmed', async context => {
  const h = core(() => modelReply());
  let reviews = 0;
  const confirms: string[] = [];
  const fetch_ = async (input: unknown, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith('/launch/preview')) {
      reviews++;
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      h.calls.push({ url, body });
      return Response.json({
        executionOwner: 'core_turn',
        ...(body.continueGoal === false ? { continueGoal: false } : {}),
        proposalId: `proposal-${reviews}-${String(body.objective).length}`,
        title: `Title: ${String(body.title)}`,
      });
    }
    if (url.endsWith('/launch/apply')) {
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      h.calls.push({ url, body });
      confirms.push(String(body.proposalId));
      // The first proposal is unknown here (the daemon restarted): the daemon says so before creating anything.
      if (confirms.length === 1) return Response.json({ error: '这份预览已失效，请重新预览', code: 'preview_expired' }, { status: 409 });
      return Response.json({ threadId: 'thread-test', goalId: 'goal-test' });
    }
    return h.fetch_(input as never, init);
  };
  context.mock.method(globalThis, 'fetch', fetch_);
  const attempt = { launch: { agent: 'draft-agent', cwd: '/candidate-workspace', permission: 'read_only' as const, executionOwner: 'core_turn' as const, continueGoal: false, objective: 'Concrete objective for the project', title: 'Synthetic launch task', completion: 'Concrete completion', boundary: 'Concrete boundary' },
    proposalId: 'proposal-gone', title: 'Title: Synthetic launch task', schedule: { cron: '0 9 * * 1-5', prompt: 'Model prompt', maxRuns: 5, endAt: null }, generatedBy: 'model' as const };
  const created = await createLoopOneClick({ ...input, api: h.api, token: 'test-token', retry: attempt });
  assert.deepEqual(confirms, ['proposal-gone', 'proposal-1-34'], 'the kept proposal first, then the one reviewed again');
  assert.equal(reviews, 1);
  assert.deepEqual(h.calls[1].body, attempt.launch, 'the same content is reviewed again, not a new draft');
  assert.equal(created.title, 'Title: Synthetic launch task');
  assert.equal(created.cadence, '每个工作日 09:00 · 最多 5 次');
  assert.equal(h.drafts().length, 0);
  // When the second review fails too, nothing is kept: the next click starts anew.
  reviews = 0; confirms.length = 0;
  context.mock.method(globalThis, 'fetch', async (input: unknown, init?: RequestInit) => String(input).endsWith('/launch/preview')
    ? Response.json({ error: 'loopx core unavailable' }, { status: 502 }) : fetch_(input, init));
  const failed = await createLoopOneClick({ ...input, api: h.api, token: 'test-token', retry: attempt }).catch((error: unknown) => error);
  assert.ok(failed instanceof OneClickError && failed.message === 'loopx core unavailable');
  assert.equal(failed.attempt, undefined, 'an expired proposal is not kept');
});

test('a kept proposal belongs to the agent and permission it was reviewed for: with the composer changed, the click starts anew', async context => {
  const h = core(() => modelReply());
  context.mock.method(globalThis, 'fetch', h.fetch_);
  const attempt = { launch: { agent: 'other-agent', cwd: '/candidate-workspace', permission: 'read_only' as const, objective: 'Concrete objective for the project', title: 'Synthetic launch task', completion: 'Concrete completion', boundary: 'Concrete boundary' },
    proposalId: 'proposal-other', title: 'Title: Synthetic launch task', schedule: null, generatedBy: 'rules' as const };
  const created = await createLoopOneClick({ ...input, api: h.api, token: 'test-token', retry: attempt });
  assert.deepEqual(h.calls.map(call => call.url), ['/api/loopx/goal-draft', '/api/loopx/launch/preview', '/api/loopx/launch/apply', '/api/threads/thread-test', '/api/schedules', '/api/schedules/schedule-test']);
  assert.equal(h.calls[2].body?.proposalId, 'proposal-34', 'a new review for the agent the composer has now');
  assert.equal(created.generatedBy, 'model');
});

test('a kept proposal belongs to the workspace it was reviewed for: a starter clicked in another workspace starts anew', async context => {
  const h = core(() => modelReply());
  context.mock.method(globalThis, 'fetch', h.fetch_);
  const template = starterTemplates()[0];
  const attempt = { launch: { agent: 'draft-agent', cwd: '/workspace-before', permission: 'read_only' as const, objective: template.objective, title: template.title, completion: template.completion, boundary: template.boundary },
    proposalId: 'proposal-before', title: template.title, schedule: null, generatedBy: 'rules' as const };
  const phases: string[] = [];
  const created = await createLoopOneClick({ ...input, api: h.api, token: 'test-token', source: { template: template.id, row: template, cwd: '/workspace-now' }, retry: attempt, onPhase: phase => phases.push(phase) });
  assert.deepEqual(phases, ['drafting', 'creating'], 'drafted and reviewed again');
  assert.deepEqual(h.calls.map(call => call.url), ['/api/loopx/goal-draft', '/api/loopx/launch/preview', '/api/loopx/launch/apply', '/api/threads/thread-test', '/api/schedules', '/api/schedules/schedule-test']);
  assert.equal(h.drafts()[0]?.cwd, '/workspace-now', 'drafted for the workspace the page shows now');
  assert.equal(h.calls[1].body?.cwd, '/workspace-now', 'reviewed for the workspace the page shows now, not for the one of the kept proposal');
  assert.equal(h.calls[2].body?.proposalId, 'proposal-34', 'a new review, not the kept proposal');
  assert.equal(created.generatedBy, 'model');
});

test('without a workspace nothing is created and the dialog is the way', async context => {
  const calls: string[] = [];
  context.mock.method(globalThis, 'fetch', async (input: unknown) => { calls.push(String(input)); throw new Error(`Unexpected URL: ${String(input)}`); });
  await assert.rejects(createLoopOneClick({ ...input, source: { row: { ...candidate, cwd: null }, cwd: null }, api: new Api('test-token'), token: 'test-token' }), new RegExp(t('loopx.goal.workspaceMissing')));
  assert.deepEqual(calls, []);
});

const composer = { agent: 'draft-agent', cwd: '/home/me/loop', permission: 'read_only' as const, objective: '把登录页的图标换成新的' };

test('a Goal from the composer is reviewed and confirmed at once, with the agent, permission, directory, model and effort chosen there and no cadence; its pictures ride on the confirmation', async context => {
  const h = core(() => modelReply());
  context.mock.method(globalThis, 'fetch', h.fetch_);
  const pictures = [{ data: 'data:image/png;base64,AAAA', mimeType: 'image/png' }];
  const created = await createGoalFromComposer({ api: h.api, token: 'test-token', launch: composer, model: 'model-x', effort: 'high', images: pictures });
  assert.deepEqual(h.calls.map(call => call.url), ['/api/loopx/launch/preview', '/api/loopx/launch/apply'], 'no draft, no schedule, nothing else');
  assert.deepEqual(h.calls[0].body, { ...composer, executionOwner: 'core_turn' }, 'the words as typed are reviewed on Core managed_runtime');
  assert.deepEqual(h.calls[1].body, { proposalId: `proposal-${composer.objective.length}`, agent: 'draft-agent', permission: 'read_only', executionOwner: 'core_turn', model: 'model-x', effort: 'high', images: pictures });
  assert.equal(created.done.threadId, 'thread-test');
  assert.equal(created.done.goalId, 'goal-test');
  assert.equal(created.done.scheduleError, undefined);
  assert.equal(created.attempt.schedule, null);
  // Without pictures nothing about them is sent; without a model preference the agent's own model is used.
  const plain = core(() => modelReply());
  context.mock.method(globalThis, 'fetch', plain.fetch_);
  await createGoalFromComposer({ api: plain.api, token: 'test-token', launch: composer });
  assert.deepEqual(plain.calls[1].body, { proposalId: `proposal-${composer.objective.length}`, agent: 'draft-agent', permission: 'read_only', executionOwner: 'core_turn' });

  // Videos/files are staged after review and before confirmation.
  const media = core(() => modelReply());
  context.mock.method(globalThis, 'fetch', media.fetch_);
  const videoFile = new File([new Uint8Array([0, 0, 0, 24])], 'demo.mp4', { type: 'video/mp4' });
  await createGoalFromComposer({ api: media.api, token: 'test-token', launch: { ...composer, objective: '长文本描述\n'.repeat(250) }, videos: [videoFile] });
  assert.match(media.calls[1]!.url, /\/api\/loopx\/launch\/uploads\/[0-9a-f-]+\/videos$/);
  assert.equal(media.calls[0]!.body?.executionOwner, 'core_turn');
  assert.deepEqual((media.calls[2]!.body?.stagedUploads as { videos?: string[] })?.videos, ['staged-media-1']);
});

test('a LAN upload works with getRandomValues alone and waits for an accepted preview', async ctx => {
  const saved = Object.getOwnPropertyDescriptor(globalThis, 'crypto')!;
  const getRandomValues = crypto.getRandomValues.bind(crypto);
  Object.defineProperty(globalThis, 'crypto', { configurable: true, value: { getRandomValues } });
  ctx.after(() => { Object.defineProperty(globalThis, 'crypto', saved); });
  const h = core(() => modelReply());
  ctx.mock.method(globalThis, 'fetch', h.fetch_);
  const videos = [new File(['sample'], 'sample.txt')];
  await createGoalFromComposer({ api: h.api, token: 'test-token', launch: composer, videos });
  assert.match(h.calls[0]!.url, /\/launch\/preview$/);
  assert.match(h.calls[1]!.url, /\/uploads\/[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}\/files$/);
  assert.match(h.calls[2]!.url, /\/launch\/apply$/);
});

test('an interrupted confirmation keeps its proposal and original uploads across uncertain replies', async ctx => {
  const h = core(() => modelReply());
  const applied: unknown[] = [];
  ctx.mock.method(globalThis, 'fetch', async (url: unknown, init?: RequestInit) => {
    if (!String(url).endsWith('/launch/apply')) return h.fetch_(url, init);
    applied.push(JSON.parse(String(init?.body)));
    if (applied.length === 1) throw new TypeError('Failed to fetch');
    if (applied.length === 2) return Response.json({ code: 'managed_launch_unconfirmed', error: 'Check the original Goal' }, { status: 409 });
    if (applied.length === 3) return Response.json({});
    return Response.json({ goalId: 'goal-test', threadId: 'thread-test', reused: true });
  });
  const file = new File(['sample'], 'sample.txt');
  const request = { api: h.api, token: 'test-token', launch: composer };
  let retry;
  for (let i = 0; i < 3; i++) {
    const failure = await createGoalFromComposer({ ...request, videos: [file], retry }).catch((e: unknown) => e);
    assert.ok(failure instanceof OneClickError && failure.attempt);
    retry = failure.attempt;
  }
  const { done } = await createGoalFromComposer({ ...request, videos: [file], retry });
  assert.equal(done.reused, true);
  assert.equal(h.calls.filter(row => row.url.includes('/launch/uploads/')).length, 1);
  assert.equal(h.calls.filter(row => row.url.endsWith('/launch/preview')).length, 1);
  assert.deepEqual(applied, Array(4).fill(applied[0]));
});

test('a send whose confirmation did not finish keeps its proposal: the next send of the same words confirms that one, so one Goal; edited words or another agent, permission or directory review anew', async context => {
  const h = core(() => modelReply());
  const applies: Array<Record<string, unknown>> = [];
  const fetch_ = async (input: unknown, init?: RequestInit) => {
    const url = String(input);
    if (!url.endsWith('/launch/apply')) return h.fetch_(input as never, init);
    const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
    h.calls.push({ url, body });
    applies.push(body);
    // The daemon confirmed the first proposal ever; its reply was lost on the way back.
    if (!lost) { lost = true; throw new TypeError('Failed to fetch'); }
    return Response.json({ threadId: 'thread-test', goalId: 'goal-test', reused: true });
  };
  let lost = false;
  context.mock.method(globalThis, 'fetch', fetch_);
  const first = await createGoalFromComposer({ api: h.api, token: 'test-token', launch: composer }).catch((error: unknown) => error);
  assert.ok(first instanceof OneClickError && first.message === 'Failed to fetch', 'the send fails');
  assert.ok(first.attempt, 'the proposal is kept for the next send');
  assert.deepEqual(h.calls.map(call => call.url), ['/api/loopx/launch/preview', '/api/loopx/launch/apply']);
  const second = await createGoalFromComposer({ api: h.api, token: 'test-token', launch: composer, retry: first.attempt });
  assert.equal(second.done.threadId, 'thread-test');
  assert.equal(second.done.reused, true, 'the Goal of the first send, not a second one');
  assert.deepEqual(h.calls.slice(2).map(call => call.url), ['/api/loopx/launch/apply'], 'no second review');
  assert.deepEqual(applies.map(call => call.proposalId), [`proposal-${composer.objective.length}`, `proposal-${composer.objective.length}`], 'the same proposal is confirmed');
  for (const changed of [{ ...composer, objective: 'other words' }, { ...composer, agent: 'other-agent' }, { ...composer, permission: 'workspace_auto' as const }, { ...composer, cwd: '/home/me/other' }]) {
    applies.length = 0; h.calls.length = 0;
    await createGoalFromComposer({ api: h.api, token: 'test-token', launch: changed, retry: first.attempt });
    assert.deepEqual(h.calls.map(call => call.url), ['/api/loopx/launch/preview', '/api/loopx/launch/apply'], JSON.stringify(changed));
  }
});

test('a refused send ends the attempt: nothing is kept for the next send, and the refusal is what is said', async context => {
  const h = core(() => modelReply(), { apply: 'denied' });
  context.mock.method(globalThis, 'fetch', h.fetch_);
  const refused = await createGoalFromComposer({ api: h.api, token: 'test-token', launch: composer }).catch((error: unknown) => error);
  assert.ok(refused instanceof OneClickError && refused.message === 'Apply denied');
  assert.equal(refused.attempt, undefined, 'a refusal ends the attempt: the next send reviews anew');
  assert.deepEqual(h.calls.map(call => call.url), ['/api/loopx/launch/preview', '/api/loopx/launch/apply']);
});

test('all composer and capability launches stay on Core managed_runtime across long prompts, permissions, and OAR executors', async context => {
  const h = core(() => modelReply());
  context.mock.method(globalThis, 'fetch', h.fetch_);
  const launch = { ...composer, permission: 'full_access' as const, objective: 'X'.repeat(2500) };
  const result = await createGoalFromComposer({ api: h.api, token: 'test-token', launch });
  assert.deepEqual(h.calls.map(call => call.body?.executionOwner), ['core_turn', 'core_turn']);
  await createGoalFromComposer({ api: h.api, token: 'test-token', launch: { ...launch, continueGoal: false }, retry: result.attempt });
  assert.equal(h.calls.length, 4);
  assert.equal(h.calls.at(-1)?.body?.executionOwner, 'core_turn');
  assert.equal(h.calls.at(-1)?.body?.continueGoal, false);

  const codexCap: GoalAgentCapability = {
    agent: 'codex',
    goalAgentId: 'codex',
    available: true,
    managedLaunch: { subscriptions: true, fullAccess: true },
    permissions: [
      { id: 'read_only', available: true },
      { id: 'workspace_auto', available: true, isDefault: true, sandboxed: true },
      { id: 'full_access', available: true },
    ],
  };
  assert.equal(canLaunchManagedGoal(codexCap), true);
  assert.equal(canLaunchManagedGoalPermission({ ...codexCap, managedLaunch: {} }, 'full_access'), false);
  for (const perm of ['read_only', 'workspace_auto', 'full_access'] as const) {
    assert.equal(canLaunchManagedGoalPermission(codexCap, perm), true);
  }

  for (const [agent, executorId] of [['agy', 'agy-cli'], ['claude', 'claude-code'], ['pi', 'pi'], ['opencode', 'opencode']] as const) {
    const oarCap: GoalAgentCapability = {
      agent,
      goalAgentId: executorId,
      available: true,
      reviewedLaunch: { executorId },
      permissions: [
        { id: 'read_only', available: true },
        { id: 'workspace_auto', available: true, isDefault: true },
        { id: 'full_access', available: true },
      ],
    };
    assert.equal(canLaunchManagedGoal(oarCap), true);
    assert.equal(canLaunchManagedGoalPermission(oarCap, 'workspace_auto'), true);
    assert.equal(canLaunchManagedGoalPermission(oarCap, 'full_access'), true);
    assert.equal(canLaunchManagedGoalPermission(oarCap, 'read_only'), false);
    const projected = launchGoalCapability(oarCap)!;
    assert.equal(projected.permissions.find(p => p.id === 'read_only')?.available, false);
  }

  const namedAccountCap: GoalAgentCapability = {
    agent: 'codex-work',
    goalAgentId: 'codex',
    available: true,
    permissions: [{ id: 'workspace_auto', available: true }],
  };
  assert.equal(canLaunchManagedGoal(namedAccountCap), false);
  assert.equal(launchGoalCapability(namedAccountCap)?.available, false);

  assert.equal(await uploadLaunchFiles('tok', []), undefined);
});

test('LoopStarters routes all starters and discovery candidates to GoalConfirm when reviewedLaunch is active, and runs 100% managed_runtime one-click otherwise', async context => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { LoopStarters } = await import('../src/components/LoopStarters');
  Object.assign(globalThis, { React });
  const unscheduled = { ...candidate, id: 'cand-unscheduled', schedule: null, suggestedPermission: undefined };
  const scheduled = { ...candidate, id: 'cand-scheduled', suggestedPermission: 'workspace_auto' as const };
  const longUnscheduled = { ...candidate, id: 'cand-long', schedule: null, suggestedPermission: 'workspace_auto' as const, objective: 'x'.repeat(1800) };
  const h = core(() => modelReply());
  context.mock.method(globalThis, 'fetch', h.fetch_);
  const status = {
    id: 'scan-1', state: 'ready' as const, cwd: '/home/me/work', steps: [],
    candidates: [unscheduled, scheduled, longUnscheduled],
  };
  const api = {
    ...h.api,
    demo: false,
    loopDiscovery: async () => status,
    discoverLoops: async () => status,
    dismissLoopCandidate: async (id: string) => ({ ok: true as const, dismissed: id }),
  } as unknown as Api;
  const customized: Array<Record<string, unknown>> = [];
  const created: Array<Record<string, unknown>> = [];
  const reviewedLaunch = { executorId: 'agy-cli' };
  const flush = () => new Promise<void>(resolve => setImmediate(resolve));
  const renderStarters = (props: Partial<React.ComponentProps<typeof LoopStarters>> = {}) => React.createElement(LoopStarters, {
    api, cwd: '/home/me/work', token: 'test-token', agent: 'agy', model: null, effort: null,
    reviewedLaunch,
    permissionFor: prefill => prefill.initialPermission ?? 'full_access',
    onCreated: item => { created.push(item as unknown as Record<string, unknown>); },
    onCustomize: prefill => { customized.push(prefill as unknown as Record<string, unknown>); },
    ...props,
  });
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(renderStarters()); await flush(); });
  context.after(() => act(() => ui.unmount()));
  await act(async () => { ui.root.findByProps({ className: 'loop-starter-card loop-starter-discover' }).props.onClick(); await flush(); });
  const createBtns = () => ui.root.findAllByProps({ className: 'loop-discovery-create' });
  assert.equal(createBtns().length, 3);

  // 1. Under reviewedLaunch (unsandboxed OAR), both discovery candidates and starter templates route to GoalConfirm for explicit disclosure.
  await act(async () => { createBtns()[0]!.props.onClick(); await flush(); });
  assert.equal(customized.length, 1);
  assert.equal(customized[0]!.text, unscheduled.objective);
  assert.equal(customized[0]!.initialPermission, 'full_access');

  await act(async () => { createBtns()[1]!.props.onClick(); await flush(); });
  assert.equal(customized.length, 2);

  const templateCard = ui.root.findAllByProps({ className: 'loop-starter-card' })[0]!;
  await act(async () => { templateCard.props.onClick(); await flush(); });
  assert.equal(customized.length, 3);
  assert.equal(h.calls.length, 0, 'unsandboxed OAR never launches without GoalConfirm disclosure');

  // 2. For sandboxed Codex (reviewedLaunch=undefined), all candidates (including >1000-char prompts) and starter templates create one-click on Core managed_runtime.
  await act(async () => { ui.update(renderStarters({ agent: 'codex', reviewedLaunch: undefined })); await flush(); });
  await act(async () => { createBtns()[2]!.props.onClick(); await flush(); });
  assert.equal(created.length, 1);
  assert.equal(h.calls[0]?.body?.executionOwner, 'core_turn');
  assert.equal((h.calls[0]?.body?.objective as string).length, 1800);
});

test('an old daemon that ignores the managed destination cannot confirm a local Turn', async context => {
  let calls = 0;
  context.mock.method(globalThis, 'fetch', async () => { calls++; return Response.json({ proposalId: 'old' }); });
  await assert.rejects(createGoalFromComposer({ api: new Api('test-token'), token: 'test-token',
    launch: { ...composer, permission: 'workspace_auto', executionOwner: 'core_turn' } }), { code: 'launch_owner_mismatch' });
  assert.equal(calls, 1);
});

test('a bounded schedule keeps one dispatcher on Core managed_runtime by setting continueGoal=false when scheduled', async context => {
  const h = core(() => modelReply());
  context.mock.method(globalThis, 'fetch', h.fetch_);
  for (const scheduled of [true, false]) {
    h.calls.length = 0;
    const row = scheduled ? candidate : { ...candidate, schedule: null };
    await createLoopOneClick({ ...input, source: { ...input.source, row }, permission: 'workspace_auto', api: h.api, token: 'test-token' });
    const launchCalls = h.calls.filter(c => c.url.includes('/launch/'));
    assert.deepEqual(launchCalls.map(c => c.body?.executionOwner), ['core_turn', 'core_turn']);
    assert.deepEqual(launchCalls.map(c => c.body?.continueGoal), scheduled ? [false, false] : [undefined, undefined]);
    assert.equal(h.calls.some(c => c.url.endsWith('/schedules')), scheduled);
  }
});

test('a missing launch receipt only offers an explicit choice within the original Goal lifetime', async ctx => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { LaunchedConversation } = await import('../src/components/OriginalConversations.js');
  Object.assign(globalThis, { React });
  const reads: string[] = [];
  let lifetime: string | null;
  let empty: boolean;
  ctx.mock.method(globalThis, 'fetch', async (url: string) => {
    reads.push(url);
    const session = { goal_id: 'goal', managed_agent_id: 'writer', goal_instance_id: lifetime,
      session_id: 'second', session_mode: 'managed_runtime', status: 'ready', channel_id: 'agent.writer' };
    return Response.json({ ...session, ok: true, schema_version: 'loopx_chat_session_list_v1', sessions: empty ? [] : [session] });
  });
  for (const scenario of ['recreated', 'unknown', 'empty', 'empty-recreated', 'original']) {
    reads.length = 0;
    lifetime = scenario.endsWith('recreated') ? 'next' : scenario === 'unknown' ? null : 'first';
    empty = scenario.startsWith('empty');
    let ui!: ReturnType<typeof create>;
    try {
      await act(async () => {
        ui = create(React.createElement(LaunchedConversation, { active: true, token: 'test',
          binding: { goalId: 'goal', goalInstanceId: scenario === 'unknown' ? null : 'first',
            goalAgentId: 'writer', managedAgentId: 'writer', workspace: '/example', permission: 'workspace_auto', managedLaunch: {} } }));
        await new Promise<void>(resolve => setImmediate(resolve));
      });
      assert.ok(reads.every(url => url.includes('/sessions?')), scenario);
      assert.equal(ui.root.findAllByProps({ className: 'goal-files-row' }).length, scenario === 'original' ? 1 : 0);
      assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, scenario === 'original' ? 0 : 1);
      assert.equal(ui.root.findAllByProps({ 'data-managed-start': 'true' }).length, 0);
    } finally { await act(async () => ui?.unmount()); }
  }
});
