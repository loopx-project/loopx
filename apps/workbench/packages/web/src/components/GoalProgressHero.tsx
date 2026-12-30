/**
 * Calm spatial Goal Trajectory & Distance Hero for Goal Overview:
 * communicates current progress, remaining distance, and the target finish line at a glance,
 * strictly backed by `deriveGoalDistance` without inventing synthetic percentages.
 */
import { t } from '../i18n';
import type { AcceptanceTreeView, Contract, Observation } from '../loopx/acceptance';
import type { LoopxGoalDetail } from '../loopx/goal-detail';
import {
  deriveGoalDistance,
  type GoalDistanceBasis,
  type GoalDistanceBlocker,
  type GoalDistanceSummary,
} from '../loopx/goal-progress';
import type { LoopxGoal } from '../loopx/status';

export interface GoalProgressHeroProps {
  detail: LoopxGoalDetail;
  goal?: LoopxGoal;
  tree?: AcceptanceTreeView | null;
  observation?: Observation | null;
  treeContract?: Contract;
  /** Suppresses duplicating the target objective line when an outer sidebar header already renders it. */
  hideObjective?: boolean;
  /** Suppresses duplicating the status word when an outer sidebar header already renders it. */
  statusLabel?: string | null;
  onOpenAcceptance?: () => void;
  onOpenTasks?: () => void;
}

function basisLabel(basis: GoalDistanceBasis): string {
  switch (basis) {
    case 'acceptance_gates':
      return t('loopx.distance.basis.gates');
    case 'acceptance_checks':
      return t('loopx.distance.basis.checks');
    case 'acceptance_outcomes':
      return t('loopx.distance.basis.outcomes');
    case 'todos':
      return t('loopx.distance.basis.todos');
    case 'unmeasured':
      return t('loopx.distance.basis.unmeasured');
  }
}

function blockerLabel(blocker: GoalDistanceBlocker): string {
  switch (blocker.kind) {
    case 'owner_gate':
      return t('loopx.distance.blocker.ownerGate');
    case 'failed_checks':
      return t('loopx.distance.blocker.failedChecks', blocker.count);
    case 'user_todos':
      return t('loopx.distance.blocker.userTodos', blocker.count);
    case 'gaps':
      return t('loopx.distance.blocker.gaps', blocker.count);
    case 'unverified_checks':
      return t('loopx.distance.blocker.unverifiedChecks', blocker.count);
    case 'agent_todos':
      return t('loopx.distance.blocker.agentTodos', blocker.count);
  }
}

function headlineText(summary: GoalDistanceSummary): string {
  if (summary.basis === 'unmeasured') {
    const first = summary.blockers[0];
    if (first?.kind === 'owner_gate') return t('loopx.distance.headline.awaitingOwner');
    if (first?.kind === 'failed_checks') return t('loopx.distance.headline.failedChecks', first.count);
    if (first?.kind === 'gaps') return t('loopx.distance.headline.gaps', first.count);
    if (summary.incompleteState) return t('loopx.distance.headline.blocked');
    return t('loopx.distance.headline.unmeasured');
  }
  if (summary.reached) {
    return t('loopx.distance.headline.reached');
  }
  const first = summary.blockers[0];
  if (first?.kind === 'owner_gate') {
    return t('loopx.distance.headline.awaitingOwner');
  }
  if (first?.kind === 'failed_checks') {
    return t('loopx.distance.headline.failedChecks', first.count);
  }
  if (summary.remainingCount !== null && summary.remainingCount > 0) {
    if (summary.basis === 'todos') {
      return t('loopx.distance.headline.remainingTodos', summary.remainingCount);
    }
    return t('loopx.distance.headline.remainingChecks', summary.remainingCount);
  }
  if (first?.kind === 'gaps') {
    return t('loopx.distance.headline.gaps', first.count);
  }
  if (first?.kind === 'user_todos') {
    return t('loopx.distance.headline.remainingTodos', first.count);
  }
  if (first?.kind === 'agent_todos') {
    return t('loopx.distance.headline.remainingTodos', first.count);
  }
  return t('loopx.distance.headline.blocked');
}

function currentPinLabel(summary: GoalDistanceSummary): string {
  if (summary.reached) return t('loopx.distance.pin.reached');
  if (summary.completed !== null && summary.total !== null) {
    if (summary.completed === 0) return t('loopx.distance.pin.started', summary.total);
    return t('loopx.distance.pin.fraction', summary.completed, summary.total);
  }
  return t('loopx.distance.pin.unmeasured');
}

