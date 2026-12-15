import { useState } from 'react';
import { t } from '../i18n';
import { CORE_GOAL_TITLE_MAX, renameGoal } from '../loopx/actions';
import { Dialog } from './Dialog';

export function RenameGoalDialog({ token, goalId, title, onClose, onSaved }: {
  token: string;
  goalId: string;
  title: string;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState('');
  const save = async (value?: string) => {
    if (!value || saving) return;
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
    confirmDisabled={saving} cancelDisabled={saving} onConfirm={save} onCancel={onClose}>
    {failure && <p role="alert" className="dialog-message">{failure}</p>}
  </Dialog>;
}
