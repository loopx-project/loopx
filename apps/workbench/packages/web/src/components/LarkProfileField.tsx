import { useId } from 'react';
import { isValidLarkProfileDraft } from '@loopx/lark/profile';
import { t } from '../i18n';

export function LarkProfileField({ profile = '', onChange, disabled }: {
  profile?: string; onChange: (value: string) => void; disabled?: boolean;
}) {
  const errorId = useId();
  const invalid = !isValidLarkProfileDraft(profile);
  return <label className="personal-setting-line">
    <span>{t('lark.profile')}{invalid && <small className="personal-warning" id={errorId} role="alert">{t('lark.profileInvalid')}</small>}</span>
    <input value={profile} placeholder={t('lark.profilePlaceholder')} disabled={disabled} spellCheck={false}
      aria-invalid={invalid} aria-describedby={invalid ? errorId : undefined} onChange={e => onChange(e.target.value)} />
  </label>;
}
