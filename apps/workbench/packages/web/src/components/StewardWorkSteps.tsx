import { useId, useState } from 'react';
import { t } from '../i18n';
import type { ManagerWorkStep } from '../loopx/manager-steps';

/** Live preview only: terminal readback replaces this with the Core's stored conversation. */
export function StewardWorkSteps({ steps, live }: { steps: readonly ManagerWorkStep[]; live: boolean }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const failed = steps.filter(step => step.state === 'failed').length;
  return <section className="steward-work-steps">
    <button type="button" className="ghost" aria-expanded={open} aria-controls={id} onClick={() => setOpen(value => !value)}>
      {t('loopx.workSteps.title', steps.length)}{failed ? ` · ${t('loopx.workSteps.failures', failed)}` : ''}
    </button>
    {open && <div id={id}>
      <p className="steward-work-steps-note">{t('loopx.workSteps.liveOnly')}</p>
      <ol>{steps.map(step => <li key={step.id} data-work-step={step.id}>
        <div className="steward-work-step-head"><span>{step.title || t('loopx.workSteps.untitled')}</span>
          <small>{t(step.state === 'running' && !live ? 'loopx.workSteps.unknown' : `loopx.workSteps.${step.state}`)}
            {step.exit_code !== undefined ? ` · ${t('loopx.workSteps.exit', step.exit_code)}` : ''}
          </small>
        </div>
        {step.detail ? <pre>{step.detail}</pre> : null}
      </li>)}</ol>
    </div>}
  </section>;
}
