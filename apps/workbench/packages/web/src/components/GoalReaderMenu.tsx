import type { ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { t } from '../i18n';
import { IconEdit, IconMore } from './icons';
import { Popover } from './Popover';

export function GoalReaderMenu({ headerSlot, onRenameGoal, renameLast = false, children }: {
  headerSlot?: HTMLElement | null;
  onRenameGoal?: () => void;
  /** Lists renaming after the page's own actions, for a page about something narrower than the Goal. */
  renameLast?: boolean;
  children?: (close: () => void) => ReactNode;
}) {
  const renameItem = (close: () => void) => <button type="button" data-testid="goal-reader-rename" disabled={!onRenameGoal}
    title={onRenameGoal ? undefined : t('loopx.goal.renameUnavailable')}
    onClick={() => { close(); onRenameGoal?.(); }}>
    <IconEdit size={15} />{t('loopx.goal.rename')}
  </button>;
  const menu = <Popover label={t('a2ui.more')} triggerLabel={t('a2ui.more')} triggerTestId="goal-reader-menu"
    align="end" placement="below" triggerClassName="icon-btn" trigger={<IconMore size={19} />}
    panelClassName="gs-menu">
    {close => <>
      {!renameLast && renameItem(close)}
      {children?.(close)}
      {renameLast && renameItem(close)}
    </>}
  </Popover>;
  return headerSlot ? createPortal(menu, headerSlot) : menu;
}
