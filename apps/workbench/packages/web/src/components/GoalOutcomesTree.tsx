import { useMemo, useState } from 'react';
import { t } from '../i18n';
import {
  criterionStates,
  outcomesForTodo,
  prioritizeOutcomes,
  requirementVerificationLayer,
  summarizeOutcomeRequirements,
  type AcceptanceStatus,
  type Checks,
  type Outcome,
  type OutcomeRequirement,
  type VerificationLayer,
} from '../loopx/acceptance';
import { IconAlertTriangle, IconCheckCircle, IconChevron, IconSearch } from './icons';

export interface GoalOutcomesTreeProps {
  outcomes: readonly Outcome[];
  checks?: Checks | null;
  focusGateId?: string | null;
  /** Compact overview mode shows at most 3 prioritized open outcomes and collapses the rest. */
  compact?: boolean;
  onOpenAcceptance?: () => void;
  onOpenTask?: (todoId: string) => void;
}

const COMPACT_DEFAULT_ROWS = 3;

function layerChipTone(layer: VerificationLayer): AcceptanceStatus {
  if (layer === 'accepted') return 'accepted';
  if (layer === 'failed') return 'failed';
  if (layer === 'held') return 'held';
  if (layer === 'stale') return 'stale';
  if (layer === 'partial') return 'partial';
  return 'unverified';
}

function layerLabel(layer: VerificationLayer): string {
  switch (layer) {
    case 'accepted':
      return t('loopx.outcomes.layer.accepted');
    case 'agent_self_review':
      return t('loopx.outcomes.layer.agentSelfReview');
    case 'failed':
      return t('loopx.accept.status.failed');
    case 'held':
      return t('loopx.accept.status.held');
    case 'stale':
      return t('loopx.accept.status.stale');
    case 'partial':
      return t('loopx.accept.status.partial');
    case 'unverified':
      return t('loopx.outcomes.layer.unverified');
  }
}

