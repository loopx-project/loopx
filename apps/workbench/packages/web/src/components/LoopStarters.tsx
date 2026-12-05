import { useEffect, useRef, useState } from 'react';
import type { Api } from '../api';
import { t } from '../i18n';
import { discoveryErrorText, discoveryIsRunning, stepReasonText, visibleCandidates } from '../loopx/discovery';
import { LoopDiscoverySession, type DiscoveryView } from '../loopx/discovery-session';
import type { GoalPermission } from '../loopx/launch';
import { createLoopOneClick, OneClickError, type CreatedLoop, type OneClickAttempt, type OneClickSource } from '../loopx/one-click';
import { boundedSchedule, cadenceLabel, goalPrefill, starterTemplates, type GoalPrefill } from '../loopx/starter-templates';
import { IconActivity, IconPalette, IconSearch, IconTarget } from './icons';

interface Props {
  api: Api;
  cwd: string;
  token: string | undefined;
  /** The composer's draft agent, model and effort: a one-click Goal runs on them, like the dialog's. */
  agent: string;
  model: string | null;
  effort: string | null;
  /** The permission a one-click Goal runs with: the template's suggestion when the agent supports it, else the composer's. */
  permissionFor: (prefill: GoalPrefill) => GoalPermission;
  onCreated: (created: CreatedLoop) => void;
  /** The secondary entry: the full dialog, prefilled with the same card. */
  onCustomize: (prefill: GoalPrefill) => void;
}

/** The create button creates at once; the quiet customize / adjust-first entry opens the full dialog with the same card prefilled. */
export function LoopStarters({ api, cwd, token, agent, model, effort, permissionFor, onCreated, onCustomize }: Props) {
  const session = useRef<LoopDiscoverySession | null>(null);
  const [view, setView] = useState<DiscoveryView>({ status: null, expanded: false, busy: false, error: null, dismissed: new Set() });
  const [demoNotice, setDemoNotice] = useState(false);
  // One creation at a time; the ref closes the door before the state has repainted.
  const [busy, setBusy] = useState<{ key: string; phase: 'drafting' | 'creating' } | null>(null);
  const busyRef = useRef(false);
  const [errors, setErrors] = useState<Record<string, string>>({});
  // A click whose confirmation did not finish keeps, per card, the proposal the core reviewed for it: the next click
  // confirms that one instead of reviewing another, so a reply the browser lost does not become a second Goal.
  const attempts = useRef(new Map<string, OneClickAttempt>());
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
  const phaseLabel = (key: string) => busy?.key === key ? (busy.phase === 'drafting' ? t('loopStarter.generating') : t('loopx.goal.creating')) : null;
  const create = async (key: string, source: OneClickSource, permission: GoalPermission) => {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy({ key, phase: 'drafting' }); setErrors(current => { const next = { ...current }; delete next[key]; return next; });
    try {
      const created = await createLoopOneClick({ api, token, agent, model, effort, permission, source, retry: attempts.current.get(key), onPhase: phase => setBusy({ key, phase }) });
      attempts.current.delete(key);
      session.current?.refresh();
      onCreated(created);
    } catch (error) {
      if (error instanceof OneClickError && error.attempt) attempts.current.set(key, error.attempt); else attempts.current.delete(key);
      setErrors(current => ({ ...current, [key]: error instanceof Error ? error.message : String(error) }));
    } finally { busyRef.current = false; setBusy(null); }
  };
  const failure = (key: string) => errors[key] ? <p className="loop-starter-error" role="alert">{t('loopStarter.createFailed', errors[key])}</p> : null;
  const scanError = view.error ?? (view.status?.error ? discoveryErrorText(view.status.error) : null);
  return <section className="loop-starters" aria-label={t('loopStarter.label')}>
    <div className="loop-starter-grid">
      {starterTemplates().map(template => {
        const Icon = icons[template.id];
        const prefill = goalPrefill(template, cwd);
        return <div className="loop-starter" key={template.id}>
          <button type="button" className="loop-starter-card" disabled={busy !== null} aria-busy={busy?.key === template.id || undefined}
            onClick={() => api.demo ? setDemoNotice(true) : void create(template.id, { template: template.id, row: template, cwd }, permissionFor(prefill))}>
            <Icon size={19} /><span><strong>{template.title}</strong><span>{template.summary}</span>
              <span className="loop-starter-cadence">{phaseLabel(template.id) ?? cadenceLabel(template.schedule!)}</span></span>
          </button>
          <div className="loop-starter-tools">
            <button type="button" className="loop-discovery-action" disabled={busy !== null} onClick={() => api.demo ? setDemoNotice(true) : onCustomize(prefill)}>{t('loopStarter.customize')}</button>
          </div>
          {failure(template.id)}
        </div>;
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
        {step.count != null && <p>{t('loopDiscovery.stepCount', step.count)}</p>}{step.reason && <p>{stepReasonText(step.reason)}</p>}
      </li>)}</ul> : null}
      {scanError && <div className="loop-discovery-error" role="alert"><p>{scanError}</p>
        <button type="button" className="loop-discovery-action" disabled={view.busy} onClick={() => session.current?.open(true)}>{t('loopDiscovery.retry')}</button></div>}
      <div className="loop-discovery-candidates">{candidates.map(candidate => {
        const schedule = boundedSchedule(candidate.schedule);
        const prefill = goalPrefill(candidate, cwd);
        return <article className="loop-discovery-candidate" key={candidate.id}>
          <span className="loop-discovery-category">{t(`loopDiscovery.category.${candidate.category}`)}</span>
          <h4>{candidate.title}</h4><p>{candidate.summary}</p>
          <blockquote><span>{t('loopDiscovery.evidence')}</span>{candidate.evidence}</blockquote>
          {schedule && <p className="loop-discovery-note">{cadenceLabel(schedule)}</p>}
          <footer><button type="button" className="loop-discovery-create" disabled={busy !== null} aria-busy={busy?.key === candidate.id || undefined}
              onClick={() => void create(candidate.id, { row: candidate, cwd }, permissionFor(prefill))}>{phaseLabel(candidate.id) ?? t('loopDiscovery.create')}</button>
            <button type="button" className="loop-discovery-action" disabled={busy !== null} onClick={() => onCustomize(prefill)}>{t('loopDiscovery.adjust')}</button>
            <button type="button" className="loop-discovery-action" disabled={busy !== null} onClick={() => void session.current?.dismiss(candidate.id)}>{t('loopDiscovery.dismiss')}</button></footer>
          {failure(candidate.id)}
        </article>;
      })}</div>
      {view.status?.state === 'ready' && !candidates.length && <p className="loop-discovery-note">{t('loopDiscovery.empty')}</p>}
    </section>}
  </section>;
}
