import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useIsNarrow } from '../hooks';
import { t } from '../i18n';
import { EFFORT_LABELS } from '../permissions';
import { EffortSlider } from './EffortSlider';
import { Popover } from './Popover';
import { IconCheck, IconChevron, IconChevronRight, IconEffortGauge, IconRefresh } from './icons';
import {
  fetchExecutorModelCatalog,
  invalidateExecutorModelCatalog,
  ManagedDirectoryChanged,
  OriginalConversationReadError,
  peekExecutorModelCatalog,
  saveManagedModelSettings,
  type ManagedModelOption,
  type OriginalConversation,
} from '../loopx/original-conversations';

/** Canonical effort ladder used to size the dial before the catalog opens. */
const EFFORT_LADDER = ['off', 'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'];

/** Fraction (0..1) of the Calli gauge arc to fill for the pinned effort; null = agent default. */
export function managedEffortGaugeLevel(effort: string | null | undefined, levels?: readonly string[]): number | null {
  if (!effort) return null;
  if (levels && levels.length > 0) {
    const index = levels.indexOf(effort);
    if (index >= 0) return (index + 1) / levels.length;
  }
  const index = EFFORT_LADDER.indexOf(effort.trim().toLowerCase());
  if (index < 0) return null;
  return (index + 1) / EFFORT_LADDER.length;
}

function effortLabel(effort: string | null | undefined): string {
  if (!effort) return t('pickers.defaultEffort');
  return EFFORT_LABELS[effort] ?? effort;
}

function activeSelection(target: OriginalConversation): { model: string; effort: string | null; pending: boolean } {
  const model = target.requestedModelId || target.modelId || '';
  const effort = target.requestedEffort || (model === target.modelId ? target.effort : undefined) || null;
  const modelPending = Boolean(target.requestedModelId && target.requestedModelId !== target.modelId);
  const effortPending = Boolean(target.requestedEffort && target.requestedEffort !== target.effort);
  return { model, effort, pending: modelPending || effortPending };
}

function targetSelectionKey(target: OriginalConversation): string {
  return `${target.sessionId}\0${target.updatedAt ?? ''}\0${target.modelId ?? ''}\0${target.requestedModelId ?? ''}\0${target.effort ?? ''}\0${target.requestedEffort ?? ''}`;
}

interface PendingModelSelection {
  model: string;
  effort: string | null;
  pending?: boolean;
  confirmed: boolean;
  forTargetKey: string;
  forOwnerKey: string;
}

interface OwnedCatalog {
  ownerKey: string;
  models: ManagedModelOption[] | null;
}

interface ConflictRevision {
  ownerKey: string;
  updatedAt: string;
}

export interface ManagedModelPickerProps {
  target: OriginalConversation;
  token?: string;
  /** A turn is running: model and effort changes stay locked until it finishes. */
  running?: boolean;
  /** Parent control busy / refresh failure blocks saving. */
  blocked?: boolean;
  onPending?: (active: boolean) => void;
  onRead?: (row: OriginalConversation) => void;
  onConflict?: () => void;
}

/**
 * Calli/Chat-aligned model & effort selector for a single Managed Loop conversation.
 * Desktop renders the monochrome pill (`model · gauge · chevron`); narrow screens
 * collapse to a 32×32 circular dial. Scoped strictly to the active executor:
 * no cross-executor switcher, no permission summary, and no handoff flow.
 */
