import type { ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { t } from '../i18n';
import { IconEdit, IconMore, IconSparkle } from './icons';
import { Popover } from './Popover';

export function GoalReaderMenu({ headerSlot, onRenameGoal, onAutoRenameGoal, autoRenamingGoal = false, children }: {
  headerSlot?: HTMLElement | null;
  onRenameGoal?: () => void;
  onAutoRenameGoal?: () => void;
  autoRenamingGoal?: boolean;
  children?: (close: () => void) => ReactNode;
}) {
  const menu = <Popover label={t('a2ui.more')} triggerLabel={t('a2ui.more')} triggerTestId="goal-reader-menu"
    align="end" placement="below" triggerClassName="icon-btn" trigger={<IconMore size={19} />}
    panelClassName="gs-menu">
    {close => <>
      <button type="button" data-testid="goal-reader-rename" disabled={!onRenameGoal}
        title={onRenameGoal ? undefined : t('loopx.goal.renameUnavailable')}
        onClick={() => { close(); onRenameGoal?.(); }}>
        <IconEdit size={15} />{t('loopx.goal.rename')}
      </button>
      {onAutoRenameGoal && (
        <button type="button" data-testid="goal-reader-autotitle" disabled={autoRenamingGoal}
          onClick={() => { close(); onAutoRenameGoal(); }}>
          <IconSparkle size={15} />{t(autoRenamingGoal ? 'actions.autotitling' : 'actions.autotitle')}
        </button>
      )}
      {children?.(close)}
    </>}
  </Popover>;
  return headerSlot ? createPortal(menu, headerSlot) : menu;
}
