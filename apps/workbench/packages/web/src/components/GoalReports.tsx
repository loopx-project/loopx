import { useCallback, useEffect, useRef, useState } from 'react';
import Markdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { formatDateTime, t } from '../i18n';
import { ReportSchedule } from './ReportSchedule';
import { downloadBlob } from '../images';
import { ActionError } from '../loopx/actions';
import { getLoopxHostId } from '../loopx/host-url';
import { goalOverviewHash } from '../loopx/goal-navigation';
import {
  buildReportRevisionNote,
  fetchReportPreviewLink,
  fetchReportReviews,
  readReportReview,
  reportMarkdownDownload,
  reportRejectMutationKind,
  selectReportActorAgent,
  sendStewardReportFeedback,
  type ReportReviewDetail,
  type ReportReviewPage,
  type ReportReviewRow,
} from '../loopx/report-reviews';
import { executeTodoMutationOneClick } from '../loopx/tasks';

type ViewMode = 'html' | 'markdown';

function reportStatusLabel(status: string): string {
  return status === 'done' ? t('loopx.reports.status.accepted') : t('loopx.reports.status.pending');
}

function reportDraftKey(goalId: string, row: { todoId: string; bundleSha256: string }): string {
  return `${goalId}:${row.todoId}:${row.bundleSha256}`;
}

function reportTimestamp(row: ReportReviewRow): string | null {
  const value = row.completedAt ?? row.updatedAt ?? row.createdAt;
  return value && Number.isFinite(Date.parse(value)) ? formatDateTime(value) : null;
}

