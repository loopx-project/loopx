import { useEffect, useRef, type ReactNode } from 'react';
import { t } from '../i18n';
import {
  IconAgents,
  IconClock,
  IconClose,
  IconFolder,
  IconMore,
  IconShield,
  IconTarget,
  IconTerminal,
} from './icons';

export type RightRailTab = 'overview' | 'subtasks' | 'todos' | 'supervision';

export interface LoopRightRailProps {
  /** Whether the active conversation is a loop (shows loop-specific rail items like subtasks/supervision/todos). */
  isLoop: boolean;
  /** Which slide-out drawer tab is currently open, or null when collapsed. */
  activeDrawer: RightRailTab | null;
  onSelectDrawer: (tab: RightRailTab | null) => void;
  /** Secondary workbench actions anchored into the same calm vertical rail. */
  onOpenFiles?: () => void;
  filesOpen?: boolean;
  onOpenSchedules?: () => void;
  schedulesOpen?: boolean;
  onOpenTerminal?: () => void;
  terminalOpen?: boolean;
  onOpenMore?: (x: number, y: number) => void;
  /** Drawer body rendered when activeDrawer is non-null. */
  drawerTitle?: string;
  drawerBody?: ReactNode;
}

/**
 * 36px floating right-edge vertical icon pill + slide-out overlay drawer.
 * Keeps the reading column completely centered and unobstructed until the owner requests detail.
 */
export function LoopRightRail({
  isLoop,
  activeDrawer,
  onSelectDrawer,
  onOpenFiles,
  filesOpen = false,
  onOpenSchedules,
  schedulesOpen = false,
  onOpenTerminal,
  terminalOpen = false,
  onOpenMore,
  drawerTitle,
  drawerBody,
}: LoopRightRailProps) {
  const drawerRef = useRef<HTMLDivElement>(null);
  const railRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!activeDrawer || typeof window === 'undefined') return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented) return;
      if (document.querySelector('[role="dialog"][aria-modal="true"], .menu-float')) return;
      e.stopPropagation();
      onSelectDrawer(null);
    };
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target as Node | null;
      if (!target) return;
      if (drawerRef.current?.contains(target) || railRef.current?.contains(target)) return;
      if (target instanceof Element && target.closest('.menu-float, .pop-panel.anchored-pop, [role="dialog"]')) return;
      onSelectDrawer(null);
    };
    window.addEventListener('keydown', onKeyDown, true);
    document.addEventListener('pointerdown', onPointerDown);
    return () => {
      window.removeEventListener('keydown', onKeyDown, true);
      document.removeEventListener('pointerdown', onPointerDown);
    };
  }, [activeDrawer, onSelectDrawer]);

  const toggle = (tab: RightRailTab) => {
    onSelectDrawer(activeDrawer === tab ? null : tab);
  };

  const hasUtilities = Boolean(onOpenFiles || onOpenTerminal || onOpenMore);

  return (
    <>
      {activeDrawer && drawerBody && (
        <>
          <div
            className="wb-drawer-scrim"
            data-testid="wb-drawer-scrim"
            aria-hidden="true"
            onClick={() => onSelectDrawer(null)}
          />
          <aside
            ref={drawerRef}
            className="wb-right-drawer"
            data-testid="wb-right-drawer"
            data-drawer-tab={activeDrawer}
            aria-label={drawerTitle ?? t('rail.label')}
          >
            <div className="wb-right-drawer-head">
              <span className="wb-right-drawer-title">{drawerTitle}</span>
              <button
                type="button"
                className="wb-rail-close"
                aria-label={t('rail.closeDrawer')}
                onClick={() => onSelectDrawer(null)}
              >
                <IconClose size={14} />
              </button>
            </div>
            <div className="wb-right-drawer-body">{drawerBody}</div>
          </aside>
        </>
      )}

      <nav ref={railRef} className="wb-right-rail" data-testid="wb-right-rail" aria-label={t('rail.label')}>
        <button
          type="button"
          className={`wb-rail-btn${activeDrawer === 'overview' || activeDrawer === 'todos' ? ' active' : ''}`}
          data-testid="rail-btn-overview"
          aria-label={t('rail.goalAndTodos')}
          aria-pressed={activeDrawer === 'overview' || activeDrawer === 'todos'}
          title={t('rail.goalAndTodos')}
          onClick={() => toggle('overview')}
        >
          <IconTarget size={15} />
        </button>

        {isLoop && (
          <button
            type="button"
            className={`wb-rail-btn${activeDrawer === 'subtasks' ? ' active' : ''}`}
            data-testid="rail-btn-subtasks"
            aria-label={t('rail.subtasks')}
            aria-pressed={activeDrawer === 'subtasks'}
            title={t('rail.subtasks')}
            onClick={() => toggle('subtasks')}
          >
            <IconAgents size={15} />
          </button>
        )}

        {onOpenSchedules && (
          <button
            type="button"
            className={`wb-rail-btn${schedulesOpen ? ' active' : ''}`}
            data-testid="rail-btn-schedules"
            aria-label={t('rail.schedules')}
            aria-pressed={schedulesOpen}
            title={t('rail.schedules')}
            onClick={onOpenSchedules}
          >
            <IconClock size={15} />
          </button>
        )}

        {isLoop && (
          <button
            type="button"
            className={`wb-rail-btn${activeDrawer === 'supervision' ? ' active' : ''}`}
            data-testid="rail-btn-supervision"
            aria-label={t('rail.supervision')}
            aria-pressed={activeDrawer === 'supervision'}
            title={t('rail.supervision')}
            onClick={() => toggle('supervision')}
          >
            <IconShield size={15} />
          </button>
        )}

        {hasUtilities && <span className="wb-rail-sep" aria-hidden="true" />}

        {onOpenFiles && (
          <button
            type="button"
            className={`wb-rail-btn${filesOpen ? ' active' : ''}`}
            data-testid="rail-btn-files"
            aria-label={t('rail.files')}
            aria-pressed={filesOpen}
            title={t('rail.files')}
            onClick={onOpenFiles}
          >
            <IconFolder size={15} />
          </button>
        )}

        {onOpenTerminal && (
          <button
            type="button"
            className={`wb-rail-btn${terminalOpen ? ' active' : ''}`}
            data-testid="rail-btn-terminal"
            aria-label={t('rail.terminal')}
            aria-pressed={terminalOpen}
            title={t('rail.terminal')}
            onClick={onOpenTerminal}
          >
            <IconTerminal size={15} />
          </button>
        )}

        {onOpenMore && (
          <button
            type="button"
            className="wb-rail-btn"
            data-testid="rail-btn-more"
            aria-label={t('app.threadMore')}
            title={t('app.threadMore')}
            onClick={(e) => {
              const rect = e.currentTarget.getBoundingClientRect();
              onOpenMore(rect.left, rect.bottom + 6);
            }}
          >
            <IconMore size={15} />
          </button>
        )}
      </nav>
    </>
  );
}
