/**
 * The monitoring loop control of the surface bar: attach a loop to the Goal, or configure the one it has.
 *
 * A loop is what keeps measuring a Goal between sessions. How far it goes on its own is a choice
 * made here and shown in full before it is saved: a loop observes, proposes, or opens a pull
 * request, and nothing it does merges. A loop measures one repository, or one address when it
 * only takes signals; the daemon checks that it may open what is named here.
 */
import { useId, useState, type ReactNode } from 'react';
import type { Api } from '../api';
import {
  STITCH_LOOP_AUTONOMY_MODES, STITCH_LOOP_TEMPLATES,
  type GoalSurfaceProbeSnapshot, type StitchLoop, type StitchLoopAutonomyMode, type StitchLoopTemplate,
} from '../a2ui/goal-surface';
import { formatDateTime, formatNumber, t, type MessageKey } from '../i18n';
import { DialogSurface } from './Dialog';
import { Popover } from './Popover';
import { IconCheckCircle, IconChevron, IconFlask, IconPause, IconPlay, IconXCircle } from './icons';

const TEMPLATE_KEYS: Record<StitchLoopTemplate, MessageKey> = {
  security: 'a2ui.loop.template.security',
  latency: 'a2ui.loop.template.latency',
  accessibility: 'a2ui.loop.template.accessibility',
  test_duration: 'a2ui.loop.template.test_duration',
  repo_health: 'a2ui.loop.template.repo_health',
  custom: 'a2ui.loop.template.custom',
};
const MODE_KEYS: Record<StitchLoopAutonomyMode, MessageKey> = { observe: 'a2ui.loop.mode.observe', propose: 'a2ui.loop.mode.propose', pr: 'a2ui.loop.mode.pr' };

const failure = (cause: unknown): string => (cause instanceof Error ? cause.message : String(cause));

/** A labelled row with one choice out of a few, picked from the app's own menu. */
function Picker({ label, value, display, options, disabled, onPick }: {
  label: string;
  value: string | null;
  display: string;
  options: Array<{ id: string; label: string }>;
  disabled: boolean;
  onPick: (id: string) => void;
}) {
  return <div className="gs-picker">
    <span className="gs-picker-label">{label}</span>
    <Popover label={label} triggerClassName="ghost" align="start" placement="below" disabled={disabled}
      trigger={<><span className="gs-picker-value">{display}</span><IconChevron size={12} open /></>}>
      {close => options.map(option => <button key={option.id} type="button" role="menuitemradio" aria-checked={option.id === value}
        className="pop-item compact" onClick={() => { onPick(option.id); close(); }}>
        <span className="pop-item-text"><span className="pop-item-label">{option.label}</span></span>
      </button>)}
    </Popover>
  </div>;
}

