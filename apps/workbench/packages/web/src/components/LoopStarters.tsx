import { useEffect, useRef, useState } from 'react';
import type { Api } from '../api';
import { t } from '../i18n';
import { discoveryErrorText, discoveryIsRunning, visibleCandidates } from '../loopx/discovery';
import { LoopDiscoverySession, type DiscoveryView } from '../loopx/discovery-session';
import { LoopxError, type GoalAgentCapability, type GoalPermission } from '../loopx/launch';
import { createLoopOneClick, needsLaunchReview, OneClickError, type CreatedLoop, type OneClickAttempt, type OneClickSource } from '../loopx/one-click';
import { goalPrefill, starterTemplates, type GoalPrefill } from '../loopx/starter-templates';
import { IconActivity, IconClose, IconEdit, IconPalette, IconSparkle, IconTarget } from './icons';

const COMPACT_DISCOVERY_LIMIT = 3;

/** Strip raw UTC ISO timestamps from tooltip evidence strings so hover text stays human-readable. */
function cleanEvidenceTooltip(text: string): string {
  return text.replace(/\s*·?\s*\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z/g, '').trim();
}

interface Props {
  api: Api;
  cwd: string;
  token: string | undefined;
  /** The composer's draft agent, model and effort: a one-click Goal runs on them, like the dialog's. */
  agent: string;
  model: string | null;
  effort: string | null;
  continueGoal?: boolean;
  /** Available reviewedLaunch OAR executor, forwarded to the same preview/apply launch as Codex. */
  selectedPermission?: GoalPermission;
  /** True only when persisted machine_configuration confirms full_access for all supported local executors. */
  confirmedFullAccess?: boolean;
  /** Re-verifies the confirmed default right before a direct launch (returns false or throws on drift). */
  verifyConfirmedFullAccess?: () => Promise<boolean>;
  reviewedLaunch?: GoalAgentCapability['reviewedLaunch'];
  permissionFor: (prefill: GoalPrefill) => GoalPermission;
  onCreated: (created: CreatedLoop) => void;
  /** The secondary entry: the full dialog, prefilled with the same card. */
  onCustomize: (prefill: GoalPrefill) => void;
}

/**
 * Minimal 2x2 single-line starter pills (icon + short label only; zero verbose descriptions).
 * Clicking the 4th pill reveals a feather-light single-line discovery list directly underneath.
 */
