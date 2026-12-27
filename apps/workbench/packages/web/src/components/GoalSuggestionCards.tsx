import { useEffect, useRef, useState } from 'react';
import { t, type MessageKey } from '../i18n';
import {
  decideGoalSuggestion,
  fetchGoalSuggestions,
  splitBeforeAfterSpec,
  svgToDataUrl,
  type GoalSuggestionsSnapshot,
  type SuggestionCardDecision,
  type SuggestionProposal,
  type SuggestionSourceKind,
  type SuggestionTargetLayer,
} from '../loopx/goal-suggestions';
import { Dialog } from './Dialog';
import { IconAlertTriangle, IconCheckCircle } from './icons';

export type SuggestionCardsLayout = 'gallery' | 'focus';

const SOURCE_LABELS: Record<SuggestionSourceKind, MessageKey> = {
  trajectory_friction: 'a2ui.suggestions.source.trajectory_friction',
  metric: 'a2ui.suggestions.source.metric',
  community: 'a2ui.suggestions.source.community',
  oss_teardown: 'a2ui.suggestions.source.oss_teardown',
  doc_registry: 'a2ui.suggestions.source.doc_registry',
  acceptance: 'a2ui.suggestions.source.acceptance',
};

const LAYER_LABELS: Record<SuggestionTargetLayer, MessageKey> = {
  root_cause_fix: 'a2ui.suggestions.layer.root_cause_fix',
  product_capability: 'a2ui.suggestions.layer.product_capability',
  automated_check: 'a2ui.suggestions.layer.automated_check',
  workflow_rule: 'a2ui.suggestions.layer.workflow_rule',
};