function OutcomeRow({
  outcome,
  checkMap,
  focusGateId,
  onOpenTask,
}: {
  outcome: Outcome;
  checkMap: ReadonlyMap<string, AcceptanceStatus>;
  focusGateId?: string | null;
  onOpenTask?: (todoId: string) => void;
}) {
  const counts = useMemo(() => {
    let accepted = 0;
    let failed = 0;
    let selfReviewed = 0;
    let unverified = 0;
    for (const req of outcome.requirements) {
      const layer = requirementVerificationLayer(req, checkMap.get(req.id));
      if (layer === 'accepted') accepted += 1;
      else if (layer === 'failed') failed += 1;
      else if (layer === 'agent_self_review') selfReviewed += 1;
      else unverified += 1;
    }
    return { accepted, failed, selfReviewed, unverified, total: outcome.requirements.length };
  }, [outcome, checkMap]);

  const hasFocus = Boolean(focusGateId && outcome.requirements.some(req => req.id === focusGateId));
  const workItems = outcome.workItems ?? [];
  const linkedTodoIds = outcome.todoIds ?? [];

  const renderRequirement = (req: OutcomeRequirement) => {
    const layer = requirementVerificationLayer(req, checkMap.get(req.id));
    const chipTone = layerChipTone(layer);
    const refs = req.review?.evidenceRefs ?? [];
    const staleBasis = req.review?.basisCurrent === false;
    return (
      <li
        key={req.id}
        className="goal-outcome-req"
        data-layer={layer}
        tabIndex={req.id === focusGateId ? -1 : undefined}
      >
        <div className="goal-outcome-req-head">
          <span className={`goal-accept-chip is-${chipTone}`} data-verification-layer={layer}>
            {layerLabel(layer)}
          </span>
          {staleBasis && (
            <span className="goal-outcome-tag is-warn">{t('loopx.outcomes.historicalBasis')}</span>
          )}
          <span className="goal-outcome-req-text">{req.description}</span>
        </div>
        {req.review && (
          <div className="goal-outcome-review">
            <small className="goal-outcome-review-meta">
              {t(`loopx.accept.review.${req.review.conclusion}`)}
              {req.review.recordedForAgentId ? ` · ${req.review.recordedForAgentId}` : ''}
              {req.review.independentlyVerified === false ? ` · ${t('loopx.outcomes.notIndependentlyVerified')}` : ''}
            </small>
            {req.review.note && <p className="goal-outcome-review-note">{req.review.note}</p>}
            {refs.length > 0 && (
              <details className="acceptance-tree-tech goal-outcome-refs">
                <summary>{t('loopx.outcomes.evidenceRefs', refs.length)}</summary>
                <div className="acceptance-tree-tech-body">
                  {refs.map(ref => (
                    <code key={ref}>{ref}</code>
                  ))}
                </div>
              </details>
            )}
          </div>
        )}
      </li>
    );
  };

  return (
    <details
      className="goal-outcome-row"
      data-testid={`goal-outcome-${outcome.id}`}
      data-has-failed={counts.failed > 0 || undefined}
      open={hasFocus || undefined}
    >
      <summary className="goal-outcome-summary">
        <IconChevron size={13} />
        <span className="goal-outcome-title">{outcome.objective || outcome.id}</span>
        <span className="goal-outcome-badges">
          {outcome.ownerAgentId && <span className="goal-outcome-owner">{outcome.ownerAgentId}</span>}
          {counts.failed > 0 && (
            <span className="goal-accept-chip is-failed">{t('loopx.outcomes.countFailed', counts.failed)}</span>
          )}
          {counts.selfReviewed > 0 && (
            <span className="goal-outcome-tag">{t('loopx.outcomes.countSelfReview', counts.selfReviewed)}</span>
          )}
          {counts.unverified > 0 && (
            <span className="goal-accept-chip is-unverified">{t('loopx.outcomes.countUnverified', counts.unverified)}</span>
          )}
          {counts.accepted > 0 && (
            <span className="goal-accept-chip is-accepted">
              {t('loopx.outcomes.countAccepted', counts.accepted, counts.total)}
            </span>
          )}
        </span>
      </summary>
      <div className="goal-outcome-body">
        <ul className="goal-outcome-req-list">{outcome.requirements.map(renderRequirement)}</ul>
        <div className="goal-outcome-trace">
          <span className="goal-outcome-trace-label">{t('loopx.outcomes.linkedTasks')}</span>
          {workItems.length > 0 ? (
            <div className="goal-outcome-task-chips">
              {workItems.map(work => (
                onOpenTask ? (
                  <button
                    key={work.todoId}
                    type="button"
                    className="goal-outcome-task-chip"
                    onClick={() => onOpenTask(work.todoId)}
                  >
                    <code>{work.todoId}</code>
                    <span>{work.status}</span>
                  </button>
                ) : (
                  <span key={work.todoId} className="goal-outcome-task-chip">
                    <code>{work.todoId}</code>
                    <span>{work.status}</span>
                  </span>
                )
              ))}
            </div>
          ) : linkedTodoIds.length > 0 ? (
            <div className="goal-outcome-task-chips">
              {linkedTodoIds.map(id => (
                <span key={id} className="goal-outcome-task-chip">
                  <code>{id}</code>
                </span>
              ))}
            </div>
          ) : (
            <span className="goal-outcome-missing-link">{t('loopx.outcomes.noLinkedTask')}</span>
          )}
        </div>
      </div>
    </details>
  );
}

/**
 * Outcome-centric AcceptanceTree view:
 * - Shows requirement-state counts once at section level, explicitly separating independent
 *   acceptance from Agent self-review.
 * - Prioritizes failed, held, stale, and unverified outcomes first; verified outcomes fold by default.
 * - Each whole outcome body starts collapsed; expanding reveals requirements, evidence refs, owner,
 *   and linked Todos (or an honest missing-link state).
 */