function LoopDialog({ api, goalId, goalTitle, loop, defaultName, run, onClose, onChanged }: {
  api: Api;
  goalId: string;
  goalTitle: string;
  loop: StitchLoop | null;
  /** What a new loop is called when nothing is typed. */
  defaultName: string;
  /** Asks the surface to run an allowlisted action, with its confirmation. */
  run: (actionId: 'pause_loop' | 'resume_loop') => void;
  onClose: () => void;
  onChanged: () => void;
}) {
  const [name, setName] = useState(loop?.name ?? defaultName);
  const [template, setTemplate] = useState<StitchLoopTemplate | null>(loop?.template ?? null);
  const [mode, setMode] = useState<StitchLoopAutonomyMode>(loop?.autonomyMode ?? 'observe');
  const [repo, setRepo] = useState('');
  const [target, setTarget] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [probe, setProbe] = useState<GoalSurfaceProbeSnapshot | null>(null);
  const titleId = useId();
  const paused = loop?.state === 'paused';
  // Only a loop that takes signals measures anything without a repository or an address.
  const needsSource = loop === null && template !== null && template !== 'custom' && !repo.trim() && !target.trim();
  const cannotSave = !template || needsSource || (loop !== null && name.trim().length === 0);

  const save = async () => {
    if (cannotSave) return;
    setBusy(true); setError(null);
    try {
      if (loop) {
        await api.updateStitchLoop(loop.id, {
          name: name.trim() || loop.name, autonomyMode: mode,
          ...(!loop.repoPath && repo.trim() ? { repoPath: repo.trim() } : {}),
        });
        await api.getStitchLoop(loop.id);
      } else {
        const created = await api.createStitchLoop({
          goalId, goalTitle, template, autonomyMode: mode,
          ...(name.trim() ? { name: name.trim() } : {}),
          ...(repo.trim() ? { repoPath: repo.trim() } : {}),
          ...(target.trim() ? { targetUrl: target.trim() } : {}),
        });
        // Read it back before saying it exists.
        await api.getStitchLoop(created.id);
      }
    } catch (cause) {
      setError(failure(cause)); setBusy(false); return;
    }
    onChanged(); onClose();
  };

  const runProbe = async () => {
    if (!loop) return;
    setBusy(true); setError(null); setProbe(null);
    try {
      setProbe(await api.runStitchLoopProbe(loop.id));
      onChanged();
    } catch (cause) {
      setError(failure(cause));
    }
    setBusy(false);
  };

  const lastProbe = loop?.lastProbedAt && Number.isFinite(Date.parse(loop.lastProbedAt)) ? t('a2ui.loop.lastProbe', formatDateTime(loop.lastProbedAt)) : null;
  return <DialogSurface className="gs-loop-dialog" labelledBy={titleId} onClose={onClose} busy={busy}>
    <h2 id={titleId} className="dialog-title">{loop ? t('a2ui.loop.configure', loop.name) : t('a2ui.loop.attach')}</h2>
    {loop?.cycleStage && <p className="dialog-message">{t(`a2ui.loop.cycle.${loop.cycleStage}`)}</p>}
    <label className="dialog-field gs-field">
      <span>{t('a2ui.loop.name')}</span>
      <input value={name} maxLength={120} disabled={busy} onChange={event => setName(event.target.value)} />
    </label>
    {loop
      // The template is what the loop measures. It is fixed once the loop exists.
      ? <>
        <div className="gs-picker"><span className="gs-picker-label">{t('a2ui.loop.template')}</span><span className="gs-picker-value">{t(TEMPLATE_KEYS[loop.template])}</span></div>
        {loop.repoPath
          ? <div className="gs-picker"><span className="gs-picker-label">{t('a2ui.loop.repo')}</span><span className="gs-picker-value">{loop.repoPath}</span></div>
          : <label className="dialog-field gs-field">
            <span>{t('a2ui.loop.repo')}</span>
            <input value={repo} spellCheck={false} disabled={busy} onChange={event => setRepo(event.target.value)} />
          </label>}
      </>
      : <>
        <Picker label={t('a2ui.loop.template')} value={template} display={template ? t(TEMPLATE_KEYS[template]) : t('a2ui.loop.template')}
          options={STITCH_LOOP_TEMPLATES.map(id => ({ id, label: t(TEMPLATE_KEYS[id]) }))} disabled={busy} onPick={id => setTemplate(id as StitchLoopTemplate)} />
        <label className="dialog-field gs-field">
          <span>{t('a2ui.loop.repo')}</span>
          <input value={repo} spellCheck={false} disabled={busy} onChange={event => setRepo(event.target.value)} />
        </label>
        <label className="dialog-field gs-field">
          <span>{t('a2ui.loop.targetUrl')}</span>
          <input type="url" value={target} spellCheck={false} disabled={busy} onChange={event => setTarget(event.target.value)} />
        </label>
        <p className="gs-field-hint">{t('a2ui.loop.sourceHint')}</p>
        {needsSource && <p className="gs-field-hint" data-tone="warn">{t('a2ui.loop.needsSource')}</p>}
      </>}
    <Picker label={t('a2ui.loop.mode')} value={mode} display={t(MODE_KEYS[mode])}
      options={STITCH_LOOP_AUTONOMY_MODES.map(id => ({ id, label: t(MODE_KEYS[id]) }))} disabled={busy} onPick={id => setMode(id as StitchLoopAutonomyMode)} />
    {/* What the chosen mode does is said before it can be saved, not discovered afterwards. */}
    <p className="gs-field-hint" data-tone={mode === 'observe' ? 'positive' : mode === 'propose' ? 'warn' : 'danger'}>
      {t(mode === 'observe' ? 'a2ui.loop.mode.observe.hint' : mode === 'propose' ? 'a2ui.loop.mode.propose.hint' : 'a2ui.loop.mode.pr.hint')}
    </p>
    {loop && <div className="gs-loop-facts">
      <span>{lastProbe ?? t('a2ui.loop.neverProbed')}</span>
      <button type="button" className="ghost" disabled={busy || paused} onClick={() => void runProbe()}><IconFlask size={14} />{t('a2ui.loop.runProbe')}</button>
    </div>}
    {/* A probe that could not read its source says so: no earlier number stands in for what it read now. */}
    {probe && <p className="gs-loop-facts" role="status">
      {probe.value === null ? <IconXCircle size={14} /> : <IconCheckCircle size={14} />}
      <span>{probe.value === null
        ? `${t('a2ui.metric.unavailable')}${probe.error ? ` · ${probe.error}` : ''}`
        : `${probe.label}: ${formatNumber(probe.value, { maximumFractionDigits: 3 })}${probe.unit ? ` ${probe.unit}` : ''}${probe.freshness === 'stale' ? ` · ${t('a2ui.metric.stale')}` : ''}`}</span>
    </p>}
    {error && <p className="teams-error" role="alert">{error}</p>}
    <div className="dialog-actions">
      {loop && <button type="button" className="ghost" disabled={busy} onClick={() => { onClose(); run(paused ? 'resume_loop' : 'pause_loop'); }}>
        {paused ? <IconPlay size={14} /> : <IconPause size={14} />}{t(paused ? 'a2ui.action.resume_loop' : 'a2ui.action.pause_loop')}
      </button>}
      <button type="button" className="ghost" onClick={onClose} disabled={busy}>{t('common.cancel')}</button>
      <button type="button" className="primary" disabled={busy || cannotSave} onClick={() => void save()}>
        {t(busy ? 'a2ui.inspector.saving' : 'a2ui.loop.save')}
      </button>
    </div>
  </DialogSurface>;
}

