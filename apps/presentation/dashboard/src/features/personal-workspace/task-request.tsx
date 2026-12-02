import {useCallback, useEffect, useId, useRef, useState} from "react";
import {compactPythonWhitespace, compactPythonTextLength} from "../../../../../../loopx/control_plane/coordination/python_whitespace.ts";
import {readTodoRequest} from "../../data/chat";
import type {TodoUpdateSourceBasis} from "../../data/action-source-basis";
import {useWorkspaceI18n} from "./i18n";
import {MarkdownText} from "./markdown";
import type {PersonalWorkspaceCallbacks, WorkspaceActionPreview, WorkspaceTodo} from "./personal-workspace-model";

// Per-open read/draft state, never a second Task or execution owner.
export type TaskRequestRead = {identity: string} & (
  | {phase: "loading" | "error"; detail?: never}
  | {phase: "ready"; detail: Awaited<ReturnType<typeof readTodoRequest>>}
);

export function taskRequestIdentity(todo: WorkspaceTodo, local: boolean, sourceNamespace?: string) {
  return JSON.stringify([local, sourceNamespace, todo.goalId, todo.sourceTodoId, todo.requestText,
    todo.status, todo.evidence, todo.note]);
}

export function TaskRequest({todo, local, sourceNamespace, onSave, onRead}: {todo: WorkspaceTodo; local: boolean; sourceNamespace?: string;
  onRead?: (read: TaskRequestRead) => void;
  onSave?: PersonalWorkspaceCallbacks["onSaveTodoRequirements"]}) {
  const {locale, t} = useWorkspaceI18n();
  const countId = useId();
  const sourceId = todo.sourceTodoId;
  const identity = taskRequestIdentity(todo, local, sourceNamespace);
  const [read, setRead] = useState<TaskRequestRead | null>(null);
  const publishRead = useCallback((value: TaskRequestRead) => {setRead(value); onRead?.(value);}, [onRead]);
  const [retry, setRetry] = useState(0);
  const [openMetaGoal, setOpenMetaGoal] = useState<string | null>(null);
  const [draft, setDraft] = useState<{text: string; basis: TodoUpdateSourceBasis} | null>(null);
  const [pending, setPending] = useState<WorkspaceActionPreview | null>(null);
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const savingRef = useRef(false);
  const rebaseRef = useRef(false);
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => {
    if (!local || !sourceId) return;
    const controller = new AbortController();
    publishRead({identity, phase: "loading"});
    void readTodoRequest(todo.goalId, sourceId, controller.signal, sourceNamespace).then(detail => {
      if (controller.signal.aborted) return;
      publishRead({identity, phase: "ready", detail});
      if (rebaseRef.current && detail.review_basis) {
        const basis = detail.review_basis;
        setDraft(previous => previous ? {...previous, basis} : null);
        setPending(null);
        setFailure(null);
      }
      rebaseRef.current = false;
    }).catch(() => {
      if (!controller.signal.aborted) publishRead({identity, phase: "error"});
    });
    return () => controller.abort();
  }, [identity, local, retry, todo.goalId, sourceId, sourceNamespace, publishRead]);
  const current = local && read?.identity === identity ? read : null;
  const detail = current?.phase === "ready" ? current.detail : null;
  const stride = detail?.stride_meta_goal;
  const question = stride && "meta_goal" in stride ? stride : undefined;
  const basis = question?.meta_goal.measurement_basis;
  const threshold = basis?.verification?.threshold;
  const checks = new Map((question ? [question.latest_verification, ...(question.subsequent_evidence ?? []), ...question.evidence] : [])
    .flatMap(row => row?.verification_result ? [[row.evidence_ref, row.verification_result] as const] : []));
  const editable = local && onSave && todo.claimedBy && sourceId && detail?.review_basis
    && detail.archive_state === "active" && detail.status !== "done";
  const draftLength = compactPythonTextLength(draft?.text ?? "");
  async function save() {
    if (!onSave || !draft || !sourceId || !editable || savingRef.current || !draftLength || draftLength > 8000) return;
    savingRef.current = true;
    setSaving(true); setFailure(null); setSaved(false);
    try {
      const text = compactPythonWhitespace(draft.text);
      const proposal = await onSave(todo, text, draft.basis, pending ?? undefined);
      if (!mounted.current) return;
      setPending(proposal);
      if (proposal.status !== "applied" || proposal.reviewPlan?.interaction !== "completed") {
        throw new Error(proposal.errorMessage ?? proposal.gate?.summary
          ?? (proposal.reviewPlan ? t(`actionReview.${proposal.reviewPlan.reason}`) : t("drawer.requirementsNotSaved")));
      }
      const observed = await readTodoRequest(todo.goalId, sourceId, new AbortController().signal, sourceNamespace);
      if (!mounted.current) return;
      publishRead({identity, phase: "ready", detail: observed});
      if (observed.text !== text) throw new Error(t("drawer.requirementsReadbackChanged"));
      setDraft(null); setPending(null); setSaved(true);
    } catch (error) {
      if (mounted.current) setFailure(error instanceof Error ? error.message : String(error));
    } finally {
      savingRef.current = false;
      if (mounted.current) setSaving(false);
    }
  }
  return <div className="personal-task-request">
    {!draft ? <MarkdownText text={detail?.text ?? todo.requestText ?? todo.text} /> : null}
    {stride && "meta_goal" in stride ? <details className="personal-task-meta-goal" open={openMetaGoal === stride.decision_ref}
      onToggle={event => setOpenMetaGoal(event.currentTarget.open ? stride.decision_ref : null)}>
      <summary>{t("drawer.metaGoal")}</summary>
      <MarkdownText text={stride.meta_goal.objective}/>
      <dl>
        <dt>{t("drawer.metaGoalCriterion")}</dt><dd><MarkdownText text={stride.meta_goal.resolution_criterion}/></dd>
        {basis && threshold !== undefined && checks.size > 0 ? <><dt>{t("drawer.metaGoalVerification")}</dt>
          <dd><ul>{Array.from(checks, ([ref, check]) => <li key={ref}>
            <strong>{check.value === null ? t("drawer.metaGoalNoMeasurement") : `${check.value} ${basis.authoritative.unit}`}</strong>
            {" · "}{basis.authoritative.higher_is_better ? "≥" : "≤"} {threshold} {basis.authoritative.unit}
            {check.exit_code != null && check.exit_code !== 0 ? <span> · {t("drawer.metaGoalExitCode", {code: check.exit_code})}</span> : null}
            <div><code>{check.executed_method_id}</code> · <code>{check.result_ref}</code></div>
            {check.planned_method_id !== check.executed_method_id ? <div>{t("drawer.metaGoalPlannedMethod", {method: check.planned_method_id})}
              {check.change_reason ? ` · ${check.change_reason}` : ""}</div> : null}
          </li>)}</ul></dd></> : null}
        {stride.meta_goal.resolution ? <><dt>{t("drawer.metaGoalResolution")}</dt>
          <dd><MarkdownText text={stride.meta_goal.resolution}/></dd></> : null}
        <dt>{t("drawer.metaGoalAction")}</dt><dd><code>{stride.action}</code></dd>
        <dt>{t("drawer.metaGoalProbe")}</dt><dd><MarkdownText text={stride.next_probe.scope}/></dd>
      </dl>
      {stride.evidence.length ? <><h4>{t("drawer.metaGoalEvidence")}</h4><ul>{stride.evidence.map(row =>
        <li key={row.evidence_ref}><MarkdownText text={row.summary ?? t("drawer.metaGoalEvidenceUnavailable")}/>
          <code>{row.evidence_ref}</code></li>)}</ul></> : null}
      {stride.evidence_unavailable ? <div className="personal-proposal-explainer" role="status">
        <span>{t("drawer.metaGoalEvidenceReadbackUnavailable")}</span>
        <button className="personal-secondary-action" type="button" onClick={() => setRetry(value => value + 1)}>{t("drawer.requestRetry")}</button>
      </div> : null}
    </details> : stride?.unavailable ? <div className="personal-proposal-explainer" role="alert">
      <span>{t("drawer.metaGoalUnavailable")}</span>
      <button className="personal-secondary-action" type="button" onClick={() => setRetry(value => value + 1)}>{t("drawer.requestRetry")}</button>
    </div> : null}
    {current?.phase !== "ready" ? <div className="personal-proposal-explainer" role={current?.phase === "error" ? "alert" : "status"}>
      <span>{t(!local ? "drawer.requestLocalOnly" : !sourceId ? "drawer.requestUnidentified" : current?.phase === "error" ? "drawer.requestError" : "drawer.requestLoading")}</span>
      {current?.phase === "error" ? <button className="personal-secondary-action" type="button" onClick={() => setRetry(value => value + 1)}>{t("drawer.requestRetry")}</button> : null}
    </div> : null}
    {editable && !draft ? <button className="personal-secondary-action" type="button" onClick={() => {
      setDraft({text: detail.text, basis: detail.review_basis!}); setFailure(null); setSaved(false);
    }}>{t("drawer.requirementsEdit")}</button> : null}
    {draft ? <form className="personal-task-requirements-editor" onSubmit={event => {event.preventDefault(); void save();}}>
      <label>{t("drawer.requirementsLabel")}<textarea autoFocus rows={8} value={draft.text} disabled={saving}
        aria-describedby={countId} aria-invalid={draftLength > 8000}
        onChange={event => {setDraft({...draft, text: event.target.value}); setPending(null); setSaved(false);}} /></label>
      <output id={countId} aria-live="off" aria-label={locale === "zh-CN" ? "保存字数" : "Characters to save"}>{draftLength} / 8000</output>
      <p>{t("drawer.requirementsEffect")}</p>
      <div><button className="personal-primary-action" type="submit" disabled={saving || !editable || !draftLength || draftLength > 8000}>
        {t(saving ? "drawer.requirementsSaving" : pending?.status === "applied" || pending?.status === "error" ? "drawer.requirementsReadback" : "drawer.requirementsSave")}</button>
        <button className="personal-secondary-action" type="button" disabled={saving} onClick={() => {setDraft(null); setPending(null); setFailure(null);}}>{t("common.cancel")}</button></div>
      {draftLength > 8000 ? <p role="alert">{t("drawer.requirementsTooLong")}</p> : null}
      {failure ? <div role="alert"><p>{failure}</p><button className="personal-secondary-action" type="button" disabled={saving} onClick={() => {
        rebaseRef.current = true; setRetry(value => value + 1);
      }}>{t("drawer.requirementsReload")}</button></div> : null}
    </form> : null}
    {saved ? <p role="status">{t("drawer.requirementsSaved")}</p> : null}
  </div>;
}
