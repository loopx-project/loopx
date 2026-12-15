import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { GoalDetails } from '../src/components/GoalDetails';
import { GoalReports } from '../src/components/GoalReports';
import type { LoopxGoal } from '../src/loopx/status';
import type { Thread } from '../src/api';
import { t } from '../src/i18n';

(globalThis as unknown as { React: typeof React }).React = React;
const tick = () => new Promise<void>(resolve => setImmediate(resolve));
const flush = async () => { for (let i = 0; i < 6; i++) await tick(); };

const SHA = 'c'.repeat(64);

test('GoalReports uses the current feedback route to show availability', async () => {
  const saved = globalThis.fetch;
  const sessionId = 'd'.repeat(32);
  const variants = [
    { name: 'Managed', source: null, route: { kind: 'managed', session_id: sessionId }, unavailable: false, canSend: false },
    { name: 'Unavailable', source: sessionId, route: null, unavailable: true, canSend: false },
    { name: 'Steward', source: null, route: { kind: 'bound', session_id: sessionId, binding_id: 'b'.repeat(24) }, unavailable: false, canSend: true },
    { name: 'Historical', source: sessionId, route: undefined, unavailable: false, canSend: false },
    { name: 'Invalid', source: null, route: { kind: 'managed', session_id: 'invalid' }, unavailable: true, canSend: false },
  ];
  const rows = variants.map(({ name }) => ({
    todo_id: `todo_${name.toLowerCase()}`, bundle_sha256: SHA, title: name, status: 'open',
  }));
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async (input, init) => {
    assert.equal(init?.method ?? 'GET', 'GET');
    const path = new URL(String(input), 'http://localhost').pathname;
    if (path === '/api/loopx/api/chat/report-reviews') {
      return Response.json({ ok: true, items: rows, total: rows.length, next_cursor: null });
    }
    const index = rows.findIndex(row => path.endsWith(`/${row.todo_id}`));
    assert.notEqual(index, -1, path);
    const { source, route } = variants[index];
    return Response.json({
      ok: true, goal_id: 'g', review: rows[index], source_session_id: source, feedback_route: route,
      artifacts: [{ artifact_id: 'md', renderer_id: 'markdown_v0', renderer_kind: 'markdown', content: '# Report' }],
    });
  };
  try {
    await act(async () => {
      renderer = create(React.createElement(GoalReports, { token: 'tok', goalId: 'g', readOnly: true }));
      await flush();
    });
    for (const [index, { name, unavailable, canSend }] of variants.entries()) {
      await act(async () => {
        renderer!.root.findByProps({ 'data-report-row': rows[index].todo_id }).props.onClick();
        await flush();
      });
      const warnings = renderer!.root.findAll(n =>
        n.type === 'p' && n.children.includes(t('loopx.reports.feedbackRouteUnavailable')));
      const sendButtons = renderer!.root.findAll(n =>
        n.type === 'button' && n.children.includes(t('loopx.reports.sendStewardFeedback')));
      assert.equal(warnings.length, unavailable ? 1 : 0, name);
      assert.equal(sendButtons.length, canSend ? 1 : 0, name);
      await act(async () => {
        renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.reports.back')))[0].props.onClick();
        await flush();
      });
    }
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalReports viewing stays strictly passive, falls back to Markdown on 503, and requires explicit confirmation for reject & accept', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let status: 'open' | 'done' = 'open';
  let note: string | null = null;
  let preview503 = false;
  const requests: { url: string; method: string; body?: Record<string, unknown> }[] = [];

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : undefined;
    requests.push({ url, method, body });

    if (url.includes('/api/loopx/api/chat/report-reviews/todo_rep1?goal_id=g')) {
      return Response.json({
        ok: true,
        goal_id: 'g',
        review: {
          todo_id: 'todo_rep1',
          bundle_sha256: SHA,
          title: '周度交付战报',
          status,
          created_by: 'analyst',
          bound_agent: 'analyst',
          updated_at: '2026-12-04T12:00:00Z',
        },
        todo: { todo_id: 'todo_rep1', status, note },
        artifacts: [
          { artifact_id: 'html', renderer_id: 'html_artifact_v0', renderer_kind: 'html', content: '<!doctype html><h1>Report</h1>' },
          { artifact_id: 'md', renderer_id: 'markdown_v0', renderer_kind: 'markdown', content: '# Report Markdown' },
        ],
        generation_id: 'report_generation:abc',
      });
    }
    if (url.includes('/api/loopx/api/chat/report-reviews?goal_id=g')) {
      return Response.json({
        ok: true,
        items: [{
          todo_id: 'todo_rep1',
          bundle_sha256: SHA,
          title: '周度交付战报',
          status,
          created_by: 'analyst',
          bound_agent: 'analyst',
          updated_at: '2026-12-04T12:00:00Z',
        }],
        total: 1,
        next_cursor: null,
      });
    }
    if (url.includes('/api/loopx/report-preview-link?goal_id=g&todo_id=todo_rep1')) {
      if (preview503) return Response.json({ error: 'no preview port' }, { status: 503 });
      return Response.json({ url: 'http://127.0.0.1:4174/api/loopx/report-preview/g/todo_rep1' });
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      const params = body?.normalized_parameters as Record<string, unknown>;
      return Response.json({
        proposal: {
          proposal_id: params.operation === 'complete' ? 'prop-accept' : 'prop-reject',
          action_kind: 'todo.update',
          summary: String(body?.summary ?? ''),
          status: 'preview_ready',
          validation_evidence: ['Canonical dry-run validated.'],
        },
      }, { status: 201 });
    }
    if (url.endsWith('/api/loopx/api/actions/prop-reject/apply')) {
      note = '[打回修改] 请补充回滚方案';
      status = 'open';
      return Response.json({ proposal: { proposal_id: 'prop-reject', action_kind: 'todo.update', summary: 'Rejected', status: 'applied' } });
    }
    if (url.endsWith('/api/loopx/api/actions/prop-accept/apply')) {
      status = 'done';
      return Response.json({ proposal: { proposal_id: 'prop-accept', action_kind: 'todo.update', summary: 'Accepted', status: 'applied' } });
    }
    throw new Error(`Unexpected fetch: ${method} ${url}`);
  };

  try {
    let changedCount = 0;
    await act(async () => {
      renderer = create(React.createElement(GoalReports, {
        token: 'tok',
        goalId: 'g',
        availableAgents: ['analyst'],
        onChanged: () => { changedCount += 1; },
      }));
      await tick();
    });

    // 1. Passive open renders sandboxed iframe, marks local "本次已查看 · 未变更验收状态", and issues zero writes.
    const rowBtn = renderer!.root.findByProps({ 'data-report-row': 'todo_rep1' });
    await act(async () => { rowBtn.props.onClick(); await flush(); });
    const iframe = renderer!.root.findByType('iframe');
    assert.equal(iframe.props.sandbox, 'allow-scripts allow-same-origin');
    assert.equal(iframe.props.src, 'http://127.0.0.1:4174/api/loopx/report-preview/g/todo_rep1');
    assert.equal(renderer!.root.findByProps({ 'data-report-status': 'open' }).children[0], t('loopx.reports.status.pending'));
    assert.equal(renderer!.root.findByProps({ 'data-report-viewed': 'true' }).children[0], t('loopx.reports.status.viewed'));
    assert.equal(requests.filter(r => r.method !== 'GET').length, 0, 'opening report must never mutate Core');

    // 2. Reject requires non-empty feedback, then runs preview + apply in one click and reloads open + note.
    const rejectBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.reports.action.reject')))[0];
    await act(async () => { rejectBtn.props.onClick(); });
    assert.match(JSON.stringify(renderer!.root.findByProps({ role: 'alert' }).children), new RegExp(t('loopx.reports.feedbackRequired')));

    const textarea = renderer!.root.findByType('textarea');
    await act(async () => { textarea.props.onChange({ target: { value: '请补充回滚方案' } }); });
    await act(async () => { rejectBtn.props.onClick(); await flush(); });
    const previewRejectReq = requests.find(r => r.url.endsWith('/actions/preview'));
    assert.equal((previewRejectReq?.body?.normalized_parameters as Record<string, unknown>).note, '[打回修改] 请补充回滚方案');
    assert.equal((previewRejectReq?.body?.normalized_parameters as Record<string, unknown>).operation, 'edit');
    assert.equal(changedCount, 1);
    assert.equal(renderer!.root.findByProps({ 'data-report-status': 'open' }).children[0], t('loopx.reports.status.pending'));
    assert.ok(renderer!.root.findByProps({ 'data-report-note': 'true' }));
    assert.match(JSON.stringify(renderer!.toJSON()), /请补充回滚方案/);

    // 3. Accept runs preview + apply in one click, and readback reflects status === 'done'.
    const acceptBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.reports.action.accept')))[0];
    await act(async () => { acceptBtn.props.onClick(); await flush(); });
    assert.equal(changedCount, 2);
    assert.equal(renderer!.root.findByProps({ 'data-report-status': 'done' }).children[0], t('loopx.reports.status.accepted'));
    assert.equal(renderer!.root.findAllByProps({ 'data-report-actions': 'true' }).length, 0);

    // 4. When previewPort is disabled (503), GoalReports falls back automatically to Markdown rendering.
    preview503 = true;
    const backBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.reports.back')))[0];
    await act(async () => { backBtn.props.onClick(); });
    await act(async () => { renderer!.root.findByProps({ 'data-report-row': 'todo_rep1' }).props.onClick(); await flush(); });
    assert.equal(renderer!.root.findAllByType('iframe').length, 0);
    assert.match(JSON.stringify(renderer!.toJSON()), /Report Markdown/);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalTasks review_periodic_report button opens GoalReports directly on that report', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  globalThis.fetch = async (input) => {
    const url = String(input);
    if (url.includes('status.json')) {
      return Response.json({
        goal_filter: 'g',
        attention_queue: {
          items: [{
            goal_id: 'g',
            user_todos: {
              items: [{
                todo_id: 'todo_rep1',
                text: '审阅周报',
                status: 'open',
                task_class: 'user_action',
                action_kind: 'review_periodic_report',
                bound_agent: 'analyst',
              }],
              total_count: 1,
              open_count: 1,
              done_count: 0,
            },
            agent_todos: { items: [], total_count: 0, open_count: 0, done_count: 0 },
          }],
        },
        run_history: { goals: [{ id: 'g', coordination: { registered_agents: ['analyst'] } }] },
      });
    }
    if (url.includes('/api/chat/report-reviews/todo_rep1')) {
      return Response.json({
        ok: true,
        goal_id: 'g',
        review: { todo_id: 'todo_rep1', bundle_sha256: SHA, title: '审阅周报', status: 'open', created_by: 'analyst', bound_agent: 'analyst' },
        todo: { todo_id: 'todo_rep1', status: 'open' },
        artifacts: [{ artifact_id: 'md', renderer_id: 'markdown_v0', renderer_kind: 'markdown', content: '# Deep linked markdown' }],
      });
    }
    if (url.includes('/api/chat/report-reviews?goal_id=g')) {
      return Response.json({
        ok: true,
        items: [{ todo_id: 'todo_rep1', bundle_sha256: SHA, title: '审阅周报', status: 'open', created_by: 'analyst', bound_agent: 'analyst' }],
        total: 1,
        next_cursor: null,
      });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  };
  try {
    const goal: LoopxGoal = { goalId: 'g', title: 'Report Goal', status: 'active', activationState: 'active', objective: null, parentId: null, agents: ['analyst'], registeredAgents: ['analyst'], lifecyclePhase: null, updatedAt: null };
    const thread = { id: 't1', status: 'idle', loopxInfo: { goalId: 'g', goalTitle: 'Report Goal' } } as Thread;
    await act(async () => {
      renderer = create(React.createElement(GoalDetails, {
        token: 'tok',
        goalId: 'g',
        goal,
        threads: [thread],
        section: 'tasks',
        onBrowseFiles() {},
      }));
      await tick();
    });
    const openBtn = renderer!.root.findByProps({ 'data-open-report': 'todo_rep1' });
    await act(async () => { openBtn.props.onClick(); await flush(); });
    assert.ok(renderer!.root.findByProps({ 'data-report-id': 'todo_rep1' }));
    assert.match(JSON.stringify(renderer!.toJSON()), /Deep linked markdown/);

    // Going back clears selectedReportId in GoalDetails so clicking the same task button again reopens the reader.
    const backBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.reports.back')))[0];
    await act(async () => { backBtn.props.onClick(); await flush(); });
    assert.equal(renderer!.root.findAllByProps({ 'data-report-id': 'todo_rep1' }).length, 0);

    await act(async () => { renderer!.root.findByProps({ 'data-open-report': 'todo_rep1' }).props.onClick(); await flush(); });
    assert.equal(renderer!.root.findAllByProps({ 'data-report-id': 'todo_rep1' }).length, 1);
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('GoalReports isolates revision feedback drafts across reports A and B', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  const previewNotes: { todoId: unknown; note: unknown }[] = [];

  globalThis.fetch = async (input, init) => {
    const url = String(input);
    const body = typeof init?.body === 'string' ? JSON.parse(init.body) as Record<string, unknown> : undefined;
    if (url.includes('/api/loopx/api/chat/report-reviews/todo_repA')) {
      return Response.json({
        ok: true,
        goal_id: 'g',
        review: { todo_id: 'todo_repA', bundle_sha256: 'a'.repeat(64), title: 'Report A', status: 'open', created_by: 'analyst', bound_agent: 'analyst' },
        todo: { todo_id: 'todo_repA', status: 'open' },
        artifacts: [{ artifact_id: 'md', renderer_id: 'markdown_v0', renderer_kind: 'markdown', content: '# Report A' }],
      });
    }
    if (url.includes('/api/loopx/api/chat/report-reviews/todo_repB')) {
      return Response.json({
        ok: true,
        goal_id: 'g',
        review: { todo_id: 'todo_repB', bundle_sha256: 'b'.repeat(64), title: 'Report B', status: 'open', created_by: 'analyst', bound_agent: 'analyst' },
        todo: { todo_id: 'todo_repB', status: 'open' },
        artifacts: [{ artifact_id: 'md', renderer_id: 'markdown_v0', renderer_kind: 'markdown', content: '# Report B' }],
      });
    }
    if (url.includes('/api/loopx/api/chat/report-reviews?goal_id=g')) {
      return Response.json({
        ok: true,
        items: [
          { todo_id: 'todo_repA', bundle_sha256: 'a'.repeat(64), title: 'Report A', status: 'open', created_by: 'analyst', bound_agent: 'analyst' },
          { todo_id: 'todo_repB', bundle_sha256: 'b'.repeat(64), title: 'Report B', status: 'open', created_by: 'analyst', bound_agent: 'analyst' },
        ],
        total: 2,
        next_cursor: null,
      });
    }
    if (url.endsWith('/api/loopx/api/actions/preview')) {
      const params = body?.normalized_parameters as Record<string, unknown>;
      previewNotes.push({ todoId: params.todo_id, note: params.note });
      return Response.json({ proposal: { proposal_id: 'p-b', action_kind: 'todo.update', summary: 'Reject', status: 'preview_ready', validation_evidence: [] } }, { status: 201 });
    }
    throw new Error(`Unexpected fetch: ${url}`);
  };

  try {
    await act(async () => {
      renderer = create(React.createElement(GoalReports, { token: 'tok', goalId: 'g', availableAgents: ['analyst'] }));
      await flush();
    });

    // Type draft feedback on Report A, return to list, and open Report B.
    await act(async () => { renderer!.root.findByProps({ 'data-report-row': 'todo_repA' }).props.onClick(); await flush(); });
    await act(async () => { renderer!.root.findByType('textarea').props.onChange({ target: { value: 'Only for Report A' } }); });
    const backBtn = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.reports.back')))[0];
    await act(async () => { backBtn.props.onClick(); });

    await act(async () => { renderer!.root.findByProps({ 'data-report-row': 'todo_repB' }).props.onClick(); await flush(); });
    assert.equal(renderer!.root.findByType('textarea').props.value, '', 'Report B must start with empty feedback draft');

    // Rejecting Report B with empty feedback must fail validation and never submit Report A's draft.
    const rejectBtnB = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.reports.action.reject')))[0];
    await act(async () => { rejectBtnB.props.onClick(); await flush(); });
    assert.equal(previewNotes.length, 0);
    assert.match(JSON.stringify(renderer!.root.findByProps({ role: 'alert' }).children), new RegExp(t('loopx.reports.feedbackRequired')));

    // Returning to Report A keeps A's own draft intact.
    const backBtnB = renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.reports.back')))[0];
    await act(async () => { backBtnB.props.onClick(); });
    await act(async () => { renderer!.root.findByProps({ 'data-report-row': 'todo_repA' }).props.onClick(); await flush(); });
    assert.equal(renderer!.root.findByType('textarea').props.value, 'Only for Report A');
  } finally {
    await act(async () => renderer?.unmount());
    globalThis.fetch = saved;
  }
});

test('linked report errors retain the exact target through retry and never substitute the list', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let mode: 'missing' | 'failure' | 'available' = 'missing';
  const reads: string[] = [];
  const target = { todo_id: 'todo_older', bundle_sha256: SHA, title: 'Older exact edition', status: 'open' };
  globalThis.fetch = async (input, init) => {
    assert.equal(init?.method ?? 'GET', 'GET');
    const url = String(input); reads.push(url);
    if (mode === 'failure') return Response.json({ error: 'Temporary unavailable' }, { status: 503 });
    if (url.includes('/report-reviews/todo_older')) return Response.json({ ok: true, goal_id: 'g', review: target,
      artifacts: [{ renderer_kind: 'markdown', content: '# Older exact edition' }] });
    return Response.json({ available: true, items: mode === 'available' ? [target] : [], total: mode === 'available' ? 1 : 0, next_cursor: null });
  };
  try {
    await act(async () => { renderer = create(React.createElement(GoalReports, { token: undefined, goalId: 'g', initialReportId: 'todo_older', readOnly: true })); await flush(); });
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
    assert.equal(renderer!.root.findAll(n => Boolean(n.props['data-report-row'])).length, 0);
    for (mode of ['failure', 'available'] as const) {
      await act(async () => { renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.reports.refresh')))[0].props.onClick(); await flush(); });
      assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, mode === 'failure' ? 1 : 0);
    }
    assert.equal(renderer!.root.findAllByProps({ 'data-report-id': 'todo_older' }).length, 1);
    assert.ok(reads.some(path => path.includes('/report-reviews/todo_older')));
  } finally { await act(async () => renderer?.unmount()); globalThis.fetch = saved; }
});

test('linked reports ignore old reads after selecting another Goal or an unavailable machine', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let release: (response: Response) => void = () => {};
  const reads: string[] = [];
  globalThis.fetch = async input => {
    const url = String(input); reads.push(url);
    if (url.includes('goal_id=old')) return new Promise<Response>(resolve => { release = resolve; });
    return Response.json({ available: true, items: [], total: 0, next_cursor: null });
  };
  try {
    await act(async () => { renderer = create(React.createElement(GoalReports, { token: undefined, goalId: 'old', initialReportId: 'todo_old', readOnly: true })); await flush(); });
    await act(async () => { renderer!.update(React.createElement(GoalReports, { token: undefined, goalId: 'new', initialReportId: 'todo_new', machineAvailable: false, readOnly: true })); await flush(); });
    await act(async () => { release(Response.json({ available: true, items: [{ todo_id: 'todo_old', title: 'Old', bundle_sha256: SHA }], total: 1, next_cursor: null })); await flush(); });
    assert.equal(reads.length, 1, 'unavailable machine does not issue a replacement read');
    assert.equal(renderer!.root.findAllByProps({ 'data-report-id': 'todo_old' }).length, 0);
    assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
  } finally { await act(async () => renderer?.unmount()); globalThis.fetch = saved; }
});

test('an exact link stays busy across pages and ignores unrelated callback renders', async () => {
  const saved = globalThis.fetch;
  let renderer: ReactTestRenderer | undefined;
  let release: (response: Response) => void = () => {};
  const reads: string[] = [];
  globalThis.fetch = async input => {
    const url = String(input); reads.push(url);
    if (url.includes('cursor=next')) return new Promise<Response>(resolve => { release = resolve; });
    return Response.json({ available: true, items: [], total: 1, next_cursor: 'next' });
  };
  try {
    await act(async () => { renderer = create(React.createElement(GoalReports, { token: undefined, goalId: 'g', initialReportId: 'todo_old', readOnly: true, onSelectReport: () => {} })); await flush(); });
    await act(async () => { renderer!.update(React.createElement(GoalReports, { token: undefined, goalId: 'g', initialReportId: 'todo_old', readOnly: true, onSelectReport: () => {} })); await flush(); });
    assert.equal(reads.length, 2, 'callback identity must not restart target lookup');
    assert.equal(renderer!.root.findByProps({ 'data-goal-reports': 'g' }).props['aria-busy'], true);
    assert.equal(renderer!.root.findAll(n => n.type === 'button' && n.children.includes(t('loopx.reports.refresh')))[0].props.disabled, true);
    await act(async () => { release(Response.json({ error: 'Later page unavailable' }, { status: 503 })); await flush(); });
    const alert = renderer!.root.findByProps({ role: 'alert' });
    assert.ok(alert.children.join('').includes('Later page unavailable'));
    assert.ok(!alert.children.includes(t('loopx.reports.linkUnavailable')), 'a failed page does not prove that the target is missing');
    assert.equal(renderer!.root.findAll(n => Boolean(n.props['data-report-row'])).length, 0);
  } finally { await act(async () => renderer?.unmount()); globalThis.fetch = saved; }
});