/** Async HTML report review reader & decision panel inside GoalDetails. */
export function GoalReports({
  token,
  goalId,
  readOnly = false,
  machineAvailable = true,
  availableAgents = [],
  initialReportId = null,
  onSelectReport,
  onChanged,
}: {
  token: string | undefined;
  goalId: string;
  readOnly?: boolean;
  machineAvailable?: boolean;
  availableAgents?: readonly string[];
  initialReportId?: string | null;
  onSelectReport?: (todoId: string | null) => void;
  onChanged?: () => void;
}) {
  const [page, setPage] = useState<ReportReviewPage | null>(null);
  const [detail, setDetail] = useState<ReportReviewDetail | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [previewFallbackNotice, setPreviewFallbackNotice] = useState(false);
  const [viewMode, setViewMode] = useState<ViewMode>('html');
  const [viewedIds, setViewedIds] = useState<Record<string, boolean>>({});
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [downloadError, setDownloadError] = useState(false);

  const [feedbackByKey, setFeedbackByKey] = useState<Record<string, string>>({});
  const [sentFeedback, setSentFeedback] = useState<{ key: string; text: string } | null>(null);
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const activeDraftKey = detail ? reportDraftKey(goalId, detail.row) : null;
  const feedback = activeDraftKey ? (feedbackByKey[activeDraftKey] ?? '') : '';

  const hostId = getLoopxHostId();
  const [reload, setReload] = useState(0);
  const selectionCallback = useRef(onSelectReport);
  selectionCallback.current = onSelectReport;
  const generation = useRef(0);
  const autoOpenedId = useRef<string | null>(null);

  const openReport = useCallback(async (row: ReportReviewRow, isCurrent?: () => boolean) => {
    const tokenGen = ++generation.current;
    const stillCurrent = () => tokenGen === generation.current && getLoopxHostId() === hostId
      && machineAvailable && (!isCurrent || isCurrent());
    setBusy(true);
    setError(null);
    setDownloadError(false);
    setActionError(null);
    setPreviewUrl(null);
    setPreviewFallbackNotice(false);
    try {
      const read = await readReportReview(token, goalId, row);
      if (!stillCurrent()) return;
      let nextPreviewUrl: string | null = null;
      let nextMode: ViewMode = read.htmlArtifact ? 'html' : 'markdown';
      let fallbackNotice = false;
      if (read.htmlArtifact) {
        try {
          const link = await fetchReportPreviewLink(token, goalId, row.todoId);
          if (!stillCurrent()) return;
          nextPreviewUrl = link.url;
        } catch (cause) {
          if (!stillCurrent()) return;
          if (cause instanceof ActionError && cause.status === 503 && read.markdownArtifact) {
            nextMode = 'markdown';
            fallbackNotice = true;
          } else if (read.markdownArtifact) {
            nextMode = 'markdown';
            fallbackNotice = true;
          } else {
            throw cause;
          }
        }
      }
      if (!stillCurrent()) return;
      setDetail(read);
      setPreviewUrl(nextPreviewUrl);
      setViewMode(nextMode);
      setPreviewFallbackNotice(fallbackNotice);
      // Local passive session marker only; reading never calls Core mutation.
      const viewedKey = reportDraftKey(goalId, read.row);
      setViewedIds(prev => (prev[viewedKey] ? prev : { ...prev, [viewedKey]: true }));
      if (!isCurrent) selectionCallback.current?.(row.todoId);
    } catch (cause) {
      if (!stillCurrent()) return;
      const msg = cause instanceof ActionError && cause.status === 409
        ? t('loopx.reports.editionChanged')
        : `${t('loopx.reports.loadFailed')} ${cause instanceof Error ? cause.message : String(cause)}`;
      setError(msg);
    } finally {
      if (stillCurrent()) setBusy(false);
    }
  }, [token, goalId, hostId, machineAvailable]);

  const loadList = useCallback(async (cursor?: string, append = false, keepBusy = false) => {
    const tokenGen = ++generation.current;
    const stillCurrent = () => tokenGen === generation.current && getLoopxHostId() === hostId && machineAvailable;
    setBusy(true);
    setError(null);
    if (!append) setDetail(null);
    try {
      const next = await fetchReportReviews(token, goalId, cursor);
      if (!stillCurrent()) return;
      setPage(prev => (
        append && prev
          ? { ...next, items: [...prev.items, ...next.items] }
          : next
      ));
      return next;
    } catch (cause) {
      if (!stillCurrent()) return undefined;
      if (!append) setPage(null);
      setError(`${t('loopx.reports.loadFailed')} ${cause instanceof Error ? cause.message : String(cause)}`);
      return undefined;
    } finally {
      if (stillCurrent() && !keepBusy) setBusy(false);
    }
  }, [token, goalId, hostId, machineAvailable]);

  useEffect(() => {
    autoOpenedId.current = null;
    setPage(null);
    setDetail(null);
    setDownloadError(false);
    setActionError(null);
    setPreviewUrl(null);
    setError(null);
    if (!machineAvailable) {
      generation.current++;
      setBusy(false);
      setError(t('loopx.reports.machineUnavailable'));
      return;
    }
    let active = true;
    void (async () => {
      try {
        const first = await loadList(undefined, false, Boolean(initialReportId));
        if (!active || !first || !first.available || !initialReportId) return;
        let match = first.items.find(item => item.todoId === initialReportId);
        let cursor = first.nextCursor;
        while (!match && cursor && active) {
          const more = await loadList(cursor, true, true);
          if (!active || !more || !more.available) return;
          match = more.items.find(item => item.todoId === initialReportId);
          cursor = more.nextCursor;
        }
        if (active && match && autoOpenedId.current !== initialReportId) {
          autoOpenedId.current = initialReportId;
          await openReport(match, () => active);
        } else if (active && getLoopxHostId() === hostId) {
          setError(t('loopx.reports.linkUnavailable'));
        }
      } finally {
        if (active && getLoopxHostId() === hostId) setBusy(false);
      }
    })();
    return () => {
      active = false;
      generation.current++;
    };
  }, [goalId, initialReportId, hostId, machineAvailable, reload, loadList, openReport]);

  useEffect(() => {
    setFeedbackByKey({});
    setViewedIds({});
  }, [goalId, hostId]);

  const closeReader = () => {
    generation.current++;
    setBusy(false);
    setError(null);
    setDownloadError(false);
    autoOpenedId.current = null;
    setDetail(null);
    setPreviewUrl(null);
    setPreviewFallbackNotice(false);
    setActionError(null);
    selectionCallback.current?.(null);
  };

  const copyWorkbenchLink = async (todoId: string) => {
    const hash = goalOverviewHash(goalId, 'reports', todoId);
    const fullUrl = typeof window !== 'undefined' && window.location?.origin
      ? `${window.location.origin}${window.location.pathname}${window.location.search}${hash}`
      : hash;
    try {
      if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(fullUrl);
      }
      setCopiedId(todoId);
      setTimeout(() => setCopiedId(cur => (cur === todoId ? null : cur)), 2000);
    } catch {
      setCopiedId(todoId);
    }
  };

  const canReview = Boolean(detail && !readOnly && detail.row.status !== 'done');
  const canSendFeedback = Boolean(token && detail?.stewardFeedback && !detail.row.supersededBy);

  const submitStewardFeedback = async () => {
    if (!detail || !canSendFeedback || !activeDraftKey || !feedback.trim() || actionBusy) return;
    setActionBusy(true);
    setActionError(null);
    try {
      await sendStewardReportFeedback(token, detail, feedback);
      setSentFeedback({key: activeDraftKey, text: feedback.trim()});
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setActionBusy(false);
    }
  };

  const submitDecision = async (kind: 'accept' | 'reject') => {
    if (!detail || readOnly) return;
    setActionError(null);
    const actor = selectReportActorAgent(detail.row, availableAgents);
    if (!actor) {
      setActionError(t('loopx.reports.actorMissing'));
      return;
    }
    const draftKey = reportDraftKey(goalId, detail.row);
    const currentFeedback = feedbackByKey[draftKey] ?? '';
    const note = kind === 'reject' ? buildReportRevisionNote(currentFeedback, t('loopx.reports.rejectPrefix')) : undefined;
    if (kind === 'reject' && !currentFeedback.trim()) {
      setActionError(t('loopx.reports.feedbackRequired'));
      return;
    }
    setActionBusy(true);
    try {
      const mutationKind = kind === 'accept' ? 'complete' : reportRejectMutationKind(detail.row.status);
      const summary = kind === 'accept'
        ? `${t('loopx.reports.summary.accept')}: ${detail.row.title}`
        : `${t('loopx.reports.summary.reject')}: ${detail.row.title}`;
      const applied = await executeTodoMutationOneClick(token, {
        goalId,
        todoId: detail.row.todoId,
        role: 'user',
        taskClass: 'user_action',
        kind: mutationKind,
        summary,
        agentId: actor,
        ...(note ? { note } : {}),
      });
      if (applied.error || applied.status === 'failed' || applied.status === 'stale' || applied.status === 'gated') {
        setActionError(applied.error ?? t('loopx.reports.editionChanged'));
        return;
      }
      if (kind === 'reject') {
        setFeedbackByKey(prev => {
          const next = { ...prev };
          delete next[draftKey];
          return next;
        });
      }
      const refreshedList = await fetchReportReviews(token, goalId);
      setPage(refreshedList);
      const updatedRow = refreshedList.items.find(item => item.todoId === detail.row.todoId) ?? detail.row;
      const refreshedDetail = await readReportReview(token, goalId, updatedRow);
      setDetail(refreshedDetail);
      onChanged?.();
    } catch (cause) {
      setActionError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setActionBusy(false);
    }
  };

  return (
    <div className="goal-reports" data-goal-reports={goalId} aria-busy={busy || actionBusy}>
      <div className="goal-acceptance-head">
        <h2>{t('loopx.reports.title')}</h2>
        <button type="button" className="ghost" disabled={busy || actionBusy || !machineAvailable} onClick={() => { setBusy(true); setReload(value => value + 1); }}>
          {t('loopx.reports.refresh')}
        </button>
      </div>

      <ReportSchedule key={`${goalId}:${token ?? ""}`} token={token} goalId={goalId} readOnly={readOnly} machineAvailable={machineAvailable} />

      {busy && !detail ? <p role="status" className="goal-acceptance-note">{t('loopx.reports.loading')}</p> : null}
      {error ? <p role="alert" className="goal-failure">{error}</p> : null}
      {initialReportId && !detail && !busy ? (
        <button type="button" className="ghost" onClick={closeReader}>{t('loopx.reports.back')}</button>
      ) : null}

      {page && !page.available ? (
        <p className="goal-empty" role="status">{t('loopx.reports.authorityUnavailable')}</p>
      ) : null}

      {detail ? (
        <div className="goal-report-reader" data-report-id={detail.row.todoId}>
          <div className="goal-report-toolbar">
            <button type="button" className="ghost" onClick={closeReader}>
              {t('loopx.reports.back')}
            </button>
            <div className="goal-report-toolbar-actions">
              {detail.goalId === goalId && detail.markdownArtifact ? (
                <button type="button" className="goal-task-btn" disabled={busy || actionBusy} onClick={() => {
                  setDownloadError(false);
                  try {
                    const file = reportMarkdownDownload(detail);
                    if (file) downloadBlob(new Blob([file.text], { type: 'text/markdown;charset=utf-8' }), file.name);
                  } catch {
                    setDownloadError(true);
                  }
                }}>{t('loopx.reports.downloadMarkdown')}</button>
              ) : null}
              {detail.htmlArtifact && previewUrl ? (
                <>
                  <button
                    type="button"
                    className={`goal-task-btn${viewMode === 'html' ? ' is-primary' : ''}`}
                    aria-pressed={viewMode === 'html'}
                    onClick={() => setViewMode('html')}
                  >
                    {t('loopx.reports.mode.html')}
                  </button>
                  {detail.markdownArtifact ? (
                    <button
                      type="button"
                      className={`goal-task-btn${viewMode === 'markdown' ? ' is-primary' : ''}`}
                      aria-pressed={viewMode === 'markdown'}
                      onClick={() => setViewMode('markdown')}
                    >
                      {t('loopx.reports.mode.markdown')}
                    </button>
                  ) : null}
                  <a
                    className="goal-task-btn"
                    href={previewUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    {t('loopx.reports.openWindow')}
                  </a>
                </>
              ) : null}
              <button type="button" className="goal-task-btn" onClick={() => void copyWorkbenchLink(detail.row.todoId)}>
                {copiedId === detail.row.todoId ? t('loopx.reports.copiedLink') : t('loopx.reports.copyLink')}
              </button>
            </div>
          </div>

          <div className="goal-report-header">
            {downloadError ? <p className="goal-failure" role="alert">{t('loopx.reports.downloadFailed')}</p> : null}
            <h3>{detail.row.title}</h3>
            <div className="goal-report-badges">
              <span
                className={`goal-report-pill ${detail.row.status === 'done' ? 'is-accepted' : 'is-pending'}`}
                data-report-status={detail.row.status}
              >
                {reportStatusLabel(detail.row.status)}
              </span>
              {viewedIds[reportDraftKey(goalId, detail.row)] ? (
                <span className="goal-report-pill is-viewed" data-report-viewed="true">
                  {t('loopx.reports.status.viewed')}
                </span>
              ) : null}
              {(detail.row.createdBy ?? detail.row.boundAgent) ? (
                <span className="goal-report-meta">
                  {t('loopx.reports.producer', (detail.row.createdBy ?? detail.row.boundAgent)!)}
                </span>
              ) : null}
              {reportTimestamp(detail.row) ? (
                <span className="goal-report-meta">{reportTimestamp(detail.row)}</span>
              ) : null}
            </div>
            {detail.note ? (
              <p className="goal-report-note" data-report-note="true">
                <strong>{t('loopx.reports.revisionNoteLabel')}:</strong> {detail.note}
              </p>
            ) : null}
          </div>

          {previewFallbackNotice ? (
            <p className="goal-acceptance-note" role="status">{t('loopx.reports.previewUnavailableFallback')}</p>
          ) : null}

          {viewMode === 'html' && previewUrl ? (
            <iframe
              className="goal-report-frame"
              title={detail.row.title}
              sandbox="allow-scripts allow-same-origin"
              src={previewUrl}
            />
          ) : detail.markdownArtifact ? (
            <div className="goal-files-markdown goal-report-markdown">
              <Markdown remarkPlugins={[remarkGfm]}>{detail.markdownArtifact.content}</Markdown>
            </div>
          ) : (
            <p className="goal-empty">{t('loopx.reports.noArtifact')}</p>
          )}

          {detail.row.status === 'done' ? (
            <p className="goal-acceptance-note" role="status">{t('loopx.reports.acceptedNotice')}</p>
          ) : readOnly && !canSendFeedback ? (
            <p className="goal-acceptance-note" role="status">{t('loopx.reports.readOnlyNotice')}</p>
          ) : null}
          {!detail.feedbackRouteAvailable ? (
            <p className="goal-acceptance-note" role="status">{t('loopx.reports.feedbackRouteUnavailable')}</p>
          ) : null}
          {canReview || canSendFeedback ? (
            <div className="goal-report-decisions" data-report-actions="true">
              <label className="goal-task-field">
                <span>{t('loopx.reports.feedbackLabel')}</span>
                <textarea
                  rows={2}
                  value={feedback}
                  placeholder={t('loopx.reports.feedbackPlaceholder')}
                  disabled={actionBusy}
                  onChange={e => {
                    if (!activeDraftKey) return;
                    const value = e.target.value;
                    setFeedbackByKey(prev => ({ ...prev, [activeDraftKey]: value }));
                    setActionError(null);
                  }}
                />
              </label>

              {actionError ? <p className="goal-failure" role="alert">{actionError}</p> : null}
              {sentFeedback?.key === activeDraftKey && sentFeedback.text === feedback.trim()
                ? <p className="goal-acceptance-note" role="status">{t('loopx.reports.feedbackAccepted')}</p> : null}

              <div className="goal-task-action-row">
                {canReview ? <>
                  <button
                    type="button"
                    className="goal-task-btn is-primary"
                    disabled={actionBusy}
                    onClick={() => void submitDecision('accept')}
                  >
                    {actionBusy ? t('loopx.reports.applying') : t('loopx.reports.action.accept')}
                  </button>
                  <button
                    type="button"
                    className="goal-task-btn"
                    disabled={actionBusy}
                    onClick={() => void submitDecision('reject')}
                  >
                    {actionBusy ? t('loopx.reports.applying') : t('loopx.reports.action.reject')}
                  </button>
                </> : null}
                {canSendFeedback ? <button type="button" className="goal-task-btn"
                  disabled={actionBusy || !feedback.trim() || (sentFeedback?.key === activeDraftKey && sentFeedback.text === feedback.trim())}
                  onClick={() => void submitStewardFeedback()}>{t('loopx.reports.sendStewardFeedback')}</button> : null}
              </div>
            </div>
          ) : null}
        </div>
      ) : page?.available && !initialReportId ? (
        <>
          {!busy && !page.items.length ? (
            <p className="goal-empty">{page.nextCursor ? t('loopx.reports.emptyPage') : t('loopx.reports.empty')}</p>
          ) : null}
          <ul className="goal-files-list goal-reports-list">
            {page.items.map(row => (
              <li key={row.todoId}>
                <button
                  type="button"
                  className="goal-files-row goal-report-row"
                  data-report-row={row.todoId}
                  disabled={busy}
                  onClick={() => void openReport(row)}
                >
                  <span className="goal-report-row-top">
                    <strong>{row.title}</strong>
                    <span className={`goal-report-pill ${row.status === 'done' ? 'is-accepted' : 'is-pending'}`}>
                      {reportStatusLabel(row.status)}
                    </span>
                  </span>
                  <small>
                    {(row.createdBy ?? row.boundAgent) ? <span>{t('loopx.reports.producer', (row.createdBy ?? row.boundAgent)!)}</span> : null}
                    {reportTimestamp(row) ? <span>{reportTimestamp(row)}</span> : null}
                    {viewedIds[row.todoId] ? <span className="goal-report-pill is-viewed">{t('loopx.reports.status.viewedShort')}</span> : null}
                  </small>
                </button>
              </li>
            ))}
            {page.nextCursor ? (
              <li>
                <button
                  type="button"
                  className="ghost"
                  disabled={busy}
                  onClick={() => void loadList(page.nextCursor!, true)}
                >
                  {t('loopx.reports.loadMore')}
                </button>
              </li>
            ) : null}
          </ul>
        </>
      ) : null}
    </div>
  );
}
