import { useEffect, useRef, useState } from 'react';
import '../loopx/loopx.css';
import { normalizeAgentIdDraft } from '../loopx/original-conversations';
import { ContinuationSwitch } from './OriginalConversations';
import { canContinueLaunch, defaultGoalPermission, fetchGoalBar, fetchGoalCapabilities, fetchGoalWorkspaces, LoopxError, permissionCopy, previewGoal, selectableGoalWorkspaces, statusWord,
  type GoalAgentCapability, type GoalBarRead, type GoalBinding, type GoalPermission, type GoalPreview, type GoalWorkspace } from '../loopx/launch';
import { t } from '../i18n';
import { Dialog } from './Dialog';
import { IconCheck, IconHand, IconRefresh, IconShield, IconShieldAlert, LooMark } from './icons';
import { Popover } from './Popover';
import { effortsForModel, fitDraftModelPreference, resolveModel } from './Pickers';
import { applyModelPreference, type DraftModelPreference, type ModelPreferencePatch } from '../model-preferences';
import type { Api, ModelOption } from '../api';
import type { LoopSuggestedSchedule } from '../loopx/discovery';
import type { LaunchImage } from '../loopx/launch';
import { cadenceLabel, type GoalPrefill } from '../loopx/starter-templates';
import { createConfirmedGoal } from '../loopx/goal-creation';

export const GOAL_CONFIRM_EDIT_DEBOUNCE_MS = 220;

/** The LoopX mark next to the voice button: turns a new conversation into a Goal conversation. */
export function LoopxToggle({ active, onToggle, disabledReason }: { active: boolean; onToggle: () => void; disabledReason?: string }) {
  const title = disabledReason ?? (active ? t('loopx.goal.cancelMode') : t('loopx.goal.handOver'));
  return (
    <button type="button" className={`tool-btn composer-loopx${active ? ' active' : ''}`} disabled={Boolean(disabledReason)} onClick={onToggle} title={title} aria-label={title} aria-pressed={active}>
      {/* One mark, drawn in currentColor: the theme's ink at rest, white on the black active pill. */}
      <LooMark size={18} />
      {active && <span className="composer-loopx-label">LoopX</span>}
    </button>
  );
}

const permissionIcon = (p: GoalPermission) => p === 'full_access' ? IconShieldAlert : p === 'workspace_auto' ? IconShield : IconHand;

export interface GoalAutoContinueMenuOption {
  checked: boolean;
  available: boolean;
  reviewed?: boolean;
  disabled?: boolean;
  disabledReason?: string;
  onChange: () => void;
}

export function GoalPermissionPicker({ capability, value, onChange, disabled = false, openSignal, autoContinue }: {
  capability: GoalAgentCapability | undefined;
  value: GoalPermission;
  onChange: (p: GoalPermission) => void;
  disabled?: boolean;
  openSignal?: number;
  autoContinue?: GoalAutoContinueMenuOption;
}) {
  const Icon = permissionIcon(value);
  const continueActive = Boolean(autoContinue && autoContinue.available && autoContinue.checked);
  const continueHint = autoContinue
    ? !autoContinue.available
      ? (autoContinue.disabledReason ?? t(autoContinue.reviewed ? 'loopx.goal.autoContinueReadOnlyHint' : 'loopx.goal.autoContinuePermissionHint'))
      : autoContinue.checked
        ? t(autoContinue.reviewed ? 'loopx.goal.autoContinueReviewedHint' : 'loopx.goal.autoContinueManagedHint')
        : t('loopx.goal.autoContinueOffHint')
    : '';
  return (
    <Popover openSignal={openSignal} disabled={disabled || !capability} label={t('loopx.goal.permission')} triggerClassName="tool-btn icon-only composer-permission composer-goal-permission" triggerLabel={`${t('loopx.goal.permission')}：${permissionCopy(value, capability).label}`} triggerTitle={permissionCopy(value, capability).hint}
      trigger={<><Icon size={16} /><span className="composer-goal-permission-name">{permissionCopy(value, capability).label}</span></>}>
      {(close) => <>
        <div className="pop-title">{t('loopx.goal.permissionTitle')}</div>
        {(capability?.permissions ?? []).map((p) => {
          const ItemIcon = permissionIcon(p.id);
          const reason = p.reason === 'full_access_unavailable' ? t('loopx.goal.perm.full_access.unavailable')
            : p.reason === 'read_only_unavailable' ? t('loopx.goal.perm.read_only.unavailable') : p.reason;
          return (
            <button key={p.id} type="button" role="menuitemradio" aria-checked={p.id === value} aria-disabled={disabled || !p.available} disabled={disabled || !p.available}
              className="pop-item" title={reason} onClick={() => { onChange(p.id); close(); }}>
              <span className="pop-item-icon"><ItemIcon size={18} /></span>
              <span className="pop-item-text">
                <span className="pop-item-label">{permissionCopy(p.id, capability).label}</span>
                <span className="pop-item-hint">{p.available ? permissionCopy(p.id, capability).hint : reason}</span>
              </span>
              {p.id === value && <span className="pop-item-check"><IconCheck size={16} /></span>}
            </button>
          );
        })}
        {autoContinue && <>
          <div className="pop-divider" />
          <div className="pop-title">{t('loopx.goal.launchModeTitle')}</div>
          <button
            type="button"
            role="menuitemcheckbox"
            aria-checked={continueActive}
            aria-disabled={disabled || autoContinue.disabled || !autoContinue.available}
            disabled={disabled || autoContinue.disabled || !autoContinue.available}
            className="pop-item"
            data-goal-continue-menu-item="true"
            title={continueHint}
            onClick={() => { autoContinue.onChange(); close(); }}
          >
            <span className="pop-item-icon"><IconRefresh size={16} /></span>
            <span className="pop-item-text">
              <span className="pop-item-label">{t('loopx.original.autoContinue')}</span>
              <span className="pop-item-hint">{continueHint}</span>
            </span>
            {continueActive && <span className="pop-item-check is-positive"><IconCheck size={16} /></span>}
          </button>
        </>}
      </>}
    </Popover>
  );
}

