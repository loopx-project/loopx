import { GoalManagedOperators } from './ManagedOperatorsPanel';
import { GoalReviewPolicy } from './GoalReviewPolicy';
import { GoalAutomationCadence, type CadenceContext } from './GoalAutomationCadence';
import { useCallback, useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import {
  applyObjectiveProposal,
  parseSavedAmendmentRequest,
  parseSavedDirectionRequest,
  previewObjectiveRevision,
  readGoalAmendment,
  readGoalDirection,
  readObjectiveGovernance,
  recoverGoalAmendment,
  recoverGoalDirection,
  submitGoalAmendment,
  submitGoalDirection,
  type AmendmentRootRequest,
  type AmendmentView,
  type DirectionMaterialDraft,
  type DirectionRequest,
  type DirectionView,
  type ObjectiveGovernanceReadback,
  type ObjectiveProposal,
} from '../loopx/governance';

function safeStorageGet(key: string): string | null {
  try {
    return typeof sessionStorage !== 'undefined' ? sessionStorage.getItem(key) : null;
  } catch {
    return null;
  }
}

function safeStorageSet(key: string, value: string): boolean {
  try {
    if (typeof sessionStorage === 'undefined') return false;
    sessionStorage.setItem(key, value);
    return sessionStorage.getItem(key) === value;
  } catch {
    return false;
  }
}

function safeStorageRemove(key: string): void {
  try {
    if (typeof sessionStorage !== 'undefined') sessionStorage.removeItem(key);
  } catch { /* ignore */ }
}

const blankMaterial = (): DirectionMaterialDraft => ({
  material_id: '',
  source_path: '',
  purpose: '',
  topics: [],
  required: true,
  boundary: 'local_private',
});

const splitLines = (value: string): string[] =>
  value
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean);

function directionStateLabel(state: 'blocked' | 're_evaluation_required' | 'current' | undefined): string {
  if (state === 'current') return t('loopx.governance.direction.stateCurrent');
  if (state === 're_evaluation_required') return t('loopx.governance.direction.stateReevaluate');
  return t('loopx.governance.direction.stateBlocked');
}

function directionItemLabel(state: 'missing' | 'inaccessible' | 'required_unread' | 'stale' | 'current'): string {
  if (state === 'current') return t('loopx.governance.direction.itemCurrent');
  if (state === 'stale') return t('loopx.governance.direction.itemStale');
  if (state === 'inaccessible') return t('loopx.governance.direction.itemInaccessible');
  return t('loopx.governance.direction.itemUnread');
}

// ---------------------------------------------------------------- Objective Revisions

