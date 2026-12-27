import { test } from 'node:test';
import assert from 'node:assert/strict';
import { Api } from '../src/api';
import { canLaunchManagedGoal, canLaunchManagedGoalPermission, confirmedFullAccessDefault, defaultGoalPermission, fetchGoalCapabilities, launchGoalCapability, uploadLaunchFiles, type GoalAgentCapability } from '../src/loopx/launch';
import { t } from '../src/i18n';
import type { LoopDiscoveryCandidate } from '../src/loopx/discovery';
import { goalDraftInput, type GoalDraftResult } from '../src/loopx/goal-draft';
import { createGoalFromComposer, createLoopOneClick, needsLaunchReview, OneClickError } from '../src/loopx/one-click';
import { starterTemplates } from '../src/loopx/starter-templates';

// Synthetic contract fixture, never a fallback for the production endpoints.
const candidate: LoopDiscoveryCandidate = {
  id: 'candidate-test', category: 'launch', source: 'git-activity',
  title: 'Synthetic launch task', summary: 'Fixture summary', evidence: 'Fixture evidence: synthetic issue #1',
  objective: 'Review the launch', completion: 'Link each finding to its evidence', boundary: 'Do not publish',
  suggestedPermission: 'read_only', cwd: '/candidate-workspace',
};
const modelReply = (patch: Partial<GoalDraftResult> = {}): GoalDraftResult => ({
  title: 'Synthetic launch task', objective: 'Concrete objective for the project', completion: 'Concrete completion', boundary: 'Concrete boundary',
  generatedBy: 'model', ...patch,
});

test('a draft carries the original evidence and boundaries without requesting a timer', () => {
  const draft = goalDraftInput(candidate, '/draft-workspace');
  assert.deepEqual(draft, {
    cwd: '/candidate-workspace',
    draft: { title: candidate.title, objective: candidate.objective, completion: candidate.completion, boundary: candidate.boundary },
    source: { candidate: { id: candidate.id, category: candidate.category, evidence: candidate.evidence } },
  });
  assert.equal(goalDraftInput({ ...candidate, cwd: null }, '/draft-workspace').cwd, '/draft-workspace');
  assert.equal(goalDraftInput({ ...candidate, evidence: 'e'.repeat(400) }, '/draft').source.candidate?.evidence?.length, 300);
  const template = starterTemplates()[0];
  assert.deepEqual(goalDraftInput(template, '/draft', template.id).source, { template: 'feedback' });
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

function core(draft: (input: unknown) => Promise<GoalDraftResult> | GoalDraftResult, options: { apply?: 'ok' | 'denied' } = {}) {
  const calls: Array<{ url: string; body: Record<string, unknown> | undefined }> = [];
  const fetch_ = async (input: unknown, init?: RequestInit) => {
    const url = String(input);
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : undefined;
    calls.push({ url, body });
    if (url.includes('/api/loopx/launch/uploads/')) return Response.json({ id: 'staged-media-1' });
    if (url.endsWith('/api/loopx/goal-draft')) return Response.json(await draft(body));
    if (url.endsWith('/launch/preview')) {
      return Response.json({
        ...body,
        executionOwner: body?.executionOwner ?? 'core_turn',
        goalId: 'goal-test',
        goalAgent: body?.unrestrictedExecutor ?? body?.agent,
        proposalId: `proposal-${String(body?.objective).length}`,
        title: `Title: ${String(body?.title)}`,
      });
    }
    if (url.endsWith('/launch/apply')) return options.apply === 'denied' ? Response.json({ error: 'Apply denied' }, { status: 403 }) : Response.json({ threadId: 'thread-test', goalId: 'goal-test' });
    throw new Error(`Unexpected URL: ${url}`);
  };
  return { calls, fetch_, api: new Api('test-token'), drafts: () => calls.filter(call => call.url.endsWith('/goal-draft')).map(call => call.body) };
}
const input = { agent: 'draft-agent', permission: 'read_only' as const, model: 'model-x', effort: 'high', source: { row: candidate, cwd: '/draft' } };

test('one click asks the model first, then creates the Goal with its texts, without another question', async context => {
  const h = core(() => modelReply());
  context.mock.method(globalThis, 'fetch', h.fetch_);
  const phases: string[] = [];
  const created = await createLoopOneClick({ ...input, api: h.api, token: 'test-token', onPhase: phase => phases.push(phase) });
  assert.deepEqual(phases, ['drafting', 'creating']);
  assert.equal(created.threadId, 'thread-test');
  assert.equal(created.goalId, 'goal-test');
  assert.equal(created.title, 'Title: Synthetic launch task');
  assert.equal(created.generatedBy, 'model');
  assert.deepEqual(h.calls.map(call => call.url), ['/api/loopx/goal-draft', '/api/loopx/launch/preview', '/api/loopx/launch/apply']);
  assert.deepEqual(h.drafts()[0], { ...goalDraftInput(candidate, '/draft'), agent: 'draft-agent', model: 'model-x' });
  assert.deepEqual(h.calls[1].body, {
    agent: 'draft-agent',
    cwd: '/candidate-workspace',
    permission: 'read_only',
    executionOwner: 'core_turn',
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
    model: 'model-x',
    effort: 'high',
  });
});

test('when the model is unavailable, fails or answers unusably, the static draft is created with its own fields', async context => {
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
    assert.deepEqual(h.calls[0].body, {
      agent: 'draft-agent',
      cwd: '/candidate-workspace',
      permission: 'read_only',
      executionOwner: 'core_turn',
      objective: candidate.objective,
      title: candidate.title,
      completion: candidate.completion,
      boundary: candidate.boundary,
    });
    assert.equal(calls.length, 1);
  }
});

test('a Goal that cannot be created fails the click', async context => {
  let h = core(() => modelReply(), { apply: 'denied' });
  context.mock.method(globalThis, 'fetch', h.fetch_);
  const refused = await createLoopOneClick({ ...input, api: h.api, token: 'test-token' }).catch((error: unknown) => error);
  assert.ok(refused instanceof OneClickError && /Apply denied/.test(refused.message));
  assert.equal(refused.attempt, undefined, 'a refusal ends the attempt: the next click reviews anew');
  assert.deepEqual(h.calls.map(call => call.url), ['/api/loopx/goal-draft', '/api/loopx/launch/preview', '/api/loopx/launch/apply']);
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
  });
});

