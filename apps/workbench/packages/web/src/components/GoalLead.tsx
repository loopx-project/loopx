import { useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import { randomUuid } from '../random-id';
import { redactRawPathsInText } from '../loopx/scope-paths';
import { readLeadResult, goalLeadMode, type LeadAction, type LeadMode, type Squad } from '../loopx/manager';
import { IconActivity, IconFiles, IconArrowRight, IconChevron, IconRefresh } from './icons';
import { sameRoster } from '../loopx/squad';
import { SquadPerformance } from './SquadPerformance';
import { SquadLibrary } from './SquadLibrary';
import { ArtifactFlow } from './ArtifactFlow';
import { CompareDeliveries } from './CompareDeliveries';
import { LoopCycleIcon } from './LoopCycleIcon';

function stateLabel(state: string) {
  switch (state) {
    case 'active': case 'running': return t('loopx.delivery.inProgress');
    case 'paused': return t('settings.paused');
    case 'complete': return t('loopx.lead.finished');
    case 'accepted': return t('loopx.lead.verified');
    case 'rejected': return t('loopx.delegation.rejected');
    case 'prepared': return t('loopx.lead.prepared');
    case 'blocked': return t('loopx.lead.blocked');
    case 'usageLimited': case 'budgetLimited': return t('loopx.lead.limited');
    default: return t('loopx.delegation.unknown');
  }
}

function Delivery({token, session, row, revision}: {
  revision: number;
  token?: string; session: string; row: LeadMode['deliveries'][number];
}) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<Awaited<ReturnType<typeof readLeadResult>>>();
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setData(undefined);
    setFailed(false);
    void readLeadResult(token, session, row.operation_id, row.agent_id, controller.signal)
      .then(result => { if (!controller.signal.aborted) setData(result); })
      .catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [open, session, token, row.operation_id, row.agent_id, row.status, revision]);
  const status = open && data
    ? (data.use?.state === 'unavailable' ? 'unavailable' : data.status)
    : row.status;
  return <div className="gt-delivery" data-status={status}>
    <button type="button" aria-expanded={open} onClick={() => setOpen(!open)}>
      <i aria-hidden="true"/><strong>{row.agent_id}</strong><span>{row.operation_id}</span>
      <b>{stateLabel(status)}</b><IconChevron size={16} open={open}/>
    </button>
    {open && <div className="gt-outcome">
      {failed ? <p role="alert">{t('loopx.lead.error')}</p> : !data ? t('common.loading')
        : data.error ? <p role="alert">{redactRawPathsInText(data.error)}</p>
        : data.artifacts.length ? data.artifacts.map(item => <div key={item.ref}>
            <strong>{redactRawPathsInText(item.ref)}</strong><pre>{redactRawPathsInText(item.text)}</pre>
          </div>) : t('loopx.team.noReport')}
    </div>}
  </div>;
}

function Assignments({token, session, rows, disabled, onQuote, revision}: {
  revision: number;
  token?: string; session: string; rows: LeadMode['deliveries']; disabled: boolean; onQuote: (quote: string) => void;
}) {
  const [compare, setCompare] = useState(false);
  const [attention, setAttention] = useState(false);
  const ready = rows.filter(row => row.status === 'accepted');
  const issues = rows.filter(row => !['accepted', 'prepared', 'running'].includes(row.status));
  const grouped = new Map<string, typeof rows>();
  for (const row of attention ? issues : rows) {
    const group = grouped.get(row.agent_id) ?? [];
    group.push(row);
    grouped.set(row.agent_id, group);
  }
  return <section className="gt-operations">
    <div className="gc-toolbar">
      <h4>{t('loopx.lead.operations')} · {rows.length}</h4>
      {!compare && (attention || issues.length > 0) && <button type="button" className="gt-toggle" aria-pressed={attention}
        onClick={() => setAttention(!attention)}>{t('loopx.team.attention')} · {issues.length}</button>}
      {(compare || ready.length >= 2) && <button className="gt-toggle" type="button" aria-pressed={compare}
        onClick={() => setCompare(!compare)}>{t(compare ? 'loopx.compare.back' : 'loopx.compare.open')}</button>}
    </div>
    {compare ? <CompareDeliveries revision={revision} token={token} session={session} choices={ready} disabled={disabled} onQuote={onQuote}/>
      : [...grouped].map(([agent, group]) => {
          const items = group.map(row => <Delivery key={row.operation_id} revision={revision} row={row} session={session} token={token}/>);
          return group.length === 1 ? items : <details className="gc-member" key={agent} open>
            <summary>{agent} · {group.length}</summary>{items}
          </details>;
        })}
    {!compare && !grouped.size && <p role="status">{t('loopx.team.empty')}</p>}
  </section>;
}