export function LoopStarters({ api, cwd, token, agent, model, effort, continueGoal = true, reviewedLaunch, selectedPermission, confirmedFullAccess = false, verifyConfirmedFullAccess, permissionFor, onCreated, onCustomize }: Props) {
  const session = useRef<LoopDiscoverySession | null>(null);
  const [view, setView] = useState<DiscoveryView>({ status: null, expanded: false, busy: false, error: null, dismissed: new Set() });
  const [demoNotice, setDemoNotice] = useState(false);
  const [showAllCandidates, setShowAllCandidates] = useState(false);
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
  const shownCandidates = showAllCandidates ? candidates : candidates.slice(0, COMPACT_DISCOVERY_LIMIT);
  const hiddenCount = Math.max(0, candidates.length - shownCandidates.length);
  const icons = { feedback: IconActivity, ui: IconPalette, launch: IconTarget };
  const shortTitles = {
    feedback: t('loopStarter.short.feedback'),
    ui: t('loopStarter.short.ui'),
    launch: t('loopStarter.short.launch'),
  };
  const phaseLabel = (key: string) => busy?.key === key ? (busy.phase === 'drafting' ? t('loopStarter.generating') : t('loopx.goal.creating')) : null;
  const allowConfirmedDefault = Boolean(confirmedFullAccess && verifyConfirmedFullAccess);
  const create = async (key: string, source: OneClickSource, permission: GoalPermission, prefill: GoalPrefill) => {
    if (busyRef.current) return;
    busyRef.current = true;
    setErrors(current => { const next = { ...current }; delete next[key]; return next; });
    try {
      if (reviewedLaunch && selectedPermission === undefined && permission === 'full_access' && confirmedFullAccess) {
        setBusy({ key, phase: 'creating' });
        if (!verifyConfirmedFullAccess || !(await verifyConfirmedFullAccess())) {
          onCustomize({ ...prefill, initialPermission: permission });
          return;
        }
      }
      setBusy({ key, phase: 'drafting' });
      const created = await createLoopOneClick({ api, token, agent, model, effort, permission, source, continueGoal,
        ...(reviewedLaunch?.executorId ? { unrestrictedExecutor: reviewedLaunch.executorId } : {}),
        retry: attempts.current.get(key), onPhase: phase => setBusy({ key, phase }) });
      attempts.current.delete(key);
      session.current?.refresh();
      onCreated(created);
    } catch (error) {
      if (error instanceof LoopxError && error.code === 'workspace_not_granted') {
        attempts.current.delete(key);
        onCustomize({ ...prefill, initialPermission: permission });
        return;
      }
      if (error instanceof OneClickError && error.attempt) attempts.current.set(key, error.attempt); else attempts.current.delete(key);
      setErrors(current => ({ ...current, [key]: error instanceof Error ? error.message : String(error) }));
    } finally { busyRef.current = false; setBusy(null); }
  };
  const failure = (key: string) => errors[key] ? <p className="loop-starter-error" role="alert">{t('loopStarter.createFailed', errors[key])}</p> : null;
  const scanError = view.error ?? (view.status?.error ? discoveryErrorText(view.status.error) : null);
  return <section className="loop-starters" aria-label={t('loopStarter.label')}>
    {reviewedLaunch && <p className="main-draft-hint">{t('loopx.goal.nativeMember', reviewedLaunch.executorId)}</p>}
    <div className="loop-starter-grid">
      {starterTemplates().map(template => {
        const Icon = icons[template.id];
        const prefill = goalPrefill(template, cwd);
        const label = phaseLabel(template.id) ?? shortTitles[template.id];
        return <div className="loop-starter" key={template.id}>
          <button
            type="button"
            className="loop-starter-card"
            disabled={busy !== null}
            aria-busy={busy?.key === template.id || undefined}
            title={template.summary}
            onClick={() => {
              if (api.demo) { setDemoNotice(true); return; }
              const permission = permissionFor(prefill);
              if (needsLaunchReview(permission, reviewedLaunch, selectedPermission, allowConfirmedDefault)) {
                onCustomize({ ...prefill, initialPermission: permission });
                return;
              }
              void create(template.id, { template: template.id, row: template, cwd }, permission, prefill);
            }}
          >
            <span className="loop-starter-ico" aria-hidden="true">
              <Icon size={14} />
            </span>
            <span className="loop-starter-name">{label}</span>
          </button>
          <button
            type="button"
            className="loop-starter-tune"
            disabled={busy !== null}
            aria-label={t('loopStarter.customize')}
            title={t('loopStarter.customize')}
            onClick={() => api.demo ? setDemoNotice(true) : onCustomize(prefill)}
          >
            <IconEdit size={12} />
          </button>
          {failure(template.id)}
        </div>;
      })}
      <div className="loop-starter">
        <button
          type="button"
          className={`loop-starter-card loop-starter-discover${view.expanded ? ' is-open' : ''}`}
          aria-expanded={view.expanded || demoNotice}
          aria-controls="loop-discovery-panel"
          onClick={() => api.demo ? setDemoNotice(true) : session.current?.open()}
        >
          <span className="loop-starter-ico" aria-hidden="true">
            <IconSparkle size={14} />
          </span>
          <span className="loop-starter-name">
            {scanning ? t(`loopDiscovery.state.${view.status!.state}`) : t('loopDiscovery.shortTitle')}
          </span>
        </button>
      </div>
    </div>
    {demoNotice && <p id="loop-discovery-panel" className="loop-discovery-note" role="status">{t('loopDiscovery.demo')}</p>}
    {view.expanded && <section id="loop-discovery-panel" className="loop-discovery-panel is-minimal-list" aria-label={t('loopDiscovery.panel')}>
      {(scanning || (view.busy && !view.status)) && (
        <p className="loop-discovery-note" role="status">
          {view.busy && !view.status ? t('loopDiscovery.loading') : t(`loopDiscovery.state.${view.status!.state}`)}
        </p>
      )}
      {scanError && <div className="loop-discovery-error" role="alert"><p>{scanError}</p>
        <button type="button" className="loop-discovery-action" disabled={view.busy} onClick={() => session.current?.open(true)}>{t('loopDiscovery.retry')}</button></div>}
      {shownCandidates.length > 0 && <div className="loop-discovery-candidates">{shownCandidates.map(candidate => {
        const prefill = goalPrefill(candidate, cwd);
        const evidenceTip = cleanEvidenceTooltip(candidate.evidence);
        return <article className="loop-discovery-candidate is-compact-row" key={candidate.id} title={evidenceTip || undefined}>
          <button
            type="button"
            className="loop-discovery-row-link"
            disabled={busy !== null}
            onClick={() => onCustomize(prefill)}
          >
            <span className="loop-discovery-row-icon" aria-hidden="true">
              <span className={`loop-discovery-dot${busy?.key === candidate.id ? ' is-running' : ''}`} />
            </span>
            <span className="loop-discovery-row-title">{candidate.title}</span>
          </button>
          <div className="loop-discovery-row-actions">
            <button
              type="button"
              className="loop-discovery-create"
              disabled={busy !== null}
              aria-busy={busy?.key === candidate.id || undefined}
              onClick={() => {
                if (busyRef.current) return;
                const permission = permissionFor(prefill);
                if (needsLaunchReview(permission, reviewedLaunch, selectedPermission, allowConfirmedDefault)) {
                  onCustomize({ ...prefill, initialPermission: permission });
                  return;
                }
                void create(candidate.id, { row: candidate, cwd }, permission, prefill);
              }}
            >
              {phaseLabel(candidate.id) ?? t('loopDiscovery.createShort')}
            </button>
            <button
              type="button"
              className="loop-discovery-dismiss"
              disabled={busy !== null}
              aria-label={t('loopDiscovery.dismiss')}
              title={t('loopDiscovery.dismiss')}
              onClick={() => void session.current?.dismiss(candidate.id)}
            >
              <IconClose size={12} />
            </button>
          </div>
          {failure(candidate.id)}
        </article>;
      })}</div>}
      {(hiddenCount > 0 || (view.status?.state === 'ready' && candidates.length > 0)) && (
        <div className="loop-discovery-foot-row">
          {hiddenCount > 0 ? (
            <button type="button" className="loop-discovery-action" onClick={() => setShowAllCandidates(true)}>
              {t('loopDiscovery.more', hiddenCount)}
            </button>
          ) : <span />}
          <button type="button" className="loop-discovery-action" disabled={view.busy || scanning} onClick={() => { setShowAllCandidates(false); session.current?.open(true); }}>
            {t('loopDiscovery.rescan')}
          </button>
        </div>
      )}
      {view.status?.state === 'ready' && !candidates.length && <p className="loop-discovery-note">{t('loopDiscovery.empty')}</p>}
    </section>}
  </section>;
}