test('a click whose confirmation did not finish keeps its proposal: the next click confirms the same one, so one Goal', async context => {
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
  assert.deepEqual(h.calls.slice(3).map(call => call.url), ['/api/loopx/launch/apply'], 'no second draft or review');
  assert.deepEqual(applies.map(call => call.proposalId), ['proposal-34', 'proposal-34'], 'the same proposal is confirmed');
  assert.deepEqual(applies[1], {
    proposalId: 'proposal-34',
    agent: 'draft-agent',
    permission: 'read_only',
    executionOwner: 'core_turn',
    model: 'model-x',
    effort: 'high',
  });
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
    proposalId: 'proposal-gone', title: 'Title: Synthetic launch task', generatedBy: 'model' as const };
  const created = await createLoopOneClick({ ...input, api: h.api, token: 'test-token', continueGoal: false, retry: attempt });
  assert.deepEqual(confirms, ['proposal-gone', 'proposal-1-34'], 'the kept proposal first, then the one reviewed again');
  assert.equal(reviews, 1);
  assert.deepEqual(h.calls[1].body, attempt.launch, 'the same content is reviewed again, not a new draft');
  assert.equal(created.title, 'Title: Synthetic launch task');
  assert.equal(h.drafts().length, 0);
  // When the second review fails too, nothing is kept: the next click starts anew.
  reviews = 0; confirms.length = 0;
  context.mock.method(globalThis, 'fetch', async (input: unknown, init?: RequestInit) => String(input).endsWith('/launch/preview')
    ? Response.json({ error: 'loopx core unavailable' }, { status: 502 }) : fetch_(input, init));
  const failed = await createLoopOneClick({ ...input, api: h.api, token: 'test-token', continueGoal: false, retry: attempt }).catch((error: unknown) => error);
  assert.ok(failed instanceof OneClickError && failed.message === 'loopx core unavailable');
  assert.equal(failed.attempt, undefined, 'an expired proposal is not kept');
});

test('a kept proposal belongs to the agent and permission it was reviewed for: with the composer changed, the click starts anew', async context => {
  const h = core(() => modelReply());
  context.mock.method(globalThis, 'fetch', h.fetch_);
  const attempt = { launch: { agent: 'other-agent', cwd: '/candidate-workspace', permission: 'read_only' as const, objective: 'Concrete objective for the project', title: 'Synthetic launch task', completion: 'Concrete completion', boundary: 'Concrete boundary' },
    proposalId: 'proposal-other', title: 'Title: Synthetic launch task', generatedBy: 'rules' as const };
  const created = await createLoopOneClick({ ...input, api: h.api, token: 'test-token', retry: attempt });
  assert.deepEqual(h.calls.map(call => call.url), ['/api/loopx/goal-draft', '/api/loopx/launch/preview', '/api/loopx/launch/apply']);
  assert.equal(h.calls[2].body?.proposalId, 'proposal-34', 'a new review for the agent the composer has now');
  assert.equal(created.generatedBy, 'model');
});

