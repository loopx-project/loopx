import { useState } from 'react';
import { failureLabel } from '../loopx/status';
import type { GoalDirectoryError } from '../loopx/use-status';
import { t } from '../i18n';
import { CORE_GOAL_TITLE_MAX, renameGoal } from '../loopx/actions';
import { Dialog } from './Dialog';

export function RenameGoalDialog({ token, goalId, title, directoryError, onClose, onSaved }: {
  token: string;
  goalId: string;
  title: string;
  directoryError?: GoalDirectoryError;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState('');
  const save = async (value?: string) => {
    if (!value || saving || directoryError) return;
    setSaving(true);
    setFailure('');
    try {
      await renameGoal(token, goalId, value);
    } catch (error) {
      setFailure(t('loopx.goal.renameFailed', error instanceof Error ? error.message : String(error)));
      setSaving(false);
      return;
    }
    onClose();
    onSaved();
  };

  return <Dialog title={t('loopx.goal.rename')}
    input={{ initial: title, label: t('loopx.goal.renameLabel'), maxLength: CORE_GOAL_TITLE_MAX }}
    confirmLabel={t(saving ? 'general.saving' : 'actions.save')}
    confirmDisabled={saving || !!directoryError} cancelDisabled={saving} onConfirm={save} onCancel={onClose}>
    {directoryError && <p className="goal-failure" role="alert">
      {failureLabel(directoryError.failure)} <button className="ghost" onClick={directoryError.retry}>{t('loopx.goal.refreshState')}</button>
    </p>}
    {failure && <p role="alert" className="dialog-message">{failure}</p>}
  </Dialog>;
}
