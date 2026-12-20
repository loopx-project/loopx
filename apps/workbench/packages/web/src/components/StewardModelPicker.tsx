import { useCallback, useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import {
  bridgeExecutorOptions,
  bridgeModels,
  readStewardExecutorCatalog,
  readStewardModel,
  saveStewardModel,
  stewardPolicyEditable,
  type ExecutorOption,
} from '../loopx/executor-model';
import { callBridge, LarkBridgeError } from '../loopx/lark-bridge';
import { getLoopxHostId } from '../loopx/host-url';
import { useIsNarrow } from '../hooks';
import { EFFORT_LABELS } from '../permissions';
import { IconCheck, IconChevron, IconChevronRight, IconEffortGauge, IconRefresh } from './icons';
import { EffortSlider } from './EffortSlider';
import { Popover } from './Popover';

const V0_SCHEMA = 'steward_executor_machine_defaults_v0';
const V1_SCHEMA = 'steward_executor_machine_defaults_v1';

export interface StewardModelChoice {
  endpoint: string;
  model: string;
  effort: string;
}

export interface StewardModelChange extends StewardModelChoice {
  previous: StewardModelChoice;
  executorChanged: boolean;
  sessionApplied: boolean;
  /** Non-fatal read-back warning (e.g. the target session kept a different model). */
  notice?: string;
}

type Settings = Awaited<ReturnType<typeof readStewardModel>>;
type ModelRow = Awaited<ReturnType<typeof bridgeModels>>[number];

interface Props {
  token: string | undefined;
  hostId?: string | null;
  sessionId?: string | null;
  /** Core advertises this on the public session; manager/host-owned sessions generally do not. */
  modelSettingsSupported?: boolean;
  busy?: boolean;
  /** Explicitly read-only surfaces can still show the verified machine selection. */
  editable?: boolean;
  projectRef?: string;
  /** Parent reopens a changed executor only after the machine-default write is verified. */
  onModelChanged?: (change: StewardModelChange) => void;
  /** Observed/requested session values take precedence over the machine defaults for the label. */
  sessionSelection?: Partial<StewardModelChoice> | null;
}

function text(value: unknown): string {
  return typeof value === 'string' ? value.trim() : '';
}

function errorText(error: unknown): string {
  return error instanceof Error && error.message ? error.message : String(error);
}

function unsupportedSessionRoute(error: unknown): boolean {
  if (error instanceof LarkBridgeError) {
    return error.status === 404 || error.status === 405
      || (error.status === 424 && error.code === 'unsupported_configuration');
  }
  const row = error as { status?: unknown; code?: unknown; error_code?: unknown } | null;
  return Boolean(row && (row.status === 404 || row.status === 405
    || (row.status === 424 && (row.code === 'unsupported_configuration'
      || row.error_code === 'unsupported_configuration'))));
}

function summary(choice: StewardModelChoice | null): string {
  if (!choice) return '';
  return [choice.endpoint, choice.model, choice.effort].filter(Boolean).join(' · ');
}

/** Read the session's confirmed model id after a failed hot-apply, for an honest error. */
async function readSessionModelReadback(token: string | undefined, hostId: string | null, sessionId: string): Promise<string> {
  const snapshot = await callBridge<{ session?: Record<string, unknown> }>(
    token,
    `/api/chat/sessions/${encodeURIComponent(sessionId)}`,
    { method: 'GET' },
    hostId,
  );
  const session = snapshot.session ?? {};
  return text(session.agent_model_id) || text(session.requested_agent_model_id);
}

/** Preserve a supported current level; otherwise take the first explicit level, never undefined. */
export function nextModelEffort(levels: readonly string[], current: string): string {
  return levels.includes(current) ? current : levels[0] ?? '';
}

/** Collapse legacy Antigravity LS when agy-cli is ready, unless the user explicitly selected it. */
export function visibleStewardExecutors<T extends Pick<ExecutorOption, 'value' | 'available'>>(
  rows: readonly T[],
  activeEndpoint: string,
): T[] {
  const ready = rows.filter(row => row.available || row.value === activeEndpoint);
  const hasAgyCli = ready.some(row => row.value === 'agy-cli' && (row.available || row.value === activeEndpoint));
  if (hasAgyCli && activeEndpoint !== 'antigravity') {
    return ready.filter(row => row.value !== 'antigravity');
  }
  return ready;
}

/**
 * Compact Steward composer control. Machine defaults remain the source of truth for future
 * turns; Codex managed sessions can additionally apply model/effort to the current session.
 */
export function StewardModelPicker({
  token,
  hostId = getLoopxHostId(),
  sessionId,
  modelSettingsSupported = false,
  busy = false,
  editable = true,
  projectRef,
  onModelChanged,
  sessionSelection,
}: Props) {
  const [loadState, setLoadState] = useState<'loading' | 'ready' | 'unavailable'>('loading');
  const [source, setSource] = useState<Settings | null>(null);
  const [executors, setExecutors] = useState<ExecutorOption[]>([]);
  const [catalogEndpoints, setCatalogEndpoints] = useState<string[]>([]);
  const [choice, setChoice] = useState<StewardModelChoice | null>(null);
  const [modelsByEndpoint, setModelsByEndpoint] = useState<Record<string, ModelRow[]>>({});
  const [loadingEndpoint, setLoadingEndpoint] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [revisionRefreshing, setRevisionRefreshing] = useState(false);
  const [error, setError] = useState('');
  const [modelsError, setModelsError] = useState('');
  const [status, setStatus] = useState('');
  const [showModels, setShowModels] = useState(false);
  const [preview, setPreview] = useState<string | null | undefined>(undefined);
  const narrow = useIsNarrow();
  const sourceRef = useRef<Settings | null>(null);
  const choiceRef = useRef<StewardModelChoice | null>(null);
  const modelsRef = useRef<Record<string, ModelRow[]>>({});
  const sessionSelectionRef = useRef(sessionSelection);
  sessionSelectionRef.current = sessionSelection;
  const actionRef = useRef<boolean | null>(false);
  const modelRequestRef = useRef(0);
  const mountedRef = useRef(true);
  // Bumped whenever the token/host context changes (or the picker unmounts). A save
  // started against host A must stop after its first await once the context moves to
  // host B, so a late host-A resolution can never overwrite host-B state or emit a
  // host-B onModelChanged.
  const contextSeqRef = useRef(0);
  // Monotonic revision-refresh sequence + its abort controller. A stale open refresh
  // (re-opened, or token/host changed) must never write the source revision or clear the
  // shared refreshing lock out from under the newest request.
  const revisionSeqRef = useRef(0);
  const revisionAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  // Invalidate and abort any in-flight onOpen revision refresh when token/host changes
  // or the picker unmounts. Also invalidate in-flight persists and release their lock
  // synchronously so the new context can start its own save.
  useEffect(() => {
    return () => {
      contextSeqRef.current += 1;
      actionRef.current = null;
      setSaving(false);
      revisionSeqRef.current += 1;
      revisionAbortRef.current?.abort();
      revisionAbortRef.current = null;
    };
  }, [token, hostId]);

  useEffect(() => {
    const controller = new AbortController();
    let alive = true;
    setLoadState('loading');
    setSource(null);
    sourceRef.current = null;
    setChoice(null);
    choiceRef.current = null;
    setExecutors([]);
    setCatalogEndpoints([]);
    setModelsByEndpoint({});
    modelsRef.current = {};
    setError('');
    setModelsError('');
    setStatus('');
    setShowModels(false);
    setPreview(undefined);
    void Promise.allSettled([
      readStewardModel(token, hostId, controller.signal),
      readStewardExecutorCatalog(token, hostId, controller.signal),
      bridgeExecutorOptions(token, hostId, controller.signal),
    ]).then(([settingsResult, catalogResult, executorsResult]) => {
      if (!alive || controller.signal.aborted) return;
      if (settingsResult.status === 'rejected') {
        setLoadState('unavailable');
        return;
      }
      const settings = settingsResult.value;
      const schema = settings.config.schema_version;
      if (schema !== V0_SCHEMA && schema !== V1_SCHEMA) {
        setLoadState('unavailable');
        return;
      }
      const observed = sessionSelectionRef.current;
      const next: StewardModelChoice = {
        endpoint: text(observed?.endpoint) || settings.config.executor_endpoint,
        model: text(observed?.model) || settings.config.executor_model || '',
        effort: text(observed?.effort) || settings.config.executor_reasoning_effort || '',
      };
      sourceRef.current = settings;
      choiceRef.current = next;
      setSource(settings);
      setChoice(next);
      const catalog = catalogResult.status === 'fulfilled' ? catalogResult.value : null;
      setCatalogEndpoints(catalog?.endpointOptions.length
        ? catalog.endpointOptions : settings.catalog.endpointOptions);
      if (executorsResult.status === 'fulfilled') setExecutors(executorsResult.value);
      setLoadState('ready');
    });
    return () => {
      alive = false;
      controller.abort();
      modelRequestRef.current++;
    };
  }, [token, hostId]);

  const fetchModels = useCallback(async (endpoint: string, force = false): Promise<ModelRow[] | null> => {
    if (!endpoint) return [];
    if (!force && modelsRef.current[endpoint]) return modelsRef.current[endpoint]!;
    const request = ++modelRequestRef.current;
    setLoadingEndpoint(endpoint);
    setModelsError('');
    try {
      const rows = await bridgeModels(token, hostId, endpoint, projectRef, AbortSignal.timeout(20_000));
      if (request !== modelRequestRef.current || !mountedRef.current) return null;
      modelsRef.current = { ...modelsRef.current, [endpoint]: rows };
      setModelsByEndpoint(modelsRef.current);
      setLoadingEndpoint(null);
      return rows;
    } catch (cause) {
      if (request === modelRequestRef.current && mountedRef.current) {
        setModelsError(errorText(cause));
        setLoadingEndpoint(null);
      }
      return null;
    }
  }, [token, hostId, projectRef]);

  // The trigger's phone-only dial needs the selected model's levels before the popover opens.
  // Subsequent endpoint changes reuse the same cache and do not rediscover on every render.
  useEffect(() => {
    if (loadState === 'ready' && choice?.endpoint) void fetchModels(choice.endpoint);
  }, [loadState, choice?.endpoint, fetchModels]);

  const runAction = async (action: () => Promise<void>) => {
    if (actionRef.current) return;
    const seq = contextSeqRef.current;
    actionRef.current = true;
    setSaving(true);
    setError('');
    setStatus('');
    try {
      await action();
    } catch (cause) {
      if (mountedRef.current && seq === contextSeqRef.current) setError(errorText(cause));
    } finally {
      // A context switch already released the lock for the new context; never let this
      // stale invocation clear a newer action's lock.
      if (seq === contextSeqRef.current) {
        actionRef.current = false;
        if (mountedRef.current) setSaving(false);
      }
    }
  };

  const persist = async (next: StewardModelChoice, executorChanged: boolean, close?: () => void) => {
    const previous = choiceRef.current;
    const currentSource = sourceRef.current;
    if (!previous || !currentSource || !next.model) return;
    // Pin the context before the first await: every continuation bails once token/host
    // changes or the picker unmounts, so a late host-A write cannot touch host-B state.
    const seq = contextSeqRef.current;
    const stillLive = () => mountedRef.current && seq === contextSeqRef.current;
    // STEP 1 — CAS-checked machine defaults write first. saveStewardModel previews/applies
    // against the pinned revision and verifies the persisted config read-back; a stale
    // revision throws before any session mutation.
    const after = await saveStewardModel(token, currentSource, next,
      stewardPolicyEditable(currentSource.config) ? {
        selection_policy: currentSource.config.selection_policy ?? 'preferred',
        // Match the settings editor: a flexible primary must also belong to its pool.
        eligible_endpoints: currentSource.config.selection_policy === 'flexible'
          ? [...new Set([...(currentSource.config.eligible_endpoints ?? []), ...(executorChanged ? [next.endpoint] : [])])]
          : [],
      } : undefined);
    if (!stillLive()) return;
    sourceRef.current = after;
    setSource(after);
    choiceRef.current = next;
    setChoice(next);

    // STEP 2 — only after the machine default is durable, hot-apply the current session
    // for a same-executor change on a route that supports it.
    let sessionApplied = false;
    let sessionNote = '';
    let notice: string | undefined;
    if (!executorChanged && sessionId && modelSettingsSupported) {
      try {
        const response = await callBridge<{ ok?: boolean; session?: Record<string, unknown> }>(token,
          `/api/chat/sessions/${encodeURIComponent(sessionId)}/model-settings`, {
            method: 'POST',
            body: JSON.stringify({
              agent_model_id: next.model,
              agent_reasoning_effort: next.effort || null,
            }),
          }, hostId);
        if (!stillLive()) return;
        sessionApplied = true;
        // Verify the confirmed model in the response; never claim the switch took effect
        // when Core kept a different model.
        const confirmedModel = text(response.session?.agent_model_id);
        if (confirmedModel && confirmedModel !== next.model) {
          notice = t('loopx.stewardModel.readbackMismatch', next.model, confirmedModel);
        }
      } catch (cause) {
        if (!stillLive()) return;
        // Older Cores lack the route, and manager/host-owned sessions reject it with 424.
        // The machine default still gives future turns an explicit, verified choice.
        if (unsupportedSessionRoute(cause)) {
          sessionNote = t('loopx.stewardModel.sessionUnsupported');
        } else {
          // The machine write landed but the session apply failed: read the actual session
          // state and surface exactly what was saved vs what failed.
          const actual = await readSessionModelReadback(token, hostId, sessionId).catch(() => '');
          if (!stillLive()) return;
          throw new Error(t('loopx.stewardModel.sessionApplyFailed', actual));
        }
      }
    }
    if (!stillLive()) return;
    setStatus(executorChanged ? t('loopx.stewardModel.executorSaved')
      : notice ? notice
        : sessionApplied ? t('loopx.stewardModel.applied')
          : sessionNote || t('loopx.stewardModel.saved'));
    onModelChanged?.({ ...next, previous, executorChanged, sessionApplied, notice });
    if (executorChanged) close?.();
  };

  const changeModel = (row: ModelRow) => {
    const current = choiceRef.current;
    if (!current || revisionRefreshing) return;
    const effort = nextModelEffort(row.efforts, current.effort);
    if (current.model === row.value && current.effort === effort) return;
    void runAction(() => persist({ ...current, model: row.value, effort }, false));
  };

  const changeEffort = (effort: string | null) => {
    const current = choiceRef.current;
    if (!current || !effort || current.effort === effort || revisionRefreshing) return;
    setPreview(undefined);
    void runAction(() => persist({ ...current, effort }, false));
  };

  const changeExecutor = (endpoint: string, close: () => void) => {
    const current = choiceRef.current;
    if (!current || endpoint === current.endpoint || busy || revisionRefreshing) return;
    void runAction(async () => {
      const rows = await fetchModels(endpoint);
      if (!rows) return;
      if (!rows.length) {
        setModelsError(t('pickers.noModels'));
        return;
      }
      const remembered = sourceRef.current?.config.endpoint_models?.[endpoint];
      const selected = rows.find(row => row.value === remembered?.model) ?? rows[0]!;
      const preferredEffort = remembered?.reasoning_effort || current.effort;
      const effort = nextModelEffort(selected.efforts, preferredEffort);
      await persist({ endpoint, model: selected.value, effort }, true, close);
    });
  };

  if (loadState === 'unavailable') return null;
  const fullLabel = summary(choice);
  if (loadState === 'loading' || !choice || !source || !fullLabel) return null;

  const optionById = new Map(executors.map(row => [row.value, row]));
  const ids = catalogEndpoints.length ? catalogEndpoints : executors.filter(row => row.available).map(row => row.value);
  if (!ids.includes(choice.endpoint)) ids.unshift(choice.endpoint);
  const availableExecutors = visibleStewardExecutors(ids.map(id => optionById.get(id) ?? {
    value: id,
    label: id,
    available: false,
    managedGoalOnly: false,
  } as ExecutorOption), choice.endpoint);
  const models = modelsByEndpoint[choice.endpoint] ?? [];
  const selectedModel = models.find(row => row.value === choice.model);
  const levels = selectedModel?.efforts ?? [];
  const modelName = selectedModel?.label || choice.model;
  const effectiveEffort = levels.includes(choice.effort) ? choice.effort : null;
  const shownEffort = preview === undefined ? effectiveEffort : preview;
  const effortLevel = shownEffort && levels.includes(shownEffort) ? (levels.indexOf(shownEffort) + 1) / levels.length : null;
  const dialOnly = narrow && levels.length > 0;
  const title = fullLabel;

  if (!editable) {
    return <span className={`tool-btn model-control-trigger steward-model-trigger steward-model-readonly picker-btn${dialOnly ? ' dial-only' : ''}`}
      data-testid="steward-model-readonly" title={title} aria-label={title}>
      {!dialOnly && <span className="model-trigger-name">{modelName}</span>}
      {levels.length > 0 && <span className="model-trigger-gauge"><IconEffortGauge size={narrow ? 20 : 17} level={effortLevel} /></span>}
    </span>;
  }

  return <Popover
    label={t('pickers.modelAndEffort')}
    placement="above"
    align="end"
    triggerClassName={`tool-btn model-control-trigger steward-model-trigger picker-btn${dialOnly ? ' dial-only' : ''}`}
    panelClassName="model-control-panel steward-model-panel"
    triggerTestId="steward-model-trigger"
    triggerTitle={title}
    triggerLabel={`${t('pickers.modelAndEffort')}: ${title}`}
    triggerBusy={saving}
    disabled={saving}
    onOpen={() => {
      setError('');
      setStatus('');
      setModelsError('');
      setPreview(undefined);
      // Refresh the pinned CAS revision before any submit; lock the controls while in flight
      // so a save cannot race the revision refresh and fail with modelStale. Sequence +
      // abort guards ensure a superseded refresh never writes or unlocks for the newest one.
      const seq = ++revisionSeqRef.current;
      revisionAbortRef.current?.abort();
      const controller = new AbortController();
      revisionAbortRef.current = controller;
      const stillLatest = () => mountedRef.current && seq === revisionSeqRef.current;
      setRevisionRefreshing(true);
      void readStewardModel(token, hostId, controller.signal).then(latest => {
        if (!stillLatest()) return;
        const schema = latest.config.schema_version;
        if (schema !== V0_SCHEMA && schema !== V1_SCHEMA) {
          setRevisionRefreshing(false);
          return;
        }
        sourceRef.current = latest;
        setSource(latest);
        setRevisionRefreshing(false);
      }).catch(() => {
        if (!stillLatest()) return;
        setError(t('loopx.stewardModel.revisionRefreshFailed'));
        setRevisionRefreshing(false);
      });
      void fetchModels(choice.endpoint);
    }}
    trigger={<>
      {!dialOnly && <span className="model-trigger-name">{modelName}</span>}
      {levels.length > 0 && <span className="model-trigger-gauge"><IconEffortGauge size={narrow ? 20 : 17} level={effortLevel} /></span>}
      {!narrow && <IconChevron size={13} open />}
    </>}
  >
    {close => showModels ? <>
      <div className="model-list-head">
        <button type="button" className="icon-btn model-back" data-testid="steward-model-back"
          aria-label={t('pickers.backToEffort')} onClick={() => setShowModels(false)}>
          <IconChevron size={16} />
        </button>
        <span>{t('pickers.chooseModel')}</span>
        <button type="button" className="icon-btn model-refresh" aria-label={t('pickers.refreshModels')}
          title={t('pickers.refreshModels')} disabled={saving || revisionRefreshing}
          onClick={() => void fetchModels(choice.endpoint, true)}><IconRefresh size={15} /></button>
      </div>
      {modelsError && <p className="steward-model-error" role="alert">{modelsError}</p>}
      {loadingEndpoint === choice.endpoint && <p className="steward-model-hint">{t('common.loading')}</p>}
      <div className="pop-scroll steward-model-list" aria-busy={loadingEndpoint === choice.endpoint}>
        {models.map(row => {
          const active = row.value === choice.model;
          return <button key={row.value} type="button" role="menuitemradio"
            className={`pop-item compact steward-model-row${active ? ' active' : ''}`}
            data-testid={`steward-model-option-${row.value}`}
            aria-checked={active} disabled={saving || revisionRefreshing}
            onClick={() => { changeModel(row); setPreview(undefined); setShowModels(false); }}>
            <span className="pop-item-text">
              <span className="pop-item-label">{row.label}</span>
              {row.label !== row.value && <span className="pop-item-hint">{row.value}</span>}
            </span>
            {active && <span className="pop-item-check"><IconCheck size={16} /></span>}
          </button>;
        })}
        {!modelsError && loadingEndpoint !== choice.endpoint && !models.length &&
          <p className="steward-model-hint">{t('pickers.noModels')}</p>}
      </div>
      {error && <p className="steward-model-error" role="alert">{error}</p>}
    </> : <div className="effort-card steward-effort-card">
      <div className="effort-card-head">
        <span aria-hidden="true" />
        <div className="effort-card-heading">
          <div className="effort-value" aria-live="polite">
            {levels.length
              ? (shownEffort ? (EFFORT_LABELS[shownEffort] ?? shownEffort) : t('pickers.default'))
              : t('pickers.noEffort')}
          </div>
          <button type="button" className="effort-model" data-testid="steward-model-choose"
            disabled={!models.length} onClick={() => setShowModels(true)}
            aria-label={t('pickers.switchModel', modelName)}>
            <span className="effort-model-name">{modelName || t('statusPanel.model')}</span>
            <IconChevronRight size={13} />
          </button>
        </div>
        <button type="button" className="icon-btn effort-reset" aria-label={t('pickers.refreshModels')}
          title={t('pickers.refreshModels')} disabled={saving || revisionRefreshing || loadingEndpoint === choice.endpoint}
          onClick={() => void fetchModels(choice.endpoint, true)}><IconRefresh size={17} /></button>
      </div>

      {availableExecutors.length > 1 && <div className="steward-executor-block">
        <div className="steward-executor-options" role="group" aria-label={t('loopx.bridge.executor')}>
          {availableExecutors.map(row => {
            const active = row.value === choice.endpoint;
            return <button key={row.value} type="button" role="menuitemradio"
              data-testid={`steward-model-executor-${row.value}`}
              aria-checked={active} aria-disabled={(!row.available && !active) || undefined}
              className={`steward-executor-chip${active ? ' active' : ''}`}
              disabled={saving || revisionRefreshing || active || (busy && !active) || (!row.available && !active)}
              onClick={() => changeExecutor(row.value, close)}>
              <span>{row.value}</span>
              {active && <IconCheck size={12} />}
            </button>;
          })}
        </div>
        {busy && <p className="steward-model-hint" role="status">{t('loopx.stewardModel.executorBusy')}</p>}
      </div>}

      <div className="steward-effort-control" data-testid="steward-effort-control">
        {levels.length > 0
          ? <EffortSlider key={`${choice.model}:${levels.join(',')}`} levels={levels}
              value={effectiveEffort} includeDefault={false} onPreview={setPreview} onChange={changeEffort} />
          : <div className="pop-note">{t('pickers.modelNoEffort')}</div>}
      </div>
      {revisionRefreshing && !saving ? <p className="steward-model-saving" role="status">{t('loopx.stewardModel.revisionRefreshing')}</p> : null}
      {saving && <p className="steward-model-saving" role="status">{t('general.saving')}</p>}
      {status && !error && <p className="steward-model-status" role="status">{status}</p>}
      {error && <p className="steward-model-error" role="alert">{error}</p>}
      {modelsError && <p className="steward-model-error" role="alert">{modelsError}</p>}
    </div>}
  </Popover>;
}
