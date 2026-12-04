import { useEffect, useRef, useState } from 'react';
import type { Api } from '../api';
import { t } from '../i18n';
import { discoveryIsRunning, visibleCandidates } from '../loopx/discovery';
import { LoopDiscoverySession, type DiscoveryView } from '../loopx/discovery-session';
import { goalPrefill, starterTemplates, type GoalPrefill } from '../loopx/starter-templates';
import { IconActivity, IconPalette, IconSearch, IconTarget } from './icons';

export function LoopStarters({ api, cwd, onChoose }: { api: Api; cwd: string; onChoose: (prefill: GoalPrefill) => void }) {
  const session = useRef<LoopDiscoverySession | null>(null);
  const [view, setView] = useState<DiscoveryView>({ status: null, expanded: false, busy: false, error: null, dismissed: new Set() });
  const [demoNotice, setDemoNotice] = useState(false);
  useEffect(() => {
    if (api.demo) return;
    const current = new LoopDiscoverySession(api, cwd, setView);
    session.current = current;
    setView(current.view);
    current.initialize();
    return () => { current.dispose(); session.current = null; };
  }, [api, cwd]);
  const candidates = visibleCandidates(view.status, view.dismissed);
  const scanning = discoveryIsRunning(view.status);
  const icons = { feedback: IconActivity, ui: IconPalette, launch: IconTarget };
  return <section className="loop-starters" aria-label={t('loopStarter.label')}>
    <div className="loop-starter-grid">
      {starterTemplates().map(template => {
        const Icon = icons[template.id];
        return <button type="button" className="loop-starter-card" key={template.id} onClick={() => api.demo ? setDemoNotice(true) : onChoose(goalPrefill(template, cwd))}>
          <Icon size={19} /><span><strong>{template.title}</strong><span>{template.summary}</span></span>
        </button>;
      })}
      <button type="button" className="loop-starter-card loop-starter-discover" aria-expanded={view.expanded || demoNotice} aria-controls="loop-discovery-panel"
        onClick={() => api.demo ? setDemoNotice(true) : session.current?.open()}>
        <IconSearch size={19} /><span><strong>{t('loopDiscovery.title')}</strong><span>{candidates.length ? t('loopDiscovery.cached', candidates.length) : t('loopDiscovery.hint')}</span></span>
      </button>
    </div>
    {demoNotice && <p id="loop-discovery-panel" className="loop-discovery-note" role="status">{t('loopDiscovery.demo')}</p>}
    {view.expanded && <section id="loop-discovery-panel" className="loop-discovery-panel" aria-label={t('loopDiscovery.panel')}>
      <header><h3>{t('loopDiscovery.panel')}</h3><button type="button" className="loop-discovery-action" disabled={view.busy || scanning} onClick={() => session.current?.open(true)}>{t('loopDiscovery.rescan')}</button></header>
      <p className="loop-discovery-note" role="status">{view.busy && !view.status ? t('loopDiscovery.loading') : view.status ? t(`loopDiscovery.state.${view.status.state}`) : t('loopDiscovery.state.idle')}</p>
      {view.status?.steps.length ? <ul className="loop-discovery-steps">{view.status.steps.map(step => <li key={step.source} data-state={step.state}>
        <span><strong>{t(`loopDiscovery.source.${step.source}`)}</strong><span>{t(`loopDiscovery.step.${step.state}`)}</span></span>
        {step.line && <p>{step.line}</p>}{step.read && <p>{step.read}</p>}{step.reason && <p>{step.reason}</p>}
      </li>)}</ul> : null}
      {(view.error || view.status?.error) && <div className="loop-discovery-error" role="alert"><p>{view.error ?? view.status?.error}</p>
        <button type="button" className="loop-discovery-action" disabled={view.busy} onClick={() => session.current?.open(true)}>{t('loopDiscovery.retry')}</button></div>}
      <div className="loop-discovery-candidates">{candidates.map(candidate => <article className="loop-discovery-candidate" key={candidate.id}>
        <span className="loop-discovery-category">{t(`loopDiscovery.category.${candidate.category}`)}</span>
        <h4>{candidate.title}</h4><p>{candidate.summary}</p>
        <blockquote><span>{t('loopDiscovery.evidence')}</span>{candidate.evidence}</blockquote>
        {candidate.schedule && <p className="loop-discovery-note">{candidate.schedule.label}</p>}
        <footer><button type="button" className="loop-discovery-create" onClick={() => onChoose(goalPrefill(candidate, cwd))}>{t('loopDiscovery.create')}</button>
          <button type="button" className="loop-discovery-action" onClick={() => void session.current?.dismiss(candidate.id)}>{t('loopDiscovery.dismiss')}</button></footer>
      </article>)}</div>
      {view.status?.state === 'ready' && !candidates.length && <p className="loop-discovery-note">{t('loopDiscovery.empty')}</p>}
    </section>}
  </section>;
}
