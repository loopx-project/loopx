import { useContext, useEffect, useRef, useState } from 'react';
import { formatDateTime, t } from '../i18n';
import { getLoopxHostId } from '../loopx/host-url';
import { randomUuid } from '../random-id';
import {
  applyRequestControl,
  fetchConversationRequestInventory,
  fetchRequestControl,
  projectConversationRequestEpisode,
  RequestControlApiError,
  type ConversationRequestInventory,
  type ConversationRequestRow,
  type RequestBrief,
  type RequestControlRoute,
  type RequestControlView,
} from '../loopx/correction-episodes';
import type { OriginalConversation } from '../loopx/original-conversations';
import { GoalItemActions } from './GoalItemActions';
import { L1CorrectionEpisodeBar } from './L1CorrectionEpisodeBar';
import { ManagedHandoffOwner } from './ManagedExecutorHandoff';

const splitLines = (value: string) => value.split('\n').map(line => line.trim()).filter(Boolean);

function RequestControlDrawer({
  token,
  route,
  readOnly,
  onMutated,
}: {
  token: string;
  route: RequestControlRoute;
  readOnly: boolean;
  onMutated: () => void;
}) {
  const [view, setView] = useState<RequestControlView | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [draft, setDraft] = useState<RequestBrief | null>(null);
  const [reason, setReason] = useState('');
  const generation = useRef(0);

  const load = async () => {
    const gen = ++generation.current;
    setLoading(true);
    setError(null);
    try {
      const next = await fetchRequestControl(token, route);
      if (gen === generation.current) setView(next);
    } catch {
      if (gen === generation.current) {
        setView(null);
        setError(t('loopx.correction.controlUnavailable'));
      }
    } finally {
      if (gen === generation.current) setLoading(false);
    }
  };

  useEffect(() => {
    setDraft(null);
    setReason('');
    setNotice(null);
    void load();
    return () => { generation.current++; };
  }, [token, route.goalId, route.goalInstanceId, route.agentId, route.requestId, route.sessionId, route.turnId]);

  async function submit(operation: 'revise' | 'cancel' | 'recover') {
    if (readOnly || busy || (operation !== 'recover' && !view)) return;
    const gen = ++generation.current;
    setBusy(true);
    setError(null);
    setNotice(null);
    const parameters: Record<string, unknown> = operation === 'recover'
      ? {}
      : {
        operation_id: `request-${operation}-${randomUuid()}`,
        expected_revision: view!.revision,
        expected_digest: view!.revisionDigest,
        reason: operation === 'cancel'
          ? t('loopx.correction.defaultCancelReason')
          : reason.trim() || t('loopx.correction.defaultReviseReason'),
        ...(operation === 'revise' && draft ? { brief: draft } : {}),
      };
    try {
      if (operation !== 'recover') {
        await applyRequestControl(token, route, operation, parameters, false);
        if (gen !== generation.current) return;
      }
      const applied = await applyRequestControl(token, route, operation, parameters, true);
      if (gen !== generation.current) return;
      if (applied.view) setView(applied.view);
      if (!applied.ok || !applied.view) {
        setError(applied.readbackErrors[0] ?? t('loopx.correction.outcomeUnknown'));
        return;
      }
      setDraft(null);
      setReason('');
      setNotice(
        operation === 'revise'
          ? t('loopx.correction.revisedSaved', applied.view.revision)
          : operation === 'cancel'
            ? t('loopx.correction.cancelledSaved')
            : t('loopx.correction.recoveredSaved'),
      );
      onMutated();
    } catch (cause) {
      if (gen !== generation.current) return;
      if (cause instanceof RequestControlApiError && cause.errorCode === 'request_basis_changed') {
        setDraft(null);
        setBusy(false);
        await load();
        setError(t('loopx.correction.staleReloaded'));
        return;
      } else {
        setError(t('loopx.correction.outcomeUnknown'));
      }
    } finally {
      if (gen === generation.current) setBusy(false);
    }
  }

  if (loading && !view) return <p role="status">{t('common.loading')}</p>;
  return (
    <div className="l1-control-drawer" data-l1-control={route.requestId}>
      {view && (
        <p className="l1-control-meta">
          {t('loopx.returns.revision', view.revision)} · {view.controlState}
          {view.assessment ? ` · ${view.assessment.decision}` : ''}
        </p>
      )}
      {notice && <p className="goal-task-run-receipt" role="status">{notice}</p>}
      {error && <p className="goal-failure" role="alert">{error}</p>}
      <div className="l1-episode-actions">
        <button type="button" className="goal-task-btn" disabled={busy} onClick={() => void load()}>
          {t('loopx.goal.refresh')}
        </button>
        {!readOnly && view && !view.cancellation && !draft && (
          <button
            type="button"
            className="goal-task-btn"
            disabled={busy}
            onClick={() => { setDraft(structuredClone(view.brief)); setReason(''); setError(null); }}
          >
            {t('loopx.correction.reviseBrief')}
          </button>
        )}
        {!readOnly && view && !view.cancellation && (
          <button type="button" className="goal-task-btn" disabled={busy} onClick={() => void submit('cancel')}>
            {t('loopx.correction.cancelRequest')}
          </button>
        )}
        {!readOnly && view?.activeReservation && (
          <button type="button" className="goal-task-btn" disabled={busy} onClick={() => void submit('recover')}>
            {t('loopx.correction.recoverEffect')}
          </button>
        )}
      </div>
      {!readOnly && draft && (
        <form
          className="l1-revise-form"
          onSubmit={event => {
            event.preventDefault();
            void submit('revise');
          }}
        >
          <label className="goal-task-field">
            {t('loopx.correction.fieldPurpose')}
            <input
              required
              disabled={busy}
              value={draft.purpose}
              onChange={event => setDraft({ ...draft, purpose: event.target.value })}
            />
          </label>
          <label className="goal-task-field">
            {t('loopx.correction.fieldContext')}
            <textarea
              required
              rows={2}
              disabled={busy}
              value={draft.context}
              onChange={event => setDraft({ ...draft, context: event.target.value })}
            />
          </label>
          <label className="goal-task-field">
            {t('loopx.correction.fieldAcceptance')}
            <textarea
              required
              rows={2}
              disabled={busy}
              value={draft.acceptance.join('\n')}
              onChange={event => setDraft({ ...draft, acceptance: splitLines(event.target.value) })}
            />
          </label>
          <label className="goal-task-field">
            {t('loopx.correction.fieldReason')}
            <input
              disabled={busy}
              value={reason}
              onChange={event => setReason(event.target.value)}
            />
          </label>
          <div className="l1-episode-actions">
            <button type="submit" className="goal-task-btn is-primary" disabled={busy || !draft.purpose.trim()}>
              {busy ? t('common.loading') : t('loopx.correction.saveRevision')}
            </button>
            <button type="button" className="goal-task-btn" disabled={busy} onClick={() => setDraft(null)}>
              {t('common.cancel')}
            </button>
          </div>
        </form>
      )}
    </div>
  );
}

