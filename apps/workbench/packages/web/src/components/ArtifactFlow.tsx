import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { compareResults, displayValue } from '../loopx/compare-results';
import { t } from '../i18n';
import { previewRecheck, readLeadResult, type LeadMode } from '../loopx/manager';
import { downstream, flowLinks, layout, targets, transitions, usable, type FlowLink, type FlowNode, type Recheck } from '../loopx/artifact-flow';
import { redactRawPathsInText } from '../loopx/scope-paths';
import { IconArrowRight, IconCheckCircle, IconChevron, IconFile, IconRefresh } from './icons';

type Change = ReturnType<typeof transitions>[number];
type Props = {
  token?:string; session:string; mode:LeadMode; disabled:boolean;
  onBack:()=>void; onStart:(selection:Recheck, id:string)=>void;
};
const firstFile = (n:FlowNode) => n.result?.artifacts[0] ?? n.result?.historical?.[0];
const label = (n:FlowNode) => firstFile(n)?.ref.split('/').at(-1) || n.operation_id;
const version = (n:FlowNode) => firstFile(n)?.sha256?.slice(0,8) || '—';

function status(n:FlowNode) {
  if (!n.result) return t('af.unknown');
  if (n.result.failedCheck) return t('af.failed');
  if (n.result.status === 'rejected') return t('loopx.delegation.rejected');
  if (n.result.use?.state === 'unavailable') return t('af.stale');
  if (usable(n)) return t('loopx.lead.verified');
  return t('af.unknown');
}

function RevisionDiff({link}: {link:FlowLink}) {
  const left=link.from.result?.artifacts.find(f=>f.ref===link.dependency.ref && f.sha256===link.dependency.sha256);
  const right=link.to.result?.artifacts;
  if (!link.current || !usable(link.to) || !left || right?.length!==1) return null;
  const {rows} = compareResults(left.text,right[0].text);
  return <details className="af-diff">
    <summary>{t('af.diff',label(link.from),rows.length)}</summary>
    {rows.slice(0,60).map((row,i)=><div key={i}>
      <code>{displayValue(row.field)}</code>
      <code>{row.left == null ? '—' : displayValue(row.left)}</code>
      <code>{row.right == null ? '—' : displayValue(row.right)}</code>
    </div>)}
    {rows.length > 60 && <p>{t('af.limit')}</p>}
  </details>;
}

function Links({links,focus}: {links:FlowLink[];focus:Set<FlowNode>}) {
  const svg = useRef<SVGSVGElement>(null);
  const [lines,setLines] = useState<string[]>([]);
  useLayoutEffect(() => {
    const el = svg.current, map = el?.parentElement;
    if (!el || !map || typeof ResizeObserver==='undefined') return;
    const boxes = new Map(Array.from(map.querySelectorAll<HTMLElement>('[data-operation]'), n=>[n.dataset.operation,n]));
    const observer = new ResizeObserver(() => {
      const view = el.getBoundingClientRect();
      setLines(links.map(link=>{
        const a = boxes.get(link.from.operation_id)?.getBoundingClientRect();
        const b = boxes.get(link.to.operation_id)?.getBoundingClientRect();
        if (!a || !b || !view.width) return '';
        if (b.left > a.right) {
          const x = a.right-view.left, y = a.top-view.top+a.height/2, tx = b.left-view.left, ty = b.top-view.top+b.height/2;
          const dx = Math.min(80,(tx-x)*.6);
          return 'M'+x+','+y+' C'+(x+dx)+','+y+' '+(tx-dx)+','+ty+' '+(tx-4)+','+ty;
        }
        const x = a.left-view.left + a.width*.5, y = a.bottom-view.top, ty = b.top-view.top;
        if (ty <= y) return '';
        if (ty-y < 55) return 'M'+x+','+y+' V'+(ty-4);
        const bypass = a.left-view.left-12;
        return 'M'+x+','+y+' v8 H'+bypass+' V'+(ty-9)+' H'+x+' v5';
      }));
    });
    observer.observe(map);
    for (const box of boxes.values()) observer.observe(box);
    return () => observer.disconnect();
  },[links]);
  return <svg ref={svg} className="af-wires" aria-hidden="true">
    <defs><marker id="af-tip" orient="auto" markerWidth="6" markerHeight="6" refX="4" refY="3">
      <path d="M0 0 L5 3 L0 6 Z" fill="context-stroke"/>
    </marker></defs>
    {lines.map((d,i)=> {
      const link=links[i];
      if (!d || !link) return null;
      return <path key={i} d={d} markerEnd="url(#af-tip)" fill="none" strokeWidth="1.7"
        data-kind={!link.current ? 'unavailable' : link.dependency.relation}
        data-active={focus.has(link.from) && focus.has(link.to)}/>;
    })}
  </svg>;
}

