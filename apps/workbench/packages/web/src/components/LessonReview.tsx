import { useState } from 'react';
import { t } from '../i18n';
import { type Squad, type SquadMember } from '../loopx/manager';
import { redactRawPathsInText } from '../loopx/scope-paths';

export function LessonSwitch({squad, member, pending, onChange}: {
  squad: Squad; member: SquadMember; pending: boolean; onChange: (paused: boolean) => void;
}) {
  const [confirm, setConfirm] = useState(false);
  const paused = squad.paused_agents?.includes(member.agent_id) ?? false;
  return <div className="gl-action">
    <div><strong>{member.agent_id} · {t(paused ? 'gp.paused' : 'gp.enabled')}</strong>
      <p>{redactRawPathsInText(member.lesson)}</p></div>
    {confirm ? <>
      <p>{t(paused ? 'gp.restoreHint' : 'gp.pauseHint')}</p>
      <button className="gt-toggle" type="button" disabled={pending} onClick={() => setConfirm(false)}>{t('common.cancel')}</button>
      <button className="gt-toggle" type="button" disabled={pending} onClick={() => {
        setConfirm(false); onChange(!paused);
      }}>{t(paused ? 'gp.restoreConfirm' : 'gp.pauseConfirm')}</button>
    </> : <button className="gt-toggle" type="button" disabled={pending} onClick={() => setConfirm(true)}>
      {t(paused ? 'gp.restore' : 'gp.pause')}
    </button>}
  </div>;
}
