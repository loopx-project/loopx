import {
  lazyHandler,
  type EffectRuntimeHandlerEntry,
} from "../effect_runtime_handler_registry.ts";

export function createTodosEffectHandlers(): readonly EffectRuntimeHandlerEntry[] {
  return [
    ["todo.priority.plan", lazyHandler(() => import("./priority.ts"), ({evaluateTodoPriority}) => evaluateTodoPriority)],
    ["todo.read", lazyHandler(() => import("./read_transport.ts"), ({readTodoRuntime}) => readTodoRuntime)],
    ["todo.authority_head.verify", lazyHandler(() => import("./read_transaction.ts"), ({verifyCanonicalTodoAuthorityWitness}) => verifyCanonicalTodoAuthorityWitness)],
    ["todo.succession.project", lazyHandler(() => import("./succession.ts"), ({projectTodoSuccession}) => projectTodoSuccession)],
    ["todo.work_counts.project", lazyHandler(() => import("./summary_lanes.ts"), ({projectLegacyTodoWorkCounts}) => projectLegacyTodoWorkCounts)],
    ["todo.global_readiness.project", lazyHandler(() => import("./decision_scope.ts"), ({projectGlobalTodoReadiness}) => projectGlobalTodoReadiness)],
    ["todo.decision_scope.evaluate", lazyHandler(() => import("./decision_scope.ts"), ({evaluateDecisionScope}) => evaluateDecisionScope)],
    ["todo.user_completion.plan", lazyHandler(() => import("./user_completion.ts"), ({evaluateUserCompletion}) => evaluateUserCompletion)],
    ["todo.archive.capture_dependencies", lazyHandler(() => Promise.all([import("./archive_capture.ts"), import("../coordination/source_transfer.ts")]), ([{captureArchivedTodoDependencies}, {withCoordinationSourceTransfer}]) => withCoordinationSourceTransfer("todo.archive.capture_dependencies", captureArchivedTodoDependencies))],
    ["todo.creation_scope.plan", lazyHandler(() => import("./creation_scope.ts"), ({planTodoCreationScope}) => planTodoCreationScope)],
    ["todo.authoring_scope.plan", lazyHandler(() => import("./authoring_scope.ts"), ({planTodoAuthoringScope}) => planTodoAuthoringScope)],
    ["todo.contract_diagnostics.evaluate", lazyHandler(() => import("./authoring_scope.ts"), ({evaluateTodoContractDiagnostics}) => evaluateTodoContractDiagnostics)],
    ["todo.terminal.decide", lazyHandler(() => import("../coordination/todo_lifecycle_decision.ts"), ({evaluateCoordinationTodoTerminalDecision}) => evaluateCoordinationTodoTerminalDecision)],
    ["todo.mutation.decide", lazyHandler(() => import("../coordination/todo_lifecycle_decision.ts"), ({evaluateCoordinationTodoMutationDecision}) => evaluateCoordinationTodoMutationDecision)],
    ["todo.ownership_gate.decide", lazyHandler(() => import("../coordination/todo_lifecycle_decision.ts"), ({evaluateTodoOwnershipGate}) => evaluateTodoOwnershipGate)],
    ["todo.archive.select", lazyHandler(() => import("../coordination/todo_archive_selection.ts"), ({evaluateCoordinationTodoArchiveSelection}) => evaluateCoordinationTodoArchiveSelection)],
    ["todo.successor.derive", lazyHandler(() => import("../coordination/todo_successor_derivation.ts"), ({evaluateCoordinationTodoSuccessorDerivation}) => evaluateCoordinationTodoSuccessorDerivation)],
    ["todo.resume_condition.normalize", lazyHandler(() => import("./resume_condition.ts"), ({normalizeTodoResumeWhen}) => normalizeTodoResumeWhen)],
    ["todo.resume_condition.evaluate", lazyHandler(() => import("./resume_condition.ts"), ({evaluateTodoResumeConditionsFromSource}) => evaluateTodoResumeConditionsFromSource)],
    ["todo.pr_wait_observation.plan", lazyHandler(() => import("./pr_wait_observation.ts"), ({planPrWaitObservationsFromSource}) => planPrWaitObservationsFromSource)],
    ["todo.resume_planning.project", lazyHandler(() => import("./resume_planning.ts"), ({projectTodoResumePlanning}) => projectTodoResumePlanning)],
    ["todo.quota_planning.project", lazyHandler(
      () => Promise.all([import("./quota_selection.ts"), import("./read_transaction.ts")]),
      ([{projectTodoQuotaPlanning}, {projectCanonicalQuotaBatch}]) =>
        (params) => params?.schema_version === "todo_quota_planning_batch_v0"
          ? projectCanonicalQuotaBatch(params)
          : projectTodoQuotaPlanning(params),
    )],
    ["todo.frontier_revision.project", lazyHandler(() => import("./frontier_revision.ts"), ({projectAdvancementFrontier}) => projectAdvancementFrontier)],
    ["todo.context.page", lazyHandler(() => import("./context_projection.ts"), ({projectTodoContextPage}) => projectTodoContextPage)],
    ["todo.markdown.render", lazyHandler(() => import("./markdown_policy.ts"), ({evaluateTodoMarkdownRender}) => evaluateTodoMarkdownRender)],
    ["task_lease.acquire.native", lazyHandler(() => import("../work_items/task_lease_acquire.ts"), ({executeTaskLeaseAcquire}) => executeTaskLeaseAcquire)],
    ["task_lease.inspect.native", lazyHandler(() => import("../work_items/task_lease_inspection.ts"), ({inspectTaskLease}) => inspectTaskLease)],
    ["task_lease.lifecycle.native", lazyHandler(() => import("../work_items/task_lease_lifecycle.ts"), ({executeTaskLeaseLifecycle}) => executeTaskLeaseLifecycle)],
    ["task_lease.write_scopes.overlap", lazyHandler(() => import("../work_items/task_lease_acquire_decision.ts"), ({evaluateTaskLeaseWriteScopesOverlap}) => evaluateTaskLeaseWriteScopesOverlap)],
  ];
}
