import { useEffect, useMemo, useRef, useState } from 'react';
import type { RequirementTarget } from '../loopx/goal-home';
import { t } from '../i18n';
import {
  outcomeAccepted, outcomesForTodo,
  outcomeWorkGroup,
  prioritizeOutcomes,
  priorityGap,
  requirementVerificationLayer,
  summarizeOutcomeRequirements,
  type Outcome,
  type OutcomeRequirement,
  type VerificationLayer,
} from '../loopx/acceptance';
import { IconAlertTriangle, IconArrowRight, IconCheckCircle, IconChevron, IconSearch } from './icons';

export interface GoalOutcomesTreeProps {
  outcomes: readonly Outcome[];
  focusRequirement?: RequirementTarget;
  linkedTask?: { outcomeId: string; todoId: string };
  /** Compact overview mode shows at most 3 prioritized open outcomes and collapses the rest. */
  compact?: boolean;
  registeredAgents?: readonly string[];
  onOpenRequirement?: (target: RequirementTarget) => void;
  onOpenAcceptance?: () => void;
  onOpenTask?: (todoId: string, outcomeId: string, returnTo?: RequirementTarget) => void;
}

const COMPACT_DEFAULT_ROWS = 3;

function duplicateIds(rows: readonly { id: string }[]): Set<string> {
  const seen = new Set<string>();
  const duplicates = new Set<string>();
  for (const { id } of rows) {
    if (seen.has(id)) duplicates.add(id);
    seen.add(id);
  }
  return duplicates;
}

function OwnerGap({ requirement }: { requirement: OutcomeRequirement }) {
  const layer = requirementVerificationLayer(requirement);
  return <span className="goal-owner-gap">
    <strong>{layerLabel(layer)}</strong>{' '}{requirement.description}
  </span>;
}

function layerLabel(layer: VerificationLayer): string {
  if (layer === 'agent_self_review') return t('loopx.outcomes.layer.agentSelfReview');
  if (layer === 'accepted' || layer === 'unverified') return t(`loopx.outcomes.layer.${layer}`);
  return t(`loopx.accept.status.${layer}`);
}

export function outcomeCheckLabels(counts: ReturnType<typeof summarizeOutcomeRequirements>) {
  return (['held', 'partial', 'stale'] as const)
    .filter(state => counts[state] > 0)
    .map(state => ({ state, label: t(`loopx.accept.status.${state}`) + ' (' + counts[state] + ')' }));
}

function CheckBadges({ counts }: { counts: ReturnType<typeof summarizeOutcomeRequirements> }) {
  return outcomeCheckLabels(counts).map(({ state, label }) => (
    <span key={state} className={`goal-accept-chip is-${state}`}>{label}</span>
  ));
}

function CountChips({ counts, aggregate = false }:
  { counts: ReturnType<typeof summarizeOutcomeRequirements>; aggregate?: boolean }) {
  const { failed, accepted, totalRequirements, agentSelfReportedMet, historicalMet, unknownBasisMet } = counts;
  const pending = counts.unverified;
  const pendingChip = pending > 0 && (
    <span className="goal-accept-chip is-unverified">{t('loopx.outcomes.countUnverified', pending)}</span>
  );
  return <>
    {failed > 0 && <span className="goal-accept-chip is-failed">
      {aggregate && <IconAlertTriangle size={12} />}{t('loopx.outcomes.countFailed', failed)}
    </span>}
    <CheckBadges counts={counts} />
    {aggregate && pendingChip}
    {agentSelfReportedMet > 0 && (
      <span className="goal-outcome-tag" data-testid={aggregate ? 'goal-outcomes-self-review-count' : undefined}>
        {t('loopx.outcomes.countSelfReview', agentSelfReportedMet)}
      </span>
    )}
    {!aggregate && pendingChip}
    {aggregate && historicalMet > 0 && <span className="goal-outcome-tag">{t('loopx.outcomes.historicalMet', historicalMet)}</span>}
    {aggregate && unknownBasisMet > 0 && <span className="goal-outcome-tag">{t('loopx.outcomes.unknownBasisMet', unknownBasisMet)}</span>}
    {(aggregate ? totalRequirements > 0 : accepted > 0) && <span className={accepted > 0 ? 'goal-accept-chip is-accepted' : 'goal-accept-chip is-unverified'}>
      {aggregate && accepted > 0 && <IconCheckCircle size={12} />}{t('loopx.outcomes.countAccepted', accepted, totalRequirements)}
    </span>}
  </>;
}