export function GoalProgressHero({
  detail,
  goal,
  tree = null,
  treeContract,
  observation = null,
  hideObjective = false,
  statusLabel = null,
  onOpenAcceptance,
  onOpenTasks,
}: GoalProgressHeroProps) {
  const summary = deriveGoalDistance({ detail, goal, tree, observation, treeContract });
  const barPct = summary.barPercent;
  const pinLeft =
    barPct === null
      ? null
      : barPct === 0
        ? '8px'
        : barPct === 100
          ? 'calc(100% - 8px)'
          : `${barPct}%`;
  const calloutLeft =
    barPct === null ? null : `clamp(52px, ${barPct}%, calc(100% - 52px))`;

  const handleBlockerClick = (blocker: GoalDistanceBlocker) => {
    if (blocker.targetSection === 'acceptance') {
      onOpenAcceptance?.();
    } else {
      onOpenTasks?.();
    }
  };

  const canNavigate = (blocker: GoalDistanceBlocker) =>
    blocker.targetSection === 'acceptance' ? Boolean(onOpenAcceptance) : Boolean(onOpenTasks);

  return (
    <section
      className={`goal-distance-hero is-${summary.tone}`}
      data-testid="goal-distance-hero"
      data-basis={summary.basis}
      data-reached={summary.reached ? 'true' : 'false'}
      aria-label={t('loopx.distance.kicker')}
    >
      <div className="goal-distance-head">
        <div className="goal-distance-title-col">
          <div className="goal-distance-kicker">
            <span>{t('loopx.distance.kicker')}</span>
            <span className="goal-distance-basis">{basisLabel(summary.basis)}</span>
            {statusLabel && <span className="goal-distance-status">{statusLabel}</span>}
            {summary.observedLiveTurns > 0 && (
              <span className="goal-distance-live" data-testid="goal-distance-live">
                <span className="goal-distance-live-dot" aria-hidden="true" />
                {t('loopx.distance.liveTurns', summary.observedLiveTurns)}
              </span>
            )}
          </div>
          <h3 className="goal-distance-headline" data-testid="goal-distance-headline">
            {headlineText(summary)}
          </h3>
        </div>

        <div className="goal-distance-stat" data-testid="goal-distance-stat">
          {summary.percent !== null ? (
            <>
              <span className="goal-distance-pct">{summary.percent}%</span>
              <span className="goal-distance-frac">
                {summary.completed}/{summary.total}
              </span>
            </>
          ) : (
            <span className="goal-distance-unmeasured">{t('loopx.distance.unmeasuredShort')}</span>
          )}
        </div>
      </div>

      {/* Spatial Distance Ruler: [Start] ━━━● [Current] ┈┈┈ [Remaining Gap] ┈┈┈◎ [Target] */}
      <div className="goal-distance-ruler">
        {calloutLeft !== null && (
          <div className="goal-distance-pin-row">
            <span
              className="goal-distance-pin-callout"
              style={{ left: calloutLeft }}
              data-testid="goal-distance-pin-label"
            >
              {currentPinLabel(summary)}
            </span>
          </div>
        )}

        <div
          className="goal-distance-track-wrap"
          role="progressbar"
          aria-label={t('loopx.distance.kicker')}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={barPct ?? undefined}
          aria-valuetext={
            summary.percent !== null
              ? `${summary.percent}% (${summary.completed}/${summary.total})`
              : t('loopx.distance.unmeasuredShort')
          }
        >
          <div className="goal-distance-rail">
            {barPct !== null && (
              <div
                className="goal-distance-fill"
                style={{ width: `${barPct}%` }}
                data-testid="goal-distance-fill"
              />
            )}
          </div>
          {pinLeft !== null && (
            <span
              className="goal-distance-pin"
              style={{ left: pinLeft }}
              aria-hidden="true"
            />
          )}
          <span
            className={`goal-distance-target-flag${summary.reached ? ' is-reached' : ''}`}
            aria-hidden="true"
          />
        </div>

        <div className="goal-distance-captions">
          <span className="goal-distance-cap-start">{t('loopx.distance.start')}</span>
          <span className="goal-distance-cap-target">{t('loopx.distance.targetEnd')}</span>
        </div>
      </div>

      {(summary.blockers.length > 0 || (!hideObjective && summary.targetText)) && (
        <div className="goal-distance-facts">
          {summary.blockers.length > 0 && (
            <div className="goal-distance-fact-row">
              <span className="goal-distance-fact-key is-gap">
                {t('loopx.distance.remainingLabel')}
              </span>
              <div className="goal-distance-chips">
                {summary.blockers.map((blocker) => {
                  const hot =
                    blocker.kind === 'owner_gate' ||
                    blocker.kind === 'failed_checks' ||
                    blocker.kind === 'user_todos' ||
                    blocker.kind === 'gaps';
                  const cls = `goal-distance-chip${hot ? ' is-hot' : ''}`;
                  return canNavigate(blocker) ? (
                    <button
                      key={blocker.id}
                      type="button"
                      className={cls}
                      data-testid={`goal-distance-blocker-${blocker.kind}`}
                      onClick={() => handleBlockerClick(blocker)}
                    >
                      {blockerLabel(blocker)}
                    </button>
                  ) : (
                    <span
                      key={blocker.id}
                      className={cls}
                      data-testid={`goal-distance-blocker-${blocker.kind}`}
                    >
                      {blockerLabel(blocker)}
                    </span>
                  );
                })}
              </div>
            </div>
          )}

          {!hideObjective && summary.targetText && (
            <div className="goal-distance-fact-row">
              <span className="goal-distance-fact-key">{t('loopx.distance.targetLabel')}</span>
              <p className="goal-distance-target-text goal-detail-objective" title={summary.targetText}>
                {summary.targetText}
              </p>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