export function ManagedModelPicker({
  target,
  token,
  running = false,
  blocked = false,
  onPending,
  onRead,
  onConflict,
}: ManagedModelPickerProps) {
  const narrow = useIsNarrow();
  const executor = target.executorId || '';
  const supported = target.modelSettingsSupported === true && Boolean(executor);
  const authToken = token ?? '';
  const catalogOwnerKey = JSON.stringify([target.goalId, executor, authToken, target.sessionId]);
  const targetKey = targetSelectionKey(target);
  const currentRevision = target.updatedAt ?? '';
  const baseSelection = activeSelection(target);

  const [loadedCatalogState, setLoadedCatalogState] = useState<OwnedCatalog | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [conflictRevision, setConflictRevision] = useState<ConflictRevision | null>(null);
  const [overrideSelection, setOverrideSelection] = useState<PendingModelSelection | null>(null);

  const saveRequestRef = useRef<AbortController | null>(null);
  const leaseActiveRef = useRef(false);
  const mounted = useRef(true);
  const catalogOwnerKeyRef = useRef(catalogOwnerKey);
  const onPendingRef = useRef(onPending);
  const onReadRef = useRef(onRead);
  const onConflictRef = useRef(onConflict);
  catalogOwnerKeyRef.current = catalogOwnerKey;
  onPendingRef.current = onPending;
  onReadRef.current = onRead;
  onConflictRef.current = onConflict;

  const saveConflict = Boolean(
    conflictRevision
    && conflictRevision.ownerKey === catalogOwnerKey
    && conflictRevision.updatedAt === currentRevision,
  );
  const visibleSaveError = conflictRevision && !saveConflict ? null : saveError;

  const releaseLease = useCallback(() => {
    if (!leaseActiveRef.current) return;
    leaseActiveRef.current = false;
    onPendingRef.current?.(false);
  }, []);

  // Only abort an in-flight save on real unmount or session/executor/auth/goal change,
  // never when the Popover closes. Layout cleanup runs synchronously during commit
  // so post-commit microtasks cannot observe an un-aborted controller or live lease.
  useLayoutEffect(() => {
    mounted.current = true;
    setLoadedCatalogState(null);
    setSaving(false);
    setSaveError(null);
    setConflictRevision(null);
    setOverrideSelection(null);
    return () => {
      mounted.current = false;
      saveRequestRef.current?.abort();
      saveRequestRef.current = null;
      releaseLease();
    };
  }, [target.goalId, target.sessionId, executor, authToken, releaseLease]);

  // Clear the 409 conflict block automatically once the parent supplies a fresh revision.
  useEffect(() => {
    if (conflictRevision && !saveConflict) {
      setConflictRevision(null);
      setSaveError(null);
    }
  }, [conflictRevision, saveConflict]);

  const handleCatalogLoaded = useCallback((ownerKey: string, models: ManagedModelOption[] | null) => {
    if (!mounted.current || ownerKey !== catalogOwnerKeyRef.current) return;
    setLoadedCatalogState({ ownerKey, models });
  }, []);

  const selection = overrideSelection
    && overrideSelection.forOwnerKey === catalogOwnerKey
    && (!overrideSelection.confirmed || overrideSelection.forTargetKey === targetKey)
    ? {
        model: overrideSelection.model,
        effort: overrideSelection.effort,
        pending: overrideSelection.pending ?? baseSelection.pending,
      }
    : baseSelection;

  const saveSelection = useCallback((nextModel: string, nextEffort: string | null) => {
    if (!supported || running || blocked || saveRequestRef.current) return;
    const capturedTargetKey = targetKey;
    const capturedOwnerKey = catalogOwnerKey;
    const capturedRevision = currentRevision;
    const controller = new AbortController();
    saveRequestRef.current = controller;
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30_000)]);
    setOverrideSelection({
      model: nextModel,
      effort: nextEffort,
      confirmed: false,
      forTargetKey: capturedTargetKey,
      forOwnerKey: capturedOwnerKey,
    });
    setSaveError(null);
    setConflictRevision(null);
    setSaving(true);
    leaseActiveRef.current = true;
    onPendingRef.current?.(true);
    let didConflict = false;
    void saveManagedModelSettings(
      target,
      { model: nextModel, effort: nextEffort },
      authToken,
      signal,
    )
      .then(updated => {
        if (!mounted.current || controller.signal.aborted || saveRequestRef.current !== controller) return;
        const confirmed = activeSelection(updated);
        setOverrideSelection({
          model: confirmed.model,
          effort: confirmed.effort,
          pending: confirmed.pending,
          confirmed: true,
          forTargetKey: capturedTargetKey,
          forOwnerKey: capturedOwnerKey,
        });
        onReadRef.current?.(updated);
      })
      .catch(err => {
        if (!mounted.current || controller.signal.aborted || saveRequestRef.current !== controller) return;
        setOverrideSelection(null);
        const conflict = err instanceof ManagedDirectoryChanged
          || (err instanceof OriginalConversationReadError && err.status === 409);
        if (conflict) {
          didConflict = true;
          invalidateExecutorModelCatalog(target.goalId, executor, authToken, target.sessionId);
          setLoadedCatalogState(null);
          setConflictRevision({ ownerKey: capturedOwnerKey, updatedAt: capturedRevision });
          setSaveError(t('loopx.original.dialConflict'));
        } else {
          setSaveError(t('loopx.original.dialSaveFailed'));
        }
      })
      .finally(() => {
        if (saveRequestRef.current === controller) {
          saveRequestRef.current = null;
          if (mounted.current && !controller.signal.aborted) setSaving(false);
          releaseLease();
          if (didConflict && mounted.current && !controller.signal.aborted) {
            onConflictRef.current?.();
          }
        }
      });
  }, [supported, running, blocked, target, targetKey, catalogOwnerKey, currentRevision, authToken, executor, releaseLease]);

  // Read cached catalog synchronously when available without triggering discovery on mount.
  const loadedCatalog = loadedCatalogState?.ownerKey === catalogOwnerKey
    ? loadedCatalogState.models
    : undefined;
  const cachedCatalog = executor
    ? peekExecutorModelCatalog(target.goalId, executor, authToken, target.sessionId)
    : undefined;
  const knownCatalog = loadedCatalog !== undefined ? loadedCatalog : cachedCatalog;
  const knownModel = knownCatalog?.find(item => item.id === selection.model);
  const knownNoEffort = Boolean(knownModel && knownModel.efforts.length === 0);
  const confirmedKnownEffort = knownModel
    ? (knownModel.efforts.length > 0 && selection.effort && knownModel.efforts.includes(selection.effort) ? selection.effort : null)
    : selection.effort;
  const displayModelName = knownModel?.label || selection.model || executor || t('statusPanel.model');
  const gaugeLevel = knownNoEffort ? null : managedEffortGaugeLevel(confirmedKnownEffort, knownModel?.efforts);

  const routeSummary = [
    executor,
    displayModelName,
    !knownNoEffort && confirmedKnownEffort ? effortLabel(confirmedKnownEffort) : null,
  ]
    .filter(Boolean)
    .join(' · ');
  const ariaLabel = routeSummary
    ? `${t('loopx.original.modelDial')} · ${routeSummary}`
    : t('loopx.original.modelDial');

  return <Popover
    label={t('loopx.original.modelDial')}
    panelClassName="model-control-panel managed-model-panel"
    placement="above"
    align="end"
    triggerClassName={narrow
      ? 'tool-btn model-control-trigger dial-only managed-model-dial'
      : 'tool-btn model-control-trigger managed-model-dial'}
    triggerTestId="managed-model-dial"
    triggerTitle={ariaLabel}
    triggerLabel={ariaLabel}
    triggerBusy={saving}
    trigger={narrow
      ? <span className="model-trigger-gauge"><IconEffortGauge size={18} level={gaugeLevel} /></span>
      : <>
          <span className="model-trigger-name">{displayModelName}</span>
          <span className="model-trigger-gauge"><IconEffortGauge size={17} level={gaugeLevel} /></span>
          <IconChevron size={13} open />
        </>}
  >
    {() => <ManagedModelPanel
      key={catalogOwnerKey}
      target={target}
      token={authToken}
      catalogOwnerKey={catalogOwnerKey}
      running={running}
      blocked={blocked}
      selection={selection}
      saving={saving}
      saveError={visibleSaveError}
      saveConflict={saveConflict}
      onSave={saveSelection}
      onCatalogLoaded={handleCatalogLoaded}
    />}
  </Popover>;
}

