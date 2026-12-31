import { requestManagerModel, requireLocalSteward, type ManagerAdapter } from '../loopx/manager';
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import {
  bridgeExecutorOptions,
  bridgeModels,
  invalidateStewardModelCache,
  parseStewardDefaultsChangedDetail,
  parseStewardDefaultsChangedStorage,
  peekBridgeModels,
  peekStewardModel,
  STEWARD_EXECUTOR_SCHEMA_V1,
  stewardDefaultsChanged,
  type ModelChoice as StewardModelChoice,
  readStewardModel,
  saveStewardModel,
  stewardPolicyEditable,
  type ExecutorOption,
} from '../loopx/executor-model';
import { getLoopxHostId } from '../loopx/host-url';
import { useIsNarrow } from '../hooks';
import { EFFORT_LABELS } from '../permissions';
import { IconCheck, IconChevron, IconChevronRight, IconEffortGauge, IconRefresh, IconSearch } from './icons';
import { EffortSlider } from './EffortSlider';
import { Popover } from './Popover';

const V0_SCHEMA = 'steward_executor_machine_defaults_v0';
export type { StewardModelChoice };

export interface StewardModelChange extends StewardModelChoice {
  previous: StewardModelChoice;
  executorChanged: boolean;
  sessionApplied: boolean;
  notice?: string;
}

type Settings = Awaited<ReturnType<typeof readStewardModel>>;
type ModelRow = Awaited<ReturnType<typeof bridgeModels>>[number];

