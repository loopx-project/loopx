import { createContext, useCallback, useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { useIsCompact } from '../hooks';
import { t } from '../i18n';
import { defaultSidebarWidth, savedSidebarWidth, SIDEBAR_HIDDEN_KEY, SIDEBAR_WIDTH_KEY } from '../sidebar';
import { GoalEvidenceCard } from './GoalEvidenceCard';
import { IconBack, IconCornerUpLeft } from './icons';

export const GoalStartupEvidenceSlot = createContext<{
  goalId: string;
  token: string;
  attach: (slot: HTMLDivElement | null) => void;
} | null>(null);

function readSidebarPreference(key: string): string | null {
  try { return localStorage.getItem(key); } catch { return null; }
}

function OverviewFrame({ attach }: { attach: (slot: HTMLDivElement | null) => void }) {
  const compact = useIsCompact();
  const hidden = !compact && readSidebarPreference(SIDEBAR_HIDDEN_KEY) === '1';
  const width = savedSidebarWidth(readSidebarPreference(SIDEBAR_WIDTH_KEY)) ?? defaultSidebarWidth(window.innerWidth);
  const back = t('loopx.goalsPage.backToGoals');
  const openGoals = () => { location.hash = '#/goals'; };
  return <div className={hidden ? 'app sidebar-hidden' : 'app'} style={{ '--sidebar-w': `${width}px` } as CSSProperties}>
    <div className="shell">
      <aside className="sidebar" aria-hidden="true" />
      {!compact && !hidden && <div className="sidebar-resize-handle" aria-hidden="true" />}
      <main className="main">
        <header className="topbar">
          {compact && <button className="icon-btn menu-btn" type="button" aria-label={back} onClick={openGoals}>
            <IconBack size={22} />
          </button>}
        </header>
        <div className="back-strip">
          <button className="back-strip-main" type="button" onClick={openGoals}>
            <IconCornerUpLeft size={14} /><span className="back-strip-label">{back}</span>
          </button>
        </div>
        <div className="scroller">
          <article className="managed-goal-page">
            <div className="goal-details">
              <nav className="managed-goal-sections" aria-label={t('loopx.tabs')}>
                <button type="button" aria-current="page">{t('loopx.tabOverview')}</button>
                <button type="button" disabled>{t('loopx.tabTasks')}</button>
                <button type="button" disabled>{t('loopx.tabFiles')}</button>
              </nav>
              <div ref={attach} />
            </div>
          </article>
        </div>
      </main>
    </div>
  </div>;
}

export function GoalOverviewStartup({ scope, startWorkbench, children }: {
  scope: { goalId: string; token: string } | null;
  startWorkbench: () => void;
  children?: ReactNode;
}) {
  const [container] = useState(() => scope ? document.createElement('div') : null);
  const [released, setReleased] = useState(false);
  const hasScope = scope !== null;
  const focused = useRef<HTMLElement | null>(null);
  const workbenchSlot = useRef<HTMLDivElement | null>(null);
  const frames = useRef<{ paint: number; start?: number } | null>(null);

  const attach = useCallback((slot: HTMLDivElement | null) => {
    if (!container) return;
    if (!slot) {
      const active = document.activeElement;
      if (active instanceof HTMLElement && container.contains(active)) focused.current = active;
      return;
    }
    // Adopt the same portal so a selected measurement or opened evidence receipt survives startup.
    slot.appendChild(container);
    if (document.activeElement === document.body) focused.current?.focus({ preventScroll: true });
    focused.current = null;
  }, [container]);

  const adopt = useCallback((slot: HTMLDivElement | null) => {
    const previous = workbenchSlot.current;
    workbenchSlot.current = slot;
    attach(slot);
    if (slot || !previous) return;
    queueMicrotask(() => {
      // Returning from a different tab or a refresh uses the ordinary, fresh evidence read.
      if (!workbenchSlot.current && !previous.isConnected) setReleased(true);
    });
  }, [attach]);

  const startAfterPaint = useCallback(() => {
    if (frames.current) return;
    const pending: { paint: number; start?: number } = { paint: requestAnimationFrame(() => {
      pending.start = requestAnimationFrame(startWorkbench);
    }) };
    frames.current = pending;
  }, [startWorkbench]);

  useEffect(() => {
    if (!hasScope) return;
    // An unavailable or slow evidence host must still allow navigation in the full Workbench.
    const fallback = window.setTimeout(startWorkbench, 120);
    return () => {
      window.clearTimeout(fallback);
      const pending = frames.current;
      if (pending) {
        cancelAnimationFrame(pending.paint);
        if (pending.start !== undefined) cancelAnimationFrame(pending.start);
        frames.current = null;
      }
    };
  }, [hasScope, startWorkbench]);

  const activeScope = released ? null : scope;
  return <GoalStartupEvidenceSlot.Provider value={activeScope && { ...activeScope, attach: adopt }}>
    {activeScope && container && createPortal(
      <GoalEvidenceCard goalId={activeScope.goalId} token={activeScope.token} refreshKey={0} onReadSettled={startAfterPaint} />,
      container,
    )}
    {children ?? (scope ? <OverviewFrame attach={attach} /> : null)}
  </GoalStartupEvidenceSlot.Provider>;
}
