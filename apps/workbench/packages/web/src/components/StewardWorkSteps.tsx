import { memo, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { ObservedHostSubagent } from '../api';
import { t } from '../i18n';
import { shortenPaths } from '../paths';
import { stepElapsedLabel, workSections, type WorkEntry } from '../timeline';
import { EntityMarkdown, useFileLinkAction } from './EntityMarkdown';
import { WorkRun, useWorkDisclosure, useWorkDuration } from './WorkTimeline';
import type { DispatchedAgentEntry } from '../loopx/goal-dispatch-activity';
import {
  buildInlineSubagentEntry,
  isSubagentSpawnStep,
  matchSubagentSteps,
  parseSubagentStepDetail,
  resolveInlineSubagentStatus,
  type SubagentTurnWindow,
} from '../loopx/managed-subagents';
import type { ManagerTurnState } from '../loopx/manager';
import { workActions, type ManagerWorkStep } from '../loopx/manager-steps';
import {
  groupStewardWorkSteps,
  resolveStewardProgressLabel,
} from '../loopx/steward-work-steps';
import { ActivityIcon, IconAlertTriangle, IconChevron } from './icons';

export function ManagedSubagentsNotice({
  status,
  exhausted,
  onRetry,
}: {
  status: 'error' | 'incomplete';
  exhausted: boolean;
  onRetry: () => void;
}) {
  const key = status === 'incomplete'
    ? (exhausted ? 'loopx.subagentCard.incompleteExhausted' : 'loopx.subagentCard.incompleteRetrying')
    : (exhausted ? 'loopx.subagentCard.loadFailedExhausted' : 'loopx.subagentCard.loadFailedRetrying');
  return (
    <div
      className={`managed-subagents-notice is-${status}`}
      role={status === 'error' ? 'alert' : 'status'}
      data-managed-subagents-notice="true"
      data-subagents-notice-status={status}
      data-subagents-notice-exhausted={exhausted ? 'true' : undefined}
    >
      <IconAlertTriangle size={14} />
      <span className="managed-subagents-notice-text">{t(key)}</span>
      <button type="button" className="ghost managed-subagents-notice-retry" onClick={onRetry}>
        {t('common.retry')}
      </button>
    </div>
  );
}

export interface ManagedSubagentStepContext {
  goalId: string;
  sessionId: string;
  observed?: readonly ObservedHostSubagent[];
  turnWindow?: SubagentTurnWindow;
  onOpenSubagent?: (entry: DispatchedAgentEntry) => void;
}

/** Only this small label ticks while live; the tool rows and markdown do not rerender every second. */
function StewardWorkLabel({
  live,
  stopping,
  hasUnconfirmed,
  startedAt,
  endedAt,
  phaseLabel,
}: {
  live: boolean;
  stopping: boolean;
  hasUnconfirmed: boolean;
  startedAt?: string | null;
  endedAt?: string | null;
  phaseLabel?: string;
}) {
  const time = useWorkDuration(live, startedAt, endedAt);
  if (phaseLabel) {
    return <span className="work-label"><span role="status">{phaseLabel}</span>{time && ` · ${time}`}</span>;
  }
  let label: string;
  if (stopping) {
    label = time ? `${t('loopx.stopping')} · ${time}` : t('loopx.stopping');
  } else if (live) {
    label = time ? `${t('loopx.workSteps.working')} · ${time}` : t('loopx.workSteps.working');
  } else if (hasUnconfirmed) {
    label = t('loopx.workSteps.unknown');
  } else {
    label = time ? t('view.workedFor', time) : t('view.processed');
  }
  return <span className="work-label">{label}</span>;
}

export interface StewardWorkStepsProps {
  /** Raw activity phase labels from turn.steps; protocol-ack noise is filtered out. */
  statusSteps?: readonly string[];
  earlierSteps?: boolean;
  /** Visible, bounded steps from the Core stream. */
  steps: readonly ManagerWorkStep[];
  live: boolean;
  stopping?: boolean;
  /** Turn lifecycle phase so 0-step sending/streaming/stopping windows show immediate progress. */
  turnState?: ManagerTurnState;
  startedAt?: string | null;
  endedAt?: string | null;
  /** Start live turns collapsed to a 3-line newest preview window; clicking expands to a 15-line scrollable timeline. */
  compactLive?: boolean;
  /** Workspace root paths used to shorten absolute paths like Chat's StepRow. */
  roots?: readonly string[];
  /** Optional host file opener; falls back to copying the path when absent or on error. */
  onOpenFile?: (path: string) => Promise<void>;
  /** Optional managed-session subagent observation context for inline clickable subagent cards. */
  subagentContext?: ManagedSubagentStepContext;
}

/** Live progress for both steward and managed turns. */
export function StewardWorkSteps({
  earlierSteps = false,
  statusSteps = [],
  steps,
  live,
  stopping = false,
  turnState,
  startedAt = null,
  endedAt = null,
  compactLive = false,
  roots,
  onOpenFile,
  subagentContext,
}: StewardWorkStepsProps) {
  const { open, toggle } = useWorkDisclosure(live, false, false, !compactLive);
  const actions = useMemo(() => workActions(steps), [steps]);
  const panelId = useId();
  const isStopping = stopping || turnState === 'stopping';
  const hasSteps = steps.length > 0;
  const isLivePeek = hasSteps && live && compactLive && !open;
  const isCompactExpanded = hasSteps && live && compactLive && open;
  const showBody = hasSteps && (open || isLivePeek);
  const [peekOverflow, setPeekOverflow] = useState(false);
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const innerRef = useRef<HTMLDivElement | null>(null);
  const prevOpenRef = useRef(open);

  useEffect(() => {
    const inner = innerRef.current;
    if (!inner) return;
    inner.inert = isLivePeek;
  }, [isLivePeek, showBody]);

  useLayoutEffect(() => {
    const body = bodyRef.current;
    const wasOpen = prevOpenRef.current;
    prevOpenRef.current = open;
    if (!body) {
      setPeekOverflow(false);
      return;
    }
    if (isLivePeek) {
      const sync = () => {
        body.scrollTop = body.scrollHeight;
        setPeekOverflow(body.scrollHeight - body.clientHeight > 6);
      };
      sync();
      if (typeof ResizeObserver === 'undefined') return;
      const observer = new ResizeObserver(sync);
      observer.observe(body);
      if (innerRef.current) observer.observe(innerRef.current);
      return () => observer.disconnect();
    }
    setPeekOverflow(false);
    if (isCompactExpanded && !wasOpen) {
      body.scrollTop = body.scrollHeight;
    }
  }, [isLivePeek, isCompactExpanded, open, steps]);

  if (steps.length === 0) {
    const headline = resolveStewardProgressLabel({ statusSteps, workSteps: actions, live, stopping: isStopping, turnState });
    if (!headline) return null;
    const isDirectPhase =
      headline === t('loopx.workSteps.working') ||
      headline === t('loopx.stopping') ||
      headline === t('loopx.stewardSending') ||
      headline === t('loopx.stewardThinking');
    return (
      <section className="row work steward-work-steps is-status-only" aria-label={t('loopx.workSteps.inspect')}>
        <div
          className="work-toggle steward-work-steps-bar"
          data-steward-progress-bar="status-only"
          {...(turnState ? { 'data-turn-state': turnState } : {})}
        >
          {live ? <span className="steward-work-breath-dot" aria-hidden="true" /> : null}
          {isDirectPhase || startedAt ? (
            <StewardWorkLabel
              live={live}
              stopping={isStopping}
              hasUnconfirmed={!live}
              startedAt={startedAt}
              endedAt={endedAt}
              phaseLabel={isDirectPhase ? headline : undefined}
            />
          ) : null}
          {!isDirectPhase ? (
            <span className="work-active" role="status" title={headline}>
              {startedAt ? `· ${headline}` : headline}
            </span>
          ) : null}
        </div>
      </section>
    );
  }

  const failed = actions.filter(step => step.state === 'failed').length;
  const hasUnconfirmed = !live && actions.some(step => step.state === 'running');
  return (
    <section className="row work steward-work-steps" aria-label={t('loopx.workSteps.inspect')}>
      <button
        type="button"
        className={`work-toggle steward-work-steps-trigger${open ? ' is-open' : ''}`}
        data-steward-progress-bar="steps"
        {...(turnState ? { 'data-turn-state': turnState } : {})}
        aria-expanded={open}
        aria-controls={panelId}
        onClick={toggle}
      >
        {live ? <span className="steward-work-breath-dot" aria-hidden="true" /> : null}
        <StewardWorkLabel
          live={live}
          stopping={isStopping}
          hasUnconfirmed={hasUnconfirmed}
          startedAt={startedAt}
          endedAt={endedAt}
        />
        {(open || live) && actions.length > 0 ? (
          <span className="muted steward-work-steps-count">· {t(earlierSteps ? 'loopx.workSteps.recent' : 'view.steps', actions.length)}</span>
        ) : null}
        {failed > 0 ? (
          <span className="steward-work-steps-failures">· {t('loopx.workSteps.failures', failed)}</span>
        ) : null}
        <IconChevron size={14} open={open} />
      </button>

      {showBody ? (
        <div
          id={panelId}
          className={`work-body core-work-timeline${isLivePeek ? ' is-compact-preview' : ''}${isCompactExpanded ? ' is-compact-expanded' : ''}`}
          data-steward-steps-panel={open ? 'true' : undefined}
          data-steward-live-preview={isLivePeek ? 'true' : undefined}
          onClick={isLivePeek ? toggle : undefined}
        >
          <div
            ref={bodyRef}
            className={`core-work-timeline-scroll${isLivePeek && peekOverflow ? ' is-overflow' : ''}`}
          >
            <div ref={innerRef} className="core-work-timeline-inner">
              <CoreWorkTimeline
                steps={steps}
                live={live}
                roots={roots}
                onOpenFile={onOpenFile}
                subagentContext={subagentContext}
              />
            </div>
          </div>
        </div>
      ) : null}
    </section>
  );
}

const WorkNote = memo(function WorkNote({ text }: { text: string }) {
  return <EntityMarkdown className="markdown work-note" text={text} />;
});

/** Use the chat timeline's note boundaries and call counts, keeping Core's own detail renderer. */
export const CoreWorkTimeline = memo(function CoreWorkTimeline({
  steps,
  live,
  roots,
  onOpenFile,
  subagentContext,
}: {
  steps: readonly ManagerWorkStep[];
  live: boolean;
  roots?: readonly string[];
  onOpenFile?: (path: string) => Promise<void>;
  subagentContext?: ManagedSubagentStepContext;
}) {
  const byId = new Map(steps.map(step => [step.id, step]));
  const matchedSubagents = useMemo(
    () => (subagentContext
      ? matchSubagentSteps(steps, subagentContext.observed, subagentContext.turnWindow)
      : new Map<string, ObservedHostSubagent>()),
    [steps, subagentContext],
  );
  const entries: WorkEntry[] = [];
  const summaries = new Set<WorkEntry>();
  for (const step of steps) {
    const { id, title, state: status, note } = step;
    if (note) entries.push({ kind: 'note', key: 'note-' + id, text: note });
    if (step.kind === 'reasoning') {
      if (step.reasoning_summary === true && step.detail) {
        const summary: WorkEntry = { kind: 'note', key: 'summary-' + id, text: step.detail };
        summaries.add(summary);
        entries.push(summary);
      }
      continue;
    }
    const kind = step.kind === 'command'
      ? step.verb === 'read' || step.verb === 'search' ? step.verb : 'execute'
      : step.kind;
    const state = status === 'running' ? (live ? 'in_progress' : 'interrupted') : status;
    entries.push({ kind: 'step', step: { id, title, kind, status: state, diffs: [] } });
  }
  const rows = (items: typeof steps) => (
    <StepList
      groups={groupStewardWorkSteps(items, live, roots, subagentContext ? { keepSubagentStepsSeparate: true } : undefined)}
      live={live}
      roots={roots}
      onOpenFile={onOpenFile}
      subagentContext={subagentContext}
      matchedSubagents={matchedSubagents}
    />
  );
  return <>{workSections(entries).map(section => {
    if (section.kind === 'note' && summaries.has(section)) {
      return <div className="work-note" key={section.key} style={{ whiteSpace: 'pre-wrap' }}>{section.text}</div>;
    }
    if (section.kind === 'note') return <WorkNote key={section.key} text={section.text} />;
    if (section.kind !== 'run') return null;
    if (!subagentContext) {
      return <WorkRun key={section.key} steps={section.steps}>
        {() => rows(section.steps.map(step => byId.get(step.id)!))}
      </WorkRun>;
    }
    const chunks: Array<{ kind: 'run'; steps: typeof section.steps } | { kind: 'subagent'; step: ManagerWorkStep }> = [];
    for (const entryStep of section.steps) {
      const fullStep = byId.get(entryStep.id)!;
      if (isSubagentSpawnStep(fullStep)) {
        chunks.push({ kind: 'subagent', step: fullStep });
      } else {
        const last = chunks[chunks.length - 1];
        if (last && last.kind === 'run') last.steps.push(entryStep);
        else chunks.push({ kind: 'run', steps: [entryStep] });
      }
    }
    return chunks.map((chunk, idx) => (
      chunk.kind === 'subagent'
        ? (
          <div key={`${section.key}:sa:${chunk.step.id}`} className="managed-subagent-inline-wrap">
            {rows([chunk.step])}
          </div>
        )
        : (
          <WorkRun key={`${section.key}:run:${idx}`} steps={chunk.steps}>
            {() => rows(chunk.steps.map(step => byId.get(step.id)!))}
          </WorkRun>
        )
    ));
  })}</>;
});

function FileTargetButton({
  fullTarget,
  displayTarget,
  onOpenFile,
}: {
  fullTarget: string;
  displayTarget: string;
  onOpenFile?: (path: string) => Promise<void>;
}) {
  const { note, act, defaultTitle } = useFileLinkAction(fullTarget, onOpenFile);

  return (
    <div className="steward-work-step-target">
      <button
        type="button"
        className="file-link steward-work-step-target-btn"
        title={defaultTitle}
        onClick={act}
      >
        {displayTarget}
      </button>
      {note ? (
        <span className="file-link-note steward-work-step-target-note" role="status">
          {note}
        </span>
      ) : null}
    </div>
  );
}

function subagentStatusLabel(status: ReturnType<typeof resolveInlineSubagentStatus>): string {
  switch (status) {
    case 'running': return t('status.running');
    case 'completed': return t('mainConv.dock.status.completed');
    case 'failed': return t('mainConv.dock.status.failed');
    case 'cancelled': return t('loopx.subagentCard.cancelled');
    case 'launched': return t('loopx.subagentCard.launched');
  }
}

function InlineSubagentCard({
  step,
  context,
  observed,
  detailId,
  isExpanded,
  onToggleDetail,
}: {
  step: ManagerWorkStep;
  context: ManagedSubagentStepContext;
  observed?: ObservedHostSubagent;
  detailId: string;
  isExpanded: boolean;
  onToggleDetail: () => void;
}) {
  const parsed = useMemo(() => parseSubagentStepDetail(step), [step]);
  const status = resolveInlineSubagentStatus(step, observed);
  const entry = useMemo(
    () => buildInlineSubagentEntry(context.goalId, context.sessionId, step, observed),
    [context.goalId, context.sessionId, step, observed],
  );
  const roleLabel = observed?.role || parsed.role || parsed.typeName || t('loopx.subagentCard.defaultRole');
  const metaParts = [parsed.typeName ?? observed?.typeName, parsed.model].filter(
    (part): part is string => Boolean(part && part !== roleLabel),
  );
  const safeDetailLines = useMemo(() => {
    const lines: string[] = [];
    if (parsed.toolName) lines.push(`Tool: ${parsed.toolName}`);
    if (roleLabel) lines.push(`Role: ${roleLabel}`);
    const typeName = parsed.typeName ?? observed?.typeName;
    if (typeName) lines.push(`TypeName: ${typeName}`);
    if (parsed.model) lines.push(`Model: ${parsed.model}`);
    if (entry.conversationId) lines.push(`ConversationId: ${entry.conversationId}`);
    return lines;
  }, [parsed.toolName, parsed.typeName, parsed.model, observed?.typeName, roleLabel, entry.conversationId]);
  const canInspect = Boolean(entry.conversationId && context.onOpenSubagent);
  const tone = status === 'running' ? 'is-running' : status === 'failed' ? 'is-failed' : status === 'completed' ? 'is-completed' : 'is-settled';

  return (
    <li
      className={`step ${status} managed-subagent-card-item`}
      data-work-step={step.id}
      data-subagent-card="true"
      data-subagent-status={status}
      data-subagent-conversation-id={entry.conversationId ?? undefined}
    >
      <div className="managed-subagent-card">
        <div className="managed-subagent-card-main">
          <span className={`managed-subagent-card-icon ${tone}`} aria-hidden="true">
            <ActivityIcon kind="tool" size={14} />
          </span>
          <div className="managed-subagent-card-copy">
            <strong className="managed-subagent-card-role" title={roleLabel}>{roleLabel}</strong>
            {metaParts.length > 0 ? (
              <span className="managed-subagent-card-meta" title={metaParts.join(' · ')}>
                {metaParts.join(' · ')}
              </span>
            ) : null}
          </div>
        </div>
        <div className="managed-subagent-card-side">
          <span className={`managed-subagent-card-status ${tone}`} role="status">
            {status === 'running' ? <span className="managed-subagent-card-dot" aria-hidden="true" /> : null}
            <span>{subagentStatusLabel(status)}</span>
          </span>
          {canInspect ? (
            <button
              type="button"
              className="managed-subagent-card-action"
              data-testid="inline-subagent-open"
              onClick={event => {
                event.stopPropagation();
                context.onOpenSubagent?.(entry);
              }}
            >
              <span>{t('loopx.subagentCard.inspect')}</span>
              <IconChevron size={12} />
            </button>
          ) : safeDetailLines.length > 0 ? (
            <button
              type="button"
              className="managed-subagent-card-detail-toggle"
              aria-label={t('loopx.workSteps.inspect')}
              title={t('loopx.workSteps.inspect')}
              aria-expanded={isExpanded}
              aria-controls={detailId}
              onClick={event => {
                event.stopPropagation();
                onToggleDetail();
              }}
            >
              <IconChevron size={12} open={isExpanded} />
            </button>
          ) : null}
        </div>
      </div>
      {!canInspect && isExpanded && safeDetailLines.length > 0 ? (
        <div id={detailId} className="step-detail steward-work-step-detail managed-subagent-card-detail">
          <div className="step-detail-content">
            <pre className="steward-work-step-code">
              <code>{safeDetailLines.join('\n')}</code>
            </pre>
          </div>
        </div>
      ) : null}
    </li>
  );
}

function StepList({
  groups,
  live,
  roots,
  onOpenFile,
  subagentContext,
  matchedSubagents,
}: {
  groups: ReturnType<typeof groupStewardWorkSteps>;
  live: boolean;
  roots?: readonly string[];
  onOpenFile?: (path: string) => Promise<void>;
  subagentContext?: ManagedSubagentStepContext;
  matchedSubagents: ReadonlyMap<string, ObservedHostSubagent>;
}) {
  const panelId = useId();
  const rootList = useMemo(
    () => (roots?.length ? roots.map(root => root.trim()).filter(root => root && root !== '/') : []),
    [roots],
  );
  const [expandedIds, setExpandedIds] = useState<ReadonlySet<string>>(() => new Set());
  const toggleRow = (id: string) => {
    setExpandedIds(current => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  return (
    <ul className="steward-work-steps-list">
      {groups.map(group => {
        const single = group.items.length === 1 ? group.items[0]! : null;
        const isExpanded = group.expandable && expandedIds.has(group.id);
        const detailId = `${panelId}-detail-${group.id}`;
        if (single && subagentContext && isSubagentSpawnStep(single.step)) {
          return (
            <InlineSubagentCard
              key={group.id}
              step={single.step}
              context={subagentContext}
              observed={matchedSubagents.get(single.step.id)}
              detailId={detailId}
              isExpanded={isExpanded}
              onToggleDetail={() => toggleRow(group.id)}
            />
          );
        }
        const badge = group.state === 'failed'
          ? (group.exitCode !== undefined && group.exitCode !== 0
            ? t('loopx.workSteps.exit', group.exitCode)
            : t('loopx.workSteps.failed'))
          : group.state === 'unknown'
            ? t('loopx.workSteps.unknown')
            : group.state === 'running'
              ? t('step.running')
              : null;
        const elapsed = single?.step.duration_ms === undefined ? null : stepElapsedLabel(single.step.duration_ms);

        const rowInner = (
          <>
            <span className={`steward-step-ico is-${group.state}`} aria-hidden="true">
              <ActivityIcon kind={group.activityKind} size={15} />
            </span>
            <span className="step-title steward-work-step-title" title={group.fullTitle ?? group.title}>{group.title}</span>
            {group.items.length > 1 ? (
              <span className="steward-work-step-mult">×{group.items.length}</span>
            ) : null}
            {badge || elapsed ? (
              <span className={`step-status steward-work-step-badge is-${group.state}`}>{[badge, elapsed].filter(Boolean).join(' · ')}</span>
            ) : null}
          </>
        );

        return (
          <li
            key={group.id}
            className={`step ${group.state} steward-work-step-item is-${group.state}${isExpanded ? ' is-expanded' : ''}`}
            data-step-state={group.state}
            {...(single
              ? { 'data-work-step': single.step.id }
              : { 'data-work-step-group': group.groupKey, 'data-work-step-count': group.items.length })}
          >
            {group.expandable ? (
              <button
                type="button"
                className="step-head steward-work-step-row is-expandable"
                aria-expanded={isExpanded}
                aria-controls={detailId}
                onClick={() => toggleRow(group.id)}
              >
                {rowInner}
              </button>
            ) : (
              <div className="step-head steward-work-step-row">{rowInner}</div>
            )}

            {isExpanded ? (
              single ? (
                <div id={detailId} className="step-detail steward-work-step-detail">
                  <div className="step-detail-content">
                    {single.fullTarget ? (
                      single.isFileTarget ? (
                        <FileTargetButton
                          fullTarget={single.fullTarget}
                          displayTarget={single.displayTarget ?? single.fullTarget}
                          onOpenFile={onOpenFile}
                        />
                      ) : (
                        <div className="steward-work-step-target" title={single.fullTarget}>
                          {single.displayTarget ?? single.fullTarget}
                        </div>
                      )
                    ) : null}
                    {single.rawDetail ? (
                      <pre className={single.isShellCommand ? 'step-command steward-work-step-code' : 'steward-work-step-code'}>
                        <code>{single.rawDetail}</code>
                      </pre>
                    ) : null}
                  </div>
                </div>
              ) : (
                <div id={detailId} className="step-detail steward-work-step-detail is-group">
                  <div className="step-detail-content">
                    <ul className="steward-work-step-sublist">
                      {group.items.map((item, idx) => {
                        const rawLabel = item.step.title || item.title;
                        const label = rootList.length ? shortenPaths(rawLabel, rootList) : rawLabel;
                        return (
                          <li
                            key={item.step.id}
                            className="steward-work-step-subitem"
                            data-work-step={item.step.id}
                          >
                            <div className="steward-work-step-subhead">
                              <span className={`steward-step-ico is-${item.step.state === 'running' && !live ? 'unknown' : item.step.state}`} aria-hidden="true">
                                <ActivityIcon kind={item.activityKind} size={13} />
                              </span>
                              <span className="steward-work-step-sublabel" title={rawLabel}>{label}</span>
                              <span className="steward-work-step-subidx">#{idx + 1}</span>
                            </div>
                            {item.rawDetail && item.rawDetail !== item.step.title ? (
                              <pre className={item.isShellCommand ? 'step-command steward-work-step-code' : 'steward-work-step-code'}>
                                <code>{item.rawDetail}</code>
                              </pre>
                            ) : null}
                          </li>
                        );
                      })}
                    </ul>
                  </div>
                </div>
              )
            ) : null}
          </li>
        );
      })}
    </ul>
  );
}