// React remounts a row when it crosses the verified group. Transfer only the
// native disclosure and focus of a visible, uniquely identified row in this commit.
type RowMoves = Map<string, { open: boolean; focused: boolean }>;

function rowRef(id: string, moves: RowMoves) {
  let previous: HTMLDetailsElement | null = null;
  return (node: HTMLDetailsElement | null) => {
    if (!node && previous && previous.closest<HTMLDetailsElement>('.goal-outcomes-verified')?.open !== false) {
      const focused = previous.contains(previous.ownerDocument.activeElement);
      if (previous.open || focused) moves.set(id, { open: previous.open, focused });
    }
    previous = node;
    const reading = node && moves.get(id);
    if (!node || !reading) return;
    moves.delete(id);
    const group = node.closest<HTMLDetailsElement>('.goal-outcomes-verified');
    if (group) group.open = true;
    if (reading.open) node.open = true;
    if (reading.focused) node.querySelector('summary')?.focus();
  };
}

function OutcomeRow({ outcome, returnId, focusRequirement, onOpenTask, moves }:
  Pick<GoalOutcomesTreeProps, 'focusRequirement' | 'onOpenTask'> & { outcome: Outcome; returnId?: string; moves?: RowMoves }) {
  const ref = useMemo(() => moves && rowRef(outcome.id, moves), [moves, outcome.id]);
  const counts = useMemo(() => summarizeOutcomeRequirements([outcome]), [outcome]);
  const focused = focusRequirement?.outcomeId === outcome.id
    ? outcome.requirements.find(req => req.id === focusRequirement.requirementId) : undefined;
  const work = new Map(outcome.workItems?.map(item => [item.todoId, item.status]));
  const links = [...new Set([...work.keys(), ...(outcome.todoIds ?? [])])];

  const group = outcomeWorkGroup(outcome);
  const repeated = useMemo(() => duplicateIds(outcome.requirements), [outcome.requirements]);
  const renderRequirement = (req: OutcomeRequirement, index: number) => {
    const layer = requirementVerificationLayer(req);
    const chipTone = layer === 'agent_self_review' ? 'unverified' : layer;
    const refs = req.review?.evidenceRefs ?? [];
    const staleBasis = req.review?.basisCurrent === false;
    return (
      <li
        key={JSON.stringify([req.id, repeated.has(req.id) ? index : null])}
        className="goal-outcome-req"
        data-layer={layer}
        tabIndex={req === focused ? -1 : undefined}
      >
        <div className="goal-outcome-req-head">
          <span className={`goal-accept-chip is-${chipTone}`} data-verification-layer={layer}>
            {layerLabel(layer)}
          </span>
          {req.review && req.review.basisCurrent == null && (
            <span className="goal-outcome-tag">{t('loopx.outcomes.unknownBasis')}</span>
          )}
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
                  {refs.map(ref => <code key={ref}>{ref}</code>)}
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
      ref={ref}
      className="goal-outcome-row"
      data-testid={`goal-outcome-${outcome.id}`}
      data-has-failed={counts.failed > 0 || undefined}
      open={Boolean(returnId) || Boolean(focused) || undefined}
    >
      <summary className="goal-outcome-summary" data-linked-outcome-focus={returnId ? true : undefined}>
        <IconChevron size={13} />
        <span className="goal-outcome-title">{outcome.objective || outcome.id}</span>
        <span className="goal-outcome-badges">
          {counts.outcomesWithGaps > 0 && (
            <span className="goal-outcome-tag">
              {group === 'unknown' && links.length > 0 ? t('loopx.outcomes.taskStatusUnknown') : t(`loopx.outcomes.work.${group}`)}
            </span>
          )}
          <span className="goal-outcome-owner" data-missing={outcome.ownerRegistrationMissing}>
            {!outcome.ownerAgentId ? t('loopx.outcomes.noOwner')
              : outcome.ownerRegistrationMissing ? t('loopx.outcomes.missingOwner', outcome.ownerAgentId)
              : t('loopx.outcomes.owner', outcome.ownerAgentId)}
          </span>
          <CountChips counts={counts} />
        </span>
      </summary>
      <div className="goal-outcome-body">
        {outcome.declarationOwnerAgentId && (
          <span className="goal-outcome-origin">{t('loopx.outcomes.origin', outcome.declarationOwnerAgentId)}</span>
        )}
        <ul className="goal-outcome-req-list">{outcome.requirements.map(renderRequirement)}</ul>
        <div className="goal-outcome-trace">
          <span className="goal-outcome-trace-label">{t('loopx.outcomes.linkedTasks')}</span>
          {links.length ? (
            <div className="goal-outcome-task-chips">
              {links.map(id => {
                const status = work.get(id);
                const known = status === 'open' || status === 'blocked' || status === 'deferred' || status === 'done';
                const label = <><code>{id}</code>{status && <span>
                  {known ? t(`loopx.tasks.state.${status}`) : t('loopx.outcomes.taskStatusUnknown')}
                </span>}</>;
                return onOpenTask
                  ? <button key={id} type="button" className="goal-outcome-task-chip"
                      data-testid={returnId === id ? 'return-to-linked-task' : undefined}
                      title={t('loopx.dispatch.openTask', id)} onClick={() => onOpenTask(id, outcome.id, focused ? focusRequirement : undefined)}>
                      {returnId === id && <strong>{t('loopx.outcomes.returnToTask')}</strong>}
                      {label}<IconArrowRight size={14} />
                    </button>
                  : <span key={id} className="goal-outcome-task-chip">{label}</span>;
              })}
              {outcome.incompleteLinks && <span className="goal-outcome-missing-link">
                {t('loopx.outcomes.partialLinks')}
              </span>}
            </div>
          ) : (
            <span className="goal-outcome-missing-link">
              {outcome.incompleteLinks ? t('loopx.outcomes.unavailableLinks') : t('loopx.outcomes.noLinkedTask')}
            </span>
          )}
        </div>
      </div>
    </details>
  );
}

export function GoalOutcomesTree({
  outcomes,
  focusRequirement: requested,
  linkedTask,
  compact = false,
  registeredAgents,
  onOpenRequirement,
  onOpenAcceptance,
  onOpenTask,
}: GoalOutcomesTreeProps) {
  const [expandedAll, setExpandedAll] = useState(false);
  const [group, setGroup] = useState<ReturnType<typeof outcomeWorkGroup> | null>(null);
  const [byOwner, setByOwner] = useState(false);
  const [search, setSearch] = useState('');
  function changeMode(owner: boolean) {
    if (owner === byOwner) return;
    setByOwner(owner);
    setGroup(null);
    setSearch('');
  }

  const ordered = useMemo(() => prioritizeOutcomes(outcomes), [outcomes]);

  // The current task may have no link to the other outcomes this person owns.
  const owners = useMemo(() => {
    const index = new Map<string, { total: number; pending: number; missing: boolean; example: Outcome }>();
    if (compact) {
      for (const row of ordered) {
        if (!row.ownerAgentId) continue;
        const entry = index.get(row.ownerAgentId) ?? { total: 0, pending: 0, missing: false, example: row };
        entry.total++;
        // The list is already prioritized. Empty criteria can tie with a verified row.
        if (!outcomeAccepted(row)) {
          if (!entry.pending) entry.example = row;
          entry.pending++;
        }
        entry.missing ||= !!row.ownerRegistrationMissing;
        index.set(row.ownerAgentId, entry);
      }
    }
    return index;
  }, [compact, ordered]);
  // The roster can confirm a recorded owner, never assign one. Keep every
  // recorded owner (including former members) in the expanded picker.
  const members = useMemo(() => {
    if (!registeredAgents?.length || owners.size < 2) return [];
    const roster = new Set(registeredAgents);
    return Array.from(owners)
      .filter(([id, row]) => roster.has(id) && !row.missing && row.pending)
      .slice(0, COMPACT_DEFAULT_ROWS);
  }, [owners, registeredAgents]);
  const query = compact ? (owners.has(search) ? search : '') : search.trim();
  if (compact && search && !query) setSearch('');
  const filtered = useMemo(() => !query ? ordered : byOwner
    ? ordered.filter(outcome => outcome.ownerAgentId === query)
    : outcomesForTodo(ordered, query), [ordered, byOwner, query]);
  const summary = useMemo(() => summarizeOutcomeRequirements(filtered), [filtered]);
  const ambiguousIds = useMemo(() => {
    return duplicateIds(outcomes);
  }, [outcomes]);
  // A shortcut may outlive the read that produced it. Only focus a unique pair.
  const target = requested && !ambiguousIds.has(requested.outcomeId)
    ? outcomes.find(row => row.id === requested.outcomeId) : undefined;
  const focusRequirement = requested && target?.requirements.filter(req => req.id === requested.requirementId).length === 1
    ? requested : undefined;
  const moves = useRef<RowMoves>(new Map()).current;
  // An item removed by a filter or a later read must not reclaim focus on return.
  useEffect(() => { moves.clear(); });
  const renderRow = (outcome: Outcome) => (
    <OutcomeRow key={JSON.stringify([outcome.id, ambiguousIds.has(outcome.id) ? outcomes.indexOf(outcome) : null])}
      moves={outcome.id.trim() && !ambiguousIds.has(outcome.id) ? moves : undefined}
      outcome={outcome} focusRequirement={focusRequirement} onOpenTask={!outcome.id.trim() || ambiguousIds.has(outcome.id) ? undefined : onOpenTask}
      returnId={linkedTask?.outcomeId === outcome.id ? linkedTask.todoId : undefined} />
  );
  const unresolved = filtered.filter(o => !outcomeAccepted(o));
  const groups = (['open', 'waiting', 'ended', 'unknown'] as const).map(key => ({
    key, rows: unresolved.filter(o => outcomeWorkGroup(o) === key),
  })).filter(item => item.rows.length);
  const selected = groups.find(item => item.key === group);
  const activeOutcomes = selected?.rows ?? unresolved;
  if (!outcomes.length) return null;
  const verifiedOutcomes = selected ? [] : filtered.filter(outcomeAccepted);
  const visibleActive = compact && !query && !expandedAll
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
          <CountChips counts={summary} aggregate />
        </div>
      </div>

      <p className="goal-outcomes-note">{t('loopx.outcomes.verificationDistinction')}</p>

      {compact && owners.size > 0 && (
        <div className="goal-work-groups goal-owner-picker">
          <button type="button" className="ghost" data-testid="overview-owners" aria-expanded={byOwner}
            onClick={() => { setExpandedAll(false); changeMode(!byOwner); }}>
            {t('loopx.outcomes.byOwner')} <IconChevron size={13} open={byOwner} />
          </button>
          {(byOwner || members.length > 0) && <div className="goal-owner-list" data-preview={!byOwner || undefined}>
            {(byOwner ? Array.from(owners) : members).map(([id, { total, pending, missing, example }]) => {
              const requirement = priorityGap(example.requirements)?.requirement;
              const showGap = requirement?.description && requirement.description !== example.objective;
              const canOpen = showGap && onOpenRequirement && !ambiguousIds.has(example.id)
                && example.id && example.id.trim() === example.id
                && requirement.id && requirement.id.trim() === requirement.id
                && example.requirements.filter(row => row.id === requirement.id).length === 1;
              const label = canOpen ? t('loopx.outcomes.openGap', id, requirement.description) : undefined;
              return (
                <div className="goal-owner-entry" key={id}>
                  <button type="button" className="ghost" data-outcome-owner={id}
                    aria-pressed={id === query}
                    onClick={() => {
                      setByOwner(true);
                      setGroup(null);
                      setExpandedAll(false);
                      setSearch(query === id ? '' : id);
                    }}>
                    <span className="goal-owner-heading">
                      <strong>{missing ? t('loopx.outcomes.missingOwner', id) : id}</strong>
                      <span className="goal-owner-count">{t('loopx.outcomes.ownerTotal', total, pending)}</span>
                    </span>
                    <span className="goal-owner-example">{example.objective || example.id}</span>
                    {showGap && <OwnerGap requirement={requirement} />}
                  </button>
                  {canOpen && <button type="button" className="ghost goal-owner-requirement"
                    data-owner-requirement={id}
                    title={label} aria-label={label}
                    onClick={() => onOpenRequirement({ outcomeId: example.id, requirementId: requirement.id })}>
                    <IconArrowRight size={16} />
                  </button>}
                </div>
              );
            })}
          </div>}
        </div>
      )}

      {groups.length > 0 && (
        <div className="goal-work-groups" role="group" aria-label={t('loopx.outcomes.workGroups')}>
          {groups.map(({ key, rows }) => (
            <button key={key} type="button" className="ghost" data-testid={'goal-work-' + key}
              aria-pressed={selected?.key === key} onClick={() => setGroup(selected?.key === key ? null : key)}>
              {t(`loopx.outcomes.work.${key}`)} {rows.length}
            </button>
          ))}
        </div>
      )}

      {!compact && (outcomes.length > 1 || search) && (
        <div className="goal-outcomes-filter">
          <div className="goal-work-groups">
            <button type="button" className="ghost" aria-pressed={!byOwner} onClick={() => changeMode(false)}>
              {t('loopx.outcomes.taskMode')}
            </button>
            <button type="button" className="ghost" aria-pressed={byOwner} data-testid="goal-outcomes-owner-mode"
              onClick={() => changeMode(true)}>{t('loopx.outcomes.ownerMode')}</button>
          </div>
          <IconSearch size={14} />
          <input
            type="search"
            value={search}
            onChange={e => { setGroup(null); setSearch(e.target.value); }}
            placeholder={byOwner ? t('loopx.outcomes.ownerId') : t('loopx.outcomes.taskId')}
            aria-label={byOwner ? t('loopx.outcomes.ownerId') : t('loopx.outcomes.filterByTodoLabel')}
            data-testid="goal-outcomes-todo-filter"
          />
          {search && (
            <button type="button" className="ghost" onClick={() => { setGroup(null); setSearch(''); }}>
              {t('common.close')}
            </button>
          )}
        </div>
      )}

      {query && filtered.length === 0 ? (
        <p className="goal-outcomes-empty" data-testid="goal-outcomes-filter-empty">
          {byOwner ? t('loopx.outcomes.ownerEmpty') : t('loopx.outcomes.filterEmpty', query)}
        </p>
      ) : (
        <>
          {visibleActive.length > 0 && (
            <div className="goal-outcomes-list" data-testid="goal-outcomes-active-list">
              {visibleActive.map(renderRow)}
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
            <details className="goal-outcomes-verified" data-testid="goal-outcomes-verified-group"
              open={verifiedOutcomes.some(row => linkedTask ? row.id === linkedTask.outcomeId
                : row.id === focusRequirement?.outcomeId && row.requirements.some(req => req.id === focusRequirement.requirementId)) || undefined}>
              <summary>
                <IconChevron size={13} />
                <span>{t('loopx.outcomes.verifiedGroup', verifiedOutcomes.length)}</span>
              </summary>
              <div className="goal-outcomes-list">
                {verifiedOutcomes.map(renderRow)}
              </div>
            </details>
          )}
        </>
      )}
    </section>
  );
}
