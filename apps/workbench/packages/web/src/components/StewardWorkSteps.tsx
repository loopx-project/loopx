import { Fragment, memo, useId, useMemo, useState } from 'react';
import { t } from '../i18n';
import { stepElapsedLabel, workSections, type WorkEntry } from '../timeline';
import { EntityMarkdown } from './EntityMarkdown';
import { RUN_FOLD_MIN, WorkRun, useWorkDuration } from './WorkTimeline';
import type { ManagerTurnState } from '../loopx/manager';
import { workActions, type ManagerWorkStep } from '../loopx/manager-steps';
import {
  groupStewardWorkSteps,
  resolveActiveWorkSummary,
  resolveStewardProgressLabel,
} from '../loopx/steward-work-steps';
import { ActivityIcon, IconChevron } from './icons';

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
  initiallyOpen?: boolean;
  earlierSteps?: boolean;
  /** Visible, bounded steps from the Core stream. */
  steps: readonly ManagerWorkStep[];
  live: boolean;
  stopping?: boolean;
  /** Turn lifecycle phase so 0-step sending/streaming/stopping windows show immediate progress. */
  turnState?: ManagerTurnState;
  startedAt?: string | null;
  endedAt?: string | null;
  /** Show completed tool rows individually instead of folding them into a run summary. */
  expandCompletedRuns?: boolean;
}

/** Live progress for both steward and managed turns. */
export function StewardWorkSteps({
  initiallyOpen = false,
  earlierSteps = false,
  statusSteps = [],
  steps,
  live,
  stopping = false,
  turnState,
  startedAt = null,
  endedAt = null,
  expandCompletedRuns = false,
}: StewardWorkStepsProps) {
  const [expanded, setExpanded] = useState<boolean>();
  const actions = useMemo(() => workActions(steps), [steps]);
  const openByDefault = initiallyOpen || steps.some(step => step.note);
  const chronological = openByDefault || actions.length !== steps.length;
  const open = expanded ?? openByDefault;
  const panelId = useId();
  const isStopping = stopping || turnState === 'stopping';

  const headline = useMemo(
    () => resolveStewardProgressLabel({ statusSteps, workSteps: actions, live, stopping: isStopping, turnState }),
    [statusSteps, actions, live, isStopping, turnState],
  );
  const groups = useMemo(() => groupStewardWorkSteps(actions, live), [actions, live]);
  const { activeCount, activeTitle } = useMemo(
    () => resolveActiveWorkSummary(groups, statusSteps, live),
    [groups, statusSteps, live],
  );

  if (steps.length === 0) {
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
  const showActiveSummary = live && !open && activeCount > 0 && Boolean(activeTitle);
  const showStatusHeadline = live && !open && !showActiveSummary && Boolean(activeTitle) && activeTitle !== t('loopx.workSteps.working');

  return (
    <section className="row work steward-work-steps" aria-label={t('loopx.workSteps.inspect')}>
      <button
        type="button"
        className={`work-toggle steward-work-steps-trigger${open ? ' is-open' : ''}`}
        data-steward-progress-bar="steps"
        {...(turnState ? { 'data-turn-state': turnState } : {})}
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => setExpanded(!open)}
      >
        {live ? <span className="steward-work-breath-dot" aria-hidden="true" /> : null}
        <StewardWorkLabel
          live={live}
          stopping={isStopping}
          hasUnconfirmed={hasUnconfirmed}
          startedAt={startedAt}
          endedAt={endedAt}
        />
        {!showActiveSummary && actions.length > 0 ? (
          <span className="muted steward-work-steps-count">· {t(earlierSteps ? 'loopx.workSteps.recent' : 'view.steps', actions.length)}</span>
        ) : null}
        {showActiveSummary ? (
          <span className="work-active" title={activeTitle}>· {t('view.runningSteps', activeCount, activeTitle)}</span>
        ) : null}
        {showStatusHeadline ? (
          <span className="work-active" title={activeTitle}>· {activeTitle}</span>
        ) : null}
        {failed > 0 ? (
          <span className="steward-work-steps-failures">· {t('loopx.workSteps.failures', failed)}</span>
        ) : null}
        <IconChevron size={14} open={open} />
      </button>

      {open ? (
        <div id={panelId} className={chronological ? 'work-body core-work-timeline' : 'work-body steward-work-steps-panel'} data-steward-steps-panel="true">
          {chronological
            ? <CoreWorkTimeline steps={steps} live={live} expandCompletedRuns={expandCompletedRuns} />
            : <StepList groups={groups} live={live} />}
        </div>
      ) : null}
    </section>
  );
}