export function GoalLead({token, session, sync, disabled, onQuote}: {
  disabled: boolean; onQuote: (quote: string) => void;
  token?: string; session: string; sync: () => void;
}) {
  const [mode, setMode] = useState<LeadMode>();
  const [squad, setSquad] = useState<Squad>();
  const [agent, setAgent] = useState('');
  const [budget, setBudget] = useState('');
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const [revision, setRevision] = useState(0);
  const flight = useRef<AbortController | null>(null);
  const retry = useRef<{key: string; id: string} | null>(null);
  const read = async (action?: LeadAction, background = false) => {
    // A periodic status read must never swallow a user pause.
    if (flight.current) {
      if (background || pending) return;
      flight.current.abort();
    }
    const controller = new AbortController();
    flight.current = controller;
    if (!background) setPending(true);
    try {
      const data = await goalLeadMode(token, session, controller.signal, action);
      if (controller.signal.aborted) return;
      if (!mode || action) {
        setAgent(data.coordinator ?? '');
        setBudget(data.budget ? String(data.budget) : '');
      }
      // Core moves each latest observation to the tail. Preserve the user's
      // reading position across polling and keep new operations at the end.
      const order = new Map(mode?.deliveries.map((row, i) => [row.operation_id, i]));
      const index = (id: string) => order.get(id) ?? order.size;
      data.deliveries.sort((a, b) => index(a.operation_id) - index(b.operation_id));
      if (!background && !action) setRevision(n => n + 1);
      if (action?.operation === 'start' || data.executing) {
        setFlow(false);
        setSquad(undefined);
        setConfigureAgain(false);
      }
      setMode(data);
      setError('');
      if (action || mode?.busy !== data.busy) sync();
      if (action || data.executing) retry.current = null;
    } catch (cause) {
      if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : t('loopx.lead.error'));
    } finally {
      if (flight.current === controller) { flight.current = null; setPending(false); }
    }
  };
  useEffect(() => {
    void read();
    return () => { flight.current?.abort(); flight.current = null; };
  }, [session, token]);
  useEffect(() => {
    if (!mode?.enabled || error) return;
    const inFlight = mode.deliveries.some(row => ['prepared', 'running'].includes(row.status));
    if (!mode.executing && !inFlight && mode.status !== 'active') return;
    const timer = window.setInterval(() => { if (!document.hidden) void read(undefined, true); }, 5000);
    return () => window.clearInterval(timer);
  }, [mode, error]);

  const amount = Number(budget);
  const valid = mode?.agents.includes(agent) && Number.isSafeInteger(amount) && amount > 0 && amount <= 2147483647;
  const finished = mode?.status === 'complete';
  const active = mode?.enabled && !mode.paused && (mode.executing || mode.status === 'active');
  const resume = !!mode && !['absent','complete'].includes(mode.status);
  const prepared = mode && mode.coordinator === agent && mode.members.length > 0;
  const [flow, setFlow] = useState(false);
  const [performance, setPerformance] = useState(false);
  const [configureAgain, setConfigureAgain] = useState(false);
  const setup = !active && (!finished || configureAgain);
  const mismatch = squad && prepared && !sameRoster(squad, mode);
  const choose = (item?: Squad) => {
    setSquad(item);
    if (!item) return;
    setConfigureAgain(true);
    setAgent(item.coordinator);
    setBudget(String(item.budget));
  };
  const start = () => {
    if (!mode || !valid || mode.busy || pending || error || mismatch) return;
    const settings = {agent_id:agent, token_budget:amount};
    if (!prepared) { void read({operation:'configure',settings}); return; }
    const operation = resume ? 'resume' : 'start';
    const template = operation === 'start' && squad
      ? {squad_id:squad.id, paused_agents:squad.paused_agents} : {};
    const key = JSON.stringify([session,operation,settings,template]);
    if (retry.current?.key !== key) retry.current = {key,id:randomUuid()};
    void read({operation,operation_id:retry.current.id,settings,...template});
  };
  const canTrace = mode && (finished || mode.status === 'blocked') && !active && !mode.recovery;
  if (flow && mode && canTrace) return <>
    {error && <p role="alert">{error}</p>}
    <ArtifactFlow session={session} token={token} mode={mode} disabled={pending || mode.busy}
      onBack={()=>setFlow(false)} onStart={(recheck,id)=>{
        if (!mode.coordinator || !mode.budget || mode.busy || pending) return;
        void read({operation:finished ? 'start' : 'resume',operation_id:id,recheck,settings:{agent_id:mode.coordinator,token_budget:mode.budget}});
      }}/>
  </>;
  if (performance && mode?.squadName && finished && !active) return <div className="gt-run gp-view">
    <button className="gt-toggle" type="button" onClick={() => setPerformance(false)}>{t('gp.back')}</button>
    <SquadPerformance key={session} token={token} session={session} name={mode.squadName}/>
  </div>;
  return <div className="gt-run">
    <div className="gt-title"><h3><LoopCycleIcon size={32} state={mode?.executing ? 'running' : 'idle'}/>
      {t('loopx.lead.title')}</h3>
      <button type="button" className="gt-toggle" disabled={pending} onClick={() => void read()}>
        <IconRefresh size={15}/>{t('loopx.lead.refresh')}</button>
    </div>
    {error && <p role="alert">{error}</p>}
    {!mode && !error && <p role="status">{t('common.loading')}</p>}
    {mode && (!mode.configured ? <p role="status">{t('loopx.lead.missing')}</p> : <>
      {mode.enabled && mode.status !== 'absent' && <div className="gt-progress" role="status">
        <div><strong>{mode.coordinator} · {stateLabel(mode.status)}</strong>
          <span>{mode.used.toLocaleString()} / {mode.budget?.toLocaleString()} tokens</span></div>
        <progress max={mode.budget || 1} value={mode.used}/>
      </div>}
      {mode.squadName && !setup && <div className="gp-bar">
        <p className="gs-applied"><strong>{t('loopx.squad.applied')} · {mode.squadName}</strong></p>
        {finished && !active && <button className="gt-toggle" type="button" onClick={() => setPerformance(true)}>
          <IconActivity size={16}/>{t('gp.title')}</button>}
      </div>}
      {!active && !resume && <SquadLibrary token={token} session={session} mode={mode} selected={squad}
        onChoose={choose} disabled={pending || mode.busy || !!error}/>}
      {mode.recovery && <p role="alert">{t('loopx.lead.recovery')}</p>}
      {setup && <>
      <p>{t('loopx.lead.hint')}</p>
      <div className="gt-targets">
        {mode.agents.map(id => <button type="button" key={id} aria-pressed={agent===id}
          disabled={pending || mode.busy || resume || !!squad} onClick={() => setAgent(id)}>{id}</button>)}
      </div>
      <label>{t('loopx.lead.budget')}
        <input type="number" min="1" max="2147483647" placeholder="100000" value={budget}
          disabled={pending || mode.busy} onChange={e => setBudget(e.target.value)}/>
      </label>
      {prepared && <div className="gt-roles">
        {mode.members.map(m => <span key={m.id}>{m.agent_id} · {m.todo_id || m.id}</span>)}
        {!resume && <button className="gt-toggle" type="button" disabled={!valid || pending || mode.busy}
          onClick={() => void read({operation:'configure', settings:{agent_id:agent, token_budget:amount}})}>
          <IconRefresh size={14}/>{t('loopx.lead.recheck')}
        </button>}
      </div>}
      </>}
      {canTrace && mode.deliveries.length > 0 &&
        <button type="button" className="gt-toggle af-entry" onClick={()=>setFlow(true)}>
          <IconFiles size={16}/>{t('af.title')}<IconArrowRight size={15}/>
        </button>}
      {mode.deliveries.length > 0 && <Assignments revision={revision} token={token} session={session} rows={mode.deliveries}
        disabled={disabled || mode.busy || pending || !!error} onQuote={onQuote}/>}
      {active
        ? <div className="gt-stop"><span>{t('loopx.lead.stopHint')}</span>
            <button type="button" className="gt-toggle" disabled={pending} onClick={() => void read({operation:'pause'})}>{t('loopx.lead.pause')}</button></div>
        : !setup ? <div className="gt-stop"><span>{t('loopx.lead.doneHint')}</span>
            <button type="button" className="gt-toggle" onClick={() => setConfigureAgain(true)}>{t('loopx.lead.new')}</button></div>
        : <button type="button" className="gt-primary" onClick={start}
            disabled={!valid || !!error || !!mismatch || pending || mode.busy || (resume && amount <= mode.used)}>
            {t(!prepared ? 'loopx.lead.configure' : resume ? 'loopx.lead.resume' : 'loopx.lead.start')}<IconArrowRight size={16}/>
          </button>}
    </>)}
  </div>;
}
