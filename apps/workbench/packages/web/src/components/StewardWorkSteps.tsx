import { useId, useMemo, useState } from 'react';
import { t } from '../i18n';
import type { ManagerWorkStep } from '../loopx/manager-steps';
import {
  groupStewardWorkSteps,
  resolveStewardProgressLabel,
  type WorkStepVisualState,
} from '../loopx/steward-work-steps';
import { IconChevron } from './icons';

function StepStateGlyph({ state }: { state: WorkStepVisualState }) {
  if (state === 'running') {
    return (
      <span className="steward-step-glyph is-running" aria-hidden="true">
        <svg width={14} height={14} viewBox="0 0 16 16" fill="none">
          <circle cx={8} cy={8} r={5.75} stroke="currentColor" strokeOpacity={0.22} strokeWidth={1.6} />
          <path
            className="steward-step-glyph-arc"
            d="M8 2.25A5.75 5.75 0 0 1 13.75 8"
            stroke="currentColor"
            strokeWidth={1.7}
            strokeLinecap="round"
          />
          <circle cx={8} cy={8} r={1.8} fill="currentColor" />
        </svg>
      </span>
    );
  }
  if (state === 'failed') {
    return (
      <span className="steward-step-glyph is-failed" aria-hidden="true">
        <svg width={14} height={14} viewBox="0 0 16 16" fill="none">
          <circle cx={8} cy={8} r={6} stroke="currentColor" strokeWidth={1.4} />
          <path d="M5.75 5.75l4.5 4.5M10.25 5.75l-4.5 4.5" stroke="currentColor" strokeWidth={1.5} strokeLinecap="round" />
        </svg>
      </span>
    );
  }
  if (state === 'unknown') {
    return (
      <span className="steward-step-glyph is-unknown" aria-hidden="true">
        <svg width={14} height={14} viewBox="0 0 16 16" fill="none">
          <circle cx={8} cy={8} r={6} stroke="currentColor" strokeWidth={1.4} strokeDasharray="2.5 2.5" />
          <path d="M6.6 6.3a1.5 1.5 0 1 1 2.15 1.35c-.5.24-.75.5-.75 1.1" stroke="currentColor" strokeWidth={1.4} strokeLinecap="round" />
          <circle cx={8} cy={11.3} r={0.8} fill="currentColor" />
        </svg>
      </span>
    );
  }
  return (
    <span className="steward-step-glyph is-completed" aria-hidden="true">
      <svg width={14} height={14} viewBox="0 0 16 16" fill="none">
        <path d="M3.5 8.4l2.9 2.9L12.6 5.1" stroke="currentColor" strokeWidth={1.7} strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    </span>
  );
}

export interface StewardWorkStepsProps {
  /** Raw activity phase labels from turn.steps; protocol-ack noise is filtered out. */
  statusSteps?: readonly string[];
  /** Bounded live-only Core work steps; stored history remains authoritative once the turn ends. */
  steps: readonly ManagerWorkStep[];
  live: boolean;
  stopping?: boolean;
}

/**
 * Unified single-line live execution bar and compact collapsible work timeline for the steward.
 * Live preview only: terminal readback replaces this with the Core's stored conversation.
 */
