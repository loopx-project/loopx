import { useCallback, useEffect, useId, useMemo, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import type { AssessmentCitation } from '../../../../../../loopx/control_plane/capabilities/trajectory_assessment_types';
import type { TrajectoryCaseStudy } from '../../../../../../loopx/control_plane/capabilities/trajectory_case_study';
import { locale, localeTag, t } from '../i18n';
import { getLoopxHostId } from '../loopx/host-url';
import {
  computeCaseSeriesLayout,
  readCaseStudyCitation,
  type CaseStudyCitationRead,
  type CaseStudyPackDetail,
  type CaseStudyPackSummary,
  type CaseStudySeries,
} from '../loopx/research-case-study';
import { DialogSurface } from './Dialog';
import { EntityMarkdown } from './EntityMarkdown';
import { IconClose } from './icons';

function CaseSeriesFigure({ series }: { series: CaseStudySeries }) {
  const layout = useMemo(() => computeCaseSeriesLayout(series, localeTag()), [series]);
  return (
    <figure className="research-case-series">
      <figcaption>
        <strong>{series.label}</strong> <span>· {series.unit}</span>
      </figcaption>
      <ol className="research-case-series-points" role="list">
        {layout.points.map((point, index) => (
          <li key={`${point.label}-${index}`}>
            <span className="research-case-chart-label">{point.label}</span>
            <span className="research-case-chart-value">
              {point.formattedValue ?? t('loopx.caseStudy.unrecordedPoint')}
            </span>
            <span className="research-case-chart-track" aria-hidden="true">
              <span className="research-case-chart-zero" style={{ insetInlineStart: `${layout.zeroPct}%` }} />
              {point.barStartPct !== null && point.barWidthPct !== null && point.markPct !== null ? (
                <>
                  <span
                    className="research-case-chart-bar"
                    style={{
                      insetInlineStart: `${point.barStartPct}%`,
                      inlineSize: `${point.barWidthPct}%`,
                    }}
                  />
                  <span className="research-case-chart-mark" style={{ insetInlineStart: `${point.markPct}%` }} />
                </>
              ) : null}
            </span>
          </li>
        ))}
      </ol>
    </figure>
  );
}

export function ResearchCaseStudyArticle({
  token,
  goalId,
  parentGoalId,
  packs,
  pack,
  unreadablePacks = false,
  onSelectPack,
  toolbarRight,
}: {
  token?: string;
  goalId: string;
  parentGoalId?: string | null;
  packs: readonly CaseStudyPackSummary[];
  pack: CaseStudyPackDetail | null;
  unreadablePacks?: boolean;
  onSelectPack: (packId: string) => void;
  toolbarRight?: ReactNode;
}) {
  const hostId = getLoopxHostId();
  const dialogTitleId = useId();
  const articleRef = useRef<HTMLElement>(null);
  const citationOriginRef = useRef<HTMLButtonElement | null>(null);
  const citationAbortRef = useRef<AbortController | null>(null);

  const [activeCitation, setActiveCitation] = useState<AssessmentCitation | null>(null);
  const [citationData, setCitationData] = useState<CaseStudyCitationRead | null>(null);
  const [citationLoading, setCitationLoading] = useState(false);
  const [citationError, setCitationError] = useState<string | null>(null);

  const loadCitation = useCallback(
    async (citation: AssessmentCitation) => {
      if (!pack) return;
      citationAbortRef.current?.abort();
      const controller = new AbortController();
      citationAbortRef.current = controller;
      setActiveCitation(citation);
      setCitationData(null);
      setCitationError(null);
      setCitationLoading(true);
      try {
        const read = await readCaseStudyCitation(token, goalId, pack, citation, controller.signal, hostId);
        if (controller.signal.aborted) return;
        setCitationData(read);
      } catch (cause) {
        if (controller.signal.aborted) return;
        setCitationError(cause instanceof Error ? cause.message : String(cause));
      } finally {
        if (!controller.signal.aborted) setCitationLoading(false);
      }
    },
    [token, goalId, pack, hostId],
  );

  useEffect(() => {
    return () => citationAbortRef.current?.abort();
  }, [goalId, pack?.pack_id]);

  const closeCitation = useCallback(() => {
    citationAbortRef.current?.abort();
    setActiveCitation(null);
    setCitationData(null);
    setCitationError(null);
    setCitationLoading(false);
    const origin = citationOriginRef.current;
    citationOriginRef.current = null;
    if (origin && typeof origin.focus === 'function') {
      origin.focus({ preventScroll: true });
    }
  }, []);

  const study: TrajectoryCaseStudy | undefined = pack?.case_study;
  const currentUiLang = locale();
  const showVersionPicker = packs.length > 1 || (packs.length === 1 && !study);
  const sectionPrefix = `case-section-${pack?.pack_id ?? 'default'}-`;

  const renderCitations = (citations: readonly AssessmentCitation[], keyPrefix: string) => (
    <ul className="research-case-citations" role="list">
      {citations.map((citation, idx) => (
        <li key={`${keyPrefix}-${idx}`}>
          <button
            type="button"
            className="research-case-citation-btn"
            onClick={event => {
              citationOriginRef.current = event.currentTarget;
              void loadCitation(citation);
            }}
          >
            <span>{t('loopx.caseStudy.citationRange', citation.source_id, citation.first_line, citation.last_line)}</span>
            <span aria-hidden="true">↗</span>
          </button>
        </li>
      ))}
    </ul>
  );

  return (
    <div className="research-case-reader" data-testid="research-case-reader">
      {(showVersionPicker || toolbarRight) && (
        <div className="research-case-toolbar">
          {showVersionPicker ? (
            <label className="research-case-version-field">
              <span>{t('loopx.caseStudy.versionLabel')}</span>
              <select
                className="goal-research-select"
                aria-label={t('loopx.caseStudy.versionLabel')}
                value={pack?.pack_id ?? ''}
                onChange={event => {
                  if (event.target.value) onSelectPack(event.target.value);
                }}
              >
                {!pack && <option value="">{t('loopx.caseStudy.chooseVersion')}</option>}
                {packs.map(item => (
                  <option key={item.pack_id} value={item.pack_id}>
                    {item.case_study_summary?.title ? `${item.title} · ${item.case_study_summary.title}` : item.title}
                  </option>
                ))}
              </select>
            </label>
          ) : <span />}
          {toolbarRight ? <div className="goal-research-actions">{toolbarRight}</div> : null}
        </div>
      )}

      {unreadablePacks && (
        <p className="goal-research-banner" role="status">{t('loopx.caseStudy.unreadablePacks')}</p>
      )}

      {!study || !pack ? (
        <p className="goal-research-banner" role="status">{t('loopx.caseStudy.noStudyInPack')}</p>
      ) : (
        <article
          ref={articleRef}
          className="research-case-study"
          lang={study.language === 'zh' ? 'zh-CN' : 'en'}
        >
          <header className="research-case-opening">
            <div className="research-case-badges">
              <span className="goal-research-badge is-leader">{pack.scope.case_id}</span>
              {parentGoalId && (
                <span className="goal-research-badge">{t('loopx.caseStudy.parentGoalBadge', parentGoalId)}</span>
              )}
              <span className="goal-research-badge">{t('loopx.caseStudy.readOnlyBoundary')}</span>
            </div>
            <h2 tabIndex={-1}>{study.title}</h2>
            {pack.applicability !== 'current' && (
              <p className="research-case-warning" role="status">
                {t('loopx.caseStudy.historicalNotice')}
              </p>
            )}
            {study.language !== (currentUiLang === 'zh' ? 'zh' : 'en') && (
              <p className="research-case-lang-note" role="status">
                {study.language === 'en'
                  ? t('loopx.caseStudy.originalEnNotice')
                  : t('loopx.caseStudy.originalZhNotice')}
              </p>
            )}
            <EntityMarkdown className="research-case-lead" text={study.summary} />

            <details className="goal-research-provenance research-case-provenance">
              <summary>{t('loopx.caseStudy.provenanceToggle')}</summary>
              {renderCitations(study.citations, 'summary')}
              <p className="research-case-disclaimer">{t('loopx.caseStudy.provenanceDisclaimer')}</p>
              <dl className="goal-research-provenance-grid">
                <div>
                  <dt>{t('loopx.caseStudy.windowLabel')}</dt>
                  <dd>{pack.scope.window}</dd>
                </div>
                <div>
                  <dt>{t('loopx.caseStudy.runLabel')}</dt>
                  <dd>{pack.scope.run_id}</dd>
                </div>
                <div>
                  <dt>{t('loopx.caseStudy.revisionLabel')}</dt>
                  <dd>{pack.scope.revision}</dd>
                </div>
                <div>
                  <dt>{t('loopx.caseStudy.solverGoalLabel')}</dt>
                  <dd>{pack.scope.goal_id}</dd>
                </div>
              </dl>
            </details>
          </header>

          <div className="research-case-layout">
            <nav className="research-case-outline" aria-label={t('loopx.caseStudy.contentsLabel')}>
              {study.sections.map((section, index) => {
                const targetId = `${sectionPrefix}${section.id}`;
                return (
                  <a
                    key={section.id}
                    href={`#${targetId}`}
                    onClick={event => {
                      if (
                        event.defaultPrevented ||
                        event.button !== 0 ||
                        event.metaKey ||
                        event.ctrlKey ||
                        event.altKey ||
                        event.shiftKey
                      ) {
                        return;
                      }
                      event.preventDefault();
                      const el = document.getElementById(targetId);
                      if (el && articleRef.current?.contains(el)) {
                        el.focus({ preventScroll: true });
                        el.scrollIntoView?.({ block: 'start' });
                      }
                    }}
                  >
                    <span className="research-case-outline-num">{String(index + 1).padStart(2, '0')}</span>
                    <span>{section.title}</span>
                  </a>
                );
              })}
            </nav>

            <div className="research-case-sections">
              {study.sections.map((section, index) => (
                <section
                  key={section.id}
                  id={`${sectionPrefix}${section.id}`}
                  className="research-case-section"
                  tabIndex={-1}
                >
                  <div className="research-case-section-head">
                    <span className="research-case-section-num">{String(index + 1).padStart(2, '0')}</span>
                    <h3>{section.title}</h3>
                  </div>
                  <EntityMarkdown className="research-case-prose" text={section.text} />

                  {section.series ? <CaseSeriesFigure series={section.series} /> : null}

                  {section.table ? (
                    <div
                      className="goal-research-table-wrap research-case-table-wrap"
                      tabIndex={0}
                      role="region"
                      aria-label={section.title}
                    >
                      <table className="goal-research-table research-case-table">
                        <thead>
                          <tr>
                            {section.table.columns.map((col, colIndex) => (
                              <th key={colIndex} scope="col">{col}</th>
                            ))}
                          </tr>
                        </thead>
                        <tbody>
                          {section.table.rows.map((row, rowIndex) => (
                            <tr key={rowIndex}>
                              {row.map((cell, cellIndex) =>
                                cellIndex === 0 ? (
                                  <th key={cellIndex} scope="row">{cell}</th>
                                ) : (
                                  <td key={cellIndex}>
                                    <EntityMarkdown text={cell} />
                                  </td>
                                ),
                              )}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ) : null}

                  {section.timeline ? (
                    <ol className="research-case-timeline">
                      {section.timeline.map((entry, entryIndex) => (
                        <li key={entryIndex}>
                          <span className="research-case-event-label">{entry.label}</span>
                          <div className="research-case-event-body">
                            <h4>{entry.title}</h4>
                            <EntityMarkdown text={entry.text} />
                          </div>
                        </li>
                      ))}
                    </ol>
                  ) : null}

                  <details className="goal-research-provenance research-case-sources">
                    <summary>{t('loopx.caseStudy.sourcesToggle')}</summary>
                    {renderCitations(section.citations, section.id)}
                  </details>
                </section>
              ))}

              {study.limitations.length > 0 && (
                <section className="research-case-section research-case-limitations">
                  <h3>{t('loopx.caseStudy.limitationsTitle')}</h3>
                  <ul>
                    {study.limitations.map((item, idx) => (
                      <li key={idx}>{item}</li>
                    ))}
                  </ul>
                </section>
              )}
            </div>
          </div>
        </article>
      )}

      {activeCitation
        ? (() => {
            const dialogBody = (
              <>
                <header className="panel-head">
                  <h2 id={dialogTitleId} className="panel-title">
                    {t(
                      'loopx.caseStudy.citationDialogTitle',
                      activeCitation.source_id,
                      activeCitation.first_line,
                      activeCitation.last_line,
                    )}
                  </h2>
                  <button
                    type="button"
                    className="icon-btn"
                    aria-label={t('common.close')}
                    onClick={closeCitation}
                  >
                    <IconClose size={18} />
                  </button>
                </header>
                <div className="research-turn-cost-body research-case-citation-body">
                  {citationLoading && <p role="status">{t('common.loading')}</p>}
                  {citationError && (
                    <p className="goal-failure" role="alert">
                      {citationError}{' '}
                      <button
                        type="button"
                        className="ghost"
                        onClick={() => void loadCitation(activeCitation)}
                      >
                        {t('common.retry')}
                      </button>
                    </p>
                  )}
                  {citationData && (
                    <>
                      <div className="research-case-citation-meta">
                        <code>{citationData.artifact}</code>
                        {citationData.applicability === 'historical' && (
                          <span>{t('loopx.caseStudy.citationHistorical')}</span>
                        )}
                      </div>
                      <pre className="research-case-citation-pre">
                        {citationData.text.split('\n').map((line, offset) => (
                          <div key={offset} className="research-case-citation-line">
                            <span className="research-case-line-no">{citationData.first_line + offset}</span>
                            <span>{line}</span>
                          </div>
                        ))}
                      </pre>
                    </>
                  )}
                </div>
              </>
            );
            return typeof document !== 'undefined' && document.body ? (
              createPortal(
                <DialogSurface
                  labelledBy={dialogTitleId}
                  className="research-turn-cost-dialog research-case-citation-dialog"
                  onClose={closeCitation}
                >
                  {dialogBody}
                </DialogSurface>,
                document.body,
              )
            ) : (
              <section
                role="dialog"
                aria-modal="true"
                aria-labelledby={dialogTitleId}
                className="dialog research-turn-cost-dialog research-case-citation-dialog"
              >
                {dialogBody}
              </section>
            );
          })()
        : null}
    </div>
  );
}
