import { useState } from 'react';
import type { StewardLedgerItem } from '../api';
import { t } from '../i18n';
import {
  DEFAULT_VISIBLE_GOAL_STEWARDS,
  type StewardSidebarDispatchEntry,
  type StewardSidebarDispatchFilter,
  type StewardSidebarModel,
  type StewardSidebarNeedEntry,
} from '../loopx/steward-sidebar';
import { IconChevron, IconRefresh, IconSparkle } from './icons';
import './steward-sidebar.css';

export interface StewardSidebarProps {
  model: StewardSidebarModel;
  dispatchFilter: StewardSidebarDispatchFilter;
  onDispatchFilterChange: (next: StewardSidebarDispatchFilter) => void;
  goalsExpanded: boolean;
  onToggleGoalsExpanded: () => void;
  onOpenGlobalSteward: () => void;
  onOpenGoalSteward?: (goalId: string) => void;
  onSelectNeed: (entry: StewardSidebarNeedEntry) => void;
  onSelectDispatch: (entry: StewardSidebarDispatchEntry) => void;
  onOpenReviewLane?: () => void;
  onRetryCore?: () => void;
  onRetrySurface?: () => void;
}

export function StewardSidebar({
  model,
  dispatchFilter,
  onDispatchFilterChange,
  goalsExpanded,
  onToggleGoalsExpanded,
  onOpenGlobalSteward,
  onOpenGoalSteward,
  onSelectNeed,
  onSelectDispatch,
  onOpenReviewLane,
  onRetryCore,
  onRetrySurface,
}: StewardSidebarProps) {
  const globalLabel = t('sidebar.stewardNav.global');
  const showGlobalRow = model.showGlobalRow;
  const runningLabel = t('sidebar.stewardNav.filterRunning', model.runningCount);
  const reviewLabel = t('sidebar.stewardNav.filterReview', model.reviewCount);
  const blockedLabel = t('sidebar.stewardNav.filterBlocked', model.blockedCount);
  const showBlockedFilter = model.blockedCount > 0;
  const activeFilter: StewardSidebarDispatchFilter =
    dispatchFilter === 'blocked' && !showBlockedFilter ? 'all' : dispatchFilter;
  const hasFilterCounts =
    (model.runningCount ?? 0) > 0 || (model.reviewCount ?? 0) > 0 || showBlockedFilter;
  const showDispatchedList = model.filteredDispatched.length > 0;
  const showDispatchedEmpty = !showDispatchedList && model.dispatchedState === 'ready';
  const showGoalSection =
    showGlobalRow || model.shownGoals.length > 0 || model.corePending || Boolean(model.coreFailure);

  return (
    <nav className="ssb-root" data-testid="steward-sidebar" aria-label={t('sidebar.steward')}>
      {showGoalSection && (
        <section
          className="ssb-section"
          data-testid="steward-section-entry"
          aria-label={t('sidebar.stewardNav.entryTitle')}
        >
          <div className="ssb-head">
            <span className="ssb-head-left">{t('sidebar.stewardNav.entryTitle')}</span>
          </div>
          {showGlobalRow && (
            <button
              type="button"
              className={`ssb-row is-global${model.globalActive ? ' active' : ''}`}
              data-testid="steward-nav-global"
              aria-current={model.globalActive ? 'page' : undefined}
              onClick={onOpenGlobalSteward}
            >
              <span className="ssb-row-ico" aria-hidden="true">
                <IconSparkle size={14} />
              </span>
              <span className="ssb-row-title">{globalLabel}</span>
              {model.globalPendingCount > 0 && (
                <span
                  className="ssb-count-pill"
                  data-testid="steward-global-pending"
                  aria-label={t('sidebar.stewardNav.pendingAria', model.globalPendingCount)}
                >
                  {model.globalPendingCount}
                </span>
              )}
            </button>
          )}
          {model.shownGoals.map((goal) => (
            <button
              key={goal.goalId}
              type="button"
              className={`ssb-row${goal.active ? ' active' : ''}`}
              data-testid="steward-nav-goal"
              data-goal-id={goal.goalId}
              aria-current={goal.active ? 'page' : undefined}
              title={goal.title}
              disabled={!onOpenGoalSteward}
              onClick={() => onOpenGoalSteward?.(goal.goalId)}
            >
              <span className={`ssb-dot is-${goal.tone}`} aria-hidden="true" />
              <span className="ssb-row-title">{goal.title}</span>
              {goal.pendingCount > 0 && (
                <span
                  className="ssb-count-pill"
                  data-testid={`steward-goal-pending-${goal.goalId}`}
                  aria-label={t('sidebar.stewardNav.pendingAria', goal.pendingCount)}
                >
                  {goal.pendingCount}
                </span>
              )}
            </button>
          ))}
          {model.corePending && model.shownGoals.length === 0 && (
            <p className="ssb-quiet-note" role="status">
              {t('sidebar.loading')}
            </p>
          )}
          {model.coreFailure && (
            <p className="ssb-note-warn" role="alert" data-testid="steward-core-error">
              <span>{model.coreFailure}</span>
              {onRetryCore && (
                <button type="button" className="ssb-inline-retry" onClick={onRetryCore}>
                  <IconRefresh size={12} />
                  <span>{t('common.retry')}</span>
                </button>
              )}
            </p>
          )}
          {!model.isSearching && model.hiddenGoalCount > 0 && (
            <button
              type="button"
              className="ssb-disclosure"
              data-testid="steward-goals-toggle"
              aria-expanded={false}
              onClick={onToggleGoalsExpanded}
            >
              <IconChevron size={12} open={false} />
              <span>{t('sidebar.stewardNav.expandGoals', model.hiddenGoalCount)}</span>
            </button>
          )}
          {!model.isSearching && goalsExpanded && model.totalMatchingGoals > DEFAULT_VISIBLE_GOAL_STEWARDS && (
            <button
              type="button"
              className="ssb-disclosure"
              data-testid="steward-goals-toggle"
              aria-expanded={true}
              onClick={onToggleGoalsExpanded}
            >
              <IconChevron size={12} open={true} />
              <span>{t('sidebar.stewardNav.collapseGoals')}</span>
            </button>
          )}
        </section>
      )}

      <div className="ssb-divider" aria-hidden="true" />

      {model.needsYou.length > 0 && (
        <section
          className="ssb-section"
          data-testid="steward-section-needs"
          aria-label={t('sidebar.stewardNav.needsTitle')}
        >
          <div className="ssb-head">
            <span className="ssb-head-left ssb-head-waiting">
              <span className="ssb-dot is-waiting" aria-hidden="true" />
              <span>{t('sidebar.stewardNav.needsTitle')}</span>
              <span className="ssb-head-count">{model.needsYou.length}</span>
            </span>
          </div>
          {model.needsYou.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`ssb-row is-needs${item.active ? ' active' : ''}`}
              data-testid="steward-need-row"
              data-need-id={item.id}
              title={item.subtitle ? `${item.title} · ${item.subtitle}` : item.title}
              onClick={() => onSelectNeed(item)}
            >
              <span className="ssb-dot is-waiting" aria-hidden="true" />
              <span className="ssb-row-body">
                <span className="ssb-row-title">{item.title}</span>
                {item.subtitle && <span className="ssb-row-sub">{item.subtitle}</span>}
              </span>
            </button>
          ))}
        </section>
      )}

      <section
        className="ssb-section"
        data-testid="steward-section-dispatched"
        aria-label={t('sidebar.stewardNav.dispatchedTitle')}
      >
        <div className="ssb-head">
          <span className="ssb-head-left">{t('sidebar.stewardNav.dispatchedTitle')}</span>
          {(hasFilterCounts || model.dispatchedState === 'stale') && (
            <span
              className="ssb-mini-filter"
              role="group"
              aria-label={t('sidebar.stewardNav.filterLabel')}
            >
              <button
                type="button"
                className={`ssb-filter-btn${activeFilter === 'all' ? ' active' : ''}`}
                data-testid="steward-filter-all"
                aria-pressed={activeFilter === 'all'}
                onClick={() => onDispatchFilterChange('all')}
              >
                {t('sidebar.stewardNav.filterAll')}
              </button>
              <button
                type="button"
                className={`ssb-filter-btn${activeFilter === 'running' ? ' active' : ''}`}
                data-testid="steward-filter-running"
                aria-pressed={activeFilter === 'running'}
                onClick={() => onDispatchFilterChange('running')}
              >
                {runningLabel}
              </button>
              <button
                type="button"
                className={`ssb-filter-btn${activeFilter === 'review' ? ' active' : ''}`}
                data-testid="steward-filter-review"
                aria-pressed={activeFilter === 'review'}
                onClick={() => onDispatchFilterChange('review')}
              >
                {reviewLabel}
              </button>
              {showBlockedFilter && (
                <button
                  type="button"
                  className={`ssb-filter-btn${activeFilter === 'blocked' ? ' active' : ''}`}
                  data-testid="steward-filter-blocked"
                  aria-pressed={activeFilter === 'blocked'}
                  onClick={() => onDispatchFilterChange('blocked')}
                >
                  {blockedLabel}
                </button>
              )}
            </span>
          )}
        </div>

        {model.dispatchedState === 'error' && (
          <p className="ssb-note-warn" role="alert" data-testid="steward-dispatched-error">
            <span>{t('sidebar.stewardNav.sectionUnavailable')}</span>
            {onRetrySurface && (
              <button type="button" className="ssb-inline-retry" onClick={onRetrySurface}>
                <IconRefresh size={12} />
                <span>{t('common.retry')}</span>
              </button>
            )}
          </p>
        )}

        {model.dispatchedState === 'stale' && (
          <p className="ssb-note-stale" role="status" data-testid="steward-dispatched-stale">
            <span>{t('sidebar.stewardNav.staleHint')}</span>
            {onRetrySurface && (
              <button type="button" className="ssb-inline-retry" onClick={onRetrySurface}>
                {t('common.retry')}
              </button>
            )}
          </p>
        )}

        {model.dispatchedState === 'loading' && (
          <p className="ssb-quiet-note" role="status" data-testid="steward-dispatched-loading">
            {t('sidebar.loading')}
          </p>
        )}

        {model.dispatchedState === 'unknown' && (
          <p className="ssb-quiet-note" role="status" data-testid="steward-dispatched-unknown">
            {t('sidebar.stewardNav.unknownStatus')}
          </p>
        )}

        {model.ledgerUnavailable && model.dispatchedState === 'ready' && (
          <p className="ssb-note-stale" role="status" data-testid="steward-ledger-unavailable">
            <span>{t('sidebar.stewardNav.unavailableHint')}</span>
            {onRetrySurface && (
              <button type="button" className="ssb-inline-retry" onClick={onRetrySurface}>
                {t('common.retry')}
              </button>
            )}
          </p>
        )}

        {showDispatchedList &&
          model.filteredDispatched.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`ssb-row${item.active ? ' active' : ''}`}
              data-testid="steward-dispatch-row"
              data-dispatch-bucket={item.bucket}
              title={item.subtitle ? `${item.title} · ${item.subtitle}` : item.title}
              onClick={() => onSelectDispatch(item)}
            >
              <span className={`ssb-dot is-${item.tone}`} aria-hidden="true" />
              <span className="ssb-row-title">{item.title}</span>
              {item.timeLabel && <span className="ssb-row-trail">{item.timeLabel}</span>}
            </button>
          ))}

        {showDispatchedEmpty && (
          <p
            className="ssb-quiet-note"
            role={model.isSearching ? 'status' : undefined}
            data-testid="steward-dispatched-empty"
          >
            {model.isSearching ? t('sidebar.noMatch') : t('sidebar.stewardNav.quietDispatched')}
          </p>
        )}

        {!model.isSearching &&
          model.staleBacklogCount > 0 &&
          activeFilter !== 'running' &&
          activeFilter !== 'blocked' &&
          onOpenReviewLane && (
            <button
              type="button"
              className="ssb-disclosure"
              data-testid="steward-history-review"
              onClick={onOpenReviewLane}
            >
              <IconChevron size={12} open={false} />
              <span>{t('sidebar.stewardNav.historyReview', model.staleBacklogCount)}</span>
            </button>
          )}
      </section>

      {model.isSearching && !model.hasAnySearchMatch && !showDispatchedEmpty && (
        <p className="ssb-empty" role="status">
          {t('sidebar.noMatch')}
        </p>
      )}
    </nav>
  );
}