function makeOperationId(proposalId: string, decision: SuggestionCardDecision): string {
  const rand = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID()
    : `${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
  return `sug_${decision}_${proposalId}_${rand}`.slice(0, 120);
}

function DraftVisualCanvas({ item }: { item: SuggestionProposal }) {
  const preview = item.draft.visualPreview;
  if (preview?.format === 'inline_svg_safe') {
    return (
      <img
        className="gs-sug-svg"
        src={svgToDataUrl(preview.payload)}
        alt={preview.title || item.title}
        loading="lazy"
      />
    );
  }
  if (preview?.format === 'before_after_spec') {
    const { before, after } = splitBeforeAfterSpec(preview.payload);
    return (
      <div className="gs-sug-compare">
        <div className="gs-sug-pane" data-side="before">
          <span className="gs-sug-pane-tag">{t('a2ui.suggestions.before')}</span>
          <span>{before}</span>
        </div>
        {after && (
          <div className="gs-sug-pane" data-side="after">
            <span className="gs-sug-pane-tag">{t('a2ui.suggestions.after')}</span>
            <span>{after}</span>
          </div>
        )}
      </div>
    );
  }
  return (
    <div className="gs-sug-blueprint">
      <span className="gs-sug-pane-tag">{t(LAYER_LABELS[item.targetLayer])}</span>
      <span>{item.proposedSolution}</span>
      {item.draft.affectedArtifacts.length > 0 && (
        <div className="gs-sug-files">
          {item.draft.affectedArtifacts.slice(0, 2).map(path => (
            <code key={path}>{path}</code>
          ))}
        </div>
      )}
    </div>
  );
}

export function GoalSuggestionCards({
  goalId,
  token,
  writable,
  disabled = false,
  onAdopted,
}: {
  goalId: string;
  token?: string;
  writable: boolean;
  disabled?: boolean;
  onAdopted?: (todoId: string | null) => void;
}) {
  const [snapshot, setSnapshot] = useState<GoalSuggestionsSnapshot | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<{ ok: boolean; text: string } | null>(null);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [layout, setLayout] = useState<SuggestionCardsLayout>('gallery');
  const [focusedId, setFocusedId] = useState<string | null>(null);
  const [drawerId, setDrawerId] = useState<string | null>(null);
  const [reloadSeq, setReloadSeq] = useState(0);
  // Preserve identical operation_id across retries of an unconfirmed write so Core replays idempotently.
  const pendingOps = useRef<Map<string, string>>(new Map());

  useEffect(() => {
    if (disabled || !goalId) {
      setSnapshot(null);
      setLoadError(null);
      return;
    }
    const controller = new AbortController();
    setLoadError(null);
    void fetchGoalSuggestions(goalId, token, controller.signal).then(
      next => {
        if (!controller.signal.aborted) setSnapshot(next);
      },
      err => {
        if (!controller.signal.aborted) {
          setLoadError(err instanceof Error ? err.message : String(err));
        }
      },
    );
    return () => controller.abort();
  }, [goalId, token, disabled, reloadSeq]);

  const active = snapshot?.activeProposals ?? [];
  const rejectedCount = snapshot?.rejectedCount ?? 0;

  if (!loadError && !actionNotice && active.length === 0 && rejectedCount === 0) {
    return null;
  }

  const primaryFocusId = focusedId && active.some(item => item.proposalId === focusedId)
    ? focusedId
    : active[0]?.proposalId ?? null;
  const drawerProposal = drawerId ? active.find(item => item.proposalId === drawerId) ?? null : null;

  async function act(proposalId: string, decision: SuggestionCardDecision) {
    if (!snapshot || busyKey) return;
    const opKey = `${proposalId}:${decision}`;
    const operationId = pendingOps.current.get(opKey) ?? makeOperationId(proposalId, decision);
    pendingOps.current.set(opKey, operationId);
    setBusyKey(opKey);
    setActionNotice(null);
    try {
      const result = await decideGoalSuggestion({
        goalId,
        token,
        proposalId,
        decision,
        operationId,
        expectedProviderRevision: snapshot.providerRevision,
        currentSnapshot: snapshot,
      });
      if (!result.confirmed) {
        setActionNotice({
          ok: false,
          text: result.error && result.error !== 'Readback did not confirm suggestion decision'
            ? `${t('a2ui.suggestions.readbackUnconfirmed')} (${result.error})`
            : t('a2ui.suggestions.readbackUnconfirmed'),
        });
        return;
      }
      pendingOps.current.delete(opKey);
      setSnapshot(result.snapshot);
      if (drawerId === proposalId) setDrawerId(null);
      if (decision === 'adopt' && result.adoptedTodoId) {
        setActionNotice({ ok: true, text: t('a2ui.suggestions.adoptedToast', result.adoptedTodoId) });
        onAdopted?.(result.adoptedTodoId);
      }
    } finally {
      setBusyKey(null);
    }
  }

  return (
    <section className="gs-sug" data-testid="goal-suggestion-cards" aria-label={t('a2ui.suggestions.title')}>
      {active.length > 0 && (
        <div className="gs-sug-head">
          <div className="gs-sug-heading">
            <h2>{t('a2ui.suggestions.title')}</h2>
            <span className="gs-sug-count">{active.length}</span>
          </div>
          {active.length > 1 && (
            <div className="gs-sug-layouts" role="group" aria-label={t('a2ui.suggestions.title')}>
              <button
                type="button"
                className="gs-sug-layout-btn"
                data-testid="goal-suggestions-layout-gallery"
                aria-pressed={layout === 'gallery'}
                onClick={() => setLayout('gallery')}
              >
                {t('a2ui.suggestions.layoutGallery')}
              </button>
              <button
                type="button"
                className="gs-sug-layout-btn"
                data-testid="goal-suggestions-layout-focus"
                aria-pressed={layout === 'focus'}
                onClick={() => setLayout('focus')}
              >
                {t('a2ui.suggestions.layoutFocus')}
              </button>
            </div>
          )}
        </div>
      )}

      {loadError && (
        <div className="gs-outcome" role="alert" data-testid="goal-suggestions-load-error">
          <IconAlertTriangle size={14} />
          <span>{loadError}</span>
          <button type="button" className="ghost" onClick={() => setReloadSeq(n => n + 1)}>
            {t('common.retry')}
          </button>
        </div>
      )}

      {rejectedCount > 0 && (
        <p className="gs-outcome" role="alert" data-testid="goal-suggestions-schema-refused">
          <IconAlertTriangle size={14} />
          <span>{t('a2ui.suggestions.invalidSkipped', rejectedCount)}</span>
        </p>
      )}

      {actionNotice && (
        <p
          className="gs-outcome"
          data-ok={actionNotice.ok || undefined}
          role={actionNotice.ok ? 'status' : 'alert'}
          data-testid="goal-suggestions-action-notice"
        >
          {actionNotice.ok ? <IconCheckCircle size={14} /> : <IconAlertTriangle size={14} />}
          <span>{actionNotice.text}</span>
        </p>
      )}

      {active.length > 0 && (
        <div className="gs-sug-grid" data-layout={layout} data-testid="goal-suggestions-grid">
          {active.map(item => {
            const compact = layout === 'focus' && item.proposalId !== primaryFocusId;
            const freq = item.frequencyCount != null && item.frequencyCount > 0
              ? item.sampleHumanTurns != null && item.sampleHumanTurns > 0
                ? t('a2ui.suggestions.frequencyWithTurns', item.frequencyCount, item.sampleHumanTurns)
                : t('a2ui.suggestions.frequencyCount', item.frequencyCount)
              : null;
            if (compact) {
              return (
                <article
                  key={item.proposalId}
                  className="gs-sug-card"
                  data-compact="true"
                  data-proposal-id={item.proposalId}
                >
                  <div className="gs-sug-meta">
                    <span className="gs-sug-pill">{t(SOURCE_LABELS[item.sourceKind])}</span>
                    <strong className="gs-sug-title">{item.title}</strong>
                    {freq && <span>{freq}</span>}
                  </div>
                  <div className="gs-sug-actions">
                    <button
                      type="button"
                      className="ghost"
                      data-testid={`sug-focus-${item.proposalId}`}
                      onClick={() => setFocusedId(item.proposalId)}
                    >
                      {t('a2ui.suggestions.expand')}
                    </button>
                    {writable && (
                      <button
                        type="button"
                        className="primary"
                        disabled={busyKey !== null}
                        data-testid={`sug-adopt-${item.proposalId}`}
                        onClick={() => void act(item.proposalId, 'adopt')}
                      >
                        {t('a2ui.suggestions.adopt')}
                      </button>
                    )}
                  </div>
                </article>
              );
            }
            return (
              <article
                key={item.proposalId}
                className="gs-sug-card"
                data-proposal-id={item.proposalId}
              >
                <button
                  type="button"
                  className="gs-sug-visual"
                  data-testid={`sug-visual-${item.proposalId}`}
                  aria-label={`${t('a2ui.suggestions.fullDraft')} · ${item.title}`}
                  onClick={() => setDrawerId(item.proposalId)}
                >
                  <DraftVisualCanvas item={item} />
                </button>
                <div className="gs-sug-meta">
                  <span className="gs-sug-pill">{t(SOURCE_LABELS[item.sourceKind])}</span>
                  <span className="gs-sug-pill">{t(LAYER_LABELS[item.targetLayer])}</span>
                  {freq && <span>{freq}</span>}
                </div>
                <h3 className="gs-sug-title">{item.title}</h3>
                <p className="gs-sug-root">
                  {t('a2ui.suggestions.rootCausePrefix')}
                  {item.rootCause}
                </p>
                <div className="gs-sug-actions">
                  {writable && (
                    <button
                      type="button"
                      className="primary"
                      disabled={busyKey !== null}
                      data-testid={`sug-adopt-${item.proposalId}`}
                      onClick={() => void act(item.proposalId, 'adopt')}
                    >
                      {t('a2ui.suggestions.adopt')}
                    </button>
                  )}
                  <button
                    type="button"
                    className="ghost"
                    data-testid={`sug-draft-${item.proposalId}`}
                    onClick={() => setDrawerId(item.proposalId)}
                  >
                    {t('a2ui.suggestions.fullDraft')}
                  </button>
                  {writable && (
                    <>
                      <span className="gs-sug-spacer" />
                      <button
                        type="button"
                        className="ghost"
                        disabled={busyKey !== null}
                        data-testid={`sug-defer-${item.proposalId}`}
                        onClick={() => void act(item.proposalId, 'defer')}
                      >
                        {t('a2ui.suggestions.defer')}
                      </button>
                      <button
                        type="button"
                        className="ghost"
                        disabled={busyKey !== null}
                        data-testid={`sug-dismiss-${item.proposalId}`}
                        onClick={() => void act(item.proposalId, 'dismiss')}
                      >
                        {t('a2ui.suggestions.dismiss')}
                      </button>
                    </>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      )}

      {drawerProposal && (
        <Dialog
          title={drawerProposal.title}
          className="gs-sug-dialog"
          confirmLabel={writable ? t('a2ui.suggestions.adopt') : t('common.close')}
          hideCancel={!writable}
          confirmDisabled={busyKey !== null}
          onConfirm={() => {
            if (writable) void act(drawerProposal.proposalId, 'adopt');
            else setDrawerId(null);
          }}
          onCancel={() => setDrawerId(null)}
        >
          <div className="gs-sug-drawer" data-testid="goal-suggestion-drawer">
            <div className="gs-sug-drawer-visual">
              <DraftVisualCanvas item={drawerProposal} />
            </div>
            <dl className="gs-sug-dl">
              <div>
                <dt>{t('a2ui.suggestions.fieldProblem')}</dt>
                <dd>{drawerProposal.problemSummary}</dd>
              </div>
              <div>
                <dt>{t('a2ui.suggestions.fieldRootCause')}</dt>
                <dd>{drawerProposal.rootCause}</dd>
              </div>
              <div>
                <dt>{t('a2ui.suggestions.fieldSolution')}</dt>
                <dd>{drawerProposal.proposedSolution}</dd>
              </div>
              {drawerProposal.draft.affectedArtifacts.length > 0 && (
                <div>
                  <dt>{t('a2ui.suggestions.fieldArtifacts')}</dt>
                  <dd className="gs-sug-files">
                    {drawerProposal.draft.affectedArtifacts.map(path => (
                      <code key={path}>{path}</code>
                    ))}
                  </dd>
                </div>
              )}
              <div>
                <dt>{t('a2ui.suggestions.fieldVerification')}</dt>
                <dd>{drawerProposal.draft.verificationPlan}</dd>
              </div>
              <div>
                <dt>{t('a2ui.suggestions.fieldFalsification')}</dt>
                <dd>{drawerProposal.draft.falsificationCriterion}</dd>
              </div>
            </dl>
          </div>
        </Dialog>
      )}
    </section>
  );
}