export function StewardWorkSteps({
  statusSteps = [],
  steps,
  live,
  stopping = false,
}: StewardWorkStepsProps) {
  const [open, setOpen] = useState(false);
  const [expandedIds, setExpandedIds] = useState<ReadonlySet<string>>(() => new Set());
  const panelId = useId();

  const headline = useMemo(
    () => resolveStewardProgressLabel({ statusSteps, workSteps: steps, live, stopping }),
    [statusSteps, steps, live, stopping],
  );
  const groups = useMemo(() => groupStewardWorkSteps(steps, live), [steps, live]);

  if (steps.length === 0) {
    if (!headline) return null;
    return (
      <section className="steward-work-steps is-status-only" aria-label={t('loopx.stewardSteps')}>
        <div className="steward-work-steps-bar" role="status" data-steward-progress-bar="status-only">
          <StepStateGlyph state={live ? 'running' : 'unknown'} />
          <span className="steward-work-steps-status">{headline}</span>
        </div>
      </section>
    );
  }

  const failed = steps.filter(step => step.state === 'failed').length;
  const hasUnconfirmed = !live && steps.some(step => step.state === 'running');
  const barState: WorkStepVisualState = live
    ? 'running'
    : hasUnconfirmed
      ? 'unknown'
      : failed > 0
        ? 'failed'
        : 'completed';
  const countLabel = t('loopx.workSteps.executedCount', steps.length);

  const toggleRow = (id: string) => {
    setExpandedIds(current => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  return (
    <section className="steward-work-steps" aria-label={t('loopx.stewardSteps')}>
      <button
        type="button"
        className={`steward-work-steps-trigger${open ? ' is-open' : ''}`}
        data-steward-progress-bar="steps"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => setOpen(value => !value)}
      >
        <StepStateGlyph state={barState} />
        {headline ? (
          <>
            <span className="steward-work-steps-status">{headline}</span>
            <span className="steward-work-steps-sep"> · </span>
          </>
        ) : null}
        <span className="steward-work-steps-count">{countLabel}</span>
        {failed > 0 ? (
          <>
            <span className="steward-work-steps-sep"> · </span>
            <span className="steward-work-steps-failures">{t('loopx.workSteps.failures', failed)}</span>
          </>
        ) : null}
        <span className="steward-work-steps-chevron" aria-hidden="true">
          <IconChevron size={13} open={open} />
        </span>
      </button>

      {open ? (
        <div id={panelId} className="steward-work-steps-panel" data-steward-steps-panel="true">
          <ul className="steward-work-steps-list">
            {groups.map(group => {
              const single = group.items.length === 1 ? group.items[0]! : null;
              const isExpanded = group.expandable && expandedIds.has(group.id);
              const detailId = `${panelId}-detail-${group.id}`;
              const badge = group.state === 'failed'
                ? (group.exitCode !== undefined && group.exitCode !== 0
                  ? `${t('loopx.workSteps.failed')} · ${t('loopx.workSteps.exit', group.exitCode)}`
                  : t('loopx.workSteps.failed'))
                : group.state === 'unknown'
                  ? t('loopx.workSteps.unknown')
                  : null;

              const rowInner = (
                <>
                  <StepStateGlyph state={group.state} />
                  <span className="steward-work-step-title" title={group.title}>{group.title}</span>
                  {group.items.length > 1 ? (
                    <span className="steward-work-step-mult">×{group.items.length}</span>
                  ) : null}
                  {badge ? (
                    <span className={`steward-work-step-badge is-${group.state}`}>{badge}</span>
                  ) : null}
                  {group.expandable ? (
                    <span className="steward-work-step-chev" aria-hidden="true">
                      <IconChevron size={12} open={isExpanded} />
                    </span>
                  ) : null}
                </>
              );

              return (
                <li
                  key={group.id}
                  className={`steward-work-step-item is-${group.state}${isExpanded ? ' is-expanded' : ''}`}
                  data-step-state={group.state}
                  {...(single
                    ? { 'data-work-step': single.step.id }
                    : { 'data-work-step-group': group.groupKey, 'data-work-step-count': group.items.length })}
                >
                  {group.expandable ? (
                    <button
                      type="button"
                      className="steward-work-step-row is-expandable"
                      aria-expanded={isExpanded}
                      aria-controls={detailId}
                      onClick={() => toggleRow(group.id)}
                    >
                      {rowInner}
                    </button>
                  ) : (
                    <div className="steward-work-step-row">{rowInner}</div>
                  )}

                  {isExpanded ? (
                    single ? (
                      <div id={detailId} className="steward-work-step-detail">
                        {single.fullTarget ? (
                          <div className="steward-work-step-target">{single.fullTarget}</div>
                        ) : null}
                        {single.rawDetail ? (
                          <pre className="steward-work-step-code"><code>{single.rawDetail}</code></pre>
                        ) : null}
                      </div>
                    ) : (
                      <div id={detailId} className="steward-work-step-detail is-group">
                        <ul className="steward-work-step-sublist">
                          {group.items.map((item, idx) => (
                            <li
                              key={item.step.id}
                              className="steward-work-step-subitem"
                              data-work-step={item.step.id}
                            >
                              <div className="steward-work-step-subhead">
                                <StepStateGlyph state={item.step.state === 'running' && !live ? 'unknown' : item.step.state} />
                                <span className="steward-work-step-sublabel">{item.step.title || item.title}</span>
                                <span className="steward-work-step-subidx">#{idx + 1}</span>
                              </div>
                              {item.rawDetail && item.rawDetail !== item.step.title ? (
                                <pre className="steward-work-step-code"><code>{item.rawDetail}</code></pre>
                              ) : null}
                            </li>
                          ))}
                        </ul>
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