function Handoff({token,session,mode,change,onStart,disabled}: Pick<Props,'token'|'session'|'mode'|'onStart'|'disabled'> & {change:Change}) {
  const {change:{from,to},consumer} = change;
  const options = change.report ? targets(mode,consumer) : [];
  const [choice,setChoice] = useState(options.length===1 ? options[0].id : '');
  const [check,setCheck] = useState('');
  const [failed,setFailed] = useState(false);
  const [pending,setPending] = useState(false);
  const flight = useRef<AbortController | null>(null);
  useEffect(()=>()=>flight.current?.abort(),[]);
  const target = options.find(b=>b.id===choice);
  const prepare = async () => {
    if (!target || disabled || flight.current) return;
    const selection = {source:from.operation_id,revision:to.operation_id,consumer:consumer.operation_id,binding:target.id};
    if (check) {onStart(selection,check);return;}
    const controller=new AbortController();
    flight.current=controller;
    setPending(true);setFailed(false);
    try {
      const id = await previewRecheck(token,session,selection,target,controller.signal);
      if (!controller.signal.aborted) setCheck(id);
    } catch {if (!controller.signal.aborted) setFailed(true);}
    finally {flight.current=null;if (!controller.signal.aborted) setPending(false);}
  };
  return <div className="af-handoff">
    <div className="af-options">
      {options.map(b=><button type="button" key={b.id} aria-pressed={b===target} disabled={pending || disabled}
        onClick={()=>{setChoice(b.id);setCheck('');setFailed(false);}}>{b.agent_id} · {b.todo_id}</button>)}
    </div>
    {change.report && !options.length ? <p>{t('af.noBinding')}</p> : <>
      {failed && <p role="alert">{t('af.checkFailed')}</p>}
      {check && <p role="status">{t(mode.status==='blocked' ? 'af.resumeHint' : 'af.confirmHint',consumer.agent_id, mode.budget!.toLocaleString())}</p>}
      <button type="button" className="gt-primary" disabled={pending || disabled || !target} onClick={prepare}>
        {t(pending ? 'af.checking' : check ? 'af.confirm' : 'af.check')}<IconArrowRight size={16}/>
      </button>
    </>}
  </div>;
}

