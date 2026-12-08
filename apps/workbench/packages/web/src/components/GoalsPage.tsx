import { useMemo, useState } from 'react';
import type { Thread } from '../api';
import { t } from '../i18n';
import {
  buildGoalsDirectory,
  countGoalsByFilter,
  duplicateGoalDisambiguators,
  filterGoalsDirectory,
  type GoalsDirectoryItem,
  type GoalsPageFilter,
} from '../loopx/goals-page';
import type { LoopxAttention, LoopxGoal } from '../loopx/status';
import { timeAgo } from '../sessions';
import { IconAgents, IconChevron, IconClose, IconPlus, IconSearch, IconTarget } from './icons';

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
  onOpenGoal: (item: GoalsDirectoryItem) => void;
  onOpenMainChat: (item: GoalsDirectoryItem) => void;
}

/**
 * Dedicated Goals overview page with a compact borderless list layout.
 * Displays status, non-redundant next-step summary, todo progress, and registered employees
 * without exposing raw protocol UUIDs.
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
  onOpenMainChat,
}: GoalsPageProps) {
  const [localFilter, setLocalFilter] = useState<GoalsPageFilter>('all');
  const [localQuery, setLocalQuery] = useState('');
  const filter = controlledFilter ?? localFilter;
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
  const visible = useMemo(() => filterGoalsDirectory(items, filter, query), [items, filter, query]);
  const duplicateSuffixes = useMemo(() => duplicateGoalDisambiguators(visible), [visible]);

  const filters: { id: GoalsPageFilter; label: string; count: number; hot?: boolean }[] = [
    { id: 'all', label: t('loopx.goalsPage.filterAll'), count: counts.all },
    { id: 'needs_you', label: t('loopx.goalsPage.filterNeedsYou'), count: counts.needs_you, hot: counts.needs_you > 0 },
    { id: 'active', label: t('loopx.goalsPage.filterActive'), count: counts.active },
    { id: 'managed', label: t('loopx.goalsPage.filterManaged'), count: counts.managed },
    { id: 'paused', label: t('loopx.goalsPage.filterPaused'), count: counts.paused },
  ];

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
          {visible.map((item) => {
            const tone = item.status?.tone ?? (item.isPaused ? 'paused' : 'neutral');
            const live = Boolean(item.status?.live);
            const disambiguator = duplicateSuffixes.get(item.goal.goalId);
            const relTime = item.updatedAt ? timeAgo(item.updatedAt, now) : '';
            // Only offer the quick Main-chat shortcut when row click opens the employee reader instead of the bound thread.
            const showMainShortcut = Boolean(item.boundThread && item.registeredAgents.length > 0);

            return (
              <li
                key={item.goal.goalId}
                className={`goals-list-item${item.needsYou ? ' is-needs-you' : ''}${item.isPaused ? ' is-paused' : ''}`}
                data-goal-row={item.goal.goalId}
              >
                <div
                  className={`goals-row${item.needsYou ? ' is-needs-you' : ''}${item.isPaused ? ' is-paused' : ''}`}
                  data-tone={tone}
                >
                  <button
                    type="button"
                    className="goals-row-trigger"
                    data-testid={`goals-row-${item.goal.goalId}`}
                    onClick={() => onOpenGoal(item)}
                  >
                    <span
                      className={`goals-status-dot${live ? ' is-live' : ''}`}
                      aria-hidden="true"
                    />
                    <span className="goals-row-body">
                      <span className="goals-row-head">
                        <span className="goals-row-title" title={item.title}>
                          {item.title}
                        </span>
                        {disambiguator && (
                          <span className="goals-row-disambig" title={disambiguator}>
                            {disambiguator}
                          </span>
                        )}
                      </span>
                      <span className="goals-row-meta">
                        <span className="goals-meta-lead">
                          {item.status && (
                            <span className="goals-meta-status">{item.status.label}</span>
                          )}
                          {item.summary && (
                            <>
                              {item.status && <span className="goals-meta-sep" aria-hidden="true">·</span>}
                              <span className="goals-meta-summary" title={item.summary}>
                                {item.summary}
                              </span>
                            </>
                          )}
                        </span>
                        {(item.progress && item.progress.total > 0) || item.registeredAgents.length > 0 ? (
                          <span className="goals-meta-stats">
                            {item.progress && item.progress.total > 0 && (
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
                            )}
                            {item.registeredAgents.length > 0 && (
                              <span className="goals-meta-chip" title={item.registeredAgents.join(', ')}>
                                <IconAgents size={12} />
                                <span>{t('loopx.goalsPage.employeesCount', item.registeredAgents.length)}</span>
                              </span>
                            )}
                          </span>
                        ) : null}
                      </span>
                    </span>
                    <span className="goals-row-trail">
                      {relTime && (
                        <time className="goals-row-time" dateTime={item.updatedAt ?? undefined}>
                          {relTime}
                        </time>
                      )}
                      <span className="goals-row-chevron" aria-hidden="true">
                        <IconChevron size={13} />
                      </span>
                    </span>
                  </button>
                  {showMainShortcut && (
                    <button
                      type="button"
                      className="ghost goals-row-chat-btn"
                      data-testid={`goals-row-main-${item.goal.goalId}`}
                      onClick={() => onOpenMainChat(item)}
                    >
                      {t('loopx.goalsPage.openMainChat')}
                    </button>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
