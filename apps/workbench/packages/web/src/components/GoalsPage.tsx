import { useEffect, useMemo, useState } from 'react';
import type { Thread } from '../api';
import { t, type MessageKey } from '../i18n';
import { hasMeaningfulGoalProgress } from '../loopx/goal-summary';
import {
  buildGoalsDirectory,
  countGoalsByFilter,
  duplicateGoalDisambiguators,
  filterGoalsDirectory,
  resolveActiveGoalFilter,
  visibleGoalFilterIds,
  type GoalsDirectoryItem,
  type GoalsPageFilter,
} from '../loopx/goals-page';
import type { LoopxAttention, LoopxGoal } from '../loopx/status';
import { timeAgo } from '../sessions';
import { IconClose, IconSideChat, IconPlus, IconSearch, IconTarget } from './icons';

export interface GoalsPageProps {
  goals: readonly LoopxGoal[];
  attention: readonly LoopxAttention[];
  threads: readonly Thread[];
  pending: boolean;
  failure: string | null;
  filter?: GoalsPageFilter;
  query?: string;
  onFilterChange?: (next: GoalsPageFilter) => void;
  onQueryChange?: (next: string) => void;
  onRetry: () => void;
  onNewGoal?: () => void;
  /** Opens the Goal overview, or bound main chat when `onOpenGoalDetail` is supplied. */
  onOpenGoal: (item: GoalsDirectoryItem) => void;
  /** The primary row always opens the Goal overview when supplied. */
  onOpenGoalDetail?: (item: GoalsDirectoryItem) => void;
  /** Open this Goal’s coordinator, preserving the portfolio and worker conversations. */
  onOpenGoalSteward?: (item: GoalsDirectoryItem) => void;
}

const FILTER_LABELS: Record<GoalsPageFilter, MessageKey> = {
  all: 'loopx.goalsPage.filterAll',
  needs_you: 'loopx.goalsPage.filterNeedsYou',
  running: 'loopx.goalsPage.filterRunning',
  idle: 'loopx.goalsPage.filterIdle',
  done: 'loopx.goalsPage.filterDone',
};

/**
 * Dedicated Goals overview page with a compact borderless list layout.
 * Surfaces only real status filters, real todo progress, and non-redundant summaries
 * without protocol UUIDs or synthetic jargon.
 */