function ConversationEpisodeCard({
  row,
  target,
  token,
  readOnly,
  onMutated,
}: {
  row: ConversationRequestRow;
  target: OriginalConversation;
  token: string;
  readOnly: boolean;
  onMutated: () => void;
}) {
  const actions = useContext(GoalItemActions);
  const [expanded, setExpanded] = useState(false);
  const controlRoute: RequestControlRoute | null = target.instance
    ? {
      goalId: row.goalId,
      goalInstanceId: target.instance,
      agentId: row.agentId,
      requestId: row.requestId,
      sessionId: row.sourceSessionId,
      turnId: row.sourceTurnId,
    }
    : null;
  const episode = projectConversationRequestEpisode(
    {
      requestId: row.requestId,
      goalId: row.goalId,
      goalInstanceId: target.instance,
      agentId: row.agentId,
      sourceSessionId: row.sourceSessionId,
      sourceTurnId: row.sourceTurnId,
      unfinished: row.unfinished,
      controlState: row.controlState,
      requestRevision: row.requestRevision,
      readStatus: row.readStatus,
      decision: row.decision,
      decisionReason: row.decisionReason,
      sourceQuestion: row.sourceQuestion,
      purpose: row.brief?.purpose ?? null,
      warnings: row.warnings,
      linkedTodoCount: row.linkedTodos.length,
      evidenceCount: row.evidenceRefs.length,
      lastEventAt: row.lastEventAt,
      returns: row.returns,
    },
    {
      localOwner: true,
      readOnly,
      canDiscuss: Boolean(actions?.discuss),
      hasControlRoute: Boolean(controlRoute),
    },
  );

  return (
    <article className="l1-episode-card" data-l1-conversation-request={row.requestId}>
      <header className="l1-episode-card-head">
        <strong>{row.agentId}</strong>
        <code title={row.requestId}>{episode.shortId}</code>
        {row.lastEventAt && Number.isFinite(Date.parse(row.lastEventAt)) && (
          <time dateTime={row.lastEventAt}>{formatDateTime(row.lastEventAt)}</time>
        )}
      </header>
      {episode.challenge.purpose && <p className="l1-episode-purpose">{episode.challenge.purpose}</p>}
      <L1CorrectionEpisodeBar episode={episode} onDiscuss={actions?.discuss} />
      {episode.hasWarnings && <p className="goal-failure">{t('loopx.returns.warning')}</p>}
      <details
        className="l1-episode-details"
        open={expanded}
        onToggle={event => setExpanded(event.currentTarget.open)}
      >
        <summary>{t('loopx.correction.inspectAndControl')}</summary>
        {expanded && (
          <div className="l1-episode-detail-body">
            {row.brief && (
              <>
                {row.brief.context && <p className="l1-episode-context">{row.brief.context}</p>}
                {row.brief.acceptance.length > 0 && (
                  <ul className="l1-episode-list">
                    {row.brief.acceptance.map((item, idx) => <li key={idx}>{item}</li>)}
                  </ul>
                )}
              </>
            )}
            {row.linkedTodos.length > 0 && (
              <p className="l1-control-meta">
                {t('loopx.correction.linkedWork', row.linkedTodos.length)}
              </p>
            )}
            {controlRoute ? (
              <RequestControlDrawer
                token={token}
                route={controlRoute}
                readOnly={readOnly}
                onMutated={onMutated}
              />
            ) : (
              <p className="l1-control-meta">{t('loopx.correction.historicalReadOnly')}</p>
            )}
          </div>
        )}
      </details>
    </article>
  );
}