/** The hub that answers for loops gets this control; one that has no loops gets none. */
export function GoalSurfaceLoop({ api, goalId, goalTitle, loops, supported, busy, open, onOpen, defaultName, run, onChanged }: {
  api: Api;
  goalId: string;
  goalTitle: string;
  loops: StitchLoop[];
  supported: boolean;
  busy: boolean;
  /** Whether the dialog is up. The surface opens it for a probe on a Goal that has no loop yet. */
  open: boolean;
  onOpen: (open: boolean) => void;
  defaultName: string;
  run: (actionId: 'pause_loop' | 'resume_loop') => void;
  onChanged: () => void;
}) {
  if (!supported) return null;
  const loop = loops[0] ?? null;
  const body: ReactNode = open && <LoopDialog api={api} goalId={goalId} goalTitle={goalTitle} loop={loop} defaultName={defaultName} run={run}
    onChanged={onChanged} onClose={() => onOpen(false)} />;
  return <>
    <button type="button" className="gs-loop" data-state={loop?.state ?? 'none'} aria-haspopup="dialog" aria-expanded={open} disabled={busy}
      onClick={() => onOpen(true)}>
      <span className="gs-loop-dot" aria-hidden="true" />
      <span className="gs-loop-name">{loop?.name ?? t('a2ui.loop.attach')}</span>
      {loop && <span className="gs-loop-state">{t(`a2ui.loop.state.${loop.state}`)}</span>}
    </button>
    {body}
  </>;
}
