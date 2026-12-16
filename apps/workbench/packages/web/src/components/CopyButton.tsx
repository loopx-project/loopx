import { useEffect, useState } from 'react';
import { copyText } from '../clipboard';
import { t } from '../i18n';
import { IconCheck, IconCopy } from './icons';

/** Copies `text`, saying so the way every copy button here does; `label` names what is copied. */
export function CopyButton({ text, label, size = 15 }: { text: string; label: string; size?: number }) {
  const [state, setState] = useState<'idle' | 'done' | 'failed'>('idle');
  useEffect(() => {
    if (state === 'idle') return;
    const timer = setTimeout(() => setState('idle'), 1600);
    return () => clearTimeout(timer);
  }, [state]);
  return (
    <button
      type="button"
      className="quiet-btn"
      aria-label={label}
      title={state === 'failed' ? t('view.copyFailed') : state === 'done' ? t('common.copied') : label}
      onClick={async () => setState((await copyText(text)) ? 'done' : 'failed')}
    >
      {state === 'done' ? <IconCheck size={size} /> : <IconCopy size={size} />}
    </button>
  );
}
