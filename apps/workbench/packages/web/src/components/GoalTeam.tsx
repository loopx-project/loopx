import {useEffect, useLayoutEffect, useRef, useState} from 'react';
import {t} from '../i18n';
import type {ManagerDelegation, ManagerMessage} from '../loopx/manager';
import {delegationState} from '../loopx/goal-dispatch-activity';
import {redactRawPathsInText} from '../loopx/scope-paths';
import {memberMentions} from '../mentions';
import {IconArrowRight, IconCheck, IconChevron, IconHandover, IconPlus, IconTarget} from './icons';
import {GoalLead} from './GoalLead';
import {LoopCycleIcon} from './LoopCycleIcon';

type Receipt = ManagerDelegation;
export type TeamRequest =
  | {kind: 'plan'; assignments: {agent: string; task: string}[]}
  | {kind: 'review'; recipient: string; sources: Receipt[]; excerpts: string[]}
  | {kind: 'evidence'; recipient: string; sources: [Receipt]};

export function sameReturn(a: Receipt, b: Receipt | undefined) {
  return b !== undefined && a.goalId === b.goalId && a.requestId === b.requestId && a.agentId === b.agentId
    && a.returnedRevision !== undefined && a.returnedRevision === b.returnedRevision
    && a.resultKey === b.resultKey && a.purpose === b.purpose;
}

function teamState(item: Receipt) {
  if (item.requestCancelled) return 'cancelled';
  if (item.unavailable) return 'unknown';
  if (item.hasRemainingWork) return 'partial';
  return delegationState(item);
}

export function teamLabel(item: Receipt) {
  const state = teamState(item);
  if (state === 'cancelled' || state === 'partial') return t(`loopx.team.${state}`);
  return t(`loopx.delegation.${state}`);
}

// Only join exact return identities in the visible conversation. Core keys a
// handoff by SHA-256 of Python json.dumps([request_id, result_key]).
async function resultText(item: Receipt, messages: readonly ManagerMessage[]) {
  if (!item.resultKey || !item.returnedRevision || !globalThis.crypto?.subtle) return null;
  const pair = '[' + JSON.stringify(item.requestId) + ', ' + JSON.stringify(item.resultKey) + ']';
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(pair));
  const id = 'handoff.' + Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('');
  const matches = messages.filter(m => m.id === id && m.returnedResult?.key === item.resultKey
    && m.returnedResult?.revision === item.returnedRevision);
  return matches.length === 1 ? redactRawPathsInText(matches[0]!.text) : null;
}

// Wire positions follow the actual wrapped nodes, including expanded reports.
function Wires() {
  const svg = useRef<SVGSVGElement>(null);
  const [paths, setPaths] = useState<string[]>([]);
  useLayoutEffect(() => {
    const el = svg.current;
    const map = el?.parentElement;
    if (!map || !el || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => {
      const box = el.getBoundingClientRect();
      if (!box.width) return;
      const end = map.querySelector('.gt-review')?.getBoundingClientRect();
      if (!end) return;
      const nodes = Array.from(map.querySelectorAll('.gt-branch[data-picked="true"]'));
      setPaths(nodes.map((node, i) => {
        const start = node.getBoundingClientRect();
        const x = start.right - box.x, y = start.y - box.y + start.height / 2;
        const dest = end.x - box.x, cy = end.y - box.y + end.height / 2 + 10 * (i - (nodes.length - 1) / 2);
        const bend = (dest - x) * .54;
        return `M ${x} ${y} C ${x + bend} ${y}, ${dest - bend} ${cy}, ${dest} ${cy}`;
      }));
    });
    for (const node of map.querySelectorAll('.gt-branch, .gt-review')) observer.observe(node);
    observer.observe(map);
    return () => observer.disconnect();
  }, []);
  return <svg className="gt-wires" ref={svg} aria-hidden="true">
    {paths.map((d,i) => <path key={i} d={d} fill="none" stroke="currentColor" strokeWidth="1.6"/>)}
  </svg>;
}

function Mark({name}: {name: string}) {
  return <span className="gt-mark" aria-hidden="true">{Array.from(name)[0]?.toUpperCase()}</span>;
}