function ObjectiveGovernancePanel({
  token,
  goalId,
  readOnly,
  onChanged,
}: {
  token?: string;
  goalId: string;
  readOnly: boolean;
  onChanged?: () => void;
}) {
  const [data, setData] = useState<ObjectiveGovernanceReadback | null>(null);
  const [objective, setObjective] = useState('');
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const generation = useRef(0);
  const inFlight = useRef(false);

  const load = useCallback(async () => {
    const gen = ++generation.current;
    setBusy(true);
    setError(null);
    try {
      const next = await readObjectiveGovernance(token, goalId);
      if (gen !== generation.current) return;
      setData(next);
    } catch (cause) {
      if (gen !== generation.current) return;
      setError(cause instanceof Error ? cause.message : t('loopx.governance.objective.unavailable'));
    } finally {
      if (gen === generation.current) setBusy(false);
    }
  }, [token, goalId]);

  useEffect(() => {
    setData(null);
    setObjective('');
    setReason('');
    setError(null);
    setNotice(null);
    inFlight.current = false;
    void load();
    return () => {
      generation.current++;
    };
  }, [load]);

  const writable = !readOnly && data !== null && !busy;

  const handleOperate = async (proposal?: ObjectiveProposal) => {
    if (!writable || inFlight.current) return;
    const gen = generation.current;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      if (proposal) {
        const applied = await applyObjectiveProposal(token, proposal.proposalId);
        if (gen !== generation.current) return;
        if (applied.status !== 'applied') {
          throw new Error(t('loopx.governance.objective.basisChanged'));
        }
        setNotice(t('loopx.governance.objective.applied'));
        onChanged?.();
      } else {
        await previewObjectiveRevision(token, goalId, objective, reason);
        if (gen !== generation.current) return;
        setObjective('');
        setReason('');
        setNotice(t('loopx.governance.objective.previewReady'));
      }
      const fresh = await readObjectiveGovernance(token, goalId);
      if (gen === generation.current) setData(fresh);
    } catch (cause) {
      if (gen === generation.current) {
        setError(cause instanceof Error ? cause.message : t('loopx.governance.objective.unknownOutcome'));
      }
    } finally {
      if (gen === generation.current) {
        inFlight.current = false;
        setBusy(false);
      }
    }
  };

  const current = data?.current ?? null;
  const proposals = data?.proposals ?? [];

  return (
    <section className="goal-governance-card" aria-label={t('loopx.governance.objective.title')}>
      <header className="goal-governance-head">
        <h3>{t('loopx.governance.objective.title')}</h3>
        <button type="button" className="ghost" disabled={busy} onClick={() => void load()}>
          {t('loopx.governance.refresh')}
        </button>
      </header>

      {current ? (
        <div className="goal-governance-readback">
          <div className="goal-governance-meta">
            <strong>{t('loopx.governance.objective.revision', current.revision)}</strong>
          </div>
          <p className="goal-governance-body">{current.objective}</p>
          {current.reason ? <p className="goal-governance-muted">{current.reason}</p> : null}
          <details className="goal-governance-disclosure">
            <summary>{t('loopx.governance.objective.original')}</summary>
            <p className="goal-governance-muted">{current.originalObjective}</p>
          </details>
          {current.peerAdoption.length > 0 ? (
            <ul className="goal-governance-list">
              {current.peerAdoption.map((peer) => (
                <li key={peer.agentId}>
                  <span className={`goal-accept-chip is-${peer.current ? 'accepted' : 'unverified'}`}>
                    {peer.current
                      ? t('loopx.governance.objective.peerAdopted')
                      : t('loopx.governance.objective.peerPending')}
                  </span>
                  <span>{peer.agentId}</span>
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : data ? (
        <p className="goal-governance-muted">{t('loopx.governance.objective.none')}</p>
      ) : !error ? (
        <p className="goal-empty" role="status">{t('common.loading')}</p>
      ) : null}

      {proposals.map((proposal) => (
        <div className="goal-governance-proposal" key={proposal.proposalId}>
          <strong>{proposal.objective}</strong>
          {proposal.reason ? <p className="goal-governance-muted">{proposal.reason}</p> : null}
          {!readOnly ? (
            <div className="goal-governance-actions">
              <button
                type="button"
                className="primary"
                disabled={!writable}
                onClick={() => void handleOperate(proposal)}
              >
                {proposal.status === 'applying' || proposal.status === 'failed'
                  ? t('loopx.governance.objective.retryApply')
                  : t('loopx.governance.objective.apply')}
              </button>
            </div>
          ) : null}
        </div>
      ))}

      {!readOnly && data ? (
        <details className="goal-governance-disclosure">
          <summary>{t('loopx.governance.objective.reviseToggle')}</summary>
          <div className="goal-governance-form">
            <label className="goal-governance-field">
              <span>{t('loopx.governance.objective.newLabel')}</span>
              <textarea
                aria-label={t('loopx.governance.objective.newLabel')}
                rows={2}
                value={objective}
                disabled={!writable}
                onChange={(e) => setObjective(e.target.value)}
              />
            </label>
            <label className="goal-governance-field">
              <span>{t('loopx.governance.objective.reasonLabel')}</span>
              <textarea
                aria-label={t('loopx.governance.objective.reasonLabel')}
                rows={2}
                value={reason}
                disabled={!writable}
                onChange={(e) => setReason(e.target.value)}
              />
            </label>
            <div className="goal-governance-actions">
              <button
                type="button"
                className="primary"
                disabled={!writable || !objective.trim() || !reason.trim()}
                onClick={() => void handleOperate()}
              >
                {t('loopx.governance.objective.preview')}
              </button>
            </div>
          </div>
        </details>
      ) : null}

      {notice ? <p role="status" className="goal-governance-muted">{notice}</p> : null}
      {error ? <p role="alert" className="goal-failure">{error}</p> : null}
    </section>
  );
}

// ---------------------------------------------------------------- Direction Materials

function DirectionGovernancePanel({
  token,
  goalId,
  readOnly,
  onChanged,
}: {
  token?: string;
  goalId: string;
  readOnly: boolean;
  onChanged?: () => void;
}) {
  const [view, setView] = useState<DirectionView | null>(null);
  const [agent, setAgent] = useState('');
  const [draft, setDraft] = useState<DirectionMaterialDraft[]>([blankMaterial()]);
  const [request, setRequest] = useState<DirectionRequest | null>(null);
  const [attempted, setAttempted] = useState(false);
  const [invalidSaved, setInvalidSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const generation = useRef(0);
  const inFlight = useRef<number | null>(null);
  const selectedRef = useRef(agent);
  selectedRef.current = agent;
  const storageKey = `loopx-direction:${goalId}`;

  const load = useCallback(
    async (explicitAgent?: string) => {
      const gen = ++generation.current;
      inFlight.current = gen;
      setBusy(true);
      setError(null);
      try {
        setInvalidSaved(true);
        const raw = safeStorageGet(storageKey);
        if (raw) {
          const parsed = parseSavedDirectionRequest(JSON.parse(raw), goalId);
          if (!parsed) throw new Error(t('loopx.governance.savedInvalid'));
          setRequest(parsed.request);
          setAttempted(parsed.attempted);
          if (parsed.request.parameters.materials?.length) {
            setDraft(parsed.request.parameters.materials);
          }
        } else {
          setRequest(null);
          setAttempted(false);
        }
        setInvalidSaved(false);
        const targetAgent = explicitAgent !== undefined ? explicitAgent : selectedRef.current;
        const current = await readGoalDirection(token, goalId, targetAgent || undefined);
        if (gen !== generation.current) return;
        setView(current);
        if (!targetAgent && current.registeredAgents.length > 0) {
          setAgent(current.registeredAgents[0]!);
        }
      } catch (cause) {
        if (gen !== generation.current) return;
        setView(null);
        setError(cause instanceof Error ? cause.message : t('loopx.governance.direction.unavailable'));
      } finally {
        if (inFlight.current === gen) inFlight.current = null;
        if (gen === generation.current) setBusy(false);
      }
    },
    [token, goalId, storageKey],
  );

  useEffect(() => {
    setView(null);
    setAgent('');
    selectedRef.current = '';
    setDraft([blankMaterial()]);
    setRequest(null);
    setAttempted(false);
    setInvalidSaved(false);
    setError(null);
    void load('');
    return () => {
      generation.current++;
    };
  }, [load]);

  const editRow = (index: number, patch: Partial<DirectionMaterialDraft>) => {
    if (attempted || invalidSaved || readOnly) return;
    setDraft((rows) => rows.map((row, idx) => (idx === index ? { ...row, ...patch } : row)));
    setRequest(null);
    safeStorageRemove(storageKey);
  };

  const handleSubmit = async (operation: 'configure' | 'disable', apply: boolean) => {
    if (readOnly || invalidSaved || inFlight.current === generation.current) return;
    if ((!view && !apply) || (apply && !request)) return;
    const gen = generation.current;
    inFlight.current = gen;
    setBusy(true);
    setError(null);
    const next: DirectionRequest = apply
      ? request!
      : {
          goal_id: goalId,
          goal_instance_id: view!.goalRef.goalInstanceId,
          operation,
          operation_id: `direction:${crypto.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(16).slice(2)}`}`,
          parameters: {
            expected_provider_revision: view!.providerRevision,
            ...(operation === 'configure' ? { materials: draft } : {}),
          },
        };
    let persistedAttempt = false;
    try {
      if (apply) {
        if (!safeStorageSet(storageKey, JSON.stringify({ request: next, attempted: true }))) {
          throw new Error(t('loopx.governance.storageUnavailable'));
        }
        persistedAttempt = true;
        setAttempted(true);
      }
      const outcome = await submitGoalDirection(token, next, apply);
      if (gen !== generation.current) return;
      if (!outcome.ok) {
        if (outcome.reasonCode === 'direction_basis_changed') {
          safeStorageRemove(storageKey);
          setRequest(null);
          setAttempted(false);
          const fresh = await readGoalDirection(token, goalId, selectedRef.current || undefined);
          if (gen === generation.current) setView(fresh);
          setError(outcome.reason ?? t('loopx.governance.direction.basisChanged'));
          return;
        }
        throw new Error(outcome.reason ?? t('loopx.governance.direction.notApplied'));
      }
      if (!apply) {
        if (!outcome.reviewedRequestSha256) {
          throw new Error(t('loopx.governance.direction.unrecoverablePreview'));
        }
        const saved: DirectionRequest = {
          ...next,
          preview_digest: outcome.authorityDigest ?? undefined,
          reviewed_request_sha256: outcome.reviewedRequestSha256,
        };
        if (!safeStorageSet(storageKey, JSON.stringify({ request: saved, attempted: false }))) {
          throw new Error(t('loopx.governance.storageUnavailable'));
        }
        setRequest(saved);
      } else {
        safeStorageRemove(storageKey);
        setRequest(null);
        setAttempted(false);
        const fresh = await readGoalDirection(token, goalId, selectedRef.current || undefined);
        if (gen === generation.current) setView(fresh);
        onChanged?.();
      }
    } catch (cause) {
      if (gen === generation.current) {
        if (apply && persistedAttempt) setView(null);
        setError(cause instanceof Error ? cause.message : t('loopx.governance.unknownOutcome'));
      }
    } finally {
      if (inFlight.current === gen) inFlight.current = null;
      if (gen === generation.current) setBusy(false);
    }
  };

  const handleRecover = async () => {
    if (!request || inFlight.current === generation.current) return;
    const gen = generation.current;
    inFlight.current = gen;
    setBusy(true);
    setError(null);
    try {
      const { confirmed } = await recoverGoalDirection(token, request);
      if (gen !== generation.current) return;
      if (!confirmed) throw new Error(t('loopx.governance.receiptUnconfirmed'));
      safeStorageRemove(storageKey);
      setRequest(null);
      setAttempted(false);
      const fresh = await readGoalDirection(token, goalId, selectedRef.current || undefined);
      if (gen === generation.current) setView(fresh);
    } catch (cause) {
      if (gen === generation.current) {
        setError(cause instanceof Error ? cause.message : t('loopx.governance.receiptUnconfirmed'));
      }
    } finally {
      if (inFlight.current === gen) inFlight.current = null;
      if (gen === generation.current) setBusy(false);
    }
  };

  return (
    <section className="goal-governance-card" aria-label={t('loopx.governance.direction.title')}>
      <header className="goal-governance-head">
        <h3>{t('loopx.governance.direction.title')}</h3>
        <button type="button" className="ghost" disabled={busy} onClick={() => void load()}>
          {t('loopx.governance.refresh')}
        </button>
      </header>

      {view ? (
        <div className="goal-governance-readback">
          <div className="goal-governance-toolbar">
            <span
              role="status"
              className={`goal-accept-chip is-${
                !view.enabled
                  ? 'unverified'
                  : view.projection?.directionState === 'current'
                    ? 'accepted'
                    : view.projection?.directionState === 're_evaluation_required'
                      ? 'stale'
                      : 'failed'
              }`}
            >
              {view.enabled
                ? directionStateLabel(view.projection?.directionState)
                : t('loopx.governance.direction.disabled')}
            </span>
            {view.registeredAgents.length > 0 ? (
              <label className="goal-governance-select">
                <span>{t('loopx.governance.direction.agent')}</span>
                <select
                  aria-label={t('loopx.governance.direction.agent')}
                  value={agent}
                  disabled={busy}
                  onChange={(e) => {
                    const nextAgent = e.target.value;
                    setAgent(nextAgent);
                    void load(nextAgent);
                  }}
                >
                  <option value="">{t('loopx.governance.direction.chooseAgent')}</option>
                  {view.registeredAgents.map((id) => (
                    <option key={id} value={id}>
                      {id}
                    </option>
                  ))}
                </select>
              </label>
            ) : null}
          </div>

          {view.projection?.items.length ? (
            <ul className="goal-governance-list">
              {view.projection.items.map((row) => (
                <li key={row.materialId}>
                  <span
                    className={`goal-accept-chip is-${
                      row.state === 'current'
                        ? 'accepted'
                        : row.state === 'stale'
                          ? 'stale'
                          : row.state === 'inaccessible'
                            ? 'failed'
                            : 'unverified'
                    }`}
                  >
                    {directionItemLabel(row.state)}
                  </span>
                  <strong>{row.materialId}</strong>
                  {row.requiredRevision ? (
                    <small>
                      {row.requiredRevision}
                      {row.receiptRef ? ` · ${row.receiptRef}` : ''}
                    </small>
                  ) : null}
                </li>
              ))}
            </ul>
          ) : null}

          {view.requirements.length > 0 ? (
            <details className="goal-governance-disclosure">
              <summary>{t('loopx.governance.direction.declared', view.requirements.length)}</summary>
              <ul className="goal-governance-list">
                {view.requirements.map((req) => (
                  <li key={req.requirementId}>
                    <strong>{req.materialId}</strong>
                    {req.purpose ? <span>· {req.purpose}</span> : null}
                  </li>
                ))}
              </ul>
            </details>
          ) : null}

          {view.acceptanceContractRevision !== null ? (
            <p className="goal-governance-muted">
              {t('loopx.governance.direction.acceptanceRev', view.acceptanceContractRevision)}
            </p>
          ) : null}
        </div>
      ) : !error ? (
        <p className="goal-empty" role="status">{t('common.loading')}</p>
      ) : null}

      {!readOnly && view ? (
        <details className="goal-governance-disclosure">
          <summary>{t('loopx.governance.direction.configureToggle')}</summary>
          <div className="goal-governance-form">
            {draft.map((row, idx) => (
              <fieldset
                className="goal-governance-fieldset"
                key={idx}
                disabled={busy || Boolean(request) || invalidSaved}
              >
                <legend>{t('loopx.governance.direction.materialIndex', idx + 1)}</legend>
                <label className="goal-governance-field">
                  <span>{t('loopx.governance.direction.materialId')}</span>
                  <input
                    aria-label={t('loopx.governance.direction.materialIdIdx', idx + 1)}
                    value={row.material_id}
                    onChange={(e) => editRow(idx, { material_id: e.target.value })}
                  />
                </label>
                <label className="goal-governance-field">
                  <span>{t('loopx.governance.direction.sourcePath')}</span>
                  <input
                    aria-label={t('loopx.governance.direction.sourcePathIdx', idx + 1)}
                    value={row.source_path}
                    onChange={(e) => editRow(idx, { source_path: e.target.value })}
                  />
                </label>
                <label className="goal-governance-field">
                  <span>{t('loopx.governance.direction.purpose')}</span>
                  <input
                    aria-label={t('loopx.governance.direction.purposeIdx', idx + 1)}
                    value={row.purpose}
                    onChange={(e) => editRow(idx, { purpose: e.target.value })}
                  />
                </label>
                <label className="goal-governance-field">
                  <span>{t('loopx.governance.direction.topics')}</span>
                  <input
                    value={row.topics.join(', ')}
                    onChange={(e) =>
                      editRow(idx, {
                        topics: e.target.value
                          .split(',')
                          .map((v) => v.trim())
                          .filter(Boolean),
                      })
                    }
                  />
                </label>
                <label className="goal-governance-checkbox">
                  <input
                    type="checkbox"
                    checked={row.required}
                    onChange={(e) => editRow(idx, { required: e.target.checked })}
                  />
                  <span>{t('loopx.governance.direction.required')}</span>
                </label>
                {draft.length > 1 ? (
                  <button
                    type="button"
                    className="ghost"
                    onClick={() => setDraft((rows) => rows.filter((_, n) => n !== idx))}
                  >
                    {t('loopx.governance.direction.remove')}
                  </button>
                ) : null}
              </fieldset>
            ))}
            <div className="goal-governance-actions">
              <button
                type="button"
                className="ghost"
                disabled={busy || Boolean(request) || invalidSaved || draft.length >= 64}
                onClick={() => setDraft((rows) => [...rows, blankMaterial()])}
              >
                {t('loopx.governance.direction.addMaterial')}
              </button>
              {!request ? (
                <button
                  type="button"
                  className="primary"
                  disabled={busy || invalidSaved}
                  onClick={() => void handleSubmit('configure', false)}
                >
                  {t('loopx.governance.direction.review')}
                </button>
              ) : null}
            </div>
          </div>
        </details>
      ) : null}

      {!readOnly && request ? (
        <div className="goal-governance-proposal">
          <p className="goal-governance-muted">
            {request.operation === 'disable'
              ? t('loopx.governance.direction.confirmDisableNote')
              : t('loopx.governance.direction.confirmConfigureNote')}
          </p>
          <div className="goal-governance-actions">
            <button
              type="button"
              className="primary"
              disabled={
                busy ||
                invalidSaved ||
                Boolean(view && view.goalRef.goalInstanceId !== request.goal_instance_id)
              }
              onClick={() => void handleSubmit(request.operation, true)}
            >
              {attempted ? t('loopx.governance.retryOriginal') : t('loopx.governance.direction.apply')}
            </button>
            {!attempted ? (
              <button
                type="button"
                className="ghost"
                disabled={busy}
                onClick={() => {
                  safeStorageRemove(storageKey);
                  setRequest(null);
                }}
              >
                {t('loopx.governance.editDraft')}
              </button>
            ) : (
              <button type="button" className="ghost" disabled={busy} onClick={() => void handleRecover()}>
                {t('loopx.governance.readReceipt')}
              </button>
            )}
          </div>
        </div>
      ) : !readOnly && view?.enabled ? (
        <div className="goal-governance-actions">
          <button
            type="button"
            className="ghost"
            disabled={busy || invalidSaved}
            onClick={() => void handleSubmit('disable', false)}
          >
            {t('loopx.governance.direction.disable')}
          </button>
        </div>
      ) : null}

      {error ? <p role="alert" className="goal-failure">{error}</p> : null}
    </section>
  );
}

// ---------------------------------------------------------------- Governed Commitments & Amendments

function AmendmentGovernancePanel({
  token,
  goalId,
  readOnly,
  onChanged,
}: {
  token?: string;
  goalId: string;
  readOnly: boolean;
  onChanged?: () => void;
}) {
  const [view, setView] = useState<AmendmentView | null>(null);
  const [workText, setWorkText] = useState('');
  const [actionKind, setActionKind] = useState('');
  const [targetKey, setTargetKey] = useState('');
  const [writes, setWrites] = useState('');
  const [capabilities, setCapabilities] = useState('');
  const [terminal, setTerminal] = useState('');
  const [agents, setAgents] = useState<string[]>([]);
  const [limit, setLimit] = useState(1);
  const [preview, setPreview] = useState<(AmendmentRootRequest & { preview_digest: string }) | null>(null);
  const [attempted, setAttempted] = useState(false);
  const [invalidSaved, setInvalidSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const generation = useRef(0);
  const inFlight = useRef<number | null>(null);
  const storageKey = `loopx-root-intent:${goalId}`;

  const load = useCallback(async () => {
    const gen = ++generation.current;
    inFlight.current = gen;
    setBusy(true);
    setError(null);
    try {
      const value = await readGoalAmendment(token, goalId);
      if (gen !== generation.current) return;
      setView(value);
      setAgents(value.peerAdoption.map((row) => row.agentId));
      setInvalidSaved(true);
      const raw = safeStorageGet(storageKey);
      if (raw) {
        const saved = parseSavedAmendmentRequest(JSON.parse(raw), goalId);
        if (!saved) throw new Error(t('loopx.governance.savedInvalid'));
        setPreview(saved.request);
        setAttempted(saved.attempted);
        const params = saved.request.parameters;
        const tmpl = params.policy.templates[0]?.todo;
        setWorkText(tmpl?.text ?? '');
        setActionKind(tmpl?.action_kind ?? '');
        setTargetKey(tmpl?.target_key ?? '');
        setWrites(params.permission_scope.write_scopes.join('\n'));
        setCapabilities(params.permission_scope.capabilities.join('\n'));
        setTerminal(params.terminal_conditions.join('\n'));
        setAgents(params.policy.eligible_agents);
        setLimit(params.policy.max_created_todos);
      } else {
        setPreview(null);
        setAttempted(false);
      }
      setInvalidSaved(false);
    } catch (cause) {
      if (gen !== generation.current) return;
      setError(cause instanceof Error ? cause.message : t('loopx.governance.amendment.unavailable'));
    } finally {
      if (inFlight.current === gen) inFlight.current = null;
      if (gen === generation.current) setBusy(false);
    }
  }, [token, goalId, storageKey]);

  useEffect(() => {
    setView(null);
    setPreview(null);
    setAttempted(false);
    setInvalidSaved(false);
    setError(null);
    void load();
    return () => {
      generation.current++;
    };
  }, [load]);

  const editDraft = (fn: () => void) => {
    if (attempted || invalidSaved || readOnly) return;
    fn();
    setPreview(null);
    safeStorageRemove(storageKey);
    setError(null);
  };

  const handleSubmit = async (apply: boolean) => {
    if (readOnly || invalidSaved || inFlight.current === generation.current || !view) return;
    if (apply && !preview) return;
    const gen = generation.current;
    inFlight.current = gen;
    setBusy(true);
    setError(null);
    const req: AmendmentRootRequest = apply
      ? preview!
      : {
          goal_id: goalId,
          goal_instance_id: view.goalRef.goalInstanceId,
          operation_id: `root:${crypto.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(16).slice(2)}`}`,
          parameters: {
            expected_provider_revision: view.providerRevision,
            permission_scope: {
              write_scopes: splitLines(writes),
              capabilities: splitLines(capabilities),
            },
            terminal_conditions: splitLines(terminal),
            policy: {
              out_of_policy: 'reject',
              eligible_agents: agents,
              max_created_todos: limit,
              templates: [
                {
                  id: 'owner-work',
                  todo: {
                    text: workText.trim(),
                    action_kind: actionKind.trim(),
                    target_key: targetKey.trim(),
                    required_write_scopes: splitLines(writes),
                    required_capabilities: splitLines(capabilities),
                  },
                },
              ],
            },
          },
        };
    try {
      if (apply) {
        if (!safeStorageSet(storageKey, JSON.stringify({ request: req, attempted: true }))) {
          throw new Error(t('loopx.governance.storageUnavailable'));
        }
        setAttempted(true);
      }
      const outcome = await submitGoalAmendment(token, req, apply);
      if (gen !== generation.current) return;
      if (!outcome.ok || !outcome.intentDigest) {
        if (outcome.reasonCode === 'goal_amendment_needs_rebase') {
          safeStorageRemove(storageKey);
          setPreview(null);
          setAttempted(false);
          const fresh = await readGoalAmendment(token, goalId);
          if (gen === generation.current) setView(fresh);
        }
        throw new Error(outcome.reason ?? t('loopx.governance.amendment.notAdmitted'));
      }
      if (!apply) {
        const saved = { ...req, preview_digest: outcome.intentDigest };
        if (!safeStorageSet(storageKey, JSON.stringify({ request: saved, attempted: false }))) {
          throw new Error(t('loopx.governance.storageUnavailable'));
        }
        setPreview(saved);
        setAttempted(false);
      } else {
        safeStorageRemove(storageKey);
        setPreview(null);
        setAttempted(false);
        const fresh = await readGoalAmendment(token, goalId);
        if (gen === generation.current) setView(fresh);
        onChanged?.();
      }
    } catch (cause) {
      if (gen === generation.current) {
        setError(cause instanceof Error ? cause.message : t('loopx.governance.unknownOutcome'));
      }
    } finally {
      if (inFlight.current === gen) inFlight.current = null;
      if (gen === generation.current) setBusy(false);
    }
  };

  const handleRecover = async () => {
    if (!preview || inFlight.current === generation.current) return;
    const gen = generation.current;
    inFlight.current = gen;
    setBusy(true);
    setError(null);
    try {
      const { confirmed } = await recoverGoalAmendment(token, preview);
      if (gen !== generation.current) return;
      if (!confirmed) throw new Error(t('loopx.governance.receiptUnconfirmed'));
      safeStorageRemove(storageKey);
      setPreview(null);
      setAttempted(false);
      const fresh = await readGoalAmendment(token, goalId);
      if (gen === generation.current) setView(fresh);
    } catch (cause) {
      if (gen === generation.current) {
        setError(cause instanceof Error ? cause.message : t('loopx.governance.receiptUnconfirmed'));
      }
    } finally {
      if (inFlight.current === gen) inFlight.current = null;
      if (gen === generation.current) setBusy(false);
    }
  };

  return (
    <section className="goal-governance-card" aria-label={t('loopx.governance.amendment.title')}>
      <header className="goal-governance-head">
        <h3>{t('loopx.governance.amendment.title')}</h3>
        <button type="button" className="ghost" disabled={busy} onClick={() => void load()}>
          {t('loopx.governance.refresh')}
        </button>
      </header>

      {view ? (
        <div className="goal-governance-readback">
          {view.sourceCommitments ? (
            <div className="goal-governance-commitments">
              <strong>{view.sourceCommitments.objective}</strong>
              {view.sourceCommitments.nonGoals.length > 0 ? (
                <p className="goal-governance-muted">
                  {t('loopx.governance.amendment.nonGoals', view.sourceCommitments.nonGoals.join('; '))}
                </p>
              ) : null}
              {view.sourceCommitments.stopCondition ? (
                <p className="goal-governance-muted">{view.sourceCommitments.stopCondition}</p>
              ) : null}
            </div>
          ) : null}

          {!view.currentLifetime || !view.sourceCommitments || !view.mutationAdmitted ? (
            <p role="status" className="goal-governance-muted">
              {t('loopx.governance.amendment.notInitializable')}
            </p>
          ) : null}

          {view.intent ? (
            <>
              <div className="goal-governance-meta">
                <span className="goal-accept-chip is-accepted">
                  {t('loopx.governance.amendment.frozenRev', view.intent.goalRevision)}
                </span>
                <span className="goal-governance-muted">
                  {t(
                    'loopx.governance.amendment.counts',
                    view.intent.createdTodoCount,
                    view.intent.proposalCount,
                  )}
                </span>
              </div>
              {view.intent.templates.length > 0 ? (
                <ul className="goal-governance-list">
                  {view.intent.templates.map((tmpl) => (
                    <li key={tmpl.id}>{tmpl.text}</li>
                  ))}
                </ul>
              ) : null}
              <p className="goal-governance-muted">
                {t(
                  'loopx.governance.amendment.scopes',
                  view.intent.writeScopes.join(', ') || t('loopx.governance.none'),
                  view.intent.capabilities.join(', ') || t('loopx.governance.none'),
                )}
              </p>
              {view.intent.terminalConditions.length > 0 ? (
                <p className="goal-governance-muted">
                  {t(
                    'loopx.governance.amendment.terminal',
                    view.intent.terminalConditions.join('; '),
                  )}
                </p>
              ) : null}
              {view.peerAdoption.length > 0 ? (
                <ul className="goal-governance-list">
                  {view.peerAdoption.map((row) => (
                    <li key={row.agentId}>
                      <span className={`goal-accept-chip is-${row.current ? 'accepted' : 'unverified'}`}>
                        {row.current
                          ? t('loopx.governance.amendment.peerCurrent')
                          : t('loopx.governance.amendment.peerPending')}
                      </span>
                      <span>{row.agentId}</span>
                    </li>
                  ))}
                </ul>
              ) : null}
              {view.replanObservations.length > 0 ? (
                <ul className="goal-governance-list">
                  {view.replanObservations.map((obs) => (
                    <li key={`${obs.agentId}:${obs.obligationId}`}>
                      <span
                        className={`goal-accept-chip is-${obs.state === 'settled' ? 'accepted' : 'stale'}`}
                      >
                        {obs.state === 'settled'
                          ? t('loopx.governance.amendment.replanSettled')
                          : t('loopx.governance.amendment.replanPending')}
                      </span>
                      <span>{obs.agentId}</span>
                    </li>
                  ))}
                </ul>
              ) : null}
            </>
          ) : !readOnly && view.currentLifetime && view.sourceCommitments && view.mutationAdmitted ? (
            <details className="goal-governance-disclosure">
              <summary>{t('loopx.governance.amendment.setupToggle')}</summary>
              <div className="goal-governance-form">
                <label className="goal-governance-field">
                  <span>{t('loopx.governance.amendment.permittedWork')}</span>
                  <textarea
                    aria-label={t('loopx.governance.amendment.permittedWork')}
                    rows={2}
                    value={workText}
                    disabled={busy || invalidSaved || Boolean(preview)}
                    onChange={(e) => editDraft(() => setWorkText(e.target.value))}
                  />
                </label>
                <div className="goal-governance-row">
                  <label className="goal-governance-field">
                    <span>{t('loopx.governance.amendment.actionKind')}</span>
                    <input
                      value={actionKind}
                      disabled={busy || invalidSaved || Boolean(preview)}
                      onChange={(e) => editDraft(() => setActionKind(e.target.value))}
                    />
                  </label>
                  <label className="goal-governance-field">
                    <span>{t('loopx.governance.amendment.targetKey')}</span>
                    <input
                      value={targetKey}
                      disabled={busy || invalidSaved || Boolean(preview)}
                      onChange={(e) => editDraft(() => setTargetKey(e.target.value))}
                    />
                  </label>
                </div>
                <div className="goal-governance-row">
                  <label className="goal-governance-field">
                    <span>{t('loopx.governance.amendment.writeScopes')}</span>
                    <textarea
                      aria-label={t('loopx.governance.amendment.writeScopes')}
                      rows={2}
                      value={writes}
                      disabled={busy || invalidSaved || Boolean(preview)}
                      onChange={(e) => editDraft(() => setWrites(e.target.value))}
                    />
                  </label>
                  <label className="goal-governance-field">
                    <span>{t('loopx.governance.amendment.capabilities')}</span>
                    <textarea
                      aria-label={t('loopx.governance.amendment.capabilities')}
                      rows={2}
                      value={capabilities}
                      disabled={busy || invalidSaved || Boolean(preview)}
                      onChange={(e) => editDraft(() => setCapabilities(e.target.value))}
                    />
                  </label>
                </div>
                <label className="goal-governance-field">
                  <span>{t('loopx.governance.amendment.terminalInput')}</span>
                  <textarea
                    aria-label={t('loopx.governance.amendment.terminalInput')}
                    rows={2}
                    value={terminal}
                    disabled={busy || invalidSaved || Boolean(preview)}
                    onChange={(e) => editDraft(() => setTerminal(e.target.value))}
                  />
                </label>
                <label className="goal-governance-field">
                  <span>{t('loopx.governance.amendment.maxTodos')}</span>
                  <input
                    type="number"
                    min={1}
                    max={256}
                    value={limit}
                    disabled={busy || invalidSaved || Boolean(preview)}
                    onChange={(e) => editDraft(() => setLimit(Number(e.target.value)))}
                  />
                </label>
                {view.peerAdoption.length > 0 ? (
                  <fieldset
                    className="goal-governance-fieldset"
                    disabled={busy || invalidSaved || Boolean(preview)}
                  >
                    <legend>{t('loopx.governance.amendment.eligibleAgents')}</legend>
                    <div className="goal-governance-checks">
                      {view.peerAdoption.map((row) => (
                        <label className="goal-governance-checkbox" key={row.agentId}>
                          <input
                            type="checkbox"
                            checked={agents.includes(row.agentId)}
                            onChange={(e) =>
                              editDraft(() =>
                                setAgents(
                                  e.target.checked
                                    ? [...agents, row.agentId]
                                    : agents.filter((a) => a !== row.agentId),
                                ),
                              )
                            }
                          />
                          <span>{row.agentId}</span>
                        </label>
                      ))}
                    </div>
                  </fieldset>
                ) : null}
                {preview ? (
                  <p className="goal-governance-muted">{t('loopx.governance.amendment.freezeWarning')}</p>
                ) : null}
                <div className="goal-governance-actions">
                  <button
                    type="button"
                    className="primary"
                    disabled={busy || invalidSaved || attempted || agents.length === 0}
                    onClick={() => void handleSubmit(Boolean(preview))}
                  >
                    {preview
                      ? t('loopx.governance.amendment.freeze')
                      : t('loopx.governance.amendment.review')}
                  </button>
                  {preview && !attempted ? (
                    <button
                      type="button"
                      className="ghost"
                      disabled={busy}
                      onClick={() => editDraft(() => {})}
                    >
                      {t('loopx.governance.editDraft')}
                    </button>
                  ) : null}
                </div>
              </div>
            </details>
          ) : null}

          {!readOnly && attempted && preview ? (
            <div className="goal-governance-actions">
              <button type="button" className="primary" disabled={busy} onClick={() => void handleSubmit(true)}>
                {t('loopx.governance.retryOriginal')}
              </button>
              <button type="button" className="ghost" disabled={busy} onClick={() => void handleRecover()}>
                {t('loopx.governance.readReceipt')}
              </button>
            </div>
          ) : null}
        </div>
      ) : !error ? (
        <p className="goal-empty" role="status">{t('common.loading')}</p>
      ) : null}

      {error ? <p role="alert" className="goal-failure">{error}</p> : null}
    </section>
  );
}

/**
 * In-place Goal Governance section absorbed from legacy dashboard:
 * Objective revisions, Direction materials, and Governed commitments/amendments.
 * Mounts lazily only when its GoalDetailSection disclosure is opened.
 */
export function GoalGovernance({
  cadenceContext,
  machineAvailable = true,
  token,
  goalId,
  readOnly = false,
  operatorsReadOnly,
  onChanged,
}: {
  token?: string;
  goalId: string;
  readOnly?: boolean;
  operatorsReadOnly?: boolean;
  onChanged?: () => void;
  cadenceContext?: CadenceContext;
  machineAvailable?: boolean;
}) {
  return (
    <div className="goal-governance" data-goal-governance={goalId}>
      <GoalManagedOperators
        token={token}
        goalId={goalId}
        readOnly={operatorsReadOnly ?? readOnly}
        machineAvailable={machineAvailable}
        onChanged={onChanged}
      />
      <GoalReviewPolicy token={token} goalId={goalId} {...cadenceContext} machineAvailable={machineAvailable} />
      <GoalAutomationCadence token={token} goalId={goalId} {...cadenceContext} machineAvailable={machineAvailable} />
      <ObjectiveGovernancePanel token={token} goalId={goalId} readOnly={readOnly} onChanged={onChanged} />
      <DirectionGovernancePanel token={token} goalId={goalId} readOnly={readOnly} onChanged={onChanged} />
      <AmendmentGovernancePanel token={token} goalId={goalId} readOnly={readOnly} onChanged={onChanged} />
    </div>
  );
}
