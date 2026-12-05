import { useState } from 'react';
import { t } from '../i18n';
import {
  IconBack,
  IconChevronRight,
  IconDesktop,
  IconFiles,
  IconMore,
  IconOverview,
  IconTerminal,
  IconTrace,
  IconWorktree,
} from './icons';

export interface LoopRightRailProps {
  /** Controlled collapsed state; when omitted the rail manages its own collapse toggle. */
  collapsed?: boolean;
  /** Initial collapsed state for uncontrolled usage. */
  defaultCollapsed?: boolean;
  /** Called when the user expands or collapses the rail. */
  onToggleCollapsed?: () => void;
  /** Toggles the original overview panel (goal, todos and what needs the owner) beside the conversation. */
  onToggleOverview?: () => void;
  overviewOpen?: boolean;
  /** How many overview items wait on the owner; collapsed shows a dot, expanded shows a count badge. */
  overviewNeeds?: number;
  overviewBusy?: boolean;
  /** Opens the workbench's own files panel. */
  onOpenFiles?: () => void;
  filesOpen?: boolean;
  /** Opens the workbench's own git / worktree panel. */
  onOpenGit?: () => void;
  gitOpen?: boolean;
  /** Opens the workbench's own terminal panel. */
  onOpenTerminal?: () => void;
  terminalOpen?: boolean;
  /** Opens the workbench's own trace panel. */
  onOpenTrace?: () => void;
  traceOpen?: boolean;
  /** Toggles the workbench's own desktop panel. */
  onToggleDesktop?: () => void;
  desktopOpen?: boolean;
  /** Opens the thread's "more" menu, anchored just below the rail button's bottom-left corner. */
  onOpenMore?: (x: number, y: number) => void;
}

const toolClass = (open: boolean | undefined) => `wb-rail-btn${open ? ' active' : ''}`;

/**
 * Collapsible vertical icon rail along the desktop right edge.
 *
 * When collapsed, it rests as one quiet edge arrow (carrying a status dot while items wait on the
 * owner). When expanded, it shows only the original workbench icons in place — overview (with its
 * count badge), files, git, terminal, trace, desktop and more — opening each native panel directly.
 */
export function LoopRightRail({
  collapsed,
  defaultCollapsed = false,
  onToggleCollapsed,
  onToggleOverview,
  overviewOpen = false,
  overviewNeeds = 0,
  overviewBusy,
  onOpenFiles,
  filesOpen = false,
  onOpenGit,
  gitOpen = false,
  onOpenTerminal,
  terminalOpen = false,
  onOpenTrace,
  traceOpen = false,
  onToggleDesktop,
  desktopOpen = false,
  onOpenMore,
}: LoopRightRailProps) {
  const [internalCollapsed, setInternalCollapsed] = useState(defaultCollapsed);
  const isCollapsed = collapsed ?? internalCollapsed;
  const handleToggleCollapsed = () => {
    if (onToggleCollapsed) onToggleCollapsed();
    else setInternalCollapsed((prev) => !prev);
  };

  const needsAttention = Boolean(overviewNeeds && overviewNeeds > 0);
  const anyPanelOpen = Boolean(
    overviewOpen || filesOpen || gitOpen || terminalOpen || traceOpen || desktopOpen,
  );
  const hasTools = Boolean(
    onOpenFiles || onOpenGit || onOpenTerminal || onOpenTrace || onToggleDesktop || onOpenMore,
  );
  const hasAnyButton = Boolean(onToggleOverview || hasTools);

  if (isCollapsed) {
    return (
      <nav
        className="wb-right-rail is-collapsed"
        data-testid="wb-right-rail"
        data-collapsed="true"
        aria-label={t('rail.label')}
      >
        <button
          type="button"
          className={`wb-rail-edge-toggle${needsAttention ? ' attention' : ''}${anyPanelOpen ? ' has-open' : ''}`}
          data-testid="rail-btn-expand"
          aria-label={t('rail.expand')}
          aria-expanded={false}
          title={needsAttention ? `${t('rail.expand')} · ${t('overview.needsYou', overviewNeeds)}` : t('rail.expand')}
          onClick={handleToggleCollapsed}
        >
          <IconBack size={14} />
          {needsAttention && <span className="wb-rail-dot" aria-hidden="true" />}
        </button>
      </nav>
    );
  }

  return (
    <nav
      className="wb-right-rail"
      data-testid="wb-right-rail"
      data-collapsed="false"
      aria-label={t('rail.label')}
    >
      {hasAnyButton && (
        <>
          <button
            type="button"
            className="wb-rail-btn wb-rail-collapse-btn"
            data-testid="rail-btn-collapse"
            aria-label={t('rail.collapse')}
            aria-expanded={true}
            title={t('rail.collapse')}
            onClick={handleToggleCollapsed}
          >
            <IconChevronRight size={14} />
          </button>
          <span className="wb-rail-sep" aria-hidden="true" />
        </>
      )}

      {onToggleOverview && (
        <button
          type="button"
          className={`wb-rail-btn${overviewOpen ? ' active' : ''}${needsAttention ? ' attention' : ''}`}
          data-testid="rail-btn-overview"
          aria-label={t('overview.label')}
          aria-pressed={Boolean(overviewOpen)}
          aria-busy={overviewBusy}
          title={needsAttention ? t('overview.needsYou', overviewNeeds) : t('overview.label')}
          onClick={onToggleOverview}
        >
          <IconOverview size={16} />
          {needsAttention && (
            <span className="wb-rail-badge" aria-hidden="true">
              {overviewNeeds > 9 ? '9+' : overviewNeeds}
            </span>
          )}
        </button>
      )}

      {onToggleOverview && hasTools && <span className="wb-rail-sep" aria-hidden="true" />}

      {onOpenFiles && (
        <button
          type="button"
          className={toolClass(filesOpen)}
          data-testid="rail-btn-files"
          aria-label={t('files.files')}
          aria-pressed={Boolean(filesOpen)}
          title={t('files.files')}
          onClick={onOpenFiles}
        >
          <IconFiles size={16} />
        </button>
      )}

      {onOpenGit && (
        <button
          type="button"
          className={toolClass(gitOpen)}
          data-testid="rail-btn-git"
          aria-label={t('git.label')}
          aria-pressed={Boolean(gitOpen)}
          title={t('git.label')}
          onClick={onOpenGit}
        >
          <IconWorktree size={16} />
        </button>
      )}

      {onOpenTerminal && (
        <button
          type="button"
          className={toolClass(terminalOpen)}
          data-testid="rail-btn-terminal"
          aria-label={t('actions.terminal')}
          aria-pressed={Boolean(terminalOpen)}
          title={t('actions.terminal')}
          onClick={onOpenTerminal}
        >
          <IconTerminal size={16} />
        </button>
      )}

      {onOpenTrace && (
        <button
          type="button"
          className={toolClass(traceOpen)}
          data-testid="rail-btn-trace"
          aria-label={t('trace.openTrace')}
          aria-pressed={Boolean(traceOpen)}
          title={t('trace.openTrace')}
          onClick={onOpenTrace}
        >
          <IconTrace size={16} />
        </button>
      )}

      {onToggleDesktop && (
        <button
          type="button"
          className={toolClass(desktopOpen)}
          data-testid="rail-btn-desktop"
          aria-label={t('desktop.title')}
          aria-pressed={Boolean(desktopOpen)}
          title={t('desktop.title')}
          onClick={onToggleDesktop}
        >
          <IconDesktop size={16} />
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
          <IconMore size={16} />
        </button>
      )}
    </nav>
  );
}