interface ConfirmProps {
  api: Api;
  token: string | undefined;
  agent: string;
  agentLabel: (agent: string) => string;
  cwd: string;
  permission: GoalPermission;
  text: string;
  prefill?: GoalPrefill;
  model: string | null;
  effort: string | null;
  agentEfforts?: (agent: string) => string[];
  /** Pictures attached in the composer, for the Goal's first message. */
  images?: LaunchImage[];
  continueGoal?: boolean;
  /** Already-loaded Goal capabilities from the parent surface, avoiding an initial flicker/re-preview. */
  initialCapabilities?: GoalAgentCapability[];
  onAgentChoice?: (agent: string) => void;
  onCreated: (threadId: string, scheduleError?: string, unconfirmed?: boolean) => void;
  onCancel: () => void;
}

/**
 * All entrypoints review the same proposal. Native executors without an enforced sandbox
 * still pass through this confirmation dialog with their disclosure visible before creation;
 * when `continueGoal` is true, their auto-continue switch starts enabled so confirmation is one step.
 */
export function GoalConfirm({ api, token, agent: draftAgent, agentLabel, cwd: draftCwd, permission: draftPermission, text, prefill, model, effort, agentEfforts, images, continueGoal, initialCapabilities = [], onAgentChoice, onCreated, onCancel }: ConfirmProps) {
  const initialPermission = prefill?.initialPermission ?? draftPermission;
  const initialScheduled = Boolean(prefill?.suggestedSchedule);
  const initialCompletion = prefill?.initialCompletion ?? '';
  const initialBoundary = prefill?.initialBoundary ?? '';
  const [agent, setAgent] = useState(draftAgent);
  const [permission, setPermission] = useState(initialPermission);
  const [cwd, setCwd] = useState(prefill?.initialCwd ?? draftCwd);
  const [objective, setObjective] = useState(text);
  const [title, setTitle] = useState(prefill?.initialTitle ?? '');
  const [completion, setCompletion] = useState(initialCompletion);
  const [boundary, setBoundary] = useState(initialBoundary);
  const [agents, setAgents] = useState<GoalAgentCapability[]>(initialCapabilities);
  const [capabilitiesReady, setCapabilitiesReady] = useState(() => continueGoal !== true || initialCapabilities.length > 0);
  const [workspaces, setWorkspaces] = useState<GoalWorkspace[]>([]);
  const [models, setModels] = useState<ModelOption[]>([]);
  // Dialog edits share the composer’s model rules, but never change its saved draft.
  const [choices, setChoices] = useState(() => new Map<string, DraftModelPreference>([
    [draftAgent, { model, effort, speed: null }],
  ]));
  const choose = (patch: ModelPreferencePatch) =>
    setChoices(prev => new Map(prev).set(agent, applyModelPreference(prev.get(agent), patch)));
  // From a starter or a candidate the cadence comes prefilled and on: one click would have created it; everything stays editable here.
  const [scheduled, setScheduled] = useState(initialScheduled);
  const [cron, setCron] = useState(prefill?.suggestedSchedule?.cron ?? '0 10 * * *');
  const [maxRuns, setMaxRuns] = useState(String(prefill?.suggestedSchedule?.maxRuns ?? ''));
  const [endAt, setEndAt] = useState(prefill?.suggestedSchedule?.endAt ?? '');
  const hasPrefilledAdvanced = Boolean(
    prefill?.initialTitle?.trim()
      || prefill?.initialCompletion?.trim()
      || prefill?.initialBoundary?.trim()
      || prefill?.suggestedSchedule,
  );
  const [advancedOpen, setAdvancedOpen] = useState(hasPrefilledAdvanced);
  const scheduleValid = !scheduled || (!!cron.trim() && (!maxRuns || (/^[1-9]\d*$/.test(maxRuns) && Number.isSafeInteger(Number(maxRuns))))
    && (!endAt || Number.isFinite(Date.parse(endAt))));
  const [creating, setCreating] = useState(false);
  const creatingRef = useRef(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [automatic, setAutomatic] = useState(continueGoal ?? true);
  const capability = agents.find(a => a.agent === agent);
  const eligible = canContinueLaunch(continueGoal !== undefined ? capability?.managedLaunch : undefined, permission,
    scheduled || !!images?.length, objective, completion, boundary);
  const reviewedFor = (
    list: readonly GoalAgentCapability[],
    agentId: string,
    perm: GoalPermission,
    isScheduled: boolean,
    obj: string,
    comp: string,
    bound: string,
  ): string | null => {
    const rev = list.find(a => a.agent === agentId)?.reviewedLaunch;
    return rev && canContinueLaunch(rev, perm, isScheduled || !!images?.length, obj, comp, bound)
      ? rev.executorId
      : null;
  };
  const [consent, setConsent] = useState<string | null>(() =>
    continueGoal === true
      ? reviewedFor(initialCapabilities, draftAgent, initialPermission, initialScheduled, text, initialCompletion, initialBoundary)
      : null,
  );
  const consentTouchedRef = useRef(false);
  const reviewed = continueGoal === undefined ? undefined : capability?.reviewedLaunch;
  const canReview = canContinueLaunch(reviewed, permission, scheduled || !!images?.length, objective, completion, boundary);
  // Keep a requested managed launch blocked on incompatible edits, never convert it into a local send.
  const executionOwner = consent || (eligible && automatic) ? 'core_turn' : undefined;
  const [memberDraft, setMemberDraft] = useState('');
  const managedAgentId = normalizeAgentIdDraft(memberDraft) ?? undefined;
  const invalidMember = !!memberDraft.trim() && !managedAgentId;
  const blocked = invalidMember || (!!managedAgentId && !executionOwner)
    || (consent !== null && (!canReview || reviewed?.executorId !== consent));
  const hasPreviewedRef = useRef(false);
  const latestRef = useRef({ agent, permission, scheduled, objective, completion, boundary, automatic, consent });
  latestRef.current = { agent, permission, scheduled, objective, completion, boundary, automatic, consent };

  useEffect(() => {
    const controller = new AbortController();
    fetchGoalCapabilities(token, controller.signal).then(list => {
      if (controller.signal.aborted) return;
      setAgents(list);
      if (!consentTouchedRef.current && continueGoal === true) {
        const cur = latestRef.current;
        if (cur.automatic && cur.consent === null) {
          const nextConsent = reviewedFor(list, cur.agent, cur.permission, cur.scheduled, cur.objective, cur.completion, cur.boundary);
          if (nextConsent) setConsent(nextConsent);
        }
      }
      setCapabilitiesReady(true);
    }, () => {
      if (!controller.signal.aborted) setCapabilitiesReady(true);
    });
    fetchGoalWorkspaces(token, controller.signal).then(list => {
      if (controller.signal.aborted) return;
      setWorkspaces(list);
      const selectable = selectableGoalWorkspaces(list);
      if (!(prefill?.initialCwd ?? draftCwd)) setCwd(current => current || selectable[0]?.path || '');
    }, () => undefined);
    return () => controller.abort();
  }, [token, draftCwd, prefill?.initialCwd, continueGoal]);

  useEffect(() => {
    if (typeof api.models !== 'function') {
      setModels([]);
      return;
    }
    let active = true;
    void api.models(agent).then(list => {
      if (!active) return;
      setModels(Array.isArray(list) ? list : []);
    }, () => {
      if (active) setModels([]);
    });
    return () => { active = false; };
  }, [api, agent]);

  const levels = agentEfforts?.(agent) ?? [];
  const { model: selectedModel, effort: selectedEffort } = fitDraftModelPreference(
    choices.get(agent) ?? { model: null, effort: null, speed: null }, models, levels, false,
  );
  const inputKey = JSON.stringify({ agent, cwd, permission, objective, title, completion, boundary, executionOwner, managedAgentId,
    ...(consent && { unrestrictedExecutor: consent, model: selectedModel, effort: selectedEffort }) });
  const [review, setReview] = useState<{ key: string; preview?: GoalPreview; error?: LoopxError | Error } | null>(null);
  const currentReview = !blocked && review?.key === inputKey ? review : null;
  const activeModelOption = resolveModel(models, selectedModel);
  const effortOptions = effortsForModel(models, selectedModel, levels);

  useEffect(() => {
    const controller = new AbortController();
    if (blocked || !capabilitiesReady) { setReview(null); return; }
    const runPreview = () => {
      previewGoal(token, JSON.parse(inputKey), controller.signal).then(
        preview => { if (!controller.signal.aborted) setReview({ key: inputKey, preview }); },
        error => { if (!controller.signal.aborted) setReview({ key: inputKey, error }); },
      );
    };
    if (!hasPreviewedRef.current) {
      hasPreviewedRef.current = true;
      runPreview();
      return () => controller.abort();
    }
    const timer = setTimeout(runPreview, GOAL_CONFIRM_EDIT_DEBOUNCE_MS);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [token, inputKey, blocked, capabilitiesReady]);

  const pickAgent = (next: string) => {
    if (next === agent) return;
    const nextCap = agents.find(a => a.agent === next);
    const permissions = nextCap?.permissions ?? [];
    const nextPermission = permissions.some(p => p.id === permission && p.available)
      ? permission
      : defaultGoalPermission(nextCap);
    setAgent(next);
    onAgentChoice?.(next);
    setModels([]);
    if (nextPermission !== permission) setPermission(nextPermission);
    setConsent(
      continueGoal !== undefined && automatic
        ? reviewedFor(agents, next, nextPermission, scheduled, objective, completion, boundary)
        : null,
    );
  };
  // The schedule as the fields stand now: the create button creates it, and the cadence note in the form is its
  // words, so the note never describes another stop condition than the one that will be enabled.
  const scheduleNow = (): LoopSuggestedSchedule => ({ cron,
    prompt: objective === text ? prefill?.suggestedSchedule?.prompt ?? objective : objective, maxRuns: maxRuns ? Number(maxRuns) : null,
    endAt: endAt ? new Date(endAt).toISOString() : null });
  const create = async () => {
    if (!currentReview?.preview || !objective.trim() || !scheduleValid || creatingRef.current) return;
    creatingRef.current = true;
    setCreating(true); setFailure(null);
    let done;
    try {
      done = await createConfirmedGoal({ api, token, title: currentReview.preview.title,
        apply: { proposalId: currentReview.preview.proposalId, agent, permission, executionOwner, managedAgentId, model: selectedModel, effort: selectedEffort,
          ...(consent && { unrestrictedExecutor: consent }),
          ...(images?.length ? { images } : {}) },
        schedule: scheduled ? scheduleNow() : null });
    } catch (error) {
      setFailure(consent && !(error instanceof LoopxError) ? t('loopx.goal.checkManagedLaunch')
        : error instanceof Error ? error.message : String(error));
      creatingRef.current = false; setCreating(false);
      return;
    }
    if ((consent || managedAgentId) && done.goalId !== currentReview.preview.goalId) {
      setFailure(t('loopx.goal.checkManagedLaunch'));
      creatingRef.current = false; setCreating(false);
      return;
    }
    onCreated(done.threadId, done.scheduleError, !!executionOwner && done.delivery === 'uncertain');
  };
  const error = currentReview?.error;
  const selectableWorkspaces = selectableGoalWorkspaces(workspaces);
  const activeModelLabel = activeModelOption?.label ?? selectedModel ?? t('loopx.goal.modelDefault');
  const showModelRow = models.length > 0 || Boolean(selectedModel) || effortOptions.length > 0;
  return <Dialog title={t('loopx.goal.createTitle')} confirmLabel={creating ? t('loopx.goal.creating') : t('loopx.goal.createGo')}
    confirmDisabled={!currentReview?.preview || !objective.trim() || !scheduleValid || creating} cancelDisabled={creating}
    className="goal-confirm" onConfirm={() => void create()} onCancel={onCancel}>
    <fieldset className="goal-confirm-body" disabled={creating}>
      <div className="goal-confirm-fields">
        <label className="goal-confirm-field"><span>{t('loopx.goal.goal')}</span><textarea rows={3} value={objective} onChange={e => setObjective(e.target.value)} /></label>
        <dl className="goal-confirm-facts">
          <dt>{t('loopx.goal.agent')}</dt><dd><Popover disabled={creating} label={t('loopx.goal.agent')} triggerLabel={t('loopx.goal.agent')} trigger={agentLabel(agent)} triggerClassName="goal-confirm-select">
            {close => (agents.length ? agents : [{ agent, available: true }]).map(a => <button type="button" className="pop-item" role="menuitemradio" aria-checked={a.agent === agent} disabled={creating || !a.available} title={'reason' in a ? a.reason : undefined} key={a.agent} onClick={() => { pickAgent(a.agent); close(); }}>{agentLabel(a.agent)}</button>)}
          </Popover></dd>
          {showModelRow && <>
            <dt>{t('loopx.goal.model')}</dt>
            <dd className="goal-confirm-model-row">
              {models.length > 0 ? (
                <Popover disabled={creating} label={t('loopx.goal.model')} triggerLabel={t('loopx.goal.model')} trigger={activeModelLabel} triggerClassName="goal-confirm-select" triggerTestId="goal-confirm-model">
                  {close => models.map(m => (
                    <button key={m.id} type="button" className="pop-item" role="menuitemradio" aria-checked={m.id === (selectedModel ?? activeModelOption?.id)} disabled={creating}
                      onClick={() => { choose({ model: m.id }); close(); }}>
                      <span className="pop-item-text">
                        <span className="pop-item-label">{m.label}</span>
                        {m.description && <span className="pop-item-hint">{m.description}</span>}
                      </span>
                      {m.id === (selectedModel ?? activeModelOption?.id) && <IconCheck size={14} />}
                    </button>
                  ))}
                </Popover>
              ) : (
                <span className="goal-confirm-static">{activeModelLabel}</span>
              )}
              {effortOptions.length > 0 && (
                <Popover disabled={creating} label={t('loopx.goal.effort')} triggerLabel={t('loopx.goal.effort')} trigger={selectedEffort ?? t('loopx.goal.effort')} triggerClassName="goal-confirm-select goal-confirm-effort" triggerTestId="goal-confirm-effort">
                  {close => effortOptions.map(level => (
                    <button key={level} type="button" className="pop-item" role="menuitemradio" aria-checked={selectedEffort === level} disabled={creating}
                      onClick={() => { choose({ effort: level }); close(); }}>
                      <span className="pop-item-label">{level}</span>
                      {selectedEffort === level && <IconCheck size={14} />}
                    </button>
                  ))}
                </Popover>
              )}
            </dd>
          </>}
          <dt>{t('loopx.goal.permission')}</dt><dd>
            <GoalPermissionPicker disabled={creating} capability={capability} value={permission} onChange={setPermission} />
            {eligible && <ContinuationSwitch launching checked={automatic} disabled={creating} onChange={() => {
              consentTouchedRef.current = true;
              setAutomatic(v => !v);
            }} />}
          </dd>
          {(canReview || consent) && <>
            <dt>{t('loopx.original.executor')}</dt>
            <dd>
              <ContinuationSwitch launching checked={!!consent} disabled={creating}
                onChange={() => {
                  consentTouchedRef.current = true;
                  const next = consent ? null : reviewed?.executorId ?? null;
                  setConsent(next);
                  setAutomatic(next !== null);
                }} />
              <p className="goal-confirm-note">{t('loopx.goal.nativeMember', managedAgentId ?? consent ?? reviewed!.executorId)}</p>
            </dd>
          </>}
          {(executionOwner || memberDraft) && <>
            <dt><label htmlFor="goal-initial-member">{t('loopx.original.registerAgentIdLabel')}</label></dt>
            <dd className="goal-confirm-field">
              <input id="goal-initial-member" value={memberDraft} placeholder={consent ?? agent}
                autoCapitalize="none" spellCheck={false} aria-invalid={invalidMember}
                onChange={e => setMemberDraft(e.target.value)} />
              {invalidMember ? <span role="alert">{t('loopx.original.registerAgentInvalid')}</span>
                : managedAgentId && !executionOwner ? <span role="alert">{t('loopx.goal.memberNeedsLaunch')}</span> : null}
            </dd>
          </>}
          <dt>{t('loopx.goal.workspace')}</dt><dd className="goal-confirm-workspace-row"><label className="goal-confirm-field"><span className="sr-only">{t('loopx.goal.workspace')}</span><input value={cwd} onChange={e => setCwd(e.target.value)} /></label>
            {!!selectableWorkspaces.length && <Popover disabled={creating} label={t('loopx.goal.workspace')} triggerLabel={t('loopx.goal.chooseWorkspace')} trigger={t('loopx.goal.chooseWorkspace')} triggerClassName="goal-confirm-select">
              {close => selectableWorkspaces.map(w => <button type="button" className="pop-item" role="menuitemradio" aria-checked={w.path === cwd} disabled={creating} key={w.ref} title={w.path!} onClick={() => { setCwd(w.path!); close(); }}>{w.title}</button>)}
            </Popover>}
          </dd>
        </dl>
        <details className="goal-confirm-advanced" data-goal-confirm-advanced="true" open={advancedOpen} onToggle={e => setAdvancedOpen(e.currentTarget.open)}>
          <summary>{t('loopx.goal.moreOptions')}</summary>
          <div className="goal-confirm-advanced-body">
            <label className="goal-confirm-field"><span>{t('loopx.goal.initialTitle')}</span><input value={title} onChange={e => setTitle(e.target.value)} /></label>
            <label className="goal-confirm-field"><span>{t('loopx.goal.completion')}</span><textarea rows={2} value={completion} onChange={e => setCompletion(e.target.value)} placeholder={t('loopx.goal.completionHint')} /></label>
            <label className="goal-confirm-field"><span>{t('loopx.goal.boundary')}</span><textarea rows={2} value={boundary} onChange={e => setBoundary(e.target.value)} placeholder={t('loopx.goal.boundaryHint')} /></label>
            <label className="dialog-option"><input type="checkbox" checked={scheduled} onChange={e => setScheduled(e.target.checked)} /><span>{t('loopx.goal.scheduleEnable')}</span></label>
            {scheduled && <div className="goal-confirm-schedule">
              {prefill?.suggestedSchedule && scheduleValid && <p className="goal-confirm-note">{cadenceLabel(scheduleNow())}</p>}
              <label className="goal-confirm-field"><span>{t('loopx.goal.scheduleCron')}</span><input value={cron} onChange={e => setCron(e.target.value)} /></label>
              <label className="goal-confirm-field"><span>{t('loopx.goal.scheduleMaxRuns')}</span><input inputMode="numeric" value={maxRuns} onChange={e => setMaxRuns(e.target.value)} placeholder={t('loopx.goal.scheduleUnlimited')} /></label>
              <label className="goal-confirm-field"><span>{t('loopx.goal.scheduleEndAt')}</span><input value={endAt} onChange={e => setEndAt(e.target.value)} placeholder={t('loopx.goal.scheduleEndHint')} /></label>
              <p className="goal-confirm-note">{t('loopx.goal.scheduleHint')}</p>
              {!scheduleValid && <p className="goal-confirm-error" role="alert">{t('loopx.goal.scheduleInvalid')}</p>}
            </div>}
          </div>
        </details>
        {blocked && <p className="goal-confirm-error" role="alert">{t('loopx.goal.noManagedLaunch')}</p>}
        {!blocked && !currentReview && <p className="goal-confirm-note" role="status">{t('loopx.goal.reviewing')}</p>}
        {currentReview?.preview && <p className="goal-confirm-note ok" role="status">{t('loopx.goal.reviewed')}{currentReview.preview.title}
          {currentReview.preview.managedAgentId && <> · {currentReview.preview.managedAgentId}</>}</p>}
        {error && <div className="goal-confirm-error" role="alert"><p>{error.message}</p>
          {error instanceof LoopxError && error.code === 'workspace_not_granted' && error.candidates?.length ? <><p>{t('loopx.goal.notGranted')}</p><ul>{error.candidates.map(c => <li key={c.title}>{c.title}</li>)}</ul></> : null}
          {error instanceof LoopxError && error.code === 'loopx_core_unavailable' && <p>{t('loopx.goal.coreDown')}</p>}
        </div>}
        {failure && <div className="goal-confirm-error" role="alert">{failure}</div>}
      </div>
    </fieldset>
  </Dialog>;
}
