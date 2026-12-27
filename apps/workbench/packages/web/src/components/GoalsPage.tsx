import { useEffect, useMemo, useState } from 'react';
import type { Thread } from '../api';
import { t, type MessageKey } from '../i18n';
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
import { isPlaceholderGoalText, progressSegments } from '../loopx/goal-summary';
import type { LoopxAttention, LoopxGoal } from '../loopx/status';
import { timeAgo } from '../sessions';
import { IconAlertTriangle, IconCheckCircle, IconPause, IconClose, IconSideChat, IconPlus, IconSearch, IconTarget } from './icons';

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

const BUCKET_ICONS = { needs_you: IconAlertTriangle, running: IconTarget, idle: IconPause, done: IconCheckCircle };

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

  const preview = pending && goals.length > 0 && goals.every(goal => goal.activationState === 'unknown');
  const items = useMemo(() => buildGoalsDirectory(goals, attention, threads), [goals, attention, threads]);
  const counts = useMemo(() => countGoalsByFilter(items), [items]);
  const visibleFilterIds = useMemo(() => visibleGoalFilterIds(counts), [counts]);
  const filter = useMemo(() => resolveActiveGoalFilter(requestedFilter, counts), [requestedFilter, counts]);

  useEffect(() => {
    if (!pending && filter !== requestedFilter) {
      setLocalFilter(filter);
      onFilterChange?.(filter);
    }
  }, [filter, requestedFilter, onFilterChange, pending]);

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

      {!showInitialLoading && !showHardFailure && !preview && (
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

      {preview ? (
        <>
          <div className="goals-toolbar" role="status">{t('sidebar.goalPending')}</div>
          <ul className="goals-list" aria-busy="true">
            {requestedFilter === 'all' && visible.map(item => (
              <li key={item.goal.goalId} className="goals-row">
                <button type="button" className="goals-row-trigger" onClick={() => (onOpenGoalDetail ?? onOpenGoal)(item)}>
                  <span className="goals-row-head">
                    <strong className="goals-row-title">{item.title}</strong>
                    {duplicateSuffixes.has(item.goal.goalId) && <span className="goals-row-disambig">{item.goal.goalId}</span>}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </>
      ) : showInitialLoading ? (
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
          {visible.map(item => {
            const bucket = filter === 'running' ? 'running' : item.bucket;
            const Status = BUCKET_ICONS[bucket];
            const disambiguator = duplicateSuffixes.get(item.goal.goalId);
            const relTime = item.updatedAt ? timeAgo(item.updatedAt, now) : '';
            const progress = item.progress && (item.progressBasis === 'acceptance' ? item.progress.total >= 1 : item.progress.total >= 2)
              ? item.progress : null;
            const status = (item.isPaused && item.bucket !== 'done') || item.status?.tone === 'issue' || item.status?.tone === 'deleted'
              ? item.status?.label : null;
            const singleTask = item.progress?.total === 1 && !item.progress.done && !isPlaceholderGoalText(item.goal.objective);
            const summary = item.summary || (!status && singleTask ? t('mainConv.decision.footerTodos', 1) : null);
            return (
              <li key={item.goal.goalId} className="goals-row" data-goal-row={item.goal.goalId} data-bucket={bucket}>
                <button type="button" className="goals-row-trigger" data-testid={`goals-row-${item.goal.goalId}`}
                  onClick={() => (onOpenGoalDetail ?? onOpenGoal)(item)}>
                  <span className="goals-row-state">
                    <Status size={16} />{t(FILTER_LABELS[bucket])}
                    {relTime && <time className="goals-row-time" dateTime={item.updatedAt ?? undefined}>{relTime}</time>}
                  </span>
                  <span className="goals-row-head">
                    <strong className="goals-row-title" title={item.title}>{item.title}</strong>
                    {disambiguator && <span className="goals-row-disambig">{disambiguator}</span>}
                  </span>
                  {(status || summary || progress || item.localDispatchSummary) && <span className="goals-row-meta" data-dispatch={item.goal.executionTasks ? true : undefined}>
                    {status && <span>{status}</span>}
                    {summary && <span className="goals-meta-summary" title={summary}>{summary}</span>}
                    {item.localDispatchSummary && item.localDispatchSummary !== summary &&
                      <span className="goals-meta-dispatch">{item.localDispatchSummary}</span>}
                    {progress && <span className="goals-meta-progress"
                      aria-label={t(item.progressBasis === 'acceptance' ? 'loopx.accept.tree.gatesSummary'
                        : item.progressBasis === 'dispatch' ? 'loopx.delivery.ratio' : 'loopx.overview.todoProgress', progress.done, progress.total)}>
                      {progress.done}/{progress.total}
                      <span className="goals-micro" aria-hidden="true">
                        {progressSegments(progress.done, progress.total, 6).map((done, i) =>
                          <i key={i} data-done={done || undefined} />)}
                      </span>
                    </span>}
                  </span>}
                </button>
                {((onOpenGoalDetail && item.boundThread) || onOpenGoalSteward) && (
                  <div className="goals-row-actions">
                    {onOpenGoalSteward && <button type="button" className="goals-row-steward"
                      data-testid={`goals-row-steward-${item.goal.goalId}`}
                      aria-label={t('loopx.goalSteward.openFor', item.title)}
                      onClick={event => { event?.stopPropagation(); onOpenGoalSteward(item); }}>
                      {t('loopx.goalSteward.title')}
                    </button>}
                    {onOpenGoalDetail && item.boundThread && <button type="button" className="goals-row-detail-btn"
                      data-testid={`goals-row-chat-${item.goal.goalId}`}
                      aria-label={`${t('loopx.goalsPage.openMainChat')} · ${item.title}`}
                      onClick={event => { event.stopPropagation(); onOpenGoal(item); }}>
                      <IconSideChat size={14} />{t('loopx.goalsPage.openMainChat')}
                    </button>}
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
