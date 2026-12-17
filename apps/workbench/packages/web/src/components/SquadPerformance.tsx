import { useEffect, useState } from 'react';
import { redactRawPathsInText } from '../loopx/scope-paths';
import { t } from '../i18n';
import { squadPerformance } from '../loopx/manager';
import { coverage, lessonResults, pairRuns, teamUsage, type SquadReport, type SquadRun, type UsageReading } from '../loopx/squad-performance';
import { IconChevron, IconRefresh } from './icons';

function number(value: number | null) {
  return value === null ? '—' : value.toLocaleString(undefined, {maximumFractionDigits:1});
}
function percent(n: number) {
  return (n > 0 ? '+' : '') + number(n) + '%';
}

function Measure({label, values, unit}: {label: string; values: (number | null)[]; unit?: string}) {
  const [on, off] = values;
  const delta = on === null || off === null ? null : unit === '%' ? on - off : off > 0 ? (on / off - 1) * 100 : null;
  const max = unit === '%' ? 100 : Math.max(1, on ?? 0, off ?? 0);
  return <div className="gp-measure">
    <div><span>{label}</span><b>{delta == null ? '—' : unit === '%' ? t('gp.points',number(delta)) : percent(delta)}</b></div>
    {values.map((n,i) => <div key={i} className="gp-reading">
      <i aria-hidden="true"><span style={{width:((n ?? 0)/max*100)+'%'}}/></i>
      <strong>{number(n)}{n !== null && unit}</strong>
    </div>)}
  </div>;
}

function Run({run, field, reference}: {run: SquadRun; field: keyof UsageReading; reference?: string}) {
  const [expanded, setExpanded] = useState(false);
  const covered = coverage(run);
  const supplied = run.members.some(m => m.lesson);
  return <div className="gp-run">
    <button type="button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
      <span><strong>{run.goal}</strong><small>{new Date(run.started).toLocaleString()}</small></span>
      <span className="gp-condition" data-on={supplied}>{t(supplied ? 'gp.on' : 'gp.off')}</span>
      <span>{covered ? covered.covered + ' / ' + covered.possible : '—'}</span>
      <span>{number(run.seconds)} s</span>
      <span>{number(teamUsage(run,field))}</span>
      <IconChevron size={16} open={expanded}/>
    </button>
    {expanded && <div className="gp-detail">
      <small>{t('gp.version')} {run.version}　{reference ? t('gp.paired',reference) : t('gp.alone')}</small>
      <div><b>{t('gp.lead')}</b><span>{t('gp.budget')} {number(run.budget_used)}</span><b>{number(run.lead?.[field] ?? null)}</b></div>
      {run.members.map(m => <div key={m.agent}>
        <b>{m.agent}</b>
        <span>{m.operations !== 1 ? t('gp.operations',m.operations) : t(m.accepted ? 'loopx.lead.verified' : 'gp.unverified')}
          {' · '}{m.coverage ? m.coverage.covered + '/' + m.coverage.possible : t('gp.noCoverage')}
          {m.lesson && <small>{t(m.forwarded === true ? 'gp.sent' : 'gp.unknown')} · {m.lesson}</small>}
        </span>
        <b>{number(m.usage?.[field] ?? null)}</b>
      </div>)}
    </div>}
  </div>;
}

function Overview({report}: {report: SquadReport}) {
  const [field, setField] = useState<keyof UsageReading>('uncached');
  const pairs = pairRuns(report.runs);
  const methods = lessonResults(pairs, field);
  function averages(metric: (r: SquadRun) => number | null) {
    return (['withLessons','baseline'] as const).map(key => {
      const values = pairs.map(pair => metric(pair[key]));
      return values.every((v): v is number => v !== null) ? values.reduce((a,b) => a+b,0)/values.length : null;
    });
  }
  return <>
    {(report.skipped > 0 || report.truncated) && <p role="status">{t('gp.limits',report.skipped)}</p>}
    {!report.runs.length ? <p>{t('gp.empty')}</p> : <>
      <div className="gp-bar">
        <strong>{t('gp.pairs',pairs.length)}</strong>
        <div className="gt-filters">{(['uncached','total'] as const).map(f =>
          <button type="button" key={f} aria-pressed={field===f} onClick={() => setField(f)}>{t(f==='total' ? 'gp.all' : 'gp.net')}</button>)}</div>
      </div>
      {pairs.length ? <>
        <div className="gp-legend"><span>{t('gp.on')}</span><span>{t('gp.off')}</span></div>
        <div className="gp-metrics">
          <Measure label={t('gp.coverage')} values={averages(r => {
            const c = coverage(r);
            return c ? 100*c.covered/c.possible : null;
          })} unit="%"/>
          <Measure label={t('gp.wall')} values={averages(r => r.seconds)} unit=" s"/>
          <Measure label={t('gp.team')} values={averages(r => teamUsage(r,field))}/>
        </div>
        <p>{t('gp.method')}</p>
        <h4>{t('gp.lessons')}</h4>
        {methods.map(m => <div className="gp-method" key={JSON.stringify([m.agent,m.role,m.id])}>
          <div><strong>{m.agent} · {redactRawPathsInText(m.role || m.id)}</strong><small>{m.id}</small></div>
          <span>{t('gp.results',m.better,m.same,m.worse)}</span>
          <b>Token {m.measured === m.better + m.same + m.worse && m.off > 0 ? percent((m.on/m.off-1)*100) : '—'}</b>
        </div>)}
        <p>{t('gp.caution')}</p>
      </> : <p>{t('gp.needPair')}</p>}
      <h4>{t('gp.recent',report.runs.length)}</h4>
      <div className="gp-head"><span>{t('gp.goal')}</span><span>{t('gp.lesson')}</span><span>{t('gp.coverage')}</span><span>{t('gp.wall')}</span><span>{t('gp.team')}</span></div>
      {report.runs.map(run => {
        const pair = pairs.find(p => p.withLessons === run || p.baseline === run);
        return <Run key={run.id} run={run} field={field}
          reference={pair && (pair.baseline === run ? pair.withLessons : pair.baseline).goal}/>;
      })}
      <p>{t('gp.explain')}</p>
    </>}
  </>;
}

export function SquadPerformance({token, session, name}: {token?: string; session: string; name:string}) {
  const [report, setReport] = useState<SquadReport>();
  const [pending, setPending] = useState(true);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setPending(true);
    setFailed(false);
    void squadPerformance(token,session,name,controller.signal)
      .then(value => {if (!controller.signal.aborted) setReport(value);})
      .catch(() => {if (!controller.signal.aborted) setFailed(true);})
      .finally(() => {if (!controller.signal.aborted) setPending(false);});
    return () => controller.abort();
  },[token,session,name,retry]);
  return <section className="gp" aria-busy={pending}>
    <div className="gp-bar"><h3>{name} · {t('gp.title')}</h3>
      <button className="gt-toggle" type="button" disabled={pending} onClick={() => setRetry(retry+1)}>
        <IconRefresh size={14}/>{t('loopx.lead.refresh')}</button>
    </div>
    {pending && !report && <p role="status">{t('common.loading')}</p>}
    {failed && <p role="alert">{t('gp.failed')}</p>}
    {report && <Overview report={report}/>}
  </section>;
}