function ManagedModelPanel({
  target,
  token,
  catalogOwnerKey,
  running,
  blocked,
  selection,
  saving,
  saveError,
  saveConflict,
  onSave,
  onCatalogLoaded,
}: {
  target: OriginalConversation;
  token: string;
  catalogOwnerKey: string;
  running: boolean;
  blocked: boolean;
  selection: { model: string; effort: string | null; pending: boolean };
  saving: boolean;
  saveError: string | null;
  saveConflict: boolean;
  onSave: (nextModel: string, nextEffort: string | null) => void;
  onCatalogLoaded: (ownerKey: string, models: ManagedModelOption[] | null) => void;
}) {
  const executor = target.executorId || '';
  const supported = target.modelSettingsSupported === true && Boolean(executor);

  const [catalogState, setCatalogState] = useState<OwnedCatalog | null>(() => {
    if (!supported) return null;
    const cached = peekExecutorModelCatalog(target.goalId, executor, token, target.sessionId);
    return cached !== undefined ? { ownerKey: catalogOwnerKey, models: cached } : null;
  });
  const [loadingCatalog, setLoadingCatalog] = useState(false);
  const [catalogFailed, setCatalogFailed] = useState(false);
  const [showModels, setShowModels] = useState(false);
  const [preview, setPreview] = useState<string | null | undefined>(undefined);

  const catalogRequest = useRef<AbortController | null>(null);
  const mounted = useRef(true);
  const ownerKeyRef = useRef(catalogOwnerKey);
  const onCatalogLoadedRef = useRef(onCatalogLoaded);
  ownerKeyRef.current = catalogOwnerKey;
  onCatalogLoadedRef.current = onCatalogLoaded;

  const loadCatalog = useCallback((forceRefresh: boolean) => {
    const requestOwnerKey = catalogOwnerKey;
    if (!supported) {
      catalogRequest.current?.abort();
      catalogRequest.current = null;
      setCatalogState(null);
      setLoadingCatalog(false);
      setCatalogFailed(false);
      return;
    }
    catalogRequest.current?.abort();
    const controller = new AbortController();
    catalogRequest.current = controller;
    setLoadingCatalog(true);
    setCatalogFailed(false);
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30_000)]);
    void fetchExecutorModelCatalog(
      target.goalId,
      executor,
      token,
      signal,
      target.sessionId,
      forceRefresh ? { forceRefresh: true } : undefined,
    )
      .then(rows => {
        if (!mounted.current || controller.signal.aborted || ownerKeyRef.current !== requestOwnerKey) return;
        const models = rows ?? [];
        setCatalogState({ ownerKey: requestOwnerKey, models });
        setCatalogFailed(false);
        onCatalogLoadedRef.current(requestOwnerKey, models);
      })
      .catch(() => {
        if (!mounted.current || controller.signal.aborted || ownerKeyRef.current !== requestOwnerKey) return;
        setCatalogState(prev => (
          prev && prev.ownerKey === requestOwnerKey
            ? { ownerKey: requestOwnerKey, models: prev.models ?? [] }
            : { ownerKey: requestOwnerKey, models: [] }
        ));
        setCatalogFailed(true);
      })
      .finally(() => {
        if (catalogRequest.current === controller) {
          catalogRequest.current = null;
          if (mounted.current && !controller.signal.aborted) setLoadingCatalog(false);
        }
      });
  }, [supported, catalogOwnerKey, target.goalId, target.sessionId, executor, token]);

  useEffect(() => {
    if (saveConflict) {
      catalogRequest.current?.abort();
      catalogRequest.current = null;
      setCatalogState(null);
      setLoadingCatalog(false);
      setCatalogFailed(false);
      return;
    }
    if (!supported) {
      catalogRequest.current?.abort();
      catalogRequest.current = null;
      setCatalogState(null);
      setLoadingCatalog(false);
      setCatalogFailed(false);
      return;
    }
    if (running) {
      catalogRequest.current?.abort();
      catalogRequest.current = null;
      setLoadingCatalog(false);
      return;
    }
    const cached = peekExecutorModelCatalog(target.goalId, executor, token, target.sessionId);
    if (cached !== undefined) {
      catalogRequest.current?.abort();
      catalogRequest.current = null;
      const models = cached ?? [];
      setCatalogState({ ownerKey: catalogOwnerKey, models });
      setLoadingCatalog(false);
      setCatalogFailed(false);
      onCatalogLoadedRef.current(catalogOwnerKey, models);
      return;
    }
    loadCatalog(false);
    return () => {
      catalogRequest.current?.abort();
      catalogRequest.current = null;
    };
  }, [saveConflict, supported, running, catalogOwnerKey, target.goalId, target.sessionId, executor, token, loadCatalog]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      catalogRequest.current?.abort();
      catalogRequest.current = null;
    };
  }, []);

  const ownedCatalog = catalogState && catalogState.ownerKey === catalogOwnerKey
    ? catalogState.models
    : null;
  const models = ownedCatalog ?? [];
  const hasOwnedCatalog = ownedCatalog !== null;
  const selectedModel = models.find(item => item.id === selection.model);
  const levels = selectedModel?.efforts ?? [];
  const noEffort = Boolean(selectedModel && levels.length === 0);
  const displayModelName = selectedModel?.label || selection.model || executor || t('statusPanel.model');
  // Never coerce a missing/unknown effort into levels[0]; keep it unset (default)
  // until the server reports or the user explicitly chooses a supported level.
  const confirmedEffort = levels.length > 0 && selection.effort && levels.includes(selection.effort)
    ? selection.effort
    : null;
  const shownEffort = preview === undefined ? confirmedEffort : preview;
  const locked = !supported || running || blocked || saving;
  const submitLocked = locked || !hasOwnedCatalog || loadingCatalog;

  function handleEffortChange(next: string | null) {
    setPreview(undefined);
    if (submitLocked || !selectedModel || levels.length === 0) return;
    if ((next ?? null) === confirmedEffort) return;
    onSave(selectedModel.id, next);
  }

  function handleModelSelect(row: ManagedModelOption) {
    setPreview(undefined);
    setShowModels(false);
    if (submitLocked || row.id === selection.model) return;
    const nextEffort = selection.effort && row.efforts.includes(selection.effort)
      ? selection.effort
      : null;
    onSave(row.id, nextEffort);
  }

  const refreshDisabled = !supported || running || saving || loadingCatalog;
  const chooseDisabled = !supported || running || (!models.length && !loadingCatalog);

  if (showModels) {
    return <div data-managed-model-panel="true" data-executor-id={executor} className="managed-model-view">
      <div className="model-list-head">
        <button
          type="button"
          className="icon-btn model-back"
          data-testid="managed-model-back"
          aria-label={t('pickers.backToEffort')}
          onClick={() => setShowModels(false)}
        >
          <IconChevron size={16} />
        </button>
        <span>{t('pickers.chooseModel')}</span>
        {executor && <span className="managed-model-executor-badge">{executor}</span>}
        <button
          type="button"
          className="icon-btn model-refresh"
          aria-label={t('pickers.refreshModels')}
          title={t('pickers.refreshModels')}
          disabled={refreshDisabled}
          onClick={() => loadCatalog(true)}
        >
          <IconRefresh size={15} />
        </button>
      </div>
      {catalogFailed && <div className="managed-dial-catalog-error" role="alert">
        <span>{t('loopx.original.dialLoadFailed')}</span>
        <button
          type="button"
          className="icon-btn"
          aria-label={t('pickers.refreshModels')}
          disabled={refreshDisabled}
          onClick={() => loadCatalog(true)}
        >
          <IconRefresh size={15} />
        </button>
      </div>}
      {loadingCatalog && <p className="steward-model-hint" role="status">{t('common.loading')}</p>}
      <div className="pop-scroll managed-model-list" aria-busy={loadingCatalog}>
        {models.map(row => {
          const active = row.id === selection.model;
          return <button
            key={row.id}
            type="button"
            role="menuitemradio"
            aria-checked={active}
            className="pop-item compact"
            disabled={submitLocked}
            onClick={() => handleModelSelect(row)}
          >
            <span className="pop-item-text">
              <span className="pop-item-label">{row.label}</span>
              {row.label !== row.id && <span className="pop-item-hint">{row.id}</span>}
            </span>
            {active && <span className="pop-item-check"><IconCheck size={16} /></span>}
          </button>;
        })}
        {!loadingCatalog && !catalogFailed && models.length === 0 && (
          <p className="pop-note">{t('pickers.noModels')}</p>
        )}
      </div>
      {saving && <p className="steward-model-saving" role="status">{t('general.saving')}</p>}
      {saveError && <p className="steward-model-error" role="alert">{saveError}</p>}
    </div>;
  }

  return <div className="effort-card steward-effort-card" data-managed-model-panel="true" data-executor-id={executor}>
    <div className="effort-card-head">
      <span aria-hidden="true" />
      <div className="effort-card-heading">
        <div className="effort-value" aria-live="polite">
          {levels.length > 0
            ? (shownEffort ? (EFFORT_LABELS[shownEffort] ?? shownEffort) : t('pickers.default'))
            : noEffort
              ? t('pickers.noEffort')
              : (selection.effort ? effortLabel(selection.effort) : executor)}
        </div>
        <button
          type="button"
          className="effort-model"
          data-testid="managed-model-choose"
          disabled={chooseDisabled}
          aria-label={t('pickers.switchModel', displayModelName)}
          onClick={() => setShowModels(true)}
        >
          <span className="effort-model-name">{displayModelName}</span>
          <IconChevronRight size={13} />
        </button>
      </div>
      <button
        type="button"
        className="icon-btn effort-reset"
        aria-label={t('pickers.refreshModels')}
        title={t('pickers.refreshModels')}
        disabled={refreshDisabled}
        onClick={() => loadCatalog(true)}
      >
        <IconRefresh size={17} />
      </button>
    </div>

    {!supported && <p className="pop-note" data-managed-dial-readonly="true">
      {t('loopx.original.dialReadOnlyHint')}
    </p>}

    {supported && running && <p className="managed-dial-hint" role="status" data-managed-dial-running="true">
      {t('loopx.original.dialRunning')}
    </p>}

    {supported && levels.length > 0 && (
      <EffortSlider
        key={`${selection.model}:${levels.join(',')}`}
        levels={levels}
        value={confirmedEffort}
        includeDefault={false}
        disabled={submitLocked}
        onPreview={setPreview}
        onChange={handleEffortChange}
      />
    )}

    {supported && !running && loadingCatalog && levels.length === 0 && (
      <div className="pop-note" role="status">{t('common.loading')}</div>
    )}

    {supported && !running && !loadingCatalog && catalogFailed && (
      <div className="managed-dial-catalog-error" role="alert">
        <span>{t('loopx.original.dialLoadFailed')}</span>
        <button
          type="button"
          className="icon-btn"
          aria-label={t('pickers.refreshModels')}
          disabled={refreshDisabled}
          onClick={() => loadCatalog(true)}
        >
          <IconRefresh size={15} />
        </button>
      </div>
    )}

    {supported && !running && !loadingCatalog && !catalogFailed && !saveConflict && ownedCatalog && ownedCatalog.length === 0 && (
      <div className="pop-note">{t('pickers.noModels')}</div>
    )}

    {saving && <p className="steward-model-saving" role="status">{t('general.saving')}</p>}
    {selection.pending && !saving && !saveError && (
      <p className="steward-model-status" role="status" data-managed-dial-pending="true">
        {t('loopx.original.dialPendingNextTurn')}
      </p>
    )}
    {saveError && <p className="steward-model-error" role="alert">{saveError}</p>}
  </div>;
}
