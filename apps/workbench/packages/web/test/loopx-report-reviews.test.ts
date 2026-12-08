import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  buildReportRevisionNote,
  fetchReportPreviewLink,
  fetchReportReviews,
  parseReportReviewPage,
  readReportReview,
  reportRejectMutationKind,
  reportMarkdownDownload,
  type ReportReviewDetail,
  selectReportActorAgent,
  type ReportReviewRow,
} from '../src/loopx/report-reviews';

const ROW: ReportReviewRow = {
  todoId: 'todo_r1',
  bundleSha256: 'a'.repeat(64),
  title: '每周进展战报',
  status: 'open',
  createdBy: 'analyst',
  boundAgent: 'analyst',
  createdAt: '2026-12-04T10:00:00Z',
  updatedAt: '2026-12-04T10:05:00Z',
  completedAt: null,
  supersededBy: null,
};

test('Markdown download preserves the read edition verbatim without changing review state', () => {
  const detail: ReportReviewDetail = {
    goalId: 'g', row: { ...ROW }, note: null, sourceSessionId: null, generationId: null,
    documentTitle: '../Café : weekly.exe', htmlArtifact: null,
    feedbackRouteAvailable: false, stewardFeedback: null,
    markdownArtifact: { artifactId: 'md', rendererId: 'markdown_v0', rendererKind: 'markdown',
      content: '# Café\r\n\r\n未接受 · 0 USD\n', contentDigest: null },
  };
  const before = structuredClone(detail);
  const saved = reportMarkdownDownload(detail)!;
  assert.equal(saved.text, detail.markdownArtifact!.content);
  assert.equal(saved.name, 'report-Café-weekly-exe-aaaaaaaaaaaa.md');
  assert.deepEqual(detail, before);
  assert.equal(reportMarkdownDownload({ ...detail, markdownArtifact: null }), null);
  const newer = reportMarkdownDownload({ ...detail, row: { ...ROW, bundleSha256: 'b'.repeat(64) },
    markdownArtifact: { ...detail.markdownArtifact!, content: '# Revised' } })!;
  assert.notEqual(newer.name, saved.name);
  assert.equal(newer.text, '# Revised');
  assert.ok(reportMarkdownDownload({ ...detail, documentTitle: 'x'.repeat(1000) })!.name.length < 110);
});

test('parseReportReviewPage handles canonical_authority_required and paginated lists', () => {
  const unavailable = parseReportReviewPage({
    ok: true,
    available: false,
    reason_code: 'canonical_authority_required',
    items: [],
    total: 0,
    next_cursor: null,
  });
  assert.equal(unavailable.available, false);
  assert.equal(unavailable.reasonCode, 'canonical_authority_required');

  const page = parseReportReviewPage({
    ok: true,
    items: [
      {
        todo_id: ROW.todoId,
        bundle_sha256: ROW.bundleSha256,
        title: ROW.title,
        status: 'open',
        created_by: 'analyst',
        bound_agent: 'analyst',
        updated_at: ROW.updatedAt,
      },
    ],
    total: 1,
    next_cursor: 'cur:1',
  });
  assert.equal(page.available, true);
  assert.equal(page.items.length, 1);
  assert.equal(page.items[0].todoId, 'todo_r1');
  assert.equal(page.nextCursor, 'cur:1');
});

test('readReportReview fails closed (409) when goal_id, todo_id, or bundle_sha256 drifts', async () => {
  const saved = globalThis.fetch;
  let drift = false;
  globalThis.fetch = async (input) => {
    const url = String(input);
    if (url.includes('/api/chat/report-reviews/todo_r1?goal_id=goal-1')) {
      return Response.json({
        ok: true,
        goal_id: 'goal-1',
        review: {
          todo_id: ROW.todoId,
          bundle_sha256: drift ? 'b'.repeat(64) : ROW.bundleSha256,
          title: ROW.title,
          status: 'open',
          created_by: 'analyst',
          bound_agent: 'analyst',
        },
        todo: { note: '[打回修改] 补充指标来源' },
        artifacts: [
          { artifact_id: 'html', renderer_id: 'html_artifact_v0', renderer_kind: 'html', content: '<h1>HTML</h1>' },
          { artifact_id: 'md', renderer_id: 'markdown_v0', renderer_kind: 'markdown', content: '# Markdown' },
        ],
        generation_id: 'report_generation:123',
        source_session_id: 'a'.repeat(32),
      });
    }
    throw new Error(`Unexpected URL: ${url}`);
  };
  try {
    const detail = await readReportReview('tok', 'goal-1', ROW);
    assert.equal(detail.htmlArtifact?.content, '<h1>HTML</h1>');
    assert.equal(detail.markdownArtifact?.content, '# Markdown');
    assert.equal(detail.note, '[打回修改] 补充指标来源');

    drift = true;
    await assert.rejects(
      () => readReportReview('tok', 'goal-1', ROW),
      (err: unknown) => Boolean(err && typeof err === 'object' && 'status' in err && (err as { status: number }).status === 409),
    );
  } finally {
    globalThis.fetch = saved;
  }
});

test('fetchReportPreviewLink & actor/revision helpers match Core contract', async () => {
  const saved = globalThis.fetch;
  globalThis.fetch = async (input) => {
    const url = String(input);
    if (url.includes('/api/loopx/report-preview-link?goal_id=goal-1&todo_id=todo_r1')) {
      return Response.json({ url: 'http://127.0.0.1:4174/api/loopx/report-preview/goal-1/todo_r1' });
    }
    if (url.includes('/api/loopx/api/chat/report-reviews?goal_id=goal-1')) {
      return Response.json({ ok: true, items: [], total: 0, next_cursor: null });
    }
    throw new Error(`Unexpected URL: ${url}`);
  };
  try {
    const link = await fetchReportPreviewLink('tok', 'goal-1', 'todo_r1');
    assert.equal(link.url, 'http://127.0.0.1:4174/api/loopx/report-preview/goal-1/todo_r1');
    const emptyPage = await fetchReportReviews('tok', 'goal-1');
    assert.equal(emptyPage.items.length, 0);
  } finally {
    globalThis.fetch = saved;
  }

  assert.equal(selectReportActorAgent({ boundAgent: 'worker-a', createdBy: 'worker-b' }, ['worker-c']), 'worker-a');
  assert.equal(selectReportActorAgent({ boundAgent: null, createdBy: 'worker-b' }, ['worker-c']), 'worker-b');
  assert.equal(selectReportActorAgent({ boundAgent: null, createdBy: null }, ['worker-c']), 'worker-c');
  assert.equal(buildReportRevisionNote('  补充基线对比  ', '[打回修改]'), '[打回修改] 补充基线对比');
  assert.equal(buildReportRevisionNote('[打回修改] 已有前缀', '[打回修改]'), '[打回修改] 已有前缀');
  assert.equal(reportRejectMutationKind('open'), 'edit');
  assert.equal(reportRejectMutationKind('done'), 'resume');
});
