import { useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import { readLeadResult, squadLibrary, type LeadMode, type Squad, type SquadMember } from '../loopx/manager';
import { sameRoster, suggestedLesson } from '../loopx/squad';
import { IconAgents, IconCheck, IconChevron } from './icons';

export function SquadLibrary({session, token, mode, selected, disabled, onChoose}: {
  session: string; token?: string; mode: LeadMode; selected?: Squad; disabled: boolean;
  onChoose: (template?: Squad) => void;
}) {
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<Squad[]>([]);
  const [members, setMembers] = useState<SquadMember[]>();
  const [name, setName] = useState('');
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [removing, setRemoving] = useState('');
  const [pending, setPending] = useState(false);
  const flight = useRef<AbortController | null>(null);
  useEffect(() => () => flight.current?.abort(), [session, token]);
  const run = async (task: (signal: AbortSignal) => Promise<void>) => {
    if (flight.current || disabled) return;
    const controller = new AbortController();
    flight.current = controller;
    setPending(true);
    setError('');
    setNotice('');
    try { await task(controller.signal); }
    catch (cause) {
      if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : t('loopx.squad.error'));
    } finally {
      flight.current = null;
      if (!controller.signal.aborted) setPending(false);
    }
  };
  const locked = pending || disabled;
  const toggle = () => {
    setOpen(!open);
    setRemoving('');
    if (!open) void run(async signal => {
      const library = await squadLibrary(token, session, {operation:'list_squads'}, signal);
      if (!signal.aborted) setItems(library);
    });
  };
  const edit = () => {
    const agents = [...new Set(mode.members.map(m => m.agent_id))];
    setError('');
    const previous = items.find(s => s.id === mode.squadId && sameRoster(s, mode));
    setMembers(agents.map(agent_id => previous?.members.find(m => m.agent_id === agent_id) ?? {agent_id, role:'', lesson:''}));
    setName(previous?.name ?? '');
    setNotice('');
  };
  const collect = () => run(async signal => {
    if (!members) return;
    let found = 0;
    const next = await Promise.all(members.map(async member => {
      if (member.lesson.trim()) return member;
      const row = [...mode.deliveries].reverse().find(r => r.agent_id === member.agent_id && r.status === 'accepted');
      if (!row) return member;
      const result = await readLeadResult(token, session, row.operation_id, row.agent_id, signal);
      if (result.status !== 'accepted' || result.error) throw new Error(t('loopx.squad.error'));
      const lesson = suggestedLesson(result.artifacts);
      if (lesson) found++;
      return {...member, lesson};
    }));
    if (!signal.aborted) { setMembers(next); setNotice(t('loopx.squad.collected', found)); }
  });
  const save = () => run(async signal => {
    if (!members) return;
    const library = await squadLibrary(token, session, {operation:'save_squad', name:name.trim(), members}, signal);
    if (signal.aborted) return;
    setItems(library);
    setMembers(undefined);
    setNotice(t('loopx.squad.saved'));
  });
  const remove = (id: string) => run(async signal => {
    const library = await squadLibrary(token, session, {operation:'delete_squad', squad_id:id}, signal);
    if (signal.aborted) return;
    if (selected?.id === id) onChoose();
    setItems(library);
    setRemoving('');
  });
  const patch = (index: number, changes: Partial<SquadMember>) =>
    setMembers(rows => rows?.map((row, i) => index === i ? {...row,...changes} : row));
  return <div className="gs-library">
    <button type="button" className="gt-toggle" aria-expanded={open} onClick={toggle} disabled={locked}>
      <IconAgents size={16}/>{t('loopx.squad.title')}<IconChevron size={15} open={open}/>
    </button>
    {open && <div className="gs-panel">
      {error && <p role="alert">{error}</p>}
      {notice && <p role="status">{notice}</p>}
      {pending && <p role="status">{t('common.loading')}</p>}
      {members ? <>
        <label>{t('loopx.squad.name')}<input value={name} maxLength={60} disabled={locked}
          onChange={e => setName(e.target.value)}/></label>
        <div className="gs-bar"><strong>{mode.coordinator} · {mode.budget?.toLocaleString()} tokens</strong>
          {mode.deliveries.some(row => row.status === 'accepted') &&
            <button type="button" className="gt-toggle" disabled={locked} onClick={collect}>{t('loopx.squad.collect')}</button>}</div>
        {members.map((m, i) => <div key={m.agent_id} className="gs-editor">
          <label><strong>{m.agent_id}</strong>
            <input value={m.role} maxLength={160} disabled={locked} placeholder={t('loopx.squad.role')}
              aria-label={m.agent_id + ' · ' + t('loopx.squad.role')} onChange={e => patch(i, {role:e.target.value})}/></label>
          <textarea rows={3} maxLength={600} value={m.lesson} disabled={locked} placeholder={t('loopx.squad.method')}
            aria-label={m.agent_id + ' · ' + t('loopx.squad.method')} onChange={e => patch(i, {lesson:e.target.value})}/>
        </div>)}
        <p>{t('loopx.squad.privacy')}</p>
        <div className="gs-bar">
          <button type="button" className="gt-toggle" disabled={locked} onClick={() => {setMembers(undefined); setNotice('');}}>{t('common.cancel')}</button>
          <button type="button" className="gt-primary" disabled={!name.trim() || locked} onClick={save}>{t('loopx.squad.save')}</button>
        </div>
      </> : <>
        {mode.coordinator && mode.members.length > 0 && <button type="button" className="gt-toggle" disabled={locked} onClick={edit}>{t('loopx.squad.new')}</button>}
        {!items.length && !pending && !error && <p>{t('loopx.squad.empty')}</p>}
        {items.map(s => <div key={s.id} className="gs-item">
          <div className="gs-bar"><strong>{s.name}</strong><small>{s.source_goal} · {s.id.slice(0,8)}</small></div>
          <p>{[s.coordinator,...s.members.map(m => m.agent_id)].join(' · ')}　{t('loopx.squad.count',s.members.filter(m => m.lesson).length)}</p>
          {removing === s.id ? <div className="gs-bar"><span>{t('loopx.squad.confirm')}</span>
            <button type="button" className="gt-toggle" disabled={locked} onClick={() => setRemoving('')}>{t('common.cancel')}</button>
            <button type="button" className="gt-toggle" disabled={locked} onClick={() => remove(s.id)}>{t('loopx.squad.delete')}</button>
          </div> : <div className="gs-bar">
            <button type="button" className="gt-toggle" disabled={locked} onClick={() => setRemoving(s.id)}>{t('loopx.squad.delete')}</button>
            <button type="button" className="gt-toggle" disabled={locked || !mode.agents.includes(s.coordinator)}
              onClick={() => {onChoose(s); setOpen(false);}}>{t('loopx.squad.use')}</button>
          </div>}
        </div>)}
      </>}
    </div>}
    {selected && <div className="gs-item gs-selected">
      <div className="gs-bar"><strong><IconCheck size={15}/> {selected.name}</strong>
        <button type="button" disabled={locked} className="gt-toggle" onClick={() => onChoose()}>{t('loopx.squad.clear')}</button></div>
      <small>{selected.source_goal} · {selected.id.slice(0,8)}</small>
      {selected.members.map(m => <div key={m.agent_id}><strong>{m.agent_id}　{m.role}</strong>{m.lesson && <p>{m.lesson}</p>}</div>)}
      {mode.coordinator === selected.coordinator && !sameRoster(selected, mode)
        ? <p role="alert">{t('loopx.squad.mismatch')}</p> : <p>{t('loopx.squad.check')}</p>}
    </div>}
  </div>;
}