function TeamPlan({members, onDraft, disabled, hidden}: {
  hidden: boolean;
  members: string[]; onDraft: (request: TeamRequest) => void; disabled: boolean;
}) {
  const [tasks, setTasks] = useState(new Map<string, string>());
  const assignments = members.flatMap(agent => {
    const task = tasks.get(agent)?.trim();
    return task ? [{agent, task}] : [];
  });
  const invalid = assignments.some(row => memberMentions('· ' + row.task).size);
  return <div className="gt-plan" hidden={hidden}>
    <p>{t('loopx.team.assignHint')}</p>
    {members.map(agent => <label key={agent}>
      <Mark name={agent} /><strong>{agent}</strong>
      <input value={tasks.get(agent) ?? ''} placeholder={t('loopx.team.task')}
        maxLength={500} onChange={e => setTasks(new Map(tasks).set(agent, e.target.value))} />
    </label>)}
    {invalid && <p role="alert">{t('loopx.team.noMentions')}</p>}
    <button type="button" className="gt-primary" disabled={disabled || invalid || assignments.length < 2}
      onClick={() => onDraft({kind:'plan', assignments})}>{t('loopx.team.planDraft', assignments.length)}<IconArrowRight size={16}/></button>
  </div>;
}

export function GoalTeam({hidden, lead, goal, rows, members, messages, partialHistory, onDraft, disabled, onLoad, loading, loadError}: {
  lead?: {token?: string; session: string; sync: () => void; onQuote: (quote: string) => void};
  hidden: boolean; goal: string; rows: Receipt[]; members: string[]; messages: ManagerMessage[];
  partialHistory: boolean; disabled: boolean; onDraft: (request: TeamRequest) => void;
  onLoad: () => void; loading: boolean; loadError: string | null;
}) {
  const [plan, setPlan] = useState(rows.length === 0 && !partialHistory);
  const [auto, setAuto] = useState(false);
  const planning = plan && members.length > 1;
  const [selected, setSelected] = useState<Receipt[]>([]);
  const [recipient, setRecipient] = useState('');
  const [included, setIncluded] = useState<string[]>([]);
  const [expanded, setExpanded] = useState('');
  const [filter, setFilter] = useState<'all'|'ready'|'attention'>('all');
  const ready = rows.filter(r => r.returnedRevision !== undefined);
  const attention = rows.filter(r => ['unknown','rejected','deferred','partial'].includes(teamState(r)));
  const visible = filter === 'all' ? rows : filter === 'ready' ? ready : attention;
  const eligible = members.filter(id => !selected.some(s => s.agentId === id));
  const reviewer = eligible.includes(recipient) ? recipient : '';
  const [reports, setReports] = useState(new Map<Receipt, string | null>());
  useEffect(() => {
    if (hidden || planning) return;
    let active = true;
    const wanted = rows.filter(r => r.returnedRevision && (expanded === r.requestId || selected.some(s => sameReturn(s,r))));
    void Promise.all(wanted.map(async r => [r, await resultText(r, messages).catch(() => null)] as const))
      .then(values => { if (active) setReports(new Map(values)); });
    return () => { active = false; };
  }, [hidden, planning, rows, messages, expanded, selected]);
  const excerpts = selected.map(s => {
    const row = ready.find(r => sameReturn(s, r));
    const value = row && reports.get(row);
    return value ? value.replace(/@/g, '＠').trim().slice(0, 500) : '';
  });
  const complete = excerpts.length > 0 && excerpts.every(Boolean);
  const include = complete && included.length === excerpts.length && excerpts.every((v,i) => v === included[i]);
  const changed = selected.some(s => !ready.some(row => sameReturn(s, row)));
  const count = new Set(rows.map(row => row.agentId)).size;

  return <section hidden={hidden} className="gt-board" aria-label={t('loopx.team.title')}>
    <div className="gt-body">
      <header className="gt-title">
        <div><h2>{goal}</h2>{!auto && <p>{t('loopx.team.summary', count, rows.length, ready.length)}{partialHistory && t('loopx.team.loaded')}</p>}</div>
        <div className="gt-commands">
        {lead && <button type="button" className="gt-toggle" aria-pressed={auto} onClick={() => setAuto(!auto)}>
          <IconHandover size={16}/>{t(auto ? 'loopx.lead.back' : 'loopx.lead.title')}
        </button>}
        {!auto && members.length > 1 && (rows.length > 0 || partialHistory) &&
          <button className="gt-toggle" type="button" onClick={() => setPlan(!plan)}>
            {plan ? <IconHandover size={16}/> : <IconPlus size={16}/>}{t(plan ? 'loopx.team.flow' : 'loopx.team.plan')}
          </button>}
        </div>
      </header>
      {lead && auto && !hidden && <GoalLead key={lead.session} disabled={disabled} {...lead}/>}
      {members.length > 1 && <TeamPlan hidden={auto || !planning} members={members} disabled={disabled} onDraft={onDraft}/>}
      {!auto && !planning && <>
        <div className="gt-filters">
          {(['all','ready','attention'] as const).map((key,i) =>
            <button type="button" key={key} aria-pressed={filter === key} onClick={() => setFilter(key)}>
              {t(`loopx.team.${key}`)} <span>{[rows.length, ready.length, attention.length][i]}</span>
            </button>)}
        </div>
        <div className="gt-map">
          <Wires key={JSON.stringify(visible.map(r => [r.requestId, selected.some(s => sameReturn(s,r))]))}/>
          <div className="gt-root"><LoopCycleIcon size={50}/><strong>{t('loopx.goalSteward.title')}</strong></div>
          <div className="gt-branches">
            {!visible.length && <p className="gt-empty">{t('loopx.team.empty')}</p>}
            {visible.map(item => {
              const key = item.requestId;
              const picked = selected.some(s => sameReturn(s, item));
              const open = expanded === key;
              const state = teamState(item);
              const done = item.returnedRevision !== undefined;
              const note = item.decisionReason && redactRawPathsInText(item.decisionReason);
              const purpose = redactRawPathsInText(item.purpose) || t('loopx.team.untitled');
              return <div key={key} className="gt-branch" data-picked={picked} data-state={state}>
                <div className="gt-node">
                  <div className="gt-head">
                    <button type="button" className="gt-open" aria-expanded={open} onClick={() => setExpanded(open ? '' : key)}>
                      <Mark name={item.agentId}/>
                      <span className="gt-caption"><strong>{item.agentId}</strong><span>{purpose}</span></span>
                      <span className="gt-status">{teamLabel(item)}</span><IconChevron open={open} size={14}/>
                    </button>
                    {done && <button type="button" className="gt-pick" aria-pressed={picked}
                      aria-label={t('loopx.team.pick', item.agentId, purpose)}
                      onClick={() => {
                        setIncluded([]);
                        const rest = selected.filter(s => s.requestId !== item.requestId);
                        setSelected(picked ? rest : [...rest, item]);
                        if (recipient === item.agentId) setRecipient('');
                      }}><span>{picked && <IconCheck size={14}/>}</span></button>}
                  </div>
                  {open && <div className="gt-detail">
                    {note && <p>{note}</p>}
                    {done && <p className="gt-report">{reports.has(item) ? reports.get(item) || t('loopx.team.noBody') : t('common.loading')}</p>}
                    {!note && !done && <p>{t('loopx.team.noReport')}</p>}
                    {done && members.includes(item.agentId) && <button type="button" className="text-btn" disabled={disabled}
                      onClick={() => onDraft({kind: 'evidence', recipient: item.agentId, sources: [item]})}>{t('loopx.delegation.ask')}</button>}
                  </div>}
                </div>
              </div>;
            })}
          </div>
          <aside className="gt-review">
            <h3><IconHandover size={18}/>{t('loopx.team.review')}</h3>
            {selected.length === 0 ? <p>{t('loopx.team.pickHint')}</p> :
              <><div className="gt-review-count">{t('loopx.team.selected',selected.length)}
                <button type="button" onClick={() => {setSelected([]); setIncluded([]);}}>{t('loopx.team.clear')}</button></div>
                <ul>{selected.map((item,i) => <li key={item.requestId}><IconCheck size={14}/>
                  <span><strong>{item.agentId}</strong>{excerpts[i] || redactRawPathsInText(item.purpose)}</span></li>)}</ul></>}
            {complete && <button type="button" className="gt-include" aria-pressed={include}
              onClick={() => setIncluded(include ? [] : excerpts)}><span>{include && <IconCheck size={13}/>}</span>{t('loopx.team.include')}</button>}
            {selected.length > 0 && !complete && !changed && <p>{t('loopx.team.references')}</p>}
            {changed && <p role="alert">{t('loopx.delegation.changed')}</p>}
            <h4><IconTarget size={15}/>{t('loopx.team.reviewer')}</h4>
            <div className="gt-targets">{eligible.map(agent =>
              <button type="button" key={agent} aria-pressed={agent === reviewer} onClick={() => {setRecipient(agent);setIncluded([]);}}>
                <Mark name={agent}/>{agent}{agent === reviewer && <IconCheck size={14}/>}
              </button>)}</div>
            {!eligible.length && <p>{t('loopx.team.noReviewer')}</p>}
            <button type="button" className="gt-primary" disabled={disabled || !reviewer || !selected.length || changed}
              onClick={() => onDraft({kind:'review', recipient:reviewer, sources:selected, excerpts: include && complete ? excerpts : []})}>
              {t('loopx.team.reviewDraft')}<IconArrowRight size={16}/>
            </button>
          </aside>
        </div>
        {partialHistory && <button type="button" className="text-btn" onClick={onLoad} disabled={loading}>
          {t(loading ? 'loopx.stewardHistory.loadingEarlier' : 'loopx.stewardHistory.loadEarlier')}</button>}
        {loadError && <p role="alert">{loadError}</p>}
      </>}
    </div>
  </section>;
}