export function GoalOutcomesTree({
  outcomes,
  checks = null,
  focusGateId = null,
  compact = false,
  onOpenAcceptance,
  onOpenTask,
}: GoalOutcomesTreeProps) {
  const [expandedAll, setExpandedAll] = useState(false);
  const [todoQuery, setTodoQuery] = useState('');

  const checkMap = useMemo(
    () => new Map(checks ? criterionStates(checks).map(c => [c.id, c.state]) : []),
    [checks],
  );
  const summary = useMemo(() => summarizeOutcomeRequirements(outcomes, checks), [outcomes, checks]);
  const ordered = useMemo(() => prioritizeOutcomes(outcomes, checks), [outcomes, checks]);

  const filtered = useMemo(() => {
    const q = todoQuery.trim();
    return q ? outcomesForTodo(ordered, q) : ordered;
  }, [ordered, todoQuery]);

  if (!outcomes.length) return null;

  const isAllAccepted = (outcome: Outcome) =>
    outcome.requirements.length > 0
    && outcome.requirements.every(req => (checkMap.get(req.id) ?? req.status) === 'accepted');

  const activeOutcomes = filtered.filter(o => !isAllAccepted(o));
  const verifiedOutcomes = filtered.filter(isAllAccepted);
  const visibleActive = compact && !expandedAll
    ? activeOutcomes.slice(0, COMPACT_DEFAULT_ROWS)
    : activeOutcomes;
  const hiddenActiveCount = activeOutcomes.length - visibleActive.length;

  return (
    <section
      className={`goal-outcomes-tree${compact ? ' is-compact' : ''}`}
      data-testid="goal-outcomes-tree"
      aria-label={t('loopx.outcomes.title')}
    >
      <div className="goal-outcomes-head">
        <div className="goal-outcomes-title-row">
          <h3 className="gs-title">{t('loopx.outcomes.title')}</h3>
          <span className="goal-outcomes-counts" data-testid="goal-outcomes-counts">
            {t('loopx.outcomes.summaryLine', summary.totalOutcomes, summary.totalRequirements)}
          </span>
        </div>
        <div className="goal-outcomes-pills">
          {summary.failed > 0 && (
            <span className="goal-accept-chip is-failed">
              <IconAlertTriangle size={12} />
              {t('loopx.outcomes.countFailed', summary.failed)}
            </span>
          )}
          {summary.unverified > 0 && (
            <span className="goal-accept-chip is-unverified">
              {t('loopx.outcomes.countUnverified', summary.unverified)}
            </span>
          )}
          {summary.agentSelfReportedMet > 0 && (
            <span className="goal-outcome-tag" data-testid="goal-outcomes-self-review-count">
              {t('loopx.outcomes.countSelfReview', summary.agentSelfReportedMet)}
            </span>
          )}
          {summary.accepted > 0 && (
            <span className="goal-accept-chip is-accepted">
              <IconCheckCircle size={12} />
              {t('loopx.outcomes.countAccepted', summary.accepted, summary.totalRequirements)}
            </span>
          )}
        </div>
      </div>

      <p className="goal-outcomes-note">{t('loopx.outcomes.verificationDistinction')}</p>

      {!compact && outcomes.length > 1 && (
        <div className="goal-outcomes-filter">
          <IconSearch size={14} />
          <input
            type="search"
            value={todoQuery}
            onChange={e => setTodoQuery(e.target.value)}
            placeholder={t('loopx.outcomes.filterByTodoPlaceholder')}
            aria-label={t('loopx.outcomes.filterByTodoLabel')}
            data-testid="goal-outcomes-todo-filter"
          />
          {todoQuery && (
            <button type="button" className="ghost" onClick={() => setTodoQuery('')}>
              {t('common.close')}
            </button>
          )}
        </div>
      )}

      {todoQuery.trim() && filtered.length === 0 ? (
        <p className="goal-outcomes-empty" data-testid="goal-outcomes-filter-empty">
          {t('loopx.outcomes.filterEmpty', todoQuery.trim())}
        </p>
      ) : (
        <>
          {visibleActive.length > 0 && (
            <div className="goal-outcomes-list" data-testid="goal-outcomes-active-list">
              {visibleActive.map(outcome => (
                <OutcomeRow
                  key={outcome.id}
                  outcome={outcome}
                  checkMap={checkMap}
                  focusGateId={focusGateId}
                  onOpenTask={onOpenTask}
                />
              ))}
            </div>
          )}

          {hiddenActiveCount > 0 && (
            <div className="goal-outcomes-footer">
              <button
                type="button"
                className="ghost"
                data-testid="goal-outcomes-show-all"
                onClick={() => setExpandedAll(true)}
              >
                {t('loopx.outcomes.showAll', activeOutcomes.length)}
              </button>
              {onOpenAcceptance && (
                <button type="button" className="ghost" onClick={onOpenAcceptance}>
                  {t('loopx.home.acceptance')}
                </button>
              )}
            </div>
          )}

          {verifiedOutcomes.length > 0 && (
            <details className="goal-outcomes-verified" data-testid="goal-outcomes-verified-group">
              <summary>
                <IconChevron size={13} />
                <span>{t('loopx.outcomes.verifiedGroup', verifiedOutcomes.length)}</span>
              </summary>
              <div className="goal-outcomes-list">
                {verifiedOutcomes.map(outcome => (
                  <OutcomeRow
                    key={outcome.id}
                    outcome={outcome}
                    checkMap={checkMap}
                    focusGateId={focusGateId}
                    onOpenTask={onOpenTask}
                  />
                ))}
              </div>
            </details>
          )}
        </>
      )}
    </section>
  );
}