export interface StewardSidebarFooterProps {
  model: StewardSidebarModel;
  onOpenMonitors?: () => void;
  onOpenLarkBridge?: () => void;
  onPeekTarget?: (target: StewardLedgerItem['jumpTarget'], title?: string) => void;
}

export function StewardSidebarFooter({
  model,
  onOpenMonitors,
  onOpenLarkBridge,
  onPeekTarget,
}: StewardSidebarFooterProps) {
  const [expanded, setExpanded] = useState(false);
  const summaryLabel = t('sidebar.stewardNav.footerSummary', model.monitorCount, model.doneCount);
  const hasPanelItems =
    model.bridge.visible ||
    model.monitorItems.length > 0 ||
    model.doneItems.length > 0 ||
    Boolean(onOpenMonitors);

  return (
    <div className="ssb-footer" data-testid="steward-sidebar-footer">
      <div className="ssb-footer-row">
        <button
          type="button"
          className="ssb-foot-toggle"
          data-testid="steward-footer-toggle"
          aria-expanded={expanded}
          onClick={() => setExpanded((prev) => !prev)}
        >
          <IconChevron size={12} open={expanded} />
          <span>{summaryLabel}</span>
        </button>
        {model.bridge.visible && (
          <button
            type="button"
            className="ssb-bridge-chip"
            data-testid="steward-bridge-indicator"
            data-bridge-status={model.bridge.status}
            title={model.bridge.title}
            aria-label={model.bridge.title}
            onClick={() => (onOpenLarkBridge ? onOpenLarkBridge() : onOpenMonitors?.())}
          >
            <span className={`ssb-dot is-${model.bridge.status}`} aria-hidden="true" />
            <span>{model.bridge.label}</span>
          </button>
        )}
      </div>
      {expanded && (
        <div className="ssb-foot-panel" data-testid="steward-footer-panel">
          {model.bridge.visible && (
            <button
              type="button"
              className="ssb-foot-item"
              onClick={() => (onOpenLarkBridge ? onOpenLarkBridge() : onOpenMonitors?.())}
            >
              <span className="ssb-foot-item-left">
                <span className={`ssb-dot is-${model.bridge.status}`} aria-hidden="true" />
                <span className="ssb-row-title">{model.bridge.title}</span>
              </span>
              <span className="ssb-row-trail">{t('sidebar.stewardNav.detailAction')}</span>
            </button>
          )}
          {model.monitorItems.length > 0 && (
            <>
              <div className="ssb-foot-group-label">{t('sidebar.stewardNav.footerMonitors')}</div>
              {model.monitorItems.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  className="ssb-foot-item"
                  onClick={() => {
                    if (item.jumpTarget && onPeekTarget) onPeekTarget(item.jumpTarget, item.title);
                    else onOpenMonitors?.();
                  }}
                >
                  <span className="ssb-row-title">{item.title}</span>
                  {item.meta && <span className="ssb-row-trail">{item.meta}</span>}
                </button>
              ))}
            </>
          )}
          {model.doneItems.length > 0 && (
            <>
              <div className="ssb-foot-group-label">{t('sidebar.stewardNav.footerDone')}</div>
              {model.doneItems.map((item) =>
                item.jumpTarget && onPeekTarget ? (
                  <button
                    key={item.id}
                    type="button"
                    className="ssb-foot-item"
                    onClick={() => onPeekTarget(item.jumpTarget, item.title)}
                  >
                    <span className="ssb-row-title">{item.title}</span>
                    {item.meta && <span className="ssb-row-trail">{item.meta}</span>}
                  </button>
                ) : (
                  <div key={item.id} className="ssb-foot-item is-static">
                    <span className="ssb-row-title">{item.title}</span>
                    {item.meta && <span className="ssb-row-trail">{item.meta}</span>}
                  </div>
                ),
              )}
            </>
          )}
          {onOpenMonitors && (
            <button
              type="button"
              className="ssb-foot-item"
              data-testid="steward-footer-open-ledger"
              onClick={onOpenMonitors}
            >
              <span className="ssb-row-title">{t('sidebar.stewardNav.footerOpenLedger')}</span>
              <IconChevron size={12} open={false} />
            </button>
          )}
          {!hasPanelItems && (
            <p className="ssb-quiet-note">{t('sidebar.stewardNav.footerEmpty')}</p>
          )}
        </div>
      )}
    </div>
  );
}