interface Props {
  token: string | undefined;
  hostId?: string | null;
  sessionId?: string | null;
  adapters?: readonly Pick<ManagerAdapter, 'agentId' | 'available'>[];
  /** Core advertises this on the public session; manager/host-owned sessions generally do not. */
  modelSettingsSupported?: boolean;
  busy?: boolean;
  onSavingChange?: (saving: boolean) => void;
  /** Explicitly read-only surfaces can still show the verified machine selection. */
  editable?: boolean;
  localManager?: boolean;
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

function sessionChoice(config: Settings['config'], observed: Props['sessionSelection']): StewardModelChoice {
  const endpoint = text(observed?.endpoint) || config.executor_endpoint;
  const defaults = endpoint === config.executor_endpoint
    ? { model: config.executor_model, reasoning_effort: config.executor_reasoning_effort }
    : config.endpoint_models?.[endpoint];
  const model = text(observed?.model) || text(defaults?.model);
  const effort = text(observed?.effort) || (model && model === defaults?.model ? text(defaults.reasoning_effort) : '');
  return { endpoint, model, effort };
}

function knownSchema({ config }: Settings) {
  return config.schema_version === V0_SCHEMA || config.schema_version === STEWARD_EXECUTOR_SCHEMA_V1;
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
  const hasAgyCli = ready.some(row => row.value === 'agy-cli');
  if (hasAgyCli && activeEndpoint !== 'antigravity') {
    return ready.filter(row => row.value !== 'antigravity');
  }
  return ready;
}

/**
 * Compact Steward composer control. Machine defaults remain the source of truth for future
 * turns; Codex managed sessions can additionally apply model/effort to the current session.
 */
const RECENT_REVISION_MS = 10_000;

export function StewardModelPicker({
  token,
  hostId = getLoopxHostId(),
  sessionId,
  adapters,
  modelSettingsSupported = false,
  busy = false,
  editable = true,
  localManager,
  projectRef,
  onModelChanged,
  onSavingChange,
  sessionSelection,
}: Props) {
  const sessionSelectionRef = useRef(sessionSelection);
  sessionSelectionRef.current = sessionSelection;
  const [source, setSource] = useState<Settings | null>(() => {
    const cached = peekStewardModel(token, hostId);
    return cached && knownSchema(cached.snapshot) ? cached.snapshot : null;
  });
  const [executors, setExecutors] = useState<ExecutorOption[]>([]);
  const [catalogs, setCatalogs] = useState<Record<string, ModelRow[]>>(() => {
    const cachedSource = peekStewardModel(token, hostId);
    const validSource = cachedSource && knownSchema(cachedSource.snapshot) ? cachedSource.snapshot : null;
    const endpoint = text(sessionSelection?.endpoint) || validSource?.config.executor_endpoint || '';
    const cachedModels = endpoint ? peekBridgeModels(token, hostId, endpoint, projectRef) : null;
    return endpoint && cachedModels ? { [endpoint]: cachedModels } : {};
  });
  const [loadingEndpoint, setLoadingEndpoint] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [refresh, setRefresh] = useState<'pending' | 'failed' | null>(null);
  const [refreshQuiet, setRefreshQuiet] = useState(false);
  const [initialFailed, setInitialFailed] = useState(false);
  const [error, setError] = useState('');
  const [modelsError, setModelsError] = useState('');
  const [status, setStatus] = useState('');
  const [showModels, setShowModels] = useState(false);
  const [query, setQuery] = useState('');
  const [preview, setPreview] = useState<string | null>();
  const narrow = useIsNarrow();
  const discovery = useRef<AbortController>();
  const discoveryEndpoint = useRef<string | null>(null);
  const discoveryPromise = useRef<Promise<ModelRow[] | undefined> | null>(null);
  const revision = useRef<AbortController>();
  const revisionSeq = useRef(0);
  const revisionKind = useRef<'initial' | 'open' | 'event' | null>(null);
  const revisionPendingRef = useRef(false);
  const lastFetchedAtRef = useRef<number>(peekStewardModel(token, hostId)?.storedAt ?? 0);
  const action = useRef<AbortController>();
  const standalone = adapters === undefined;

  const refreshDefaults = useCallback((mode: 'initial' | 'open' | 'event') => {
    revision.current?.abort();
    const controller = revision.current = new AbortController();
    const seq = ++revisionSeq.current;
    revisionKind.current = mode;
    if (mode === 'event') invalidateStewardModelCache(hostId);
    if (mode === 'open') {
      revisionPendingRef.current = true;
      const recent = lastFetchedAtRef.current > 0 && (Date.now() - lastFetchedAtRef.current < RECENT_REVISION_MS);
      setRefreshQuiet(recent);
      setRefresh('pending');
    } else {
      setRefreshQuiet(false);
    }
    const forceRefresh = mode === 'open' || mode === 'event';
    void readStewardModel(token, hostId, controller.signal, forceRefresh ? { forceRefresh: true } : undefined).then(latest => {
      if (controller.signal.aborted || revisionSeq.current !== seq) return;
      if (!knownSchema(latest)) {
        if (mode === 'open') throw new Error('Unknown schema');
        if (revision.current === controller) { revision.current = undefined; revisionKind.current = null; }
        return;
      }
      if (revision.current === controller) { revision.current = undefined; revisionKind.current = null; }
      lastFetchedAtRef.current = Date.now();
      setInitialFailed(false);
      setSource(latest);
      if (mode === 'open' || mode === 'event' || revisionPendingRef.current) {
        revisionPendingRef.current = false;
        setRefreshQuiet(false);
        setRefresh(null);
        if (mode === 'event') {
          setError(prev => prev === t('loopx.stewardModel.revisionRefreshFailed') ? '' : prev);
        }
      }
    }).catch(() => {
      if (controller.signal.aborted || revisionSeq.current !== seq) return;
      if (revision.current === controller) { revision.current = undefined; revisionKind.current = null; }
      if (mode === 'initial') setInitialFailed(true);
      if (mode === 'open' || revisionPendingRef.current) {
        revisionPendingRef.current = false;
        setRefreshQuiet(false);
        setRefresh('failed');
        setError(t('loopx.stewardModel.revisionRefreshFailed'));
      }
    });
  }, [token, hostId]);

  useLayoutEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    const cached = peekStewardModel(token, hostId);
    const validSource = cached && knownSchema(cached.snapshot) ? cached.snapshot : null;
    lastFetchedAtRef.current = validSource ? cached!.storedAt : 0;
    setInitialFailed(false);
    setSource(validSource);
    setExecutors([]);
    const initialEndpoint = text(sessionSelectionRef.current?.endpoint) || validSource?.config.executor_endpoint || '';
    const cachedModels = initialEndpoint ? peekBridgeModels(token, hostId, initialEndpoint, projectRef) : null;
    setCatalogs(initialEndpoint && cachedModels ? { [initialEndpoint]: cachedModels } : {});
    setModelsError('');
    setLoadingEndpoint(null);
    discoveryEndpoint.current = null;
    discoveryPromise.current = null;
    refreshDefaults('initial'); // Older cores can still open and send without a picker.
    if (standalone && editable) void bridgeExecutorOptions(token, hostId, signal, localManager).then(rows => {
      if (!signal.aborted) setExecutors(rows);
    }).catch(() => {});
    return () => {
      controller.abort();
      revision.current?.abort();
      revision.current = undefined;
      revisionKind.current = null;
      revisionPendingRef.current = false;
      revisionSeq.current++;
      discovery.current?.abort();
      discovery.current = undefined;
      discoveryEndpoint.current = null;
      discoveryPromise.current = null;
    };
  }, [token, hostId, projectRef, standalone, editable, localManager, refreshDefaults]);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') return;
    const syncDefaults = (detail: ReturnType<typeof parseStewardDefaultsChangedDetail>) => {
      if (!detail || (detail.hostId ?? null) !== (hostId ?? null) || action.current) return;
      refreshDefaults('event');
    };
    const onChanged = (event: Event) => syncDefaults(parseStewardDefaultsChangedDetail((event as CustomEvent).detail));
    const onStorage = (event: StorageEvent) => {
      if (event.key === stewardDefaultsChanged) syncDefaults(parseStewardDefaultsChangedStorage(event.newValue));
    };
    window.addEventListener(stewardDefaultsChanged, onChanged);
    window.addEventListener('storage', onStorage);
    return () => {
      window.removeEventListener(stewardDefaultsChanged, onChanged);
      window.removeEventListener('storage', onStorage);
    };
  }, [hostId, refreshDefaults]);

  useLayoutEffect(() => {
    revisionPendingRef.current = false;
    setRefresh(null);
    setSaving(false);
    setError('');
    setStatus('');
    setPreview(undefined);
    setQuery('');
    setShowModels(false);
    return () => {
      if (revisionKind.current === 'open') {
        revision.current?.abort();
        revision.current = undefined;
        revisionKind.current = null;
        revisionPendingRef.current = false;
        revisionSeq.current++;
      }
      if (action.current) {
        action.current.abort();
        action.current = undefined;
        onSavingChange?.(false);
      }
    };
  }, [token, hostId, projectRef, sessionId, editable, standalone, onSavingChange]);

  const fetchModels = useCallback((endpoint: string, force = false): Promise<ModelRow[] | undefined> => {
    if (!force && catalogs[endpoint]) return Promise.resolve(catalogs[endpoint]);
    if (!force && discovery.current && discoveryEndpoint.current === endpoint && discoveryPromise.current) {
      return discoveryPromise.current;
    }
    discovery.current?.abort();
    const controller = discovery.current = new AbortController();
    discoveryEndpoint.current = endpoint;
    setLoadingEndpoint(endpoint);
    setModelsError('');
    const request = (async (): Promise<ModelRow[] | undefined> => {
      try {
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(20_000)]);
        const rows = await bridgeModels(
          token,
          hostId,
          endpoint,
          projectRef,
          signal,
          force ? { forceRefresh: true } : undefined,
        );
        if (controller.signal.aborted) return;
        setCatalogs(current => ({ ...current, [endpoint]: rows }));
        return rows;
      } catch (cause) {
        if (!controller.signal.aborted) setModelsError(errorText(cause));
        return undefined;
      } finally {
        if (discovery.current === controller) {
          discovery.current = undefined;
          discoveryEndpoint.current = null;
          discoveryPromise.current = null;
          setLoadingEndpoint(null);
        }
      }
    })();
    discoveryPromise.current = request;
    return request;
  }, [token, hostId, projectRef, catalogs]);

  // Derive on every render: deferred opens and tail refreshes can replace the session's
  // choice without changing host, token, or even the session id.
  const session = source && sessionChoice(source.config, sessionSelection);
  const defaultsOnly = sessionId && !modelSettingsSupported;
  const choice = defaultsOnly && source?.config.executor_model && session?.endpoint === source.config.executor_endpoint
    ? sessionChoice(source.config, null) : session;
  useEffect(() => {
    if (choice?.model && choice.endpoint) void fetchModels(choice.endpoint);
  }, [choice?.endpoint, choice?.model, fetchModels]);

  if (!source || !choice || !session) {
    const knownEndpoint = text(sessionSelection?.endpoint);
    const knownModel = text(sessionSelection?.model);
    if (initialFailed || (!knownEndpoint && !knownModel)) return null;
    const knownEffort = text(sessionSelection?.effort);
    const pendingModels = knownEndpoint ? (catalogs[knownEndpoint] ?? []) : [];
    const pendingModel = pendingModels.find(row => row.value === knownModel);
    const pendingGauge = pendingModel?.efforts ?? [];
    const pendingLevel = pendingGauge.includes(knownEffort)
      ? (pendingGauge.indexOf(knownEffort) + 1) / pendingGauge.length
      : null;
    const pendingDialOnly = narrow && pendingGauge.length > 0;
    const pendingTitle = [knownEndpoint, knownModel || t('pickers.defaultModel'), knownEffort].filter(Boolean).join(' · ');
    const pendingClass = `tool-btn model-control-trigger steward-model-trigger picker-btn steward-model-readonly${pendingDialOnly ? ' dial-only' : ''}`;
    return <span className={pendingClass} data-testid="steward-model-trigger-pending"
      aria-busy="true" title={pendingTitle} aria-label={pendingTitle}>
      {!pendingDialOnly && <span className="model-trigger-name">{pendingModel?.label || knownModel || knownEndpoint}</span>}
      {pendingGauge.length > 0 && <span className="model-trigger-gauge"><IconEffortGauge size={narrow ? 20 : 17} level={pendingLevel} /></span>}
      {editable && !narrow && <IconChevron size={13} open />}
    </span>;
  }
  const revisionRefreshing = refresh === 'pending' && !refreshQuiet;
  const locked = busy || saving || !!refresh;
  const runAction = async (write: (signal: AbortSignal) => Promise<void>) => {
    if (locked || action.current || !editable) return;
    const controller = action.current = new AbortController();
    setSaving(true);
    onSavingChange?.(true);
    setError('');
    setStatus('');
    try {
      await write(controller.signal);
    } catch (cause) {
      if (!controller.signal.aborted) setError(errorText(cause));
    } finally {
      if (action.current === controller) {
        action.current = undefined;
        setSaving(false);
        onSavingChange?.(false);
      }
    }
  };

  const persist = async (next: StewardModelChoice, signal: AbortSignal, close?: () => void) => {
    signal.throwIfAborted();
    if (!next.model) return;
    const executorChanged = choice.endpoint !== next.endpoint;
    if (localManager) {
      try { await requireLocalSteward(token, signal, hostId); }
      catch { throw new Error(t('loopx.stewardSessionUnavailable')); }
      signal.throwIfAborted();
    }
    const { config } = source;
    const after = await saveStewardModel(token, source, next,
      stewardPolicyEditable(config) && config.selection_policy === 'flexible'
        ? { selection_policy: 'flexible', eligible_endpoints: [...new Set([...(config.eligible_endpoints ?? []), next.endpoint])] }
        : undefined, signal);
    signal.throwIfAborted();
    revision.current?.abort();
    revision.current = undefined;
    revisionKind.current = null;
    revisionPendingRef.current = false;
    revisionSeq.current++;
    lastFetchedAtRef.current = Date.now();
    setSource(after);

    const sameSession = sessionId && !executorChanged;
    const result = sameSession && modelSettingsSupported
      ? await requestManagerModel(token, hostId, sessionId, next, signal) : { applied: false };
    if (result.observedOnFailure !== undefined) {
      throw new Error(t('loopx.stewardModel.sessionApplyFailed', result.observedOnFailure));
    }
    const sessionApplied = result.applied;
    const notice = sameSession && !sessionApplied ? t('loopx.stewardModel.sessionUnsupported') : undefined;
    signal.throwIfAborted();
    setStatus(notice ?? (executorChanged ? t('loopx.stewardModel.executorSaved')
      : sessionApplied ? t('loopx.stewardModel.applied') : t('loopx.stewardModel.saved')));
    onModelChanged?.({ ...next, previous: session, executorChanged, sessionApplied, notice });
    close?.();
  };

  const changeModel = (row: ModelRow) => {
    const effort = nextModelEffort(row.efforts, choice.effort);
    if (choice.model !== row.value || choice.effort !== effort) {
      void runAction(signal => persist({ ...choice, model: row.value, effort }, signal));
    }
  };
  const changeEffort = (effort: string | null) => {
    setPreview(undefined);
    if (effort && effort !== choice.effort) void runAction(signal => persist({ ...choice, effort }, signal));
  };
  const changeExecutor = (endpoint: string, close: () => void) => {
    if (endpoint === choice.endpoint || busy) return;
    void runAction(async signal => {
      const rows = await fetchModels(endpoint);
      if (!rows || signal.aborted) return;
      if (!rows.length) { setModelsError(t('pickers.noModels')); return; }
      const remembered = source.config.endpoint_models?.[endpoint];
      const selected = rows.find(row => row.value === remembered?.model) ?? rows[0]!;
      const effort = nextModelEffort(selected.efforts, remembered?.reasoning_effort || choice.effort);
      await persist({ endpoint, model: selected.value, effort }, signal, close);
    });
  };

  const options = adapters?.map(({ agentId, available }) => ({ value: agentId, available })) ?? executors;
  const catalog = source.catalog.endpointOptions;
  const ids = catalog.length ? catalog : options.map(row => row.value);
  const ready = new Set(options.filter(row => row.available).map(row => row.value));
  const availableExecutors = visibleStewardExecutors(
    [...new Set([...ids, choice.endpoint])].map(value => ({ value, available: ready.has(value) })), choice.endpoint);
  const models = catalogs[choice.endpoint] ?? [];
  const normalizedQuery = models.length > 10 ? query.trim().toLowerCase() : '';
  const filteredModels = normalizedQuery
    ? models.filter(row => `${row.label} ${row.value}`.toLowerCase().includes(normalizedQuery))
    : models;
  const selectedModel = models.find(row => row.value === choice.model);
  const levels = selectedModel?.efforts ?? [];
  const modelName = selectedModel?.label || choice.model || t('pickers.defaultModel');
  const effectiveEffort = levels.includes(choice.effort) ? choice.effort : null;
  const shownEffort = preview === undefined ? effectiveEffort : preview;
  const displayed = models.find(row => row.value === session.model);
  const gauge = displayed?.efforts ?? [];
  const effortLevel = gauge.includes(session.effort) ? (gauge.indexOf(session.effort) + 1) / gauge.length : null;
  const dialOnly = narrow && gauge.length > 0;
  const title = [session.endpoint, session.model || t('pickers.defaultModel'), session.effort].filter(Boolean).join(' · ');
  const triggerClass = `tool-btn model-control-trigger steward-model-trigger picker-btn${dialOnly ? ' dial-only' : ''}`;
  const trigger = <>
    {!dialOnly && <span className="model-trigger-name">{displayed?.label || session.model || session.endpoint}</span>}
    {gauge.length > 0 && <span className="model-trigger-gauge"><IconEffortGauge size={narrow ? 20 : 17} level={effortLevel} /></span>}
    {editable && !narrow && <IconChevron size={13} open />}
  </>;

  if (!editable) {
    return <span className={`${triggerClass} steward-model-readonly`}
      data-testid="steward-model-readonly" title={title} aria-label={title}>{trigger}</span>;
  }

  return <Popover
    label={t('pickers.modelAndEffort')}
    placement="above"
    align="end"
    triggerClassName={triggerClass}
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
      setQuery('');
      refreshDefaults('open');
      void fetchModels(choice.endpoint);
    }}
    trigger={trigger}
  >
    {close => showModels ? <>
      <div className="model-list-head">
        <button type="button" className="icon-btn model-back" data-testid="steward-model-back"
          aria-label={t('pickers.backToEffort')} onClick={() => { setQuery(''); setShowModels(false); }}>
          <IconChevron size={16} />
        </button>
        <span className="model-list-title">{t('pickers.chooseModel')}</span>
        {choice.endpoint && (
          <span className="steward-model-list-executor" data-testid="steward-model-list-executor"
            title={choice.endpoint}>{choice.endpoint}</span>
        )}
        <button type="button" className="icon-btn model-refresh" aria-label={t('pickers.refreshModels')}
          title={t('pickers.refreshModels')} disabled={locked}
          onClick={() => void fetchModels(choice.endpoint, true)}><IconRefresh size={15} /></button>
      </div>
      {modelsError && <p className="steward-model-error" role="alert">{modelsError}</p>}
      {loadingEndpoint === choice.endpoint && <p className="steward-model-hint">{t('common.loading')}</p>}
      {models.length > 10 && (
        <label className="pop-search">
          <IconSearch size={15} />
          <input data-testid="steward-model-search" aria-label={t('personal.searchModels')}
            placeholder={t('personal.searchModels')} value={query} onChange={e => setQuery(e.target.value)} />
        </label>
      )}
      <div className="pop-scroll steward-model-list" aria-busy={loadingEndpoint === choice.endpoint}>
        {filteredModels.map(row => {
          const active = row.value === choice.model;
          return <button key={row.value} type="button" role="menuitemradio"
            className={`pop-item compact steward-model-row${active ? ' active' : ''}`}
            data-testid={`steward-model-option-${row.value}`}
            aria-checked={active} disabled={locked}
            onClick={() => { changeModel(row); setPreview(undefined); setQuery(''); setShowModels(false); }}>
            <span className="pop-item-text">
              <span className="pop-item-label">{row.label}</span>
              {row.label !== row.value && <span className="pop-item-hint">{row.value}</span>}
            </span>
            {active && <span className="pop-item-check"><IconCheck size={16} /></span>}
          </button>;
        })}
        {!modelsError && loadingEndpoint !== choice.endpoint && !models.length &&
          <p className="steward-model-hint">{t('pickers.noModels')}</p>}
        {!modelsError && loadingEndpoint !== choice.endpoint && models.length > 0 && !filteredModels.length &&
          <p className="steward-model-hint">{t('common.noMatch')}</p>}
      </div>
      {error && <p className="steward-model-error" role="alert">{error}</p>}
    </> : <div className="effort-card steward-effort-card">
      {defaultsOnly && <p className="steward-model-hint">{t('loopx.bridge.stewardModel')}</p>}
      <div className="effort-card-head">
        <span aria-hidden="true" />
        <div className="effort-card-heading">
          <div className="effort-value" aria-live="polite">
            {levels.length
              ? (shownEffort ? (EFFORT_LABELS[shownEffort] ?? shownEffort) : t('pickers.default'))
              : choice.endpoint}
          </div>
          <button type="button" className="effort-model" data-testid="steward-model-choose"
            disabled={!models.length} onClick={() => setShowModels(true)}
            aria-label={t('pickers.switchModel', modelName)}>
            <span className="effort-model-name">{modelName}</span>
            <IconChevronRight size={13} />
          </button>
        </div>
        <button type="button" className="icon-btn effort-reset" aria-label={t('pickers.refreshModels')}
          title={t('pickers.refreshModels')} disabled={locked || loadingEndpoint === choice.endpoint}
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
              disabled={locked || active || !row.available}
              onClick={() => changeExecutor(row.value, close)}>
              <span>{row.value}</span>
              {active && <IconCheck size={12} />}
            </button>;
          })}
        </div>
        {busy && <p className="steward-model-hint" role="status">{t('loopx.stewardModel.executorBusy')}</p>}
      </div>}

      {levels.length > 0 ? <div className="steward-effort-control" data-testid="steward-effort-control">
        <EffortSlider key={`${choice.model}:${levels.join(',')}`} levels={levels}
          value={effectiveEffort} includeDefault={false} disabled={locked} onPreview={setPreview} onChange={changeEffort} />
      </div> : !modelsError && !models.length && <div className="pop-note">
        {loadingEndpoint === choice.endpoint ? t('common.loading') : t('pickers.noModels')}
      </div>}
      {revisionRefreshing && !saving ? <p className="steward-model-saving" role="status">{t('loopx.stewardModel.revisionRefreshing')}</p> : null}
      {saving && <p className="steward-model-saving" role="status">{t('general.saving')}</p>}
      {status && !error && <p className="steward-model-status" role="status">{status}</p>}
      {error && <p className="steward-model-error" role="alert">{error}</p>}
      {modelsError && <p className="steward-model-error" role="alert">{modelsError}</p>}
    </div>}
  </Popover>;
}