/**
 * On-demand Original Conversation L1 Correction Episodes disclosure.
 * Remains collapsed until opened, strictly local-owner scoped, and hides all
 * mutating controls when `readOnly` is true.
 */
export function OriginalCorrectionEpisodes({
  target,
  token,
  readOnly = false,
}: {
  target: OriginalConversation;
  token?: string;
  readOnly?: boolean;
}) {
  const localOwner = useContext(ManagedHandoffOwner) && !getLoopxHostId();
  const [open, setOpen] = useState(false);
  const [history, setHistory] = useState(false);
  const [search, setSearch] = useState('');
  const [reloadNonce, setReloadNonce] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);
  const [inventory, setInventory] = useState<ConversationRequestInventory | null>(null);

  useEffect(() => {
    setOpen(false);
    setInventory(null);
    setError(false);
    setSearch('');
  }, [target.sessionId]);

  useEffect(() => {
    if (!open || !localOwner || !token) return;
    const controller = new AbortController();
    setLoading(true);
    setError(false);
    void fetchConversationRequestInventory(token, target.sessionId, {
      history,
      search,
      includeWork: true,
      signal: controller.signal,
    }).then(
      data => {
        if (!controller.signal.aborted) setInventory(data);
      },
      () => {
        if (!controller.signal.aborted) {
          setInventory(null);
          setError(true);
        }
      },
    ).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [open, localOwner, token, target.sessionId, history, search, reloadNonce]);

  if (!localOwner || !token) return null;

  return (
    <details
      className="original-task original-corrections"
      data-testid="original-correction-episodes"
      open={open}
      onToggle={event => setOpen(event.currentTarget.open)}
    >
      <summary>
        {t('loopx.correction.title')}
        {inventory && inventory.pendingCount > 0 ? ` · ${inventory.pendingCount}` : ''}
      </summary>
      {open && (
        <div className="l1-episodes-panel">
          <div className="l1-episodes-toolbar">
            <div className="goal-tasks-filters" role="group" aria-label={t('loopx.correction.filterLabel')}>
              <button type="button" aria-pressed={!history} onClick={() => setHistory(false)}>
                {t('loopx.correction.filterUnfinished')}
              </button>
              <button type="button" aria-pressed={history} onClick={() => setHistory(true)}>
                {t('loopx.correction.filterHistory')}
              </button>
            </div>
            <input
              type="search"
              className="l1-episodes-search"
              maxLength={200}
              value={search}
              placeholder={t('loopx.correction.searchPlaceholder')}
              aria-label={t('loopx.correction.searchPlaceholder')}
              onChange={event => setSearch(event.target.value)}
            />
            <button type="button" className="goal-task-btn" disabled={loading} onClick={() => setReloadNonce(n => n + 1)}>
              {t('loopx.returns.reload')}
            </button>
          </div>
          {loading && !inventory && <p role="status">{t('common.loading')}</p>}
          {error && (
            <div className="goal-todo-inspector-links" role="alert">
              {t('loopx.correction.loadFailed')}
              <button type="button" className="goal-task-btn" onClick={() => setReloadNonce(n => n + 1)}>
                {t('common.retry')}
              </button>
            </div>
          )}
          {inventory?.partial && (
            <p className="goal-failure" role="status">{t('loopx.returns.partial')}</p>
          )}
          {inventory && !inventory.rows.length && !inventory.partial && (
            <p role="status">{t('loopx.correction.empty')}</p>
          )}
          {inventory?.rows.map(row => (
            <ConversationEpisodeCard
              key={row.requestId}
              row={row}
              target={target}
              token={token}
              readOnly={readOnly}
              onMutated={() => setReloadNonce(n => n + 1)}
            />
          ))}
        </div>
      )}
    </details>
  );
}
