import { useEffect, useId, useMemo, useState } from 'react';
import { t } from '../i18n';
import { durationLabel } from '../timeline';
import type { ManagerTurnState } from '../loopx/manager';
import type { ManagerWorkStep } from '../loopx/manager-steps';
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
  const [now, setNow] = useState(() => new Date(Date.now()).toISOString());
  useEffect(() => {
    if (!live || !startedAt) return;
    const tick = () => setNow(new Date(Date.now()).toISOString());
    tick();
    const timer = setInterval(tick, 1000);
    const hasDoc = typeof document !== 'undefined' && typeof document.addEventListener === 'function';
    if (hasDoc) document.addEventListener('visibilitychange', tick);
    return () => {
      clearInterval(timer);
      if (hasDoc) document.removeEventListener('visibilitychange', tick);
    };
  }, [live, startedAt]);

  const time = startedAt ? durationLabel(startedAt, live ? now : (endedAt ?? now)) : '';
  let label: string;
  if (stopping) {
    label = time ? `${t('loopx.stopping')} · ${time}` : t('loopx.stopping');
  } else if (phaseLabel) {
    label = time ? `${phaseLabel} · ${time}` : phaseLabel;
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
  /** Bounded live-only Core work steps; stored history remains authoritative once the turn ends. */
  steps: readonly ManagerWorkStep[];
  live: boolean;
  stopping?: boolean;
  /** Turn lifecycle phase so 0-step sending/streaming/stopping windows show immediate progress. */
  turnState?: ManagerTurnState;
  startedAt?: string | null;
  endedAt?: string | null;
}

/**
 * ThreadView-aligned borderless execution line and hairline compact tool timeline for the steward.
 * Live preview only: terminal readback replaces this with the Core's stored conversation.
 */
export function StewardWorkSteps({
  statusSteps = [],
  steps,
  live,
  stopping = false,
  turnState,
  startedAt = null,
  endedAt = null,
}: StewardWorkStepsProps) {
  const [open, setOpen] = useState(false);
  const [expandedIds, setExpandedIds] = useState<ReadonlySet<string>>(() => new Set());
  const panelId = useId();
  const isStopping = stopping || turnState === 'stopping';

  const headline = useMemo(
    () => resolveStewardProgressLabel({ statusSteps, workSteps: steps, live, stopping: isStopping, turnState }),
    [statusSteps, steps, live, isStopping, turnState],
  );
  const groups = useMemo(() => groupStewardWorkSteps(steps, live), [steps, live]);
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
      <section className="row work steward-work-steps is-status-only" aria-label={t('loopx.stewardSteps')}>
        <div
          className="work-toggle steward-work-steps-bar"
          role="status"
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
            <span className="work-active" title={headline}>
              {startedAt ? `· ${headline}` : headline}
            </span>
          ) : null}
        </div>
      </section>
    );
  }

  const failed = steps.filter(step => step.state === 'failed').length;
  const hasUnconfirmed = !live && steps.some(step => step.state === 'running');
  const showActiveSummary = live && !open && activeCount > 0 && Boolean(activeTitle);
  const showStatusHeadline = live && !open && !showActiveSummary && Boolean(activeTitle) && activeTitle !== t('loopx.workSteps.working');

  const toggleRow = (id: string) => {
    setExpandedIds(current => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  return (
    <section className="row work steward-work-steps" aria-label={t('loopx.stewardSteps')}>
      <button
        type="button"
        className={`work-toggle steward-work-steps-trigger${open ? ' is-open' : ''}`}
        data-steward-progress-bar="steps"
        {...(turnState ? { 'data-turn-state': turnState } : {})}
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => setOpen(value => !value)}
      >
        {live ? <span className="steward-work-breath-dot" aria-hidden="true" /> : null}
        <StewardWorkLabel
          live={live}
          stopping={isStopping}
          hasUnconfirmed={hasUnconfirmed}
          startedAt={startedAt}
          endedAt={endedAt}
        />
        {!showActiveSummary ? (
          <span className="muted steward-work-steps-count">· {t('view.steps', steps.length)}</span>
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
        <div id={panelId} className="work-body steward-work-steps-panel" data-steward-steps-panel="true">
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
                    : null;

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
        </div>
      ) : null}
    </section>
  );
}