export function ArtifactFlow(props:Props) {
  const {session,token,mode,onBack,disabled} = props;
  const [nodes,setNodes] = useState<FlowNode[]>([]);
  const [round,reload] = useState(0);
  const [done,setDone] = useState(0);
  const [selected,select] = useState('');
  const [plan,choose] = useState(0);
  const [details,expand] = useState(false);
  useEffect(()=>{
    const controller = new AbortController();
    setNodes([]);setDone(0);select('');choose(0);expand(false);
    const queue=[...mode.deliveries];
    const rows: FlowNode[]=[];
    const worker=async()=>{
      while (!controller.signal.aborted && queue.length) {
        const d = queue.shift()!;
        try {
          const result=await readLeadResult(token,session,d.operation_id,d.agent_id,controller.signal,true);
          rows.push({...d,result});
        } catch {rows.push(d);}
        if (!controller.signal.aborted) setDone(rows.length);
      }
    };
    void Promise.all([worker(),worker()]).then(()=>{
      if (!controller.signal.aborted) setNodes(mode.deliveries.map(d=>rows.find(n=>n.operation_id===d.operation_id)!));
    });
    return ()=>controller.abort();
  },[session,token,round,mode.deliveries]);
  const links=useMemo(()=>flowLinks(nodes),[nodes]);
  const isolated=useMemo(()=>nodes.filter(n=>!links.some(l=>l.from===n || l.to===n)),[nodes,links]);
  const columns=useMemo(()=>layout(nodes.filter(n=>!isolated.includes(n)),links),[nodes,links,isolated]);
  const changes=useMemo(()=>transitions(nodes,links),[nodes,links]);
  const pending=changes.filter(c=>!c.successor);
  const change=pending[plan];
  const active=nodes.find(n=>n.operation_id===selected) ?? change?.change.from ?? changes.at(-1)?.successor ?? nodes[0];
  const affected=active ? downstream(links,active,active===change?.change.from ? change.change.dependency : undefined) : new Set<FlowNode>();
  const partial=nodes.some(n=>!n.result || n.result.historical || n.result.dependencies.some(d=>!nodes.some(s=>s.operation_id===d.operation_id)));
  const focus=new Set([...affected,active]);
  const busy=disabled || mode.busy || !mode.budget;
  const superseded = new Set(links.filter(l=>l.current && usable(l.to) && l.dependency.relation==='revises').map(l=>l.from));
  const connected = links.length > 0;
  const planImpact = change ? downstream(links,change.change.from,change.change.dependency) : new Set<FlowNode>();
  const unresolved=partial || nodes.some(n=>!usable(n));
  return <div className="af">
    <div className="af-bar">
      <button type="button" className="gt-toggle" disabled={disabled} onClick={onBack}>{t('gp.back')}</button>
      <button type="button" className="gt-toggle" disabled={disabled} onClick={()=>reload(round+1)}><IconRefresh size={15}/>{t('loopx.lead.refresh')}</button>
    </div>
    <div className="af-bar"><h3>{t('af.title')}</h3>
      <span>{t('af.count',nodes.length,links.filter(l=>l.adopted).length)}</span></div>
    {!nodes.length ? <p role="status">{t('af.loading',done,mode.deliveries.length)}</p> : <>
    {partial && <p role="alert">{t('af.partial')}</p>}
    {connected && <><div className="af-legend">
      <span>{t('af.uses')}</span><span>{t('af.revises')}</span><span>{t('af.affected')}</span>
    </div>
    <div className="af-scroll"><div className="af-canvas" style={{'--layers':columns.length} as React.CSSProperties}>
      <Links links={links} focus={focus}/>
      {columns.map((col,i)=><div key={i} className="af-col">
        {col.map(n=>{
          const revised=links.some(l=>l.to===n && l.dependency.relation==='revises');
          const adopted=links.some(l=>l.from===n && l.adopted);
          const historical=superseded.has(n);
          return <button type="button" data-operation={n.operation_id} key={n.operation_id} aria-pressed={active===n}
            data-tone={!usable(n) ? 'unknown' : affected.has(n) && !historical ? 'impact' : revised ? 'revision' : 'normal'}
            onClick={()=>{select(n.operation_id);expand(true);}}>
            <span><IconFile size={16}/><strong>{label(n)}</strong></span>
            <small>{n.agent_id} · <code>{version(n)}</code>{(n.result?.artifacts.length ?? 0)>1 && ' +' + (n.result!.artifacts.length-1)}</small>
            <em>{adopted && <IconCheckCircle size={13}/>}{!usable(n) ? status(n) : historical ? t('af.history') :
              affected.has(n) ? t('af.affected') : adopted ? t('af.adopted') : revised ? t('af.revision') : status(n)}</em>
          </button>;
        })}
      </div>)}
    </div></div></>}
    {isolated.length>0 && <div className="af-isolated">
      <small>{t('af.separate')}</small>
      {isolated.map(n=><button type="button" key={n.operation_id} aria-pressed={n===active}
        onClick={()=>{select(n.operation_id);expand(true);}}>
        {usable(n) ? <IconCheckCircle size={14}/> : <IconFile size={14}/>}
        {label(n)}<small>{usable(n) ? version(n) : status(n)}</small>
      </button>)}
    </div>}
    {active && <div className="af-inspect">
      <button className="af-bar" type="button" aria-expanded={details} onClick={()=>expand(!details)}>
        <strong>{label(active)} · {t('af.downstream',affected.size)}</strong><IconChevron open={details} size={16}/>
      </button>
      {details && <div className="af-data">
        <p>{active.operation_id} · {status(active)}</p>
        {active.result?.use?.state==='unavailable' && <p role="alert">{t('af.stale')} · {t(active.result.use.reason==='input_unavailable'
          ? 'af.input' : active.result.use.reason==='source_version_changed' ? 'af.changed' : 'af.verifySource')}</p>}
        {links.filter(l=>l.from===active && l.adopted).map((l,i)=>
          <p key={i}>{t('af.adopted')} → {label(l.to)} · {l.dependency.sha256.slice(0,8)}</p>)}
        {active.result?.dependencies.map((d,i)=><p key={i}>{t(d.relation==='uses' ? 'af.uses' : d.relation==='revises' ? 'af.revises' : 'af.responds_to')} · {d.operation_id} / {redactRawPathsInText(d.ref)} · {d.sha256.slice(0,8)} · {t(d.state==='current'?'af.current':'af.stale')}</p>)}
        {links.filter(l=>l.to===active && l.dependency.relation==='revises').map((l,i)=><RevisionDiff key={i} link={l}/>)}
        {active.result?.artifacts.map(file=><details key={file.ref}>
          <summary>{redactRawPathsInText(file.ref)} · {file.sha256?.slice(0,12)}</summary>
          <pre>{redactRawPathsInText(file.text)}</pre></details>)}
      </div>}
    </div>}
    {change ? <section className="af-plan">
      <div className="af-bar"><h4>{t('af.plan')}</h4><small>{t('af.pending',pending.length)}</small></div>
      {pending.length>1 && <div className="af-options">{pending.map((c,i)=><button type="button" key={i} aria-pressed={i===plan}
        onClick={()=>{choose(i);select('');expand(false);}}>{label(c.consumer)}</button>)}</div>}
      <div className="af-swap"><span>{label(change.change.from)} · {change.change.dependency.sha256.slice(0,8)}</span>
        <IconArrowRight size={15}/><strong>{label(change.change.to)} · {version(change.change.to)}</strong></div>
      <p>{change.report ? t('af.scope',label(change.consumer)) : t('af.multipleReports',change.consumer.agent_id)}</p>
      {planImpact.size>1 && <p>{t('af.wait', [...planImpact].filter(n=>n!==change.consumer).map(label).join(' · '))}</p>}
      <Handoff key={JSON.stringify([round,plan])} {...props} disabled={busy || partial} change={change}/>
    </section> : <p className="af-empty">{t(unresolved ? 'af.verifySource' : changes.length?'af.done':links.length?'af.noRevision':'af.noLinks')}</p>}
    <p className="af-note">{t('af.note')}</p>
    </>}
  </div>;
}