test('a kept proposal belongs to the workspace it was reviewed for: a starter clicked in another workspace starts anew', async context => {
  const h = core(() => modelReply());
  context.mock.method(globalThis, 'fetch', h.fetch_);
  const template = starterTemplates()[0];
  const attempt = { launch: { agent: 'draft-agent', cwd: '/workspace-before', permission: 'read_only' as const, objective: template.objective, title: template.title, completion: template.completion, boundary: template.boundary },
    proposalId: 'proposal-before', title: template.title, generatedBy: 'rules' as const };
  const phases: string[] = [];
  const created = await createLoopOneClick({ ...input, api: h.api, token: 'test-token', source: { template: template.id, row: template, cwd: '/workspace-now' }, retry: attempt, onPhase: phase => phases.push(phase) });
  assert.deepEqual(phases, ['drafting', 'creating'], 'drafted and reviewed again');
  assert.deepEqual(h.calls.map(call => call.url), ['/api/loopx/goal-draft', '/api/loopx/launch/preview', '/api/loopx/launch/apply']);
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

for (const source of ['starter', 'composer']) {
  test(`${source} retries a lost response with the original proposal and the current continuation choice`, async ctx => {
    const h = core(() => modelReply());
    let loseReply = true;
    ctx.mock.method(globalThis, 'fetch', async (url: unknown, init?: RequestInit) => {
      const reply = await h.fetch_(url, init);
      if (loseReply && String(url).endsWith('/launch/apply')) throw new TypeError('Failed to fetch');
      return reply;
    });
    const send = (continueGoal: boolean, retry?: OneClickError['attempt']) => source === 'starter'
      ? createLoopOneClick({ ...input, api: h.api, token: undefined, continueGoal, retry })
      : createGoalFromComposer({ token: undefined, launch: { ...composer, continueGoal }, retry });
    for (const initial of [true, false]) {
      loseReply = true;
      const error = await send(initial).catch((e: unknown) => e);
      assert.ok(error instanceof OneClickError && error.attempt);
      loseReply = false;
      const start = h.calls.length;
      await send(!initial, error.attempt);
      const retry = h.calls.slice(start);
      assert.deepEqual(retry.map(c => [c.url.endsWith('/launch/apply'), c.body?.proposalId, c.body?.continueGoal ?? true]),
        [[true, error.attempt.proposalId, !initial]]);
    }
  });
}

test('a Goal from the composer is reviewed and confirmed at once, with the agent, permission, directory, model and effort chosen there and no cadence; its pictures ride on the confirmation', async context => {
  const h = core(() => modelReply());
  context.mock.method(globalThis, 'fetch', h.fetch_);
  const pictures = [{ data: 'data:image/png;base64,AAAA', mimeType: 'image/png' }];
  const created = await createGoalFromComposer({ token: 'test-token', launch: composer, model: 'model-x', effort: 'high', images: pictures });
  assert.deepEqual(h.calls.map(call => call.url), ['/api/loopx/launch/preview', '/api/loopx/launch/apply'], 'no draft, no schedule, nothing else');
  assert.deepEqual(h.calls[0].body, { ...composer, executionOwner: 'core_turn' }, 'the words as typed are reviewed on Core managed_runtime');
  assert.deepEqual(h.calls[1].body, { proposalId: `proposal-${composer.objective.length}`, agent: 'draft-agent', permission: 'read_only', executionOwner: 'core_turn', model: 'model-x', effort: 'high', images: pictures });
  assert.equal(created.done.threadId, 'thread-test');
  assert.equal(created.done.goalId, 'goal-test');
  // Without pictures nothing about them is sent; without a model preference the agent's own model is used.
  const plain = core(() => modelReply());
  context.mock.method(globalThis, 'fetch', plain.fetch_);
  await createGoalFromComposer({ token: 'test-token', launch: composer });
  assert.deepEqual(plain.calls[1].body, { proposalId: `proposal-${composer.objective.length}`, agent: 'draft-agent', permission: 'read_only', executionOwner: 'core_turn' });

  // Videos/files are staged after review and before confirmation.
  const media = core(() => modelReply());
  context.mock.method(globalThis, 'fetch', media.fetch_);
  const videoFile = new File([new Uint8Array([0, 0, 0, 24])], 'demo.mp4', { type: 'video/mp4' });
  await createGoalFromComposer({ token: 'test-token', launch: { ...composer, objective: '长文本描述\n'.repeat(250) }, videos: [videoFile] });
  assert.match(media.calls[1]!.url, /\/api\/loopx\/launch\/uploads\/[0-9a-f-]+\/videos$/);
  assert.equal(media.calls[0]!.body?.executionOwner, 'core_turn');
  assert.deepEqual((media.calls[2]!.body?.stagedUploads as { videos?: string[] })?.videos, ['staged-media-1']);
});

test('OAR composer launches preview and apply with the selected executor/model/effort and reuses only an unchanged review', async context => {
  const h = core(() => modelReply());
  context.mock.method(globalThis, 'fetch', h.fetch_);
  const launch = { ...composer, permission: 'full_access' as const, unrestrictedExecutor: 'agy-cli' };
  const request = { token: 'test-token', launch, model: 'model-oar', effort: 'high' } as const;
  const first = await createGoalFromComposer(request);
  const previews = () => h.calls.filter(call => call.url.endsWith('/launch/preview'));
  const applies = () => h.calls.filter(call => call.url.endsWith('/launch/apply'));
  assert.equal(first.attempt.goalId, 'goal-test');
  assert.equal(previews().length, 1);
  assert.equal(previews()[0]!.body?.unrestrictedExecutor, 'agy-cli');
  assert.equal(previews()[0]!.body?.model, 'model-oar');
  assert.equal(previews()[0]!.body?.effort, 'high');
  assert.equal(applies()[0]!.body?.unrestrictedExecutor, 'agy-cli');
  assert.equal(applies()[0]!.body?.model, 'model-oar');
  assert.equal(applies()[0]!.body?.effort, 'high');

  await createGoalFromComposer({ ...request, retry: first.attempt });
  assert.equal(previews().length, 1, 'same executor/model/effort confirms the kept proposal');
  assert.equal(applies().length, 2);

  const changed: Array<{ launch?: typeof launch; model?: string | null; effort?: string | null; expectedExecutor: string; expectedModel: string | null; expectedEffort: string | null }> = [
    { launch: { ...launch, unrestrictedExecutor: 'other-cli' }, expectedExecutor: 'other-cli', expectedModel: 'model-oar', expectedEffort: 'high' },
    { model: 'model-other', expectedExecutor: 'agy-cli', expectedModel: 'model-other', expectedEffort: 'high' },
    { effort: 'low', expectedExecutor: 'agy-cli', expectedModel: 'model-oar', expectedEffort: 'low' },
    { model: null, effort: null, expectedExecutor: 'agy-cli', expectedModel: null, expectedEffort: null },
  ];
  for (const change of changed) {
    await createGoalFromComposer({
      token: request.token,
      launch: change.launch ?? launch,
      model: change.model !== undefined ? change.model : request.model,
      effort: change.effort !== undefined ? change.effort : request.effort,
      retry: first.attempt,
    });
    const preview = previews().at(-1)!;
    assert.equal(preview.body?.unrestrictedExecutor, change.expectedExecutor);
    assert.equal(preview.body?.model, change.expectedModel);
    assert.equal(preview.body?.effort, change.expectedEffort);
  }
  assert.equal(previews().length, 1 + changed.length, 'every OAR identity/model/effort edit starts a fresh review');
});

test('OAR composer rejects a different applied Goal and keeps the reviewed proposal for a safe retry', async context => {
  const h = core(() => modelReply());
  let applies = 0;
  context.mock.method(globalThis, 'fetch', async (input: unknown, init?: RequestInit) => {
    if (String(input).endsWith('/launch/apply') && ++applies === 1) {
      return Response.json({ threadId: 'thread-test', goalId: 'goal-other' });
    }
    return h.fetch_(input as never, init);
  });
  const request = {
    token: 'test-token',
    launch: { ...composer, permission: 'full_access' as const, unrestrictedExecutor: 'agy-cli', model: 'model-oar', effort: 'high' },
  };
  const failure = await createGoalFromComposer(request).catch((error: unknown) => error);
  assert.ok(failure instanceof OneClickError);
  assert.equal(failure.code, 'managed_launch_unconfirmed');
  assert.equal(failure.message, t('loopx.goal.checkManagedLaunch'));
  assert.equal(failure.attempt?.goalId, 'goal-test');
  assert.equal(h.calls.filter(call => call.url.endsWith('/launch/preview')).length, 1);

  const retried = await createGoalFromComposer({ ...request, retry: failure.attempt });
  assert.equal(retried.done.goalId, 'goal-test');
  assert.equal(h.calls.filter(call => call.url.endsWith('/launch/preview')).length, 1, 'the retry confirms the same review');
  assert.equal(applies, 2);
});

test('a LAN upload works with getRandomValues alone and waits for an accepted preview', async ctx => {
  const saved = Object.getOwnPropertyDescriptor(globalThis, 'crypto')!;
  const getRandomValues = crypto.getRandomValues.bind(crypto);
  Object.defineProperty(globalThis, 'crypto', { configurable: true, value: { getRandomValues } });
  ctx.after(() => { Object.defineProperty(globalThis, 'crypto', saved); });
  const h = core(() => modelReply());
  ctx.mock.method(globalThis, 'fetch', h.fetch_);
  const videos = [new File(['sample'], 'sample.txt')];
  await createGoalFromComposer({ token: 'test-token', launch: composer, videos });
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
  const request = { token: 'test-token', launch: composer };
  let retry: OneClickError['attempt'];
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
  const first = await createGoalFromComposer({ token: 'test-token', launch: composer }).catch((error: unknown) => error);
  assert.ok(first instanceof OneClickError && first.message === 'Failed to fetch', 'the send fails');
  assert.ok(first.attempt, 'the proposal is kept for the next send');
  assert.deepEqual(h.calls.map(call => call.url), ['/api/loopx/launch/preview', '/api/loopx/launch/apply']);
  const second = await createGoalFromComposer({ token: 'test-token', launch: composer, retry: first.attempt });
  assert.equal(second.done.threadId, 'thread-test');
  assert.equal(second.done.reused, true, 'the Goal of the first send, not a second one');
  assert.deepEqual(h.calls.slice(2).map(call => call.url), ['/api/loopx/launch/apply'], 'no second review');
  assert.deepEqual(applies.map(call => call.proposalId), [`proposal-${composer.objective.length}`, `proposal-${composer.objective.length}`], 'the same proposal is confirmed');
  for (const changed of [{ ...composer, objective: 'other words' }, { ...composer, agent: 'other-agent' }, { ...composer, permission: 'workspace_auto' as const }, { ...composer, cwd: '/home/me/other' }]) {
    applies.length = 0; h.calls.length = 0;
    await createGoalFromComposer({ token: 'test-token', launch: changed, retry: first.attempt });
    assert.deepEqual(h.calls.map(call => call.url), ['/api/loopx/launch/preview', '/api/loopx/launch/apply'], JSON.stringify(changed));
  }
});

test('a refused send ends the attempt: nothing is kept for the next send, and the refusal is what is said', async context => {
  const h = core(() => modelReply(), { apply: 'denied' });
  context.mock.method(globalThis, 'fetch', h.fetch_);
  const refused = await createGoalFromComposer({ token: 'test-token', launch: composer }).catch((error: unknown) => error);
  assert.ok(refused instanceof OneClickError && refused.message === 'Apply denied');
  assert.equal(refused.attempt, undefined, 'a refusal ends the attempt: the next send reviews anew');
  assert.deepEqual(h.calls.map(call => call.url), ['/api/loopx/launch/preview', '/api/loopx/launch/apply']);
});

test('all composer and capability launches stay on Core managed_runtime across long prompts, permissions, and OAR executors', async context => {
  const h = core(() => modelReply());
  context.mock.method(globalThis, 'fetch', h.fetch_);
  const launch = { ...composer, permission: 'full_access' as const, objective: 'X'.repeat(2500) };
  const result = await createGoalFromComposer({ token: 'test-token', launch });
  assert.deepEqual(h.calls.map(call => call.body?.executionOwner), ['core_turn', 'core_turn']);
  await createGoalFromComposer({ token: 'test-token', launch: { ...launch, continueGoal: false }, retry: result.attempt });
  assert.equal(h.calls.length, 3);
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
  assert.equal(canLaunchManagedGoalPermission(codexCap, 'read_only'), false);
  assert.deepEqual(launchGoalCapability(codexCap)?.permissions.map(p => p.id), ['workspace_auto', 'full_access']);
  for (const perm of ['workspace_auto', 'full_access'] as const) {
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
    assert.equal(projected.permissions.some(p => p.id === 'read_only'), false);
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

test('LoopStarters one-clicks reviewedLaunch OAR for writable choices and keeps read-only or pencil customization', async context => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { LoopStarters } = await import('../src/components/LoopStarters');
  Object.assign(globalThis, { React });
  const readOnlyRow = { ...candidate, id: 'cand-read', suggestedPermission: undefined };
  const writableRow = { ...candidate, id: 'cand-write', suggestedPermission: 'workspace_auto' as const };
  const longCandidate = { ...candidate, id: 'cand-long', suggestedPermission: 'workspace_auto' as const, objective: 'x'.repeat(1800) };
  const h = core(() => modelReply());
  context.mock.method(globalThis, 'fetch', h.fetch_);
  const status = {
    id: 'scan-1', state: 'ready' as const, cwd: '/workspace/example', steps: [],
    candidates: [readOnlyRow, writableRow, longCandidate],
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
  const settle = async () => { await new Promise<void>(resolve => setTimeout(resolve, 10)); await flush(); };
  const renderStarters = (props: Partial<React.ComponentProps<typeof LoopStarters>> = {}) => React.createElement(LoopStarters, {
    api, cwd: '/workspace/example', token: 'test-token', agent: 'agy', model: null, effort: null,
    reviewedLaunch, selectedPermission: 'full_access',
    permissionFor: () => 'full_access' as const,
    onCreated: item => { created.push(item as unknown as Record<string, unknown>); },
    onCustomize: prefill => { customized.push(prefill as unknown as Record<string, unknown>); },
    ...props,
  });
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(renderStarters()); await flush(); });
  context.after(() => act(() => ui.unmount()));
  await act(async () => { ui.root.findByProps({ className: 'loop-starter-card loop-starter-discover' }).props.onClick(); await flush(); });
  const createBtns = () => ui.root.findAllByProps({ className: 'loop-discovery-create' });
  const templateCard = () => ui.root.findAllByProps({ className: 'loop-starter-card' })[0]!;
  const tuneButton = () => ui.root.findAllByProps({ className: 'loop-starter-tune' })[0]!;
  const click = async (node: { props: any }) => {
    await act(async () => { node.props.onClick(); await settle(); });
  };
  assert.equal(createBtns().length, 3);

  // Available reviewedLaunch OAR uses preview -> apply directly for both discovery candidates and templates.
  await click(createBtns()[1]!);
  assert.equal(customized.length, 0, 'a writable OAR candidate does not open GoalConfirm');
  assert.equal(created.length, 1);
  const oarPreview = h.calls.find(call => call.url.endsWith('/launch/preview'));
  assert.equal(oarPreview?.body?.unrestrictedExecutor, 'agy-cli');
  assert.equal(oarPreview?.body?.permission, 'full_access');
  assert.equal(oarPreview?.body?.model, null);
  assert.equal(oarPreview?.body?.effort, null);
  const oarApply = h.calls.find(call => call.url.endsWith('/launch/apply'));
  assert.equal(oarApply?.body?.unrestrictedExecutor, 'agy-cli');

  await click(templateCard());
  assert.equal(customized.length, 0, 'a writable OAR template does not open GoalConfirm');
  assert.equal(created.length, 2);

  // The explicit pencil remains the customize entry even for a writable OAR choice.
  const callsBeforePencil = h.calls.length;
  await click(tuneButton());
  assert.equal(customized.length, 1);
  assert.equal(h.calls.length, callsBeforePencil, 'customizing does not launch');

  // Read-only intent still opens the full dialog for both creation surfaces.
  const callsBeforeReadOnly = h.calls.length;
  await act(async () => { ui.update(renderStarters({ permissionFor: () => 'read_only' as const })); await flush(); });
  await click(createBtns()[0]!);
  await click(templateCard());
  assert.equal(customized.length, 3);
  assert.equal(customized[1]!.initialPermission, 'read_only');
  assert.equal(customized[2]!.initialPermission, 'read_only');
  assert.equal(h.calls.length, callsBeforeReadOnly);

  // A card or saved permission cannot silently opt into an unrestricted executor.
  await act(async () => { ui.update(renderStarters({ selectedPermission: undefined })); await flush(); });
  await click(templateCard());
  assert.equal(customized.length, 4);
  assert.equal(h.calls.length, callsBeforeReadOnly);
  await act(async () => { ui.update(renderStarters({ permissionFor: () => 'workspace_auto' })); await flush(); });
  await click(templateCard());
  assert.equal(customized.length, 5);
  assert.equal(h.calls.length, callsBeforeReadOnly);

  // A writable Codex choice still supports long one-click launches.
  await act(async () => {
    ui.update(renderStarters({ agent: 'codex', reviewedLaunch: undefined, permissionFor: () => 'full_access' as const }));
    await flush();
  });
  await click(createBtns()[2]!);
  assert.equal(created.length, 3);
  const codexPreview = h.calls.filter(call => call.url.endsWith('/launch/preview')).at(-1);
  assert.equal(codexPreview?.body?.unrestrictedExecutor, undefined);
  assert.equal((codexPreview?.body?.objective as string).length, 1800);
});

test('LoopStarters falls back to customization when the OAR workspace is not granted', async context => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { LoopStarters } = await import('../src/components/LoopStarters');
  Object.assign(globalThis, { React });
  const h = core(() => modelReply());
  context.mock.method(globalThis, 'fetch', async (input: unknown, init?: RequestInit) => {
    if (String(input).endsWith('/launch/preview')) {
      return Response.json({ error: 'Grant this workspace before launching', code: 'workspace_not_granted' }, { status: 403 });
    }
    return h.fetch_(input as never, init);
  });
  const status = { id: 'scan-ws', state: 'ready' as const, cwd: '/workspace/example', steps: [], candidates: [candidate] };
  const api = {
    ...h.api, demo: false,
    loopDiscovery: async () => status,
    discoverLoops: async () => status,
    dismissLoopCandidate: async (id: string) => ({ ok: true as const, dismissed: id }),
  } as unknown as Api;
  const customized: Array<Record<string, unknown>> = [];
  let created = 0;
  const flush = () => new Promise<void>(resolve => setImmediate(resolve));
  let ui!: ReturnType<typeof create>;
  await act(async () => {
    ui = create(React.createElement(LoopStarters, {
      api, cwd: '/workspace/example', token: 'test-token', agent: 'agy', model: 'chosen', effort: 'high',
      reviewedLaunch: { executorId: 'agy-cli' }, selectedPermission: 'full_access',
      permissionFor: () => 'full_access' as const,
      onCreated: () => { created++; },
      onCustomize: prefill => { customized.push(prefill as unknown as Record<string, unknown>); },
    }));
    await flush();
  });
  context.after(() => act(() => ui.unmount()));
  await act(async () => { ui.root.findByProps({ className: 'loop-starter-card loop-starter-discover' }).props.onClick(); await flush(); });
  await act(async () => {
    ui.root.findAllByProps({ className: 'loop-discovery-create' })[0]!.props.onClick();
    await new Promise<void>(resolve => setTimeout(resolve, 10));
    await flush();
  });
  assert.equal(created, 0);
  assert.equal(customized.length, 1);
  assert.equal(customized[0]!.text, candidate.objective);
  assert.equal(customized[0]!.initialPermission, 'full_access');
  assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 0, 'the grant fallback opens the dialog instead of showing a creation error');
});

test('an old daemon that ignores the managed destination cannot confirm a local Turn', async context => {
  let calls = 0;
  context.mock.method(globalThis, 'fetch', async () => { calls++; return Response.json({ proposalId: 'old' }); });
  await assert.rejects(createGoalFromComposer({ token: 'test-token',
    launch: { ...composer, permission: 'workspace_auto', executionOwner: 'core_turn' } }), { code: 'launch_owner_mismatch' });
  assert.equal(calls, 1);
});

test('old schedule suggestions never override the continuation choice or create a second dispatcher', async context => {
  const legacy = { cron: '0 10 * * *', prompt: 'Review', maxRuns: 5 };
  const h = core(() => ({ ...modelReply(), schedule: legacy }));
  context.mock.method(globalThis, 'fetch', h.fetch_);
  for (const continueGoal of [true, false]) {
    h.calls.length = 0;
    const row = { ...candidate, schedule: legacy };
    await createLoopOneClick({ ...input, source: { ...input.source, row }, continueGoal, api: h.api, token: 'test-token' });
    assert.deepEqual(h.calls.map(c => c.url), ['/api/loopx/goal-draft', '/api/loopx/launch/preview', '/api/loopx/launch/apply']);
    assert.deepEqual(h.calls.slice(1).map(c => c.body?.continueGoal ?? true), [continueGoal, continueGoal]);
    assert.ok(h.calls.every(c => !('schedule' in (c.body ?? {}))));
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

test('confirmedFullAccessDefault and needsLaunchReview reuse confirmed managed_loop defaults while keeping all negative guards', async ctx => {
  const { setLoopxHostId } = await import('../src/loopx/host-url');
  ctx.after(() => setLoopxHostId(null));

  const agyCap: GoalAgentCapability = {
    agent: 'agy',
    goalAgentId: 'agy-cli',
    available: true,
    reviewedLaunch: { executorId: 'agy-cli' },
    loopDefault: 'full_access',
    managedDefaultOnly: false,
    permissions: [
      { id: 'read_only', available: true },
      { id: 'workspace_auto', available: true, isDefault: true },
      { id: 'full_access', available: true },
    ],
  };

  assert.equal(confirmedFullAccessDefault(agyCap), true);
  assert.equal(confirmedFullAccessDefault(undefined), false);
  assert.equal(confirmedFullAccessDefault({ ...agyCap, available: false }), false);
  assert.equal(confirmedFullAccessDefault({ ...agyCap, managedDefaultOnly: true }), false);
  assert.equal(confirmedFullAccessDefault({ ...agyCap, managedDefaultOnly: undefined }), false);
  assert.equal(confirmedFullAccessDefault({ ...agyCap, loopDefault: undefined }), false);
  assert.equal(confirmedFullAccessDefault({ ...agyCap, loopDefault: 'workspace_auto' }), false);
  assert.equal(confirmedFullAccessDefault({ ...agyCap, loopDefault: 'read_only' }), false);
  assert.equal(confirmedFullAccessDefault({
    ...agyCap,
    permissions: agyCap.permissions.map(p => p.id === 'full_access' ? { ...p, available: false } : p),
  }), false);

  setLoopxHostId('remote-host');
  assert.equal(confirmedFullAccessDefault(agyCap), false);
  setLoopxHostId(null);

  const reviewed = { executorId: 'agy-cli' };
  // Negative guards: read_only always needs review.
  assert.equal(needsLaunchReview('read_only', undefined, undefined, true), true);
  assert.equal(needsLaunchReview('read_only', reviewed, 'read_only', true), true);
  // Negative guards: non-reviewed executors skip review for writable levels.
  assert.equal(needsLaunchReview('workspace_auto', undefined, undefined, false), false);
  assert.equal(needsLaunchReview('full_access', undefined, undefined, false), false);
  // Negative guards: reviewed executor at workspace_auto always needs review.
  assert.equal(needsLaunchReview('workspace_auto', reviewed, undefined, true), true);
  assert.equal(needsLaunchReview('workspace_auto', reviewed, 'workspace_auto', true), true);
  // Reviewed executor at full_access: confirmed default allows direct launch only when selected is unset.
  assert.equal(needsLaunchReview('full_access', reviewed, undefined, false), true);
  assert.equal(needsLaunchReview('full_access', reviewed, undefined, true), false);
  assert.equal(needsLaunchReview('full_access', reviewed, 'full_access', false), false);
  assert.equal(needsLaunchReview('full_access', reviewed, 'full_access', true), false);
  // Explicit user downgrade in selected cannot be overridden by confirmedDefault.
  assert.equal(needsLaunchReview('full_access', reviewed, 'workspace_auto', true), true);
  assert.equal(needsLaunchReview('full_access', reviewed, 'read_only', true), true);

  // End-to-end check from /capabilities + /machine-configuration through confirmedFullAccessDefault.
  const baseAgents: GoalAgentCapability[] = [
    {
      agent: 'agy',
      goalAgentId: 'agy-cli',
      available: true,
      reviewedLaunch: { executorId: 'agy-cli' },
      permissions: [
        { id: 'workspace_auto', available: true, isDefault: true },
        { id: 'full_access', available: true },
      ],
    },
  ];
  let localOwner = true;
  let stored: Record<string, unknown> = {
    schema_version: 'managed_loop_defaults_v1',
    permission_mode: 'unrestricted_explicit',
    confirm_unrestricted: true,
    all_supported_executors: true,
  };
  ctx.mock.method(globalThis, 'fetch', async (url: unknown) => {
    if (String(url).endsWith('/capabilities')) return Response.json({ agents: baseAgents.map(a => ({ ...a })), localOwner });
    return Response.json({ revision: 'rev-1', machine_configuration: { namespaces: { managed_loop: stored } } });
  });
  const check = async () => {
    const cap = (await fetchGoalCapabilities('tok'))[0]!;
    const perm = defaultGoalPermission(cap);
    return {
      perm,
      confirmed: confirmedFullAccessDefault(cap),
      review: needsLaunchReview(perm, cap.reviewedLaunch, undefined, confirmedFullAccessDefault(cap)),
    };
  };

  assert.deepEqual(await check(), { perm: 'full_access', confirmed: true, review: false });
  stored = { ...stored, confirm_unrestricted: false };
  assert.deepEqual(await check(), { perm: 'workspace_auto', confirmed: false, review: true });
  stored = { ...stored, confirm_unrestricted: true, all_supported_executors: false };
  assert.deepEqual(await check(), { perm: 'workspace_auto', confirmed: false, review: true });
  stored = { schema_version: 'managed_loop_defaults_v1', permission_mode: 'workspace_write', confirm_unrestricted: false, all_supported_executors: true };
  assert.deepEqual(await check(), { perm: 'workspace_auto', confirmed: false, review: true });
  stored = { schema_version: 'managed_loop_defaults_v1', permission_mode: 'read_only', confirm_unrestricted: false, all_supported_executors: true };
  assert.deepEqual(await check(), { perm: 'read_only', confirmed: false, review: true });
  stored = { schema_version: 'managed_loop_defaults_v1', permission_mode: 'unrestricted_explicit', confirm_unrestricted: true, all_supported_executors: true };
  localOwner = false;
  assert.deepEqual(await check(), { perm: 'workspace_auto', confirmed: false, review: true });
});

test('LoopStarters re-verifies confirmed full_access defaults before launching reviewed executors', async context => {
  const React = await import('react');
  const { act, create } = await import('react-test-renderer');
  const { LoopStarters } = await import('../src/components/LoopStarters');
  Object.assign(globalThis, { React });
  const h = core(() => modelReply());
  context.mock.method(globalThis, 'fetch', h.fetch_);
  const status = { id: 'scan-confirmed', state: 'ready' as const, cwd: '/workspace/example', steps: [], candidates: [candidate] };
  const api = {
    ...h.api, demo: false,
    loopDiscovery: async () => status,
    discoverLoops: async () => status,
    dismissLoopCandidate: async (id: string) => ({ ok: true as const, dismissed: id }),
  } as unknown as Api;
  const customized: Array<Record<string, unknown>> = [];
  const created: Array<Record<string, unknown>> = [];
  const flush = () => new Promise<void>(resolve => setImmediate(resolve));
  const settle = async () => { await new Promise<void>(resolve => setTimeout(resolve, 10)); await flush(); };
  const renderStarters = (props: Partial<React.ComponentProps<typeof LoopStarters>> = {}) => React.createElement(LoopStarters, {
    api, cwd: '/workspace/example', token: 'test-token', agent: 'agy', model: null, effort: null,
    reviewedLaunch: { executorId: 'agy-cli' },
    selectedPermission: undefined,
    confirmedFullAccess: true,
    permissionFor: () => 'full_access' as const,
    onCreated: item => { created.push(item as unknown as Record<string, unknown>); },
    onCustomize: prefill => { customized.push(prefill as unknown as Record<string, unknown>); },
    ...props,
  });
  let ui!: ReturnType<typeof create>;
  await act(async () => { ui = create(renderStarters()); await flush(); });
  context.after(() => act(() => ui.unmount()));
  const templateCard = () => ui.root.findAllByProps({ className: 'loop-starter-card' })[0]!;
  const click = async (node: { props: any }) => {
    await act(async () => { node.props.onClick(); await settle(); });
  };

  // Without verifyConfirmedFullAccess, fail closed and open GoalConfirm.
  await click(templateCard());
  assert.equal(customized.length, 1);
  assert.equal(created.length, 0);
  assert.equal(h.calls.length, 0);

  // When verification returns false (e.g. drifted off full_access), open GoalConfirm without launching.
  await act(async () => { ui.update(renderStarters({ verifyConfirmedFullAccess: async () => false })); await flush(); });
  await click(templateCard());
  assert.equal(customized.length, 2);
  assert.equal(created.length, 0);
  assert.equal(h.calls.length, 0);

  // When verification throws review_changed, show alert and do not launch.
  await act(async () => {
    ui.update(renderStarters({ verifyConfirmedFullAccess: async () => { throw new Error(t('loopx.controller.profile.launch.review_changed')); } }));
    await flush();
  });
  await click(templateCard());
  assert.equal(created.length, 0);
  assert.equal(h.calls.length, 0);
  assert.equal(ui.root.findAllByProps({ role: 'alert' }).length, 1);

  // When user explicitly downgraded selectedPermission, still open GoalConfirm even if confirmedFullAccess is true.
  await act(async () => {
    ui.update(renderStarters({ selectedPermission: 'workspace_auto', verifyConfirmedFullAccess: async () => true }));
    await flush();
  });
  await click(templateCard());
  assert.equal(customized.length, 3);
  assert.equal(created.length, 0);
  assert.equal(h.calls.length, 0);

  // When fresh verification confirms full_access, launch directly without opening GoalConfirm.
  let verifies = 0;
  await act(async () => {
    ui.update(renderStarters({
      selectedPermission: undefined,
      verifyConfirmedFullAccess: async () => { verifies++; return true; },
    }));
    await flush();
  });
  await click(templateCard());
  assert.equal(verifies, 1);
  assert.equal(created.length, 1);
  assert.equal(customized.length, 3);
  assert.equal(h.calls.find(call => call.url.endsWith('/launch/preview'))?.body?.unrestrictedExecutor, 'agy-cli');
  assert.equal(h.calls.find(call => call.url.endsWith('/launch/apply'))?.body?.permission, 'full_access');
});