const WorkNote = memo(function WorkNote({ text }: { text: string }) {
  return <EntityMarkdown className="markdown work-note" text={text} />;
});

/** Use the chat timeline's note boundaries and call counts, keeping Core's own detail renderer. */
export const CoreWorkTimeline = memo(function CoreWorkTimeline({ steps, live, expandCompletedRuns = false }: {
  steps: readonly ManagerWorkStep[]; live: boolean; expandCompletedRuns?: boolean;
}) {
  const byId = new Map(steps.map(step => [step.id, step]));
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
    entries.push({ kind: 'step', step: { id, title, kind, status, diffs: [] } });
  }
  const rows = (items: typeof steps) => <StepList groups={groupStewardWorkSteps(items, live)} live={live} />;
  return <>{workSections(entries).map(section => {
    if (section.kind === 'note' && summaries.has(section)) {
      return <div className="work-note" key={section.key} style={{ whiteSpace: 'pre-wrap' }}>{section.text}</div>;
    }
    if (section.kind === 'note') return <WorkNote key={section.key} text={section.text} />;
    if (section.kind !== 'run') return null;
    // Split at failures and active commands so folding never reorders them.
    const spans: (typeof section.steps)[] = [];
    for (const step of section.steps) {
      const previous = spans.at(-1);
      if (previous && (previous[0].status === 'completed') === (step.status === 'completed')) previous.push(step);
      else spans.push([step]);
    }
    return spans.map(span => {
      const key = span[0].id;
      const render = () => rows(span.map(step => byId.get(step.id)!));
      return !expandCompletedRuns && span.length >= RUN_FOLD_MIN && span[0].status === 'completed'
        ? <WorkRun key={key} steps={span}>{render}</WorkRun>
        : <Fragment key={key}>{render()}</Fragment>;
    });
  })}</>;
});

function StepList({ groups, live }: { groups: ReturnType<typeof groupStewardWorkSteps>; live: boolean }) {
  const panelId = useId();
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
        const badge = group.state === 'failed'
          ? (group.exitCode !== undefined && group.exitCode !== 0
            ? t('loopx.workSteps.exit', group.exitCode)
            : t('loopx.workSteps.failed'))
          : group.state === 'unknown'
            ? t('loopx.workSteps.unknown')
            : group.state === 'running'
              ? t('step.running')
              : single?.step.duration_ms === undefined ? null : stepElapsedLabel(single.step.duration_ms);

        const rowInner = (
          <>
            <span className={`steward-step-ico is-${group.state}`} aria-hidden="true">
              <ActivityIcon kind={group.activityKind} size={15} />
            </span>
            <span className="step-title steward-work-step-title" title={group.title}>{group.title}</span>
            {group.items.length > 1 ? (
              <span className="steward-work-step-mult">×{group.items.length}</span>
            ) : null}
            {badge ? (
              <span className={`step-status steward-work-step-badge is-${group.state}`}>{badge}</span>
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
                      <div className="steward-work-step-target">{single.fullTarget}</div>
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
                      {group.items.map((item, idx) => (
                        <li
                          key={item.step.id}
                          className="steward-work-step-subitem"
                          data-work-step={item.step.id}
                        >
                          <div className="steward-work-step-subhead">
                            <span className={`steward-step-ico is-${item.step.state === 'running' && !live ? 'unknown' : item.step.state}`} aria-hidden="true">
                              <ActivityIcon kind={item.activityKind} size={13} />
                            </span>
                            <span className="steward-work-step-sublabel">{item.step.title || item.title}</span>
                            <span className="steward-work-step-subidx">#{idx + 1}</span>
                          </div>
                          {item.rawDetail && item.rawDetail !== item.step.title ? (
                            <pre className={item.isShellCommand ? 'step-command steward-work-step-code' : 'steward-work-step-code'}>
                              <code>{item.rawDetail}</code>
                            </pre>
                          ) : null}
                        </li>
                      ))}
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
