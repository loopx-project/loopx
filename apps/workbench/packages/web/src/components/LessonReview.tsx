import { useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import { squadLibrary, type Squad, type SquadMember } from '../loopx/manager';
import { redactRawPathsInText } from '../loopx/scope-paths';
import type { LessonResult } from '../loopx/squad-performance';
import { IconChevron } from './icons';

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

export function LessonReview({item, session, token, delta}: {
  item: LessonResult; session?: string; token?: string; delta: string;
}) {
  const [open, setOpen] = useState(false);
  const [library, setLibrary] = useState<Squad[]>();
  const [pending, setPending] = useState(false);
  const [failed, setFailed] = useState(false);
  const flight = useRef<AbortController | null>(null);
  useEffect(() => () => flight.current?.abort(), [session, token]);
  const source = library?.find(s => item.comparisons.some(c => c.version === s.id));
  const member = source?.members.find(m => m.agent_id === item.agent && m.role === item.role);
  const request = async (paused?: boolean) => {
    if (!session || flight.current) return;
    const controller = new AbortController();
    flight.current = controller;
    setPending(true);
    setFailed(false);
    try {
      const data = await squadLibrary(token, session, paused !== undefined && source
        ? {operation:'set_lesson_paused', squad_id:source.id, agent_id:item.agent, paused}
        : {operation:'list_squads'}, controller.signal);
      if (!controller.signal.aborted) setLibrary(data);
    } catch {
      if (!controller.signal.aborted) setFailed(true);
    } finally {
      if (flight.current === controller) flight.current = null;
      if (!controller.signal.aborted) setPending(false);
    }
  };
  const label = {keep:'gp.keep', watch:'gp.watch', insufficient:'gp.insufficient', retire:'gp.retire'} as const;
  return <div className="gl-method">
    <button type="button" className="gp-method" aria-expanded={open}
      onClick={() => { if (!open) void request(); setOpen(!open); }}>
      <span className="gl-name"><strong>{item.agent} · {redactRawPathsInText(item.role || item.id)}</strong>
        <small>{t('gp.bases', item.distinct)}　{item.id.slice(0,12)}</small></span>
      <span className="gl-badge" data-advice={item.advice}>{t(label[item.advice])}</span>
      <span>{t('gp.results',item.better,item.same,item.worse)}</span>
      <b>Token {delta}</b><IconChevron open={open} size={16}/>
    </button>
    {open && <div className="gl-details">
      <p>{t('gp.criteria')}</p>
      {item.comparisons.map(c => <div className="gl-pair" key={c.id}>
        <span>{c.baseline} → {c.withGoal}</span>
        <strong>{c.before}/{c.possible} → {c.after}/{c.possible}</strong>
      </div>)}
      {pending && <p role="status">{t('common.loading')}</p>}
      {failed ? <div role="alert">{t('loopx.squad.error')}
        <button className="gt-toggle" type="button" onClick={() => void request()}>{t('loopx.lead.refresh')}</button></div>
        : source && member?.lesson ? <LessonSwitch key={source.id} squad={source} member={member}
            pending={pending} onChange={paused => void request(paused)}/>
        : session && library && <p>{t('gp.archived')}</p>}
    </div>}
  </div>;
}