export function GoalsPage({
  goals,
  attention,
  threads,
  pending,
  failure,
  filter: controlledFilter,
  query: controlledQuery,
  onFilterChange,
  onQueryChange,
  onRetry,
  onNewGoal,
  onOpenGoal,
  onOpenGoalDetail,
  onOpenGoalSteward,
}: GoalsPageProps) {
  const [localFilter, setLocalFilter] = useState<GoalsPageFilter>('all');
  const [localQuery, setLocalQuery] = useState('');
  const requestedFilter = controlledFilter ?? localFilter;
  const query = controlledQuery ?? localQuery;
  const setFilter = (next: GoalsPageFilter) => {
    setLocalFilter(next);
    onFilterChange?.(next);
  };
  const setQuery = (next: string) => {
    setLocalQuery(next);
    onQueryChange?.(next);
  };

  const items = useMemo(() => buildGoalsDirectory(goals, attention, threads), [goals, attention, threads]);
  const counts = useMemo(() => countGoalsByFilter(items), [items]);
  const visibleFilterIds = useMemo(() => visibleGoalFilterIds(counts), [counts]);
  const filter = useMemo(() => resolveActiveGoalFilter(requestedFilter, counts), [requestedFilter, counts]);

  useEffect(() => {
    if (filter !== requestedFilter) {
      setLocalFilter(filter);
      onFilterChange?.(filter);
    }
  }, [filter, requestedFilter, onFilterChange]);

  const visible = useMemo(() => filterGoalsDirectory(items, filter, query), [items, filter, query]);
  const duplicateSuffixes = useMemo(() => duplicateGoalDisambiguators(visible), [visible]);

  const filters = visibleFilterIds.map((id) => ({
    id,
    label: t(FILTER_LABELS[id]),
    count: counts[id],
    hot: id === 'needs_you' && counts.needs_you > 0,
  }));

  const hasFilters = filter !== 'all' || query.trim().length > 0;
  const showInitialLoading = pending && items.length === 0;
  const showHardFailure = Boolean(failure) && items.length === 0;

  const now = Date.now();
  return (
    <section className="goals-page" data-testid="goals-page" aria-label={t('loopx.goalsPage.title')}>
      {failure && items.length > 0 && (
        <div className="goals-page-alert" role="alert">
          <span>{failure}</span>
          <button type="button" className="ghost goals-action-btn" onClick={onRetry}>
            {t('common.retry')}
          </button>
        </div>
      )}

      {!showInitialLoading && !showHardFailure && (
        <div className="goals-toolbar">
          <div
            className="goals-filter-track"
            data-no-list-swipe="true"
            role="tablist"
            aria-label={t('loopx.goalsPage.filterLabel')}
          >
            {filters.map((tab) => {
              const selected = filter === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  className={`goals-filter-tab${selected ? ' active' : ''}`}
                  data-testid={`goals-filter-${tab.id}`}
                  aria-selected={selected}
                  onClick={() => setFilter(tab.id)}
                >
                  <span>{tab.label}</span>
                  <span className={`goals-filter-count${tab.hot ? ' is-hot' : ''}`}>{tab.count}</span>
                </button>
              );
            })}
          </div>

          <label className="goals-search-box">
            <span className="goals-search-ico" aria-hidden="true">
              <IconSearch size={14} />
            </span>
            <input
              type="search"
              className="goals-search-input"
              data-testid="goals-search-input"
              value={query}
              placeholder={t('loopx.goalsPage.searchPlaceholder')}
              aria-label={t('loopx.goalsPage.searchPlaceholder')}
              onChange={(e) => setQuery(e.target.value)}
            />
            {query && (
              <button
                type="button"
                className="icon-btn goals-search-clear"
                data-testid="goals-search-clear"
                aria-label={t('loopx.goalsPage.searchClear')}
                onClick={() => setQuery('')}
              >
                <IconClose size={13} />
              </button>
            )}
          </label>
        </div>
      )}

      {showInitialLoading ? (
        <div className="goals-empty" role="status" data-testid="goals-loading">
          <p>{t('common.loading')}</p>
        </div>
      ) : showHardFailure ? (
        <div className="goals-empty" role="alert" data-testid="goals-error">
          <p>{failure}</p>
          <button type="button" className="ghost goals-action-btn" onClick={onRetry}>
            {t('common.retry')}
          </button>
        </div>
      ) : visible.length === 0 ? (
        <div className="goals-empty" data-testid="goals-empty">
          <span className="goals-empty-ico" aria-hidden="true">
            <IconTarget size={22} />
          </span>
          <h2>{hasFilters ? t('loopx.goalsPage.emptyFilteredTitle') : t('loopx.goalsPage.emptyTitle')}</h2>
          {hasFilters ? (
            <button
              type="button"
              className="ghost goals-action-btn"
              data-testid="goals-clear-filters"
              onClick={() => {
                setFilter('all');
                setQuery('');
              }}
            >
              {t('loopx.goalsPage.clearFilters')}
            </button>
          ) : (
            onNewGoal && (
              <button type="button" className="primary goals-action-btn" onClick={onNewGoal}>
                <IconPlus size={14} />
                <span>{t('loopx.goalsPage.newGoal')}</span>
              </button>
            )
          )}
        </div>
      ) : (
        <ul className="goals-list" data-testid="goals-list">
          {visible.map((item, index) => {
            const live = item.bucket === 'running';
            const tone = live ? 'running' : item.needsYou ? 'attention' : item.status?.tone === 'running' ? 'neutral' : item.status?.tone;
            const disambiguator = duplicateSuffixes.get(item.goal.goalId);
            const relTime = item.updatedAt ? timeAgo(item.updatedAt, now) : '';
            const showProgress = hasMeaningfulGoalProgress(item.progress);
            const showStatus = Boolean(
              item.status
              && (item.isPaused || item.status.tone === 'issue' || item.status.tone === 'deleted'),
            );
            const showMeta = showStatus || Boolean(item.summary) || showProgress;

            return (
              <li
                key={item.goal.goalId}
                className={`goals-list-item${item.needsYou ? ' is-needs-you' : ''}${item.isPaused ? ' is-paused' : ''}`}
                data-goal-row={item.goal.goalId}
              >
                {filter === 'all' && visible[index - 1]?.bucket !== item.bucket &&
                  <h2 className="goals-bucket">{t(FILTER_LABELS[item.bucket])}</h2>}
                <div
                  className={`goals-row${item.needsYou ? ' is-needs-you' : ''}${item.isPaused ? ' is-paused' : ''}${showMeta ? '' : ' is-quiet'}`}
                  data-tone={tone}
                >
                  <button
                    type="button"
                    className="goals-row-trigger"
                    data-testid={`goals-row-${item.goal.goalId}`}
                    onClick={() => (onOpenGoalDetail ?? onOpenGoal)(item)}
                  >
                    <span
                      className={`goals-status-dot${live ? ' is-live' : ''}`}
                      aria-hidden="true"
                    />
                    <span className="goals-row-body">
                      <span className="goals-row-head">
                        <span className="goals-row-title" title={item.goal.title}>
                          {item.title}
                        </span>
                        {disambiguator && (
                          <span className="goals-row-disambig" title={disambiguator}>
                            {disambiguator}
                          </span>
                        )}
                      </span>
                      {showMeta && (
                        <span className="goals-row-meta">
                          {(showStatus || item.summary) && (
                            <span className="goals-meta-lead">
                              {showStatus && item.status && (
                                <span className="goals-meta-status">{item.status.label}</span>
                              )}
                              {item.summary && (
                                <>
                                  {showStatus && <span className="goals-meta-sep" aria-hidden="true">·</span>}
                                  <span className="goals-meta-summary" title={item.summary}>
                                    {item.summary}
                                  </span>
                                </>
                              )}
                            </span>
                          )}
                          {showProgress && item.progress && (
                            <span className="goals-meta-stats">
                              <span
                                className="goals-meta-progress"
                                aria-label={t('loopx.overview.todoProgress', item.progress.done, item.progress.total)}
                              >
                                <span className="loopx-card-progress-track" aria-hidden="true">
                                  <span
                                    className={`loopx-card-progress-fill${item.progress.percent >= 100 ? ' is-complete' : ''}${item.needsYou ? ' is-attention' : ''}`}
                                    style={{ width: `${item.progress.percent}%` }}
                                  />
                                </span>
                                <span>
                                  {item.progress.done}/{item.progress.total}
                                </span>
                              </span>
                            </span>
                          )}
                        </span>
                      )}
                    </span>
                    {relTime && (
                      <span className="goals-row-trail">
                        <time className="goals-row-time" dateTime={item.updatedAt ?? undefined}>
                          {relTime}
                        </time>
                      </span>
                    )}
                  </button>
                  {onOpenGoalDetail && item.boundThread && <button
                    type="button"
                    className="icon-btn goals-row-detail-btn"
                    data-testid={`goals-row-chat-${item.goal.goalId}`}
                    title={t('loopx.goalsPage.openMainChat')}
                    aria-label={`${t('loopx.goalsPage.openMainChat')} · ${item.title}`}
                    onClick={(e) => {
                      e.stopPropagation();
                      onOpenGoal(item);
                    }}
                  >
                    <IconSideChat size={16} />
                  </button>}
                  {onOpenGoalSteward && <button
                    type="button"
                    className="goals-row-steward"
                    data-testid={`goals-row-steward-${item.goal.goalId}`}
                    aria-label={t('loopx.goalSteward.openFor', item.title)}
                    onClick={() => onOpenGoalSteward(item)}
                  >
                    {t('loopx.goalSteward.title')}
                  </button>}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
