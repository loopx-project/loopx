/**
 * Pure Core contract builders for Workbench Todo lifecycle mutations.
 * Kept dependency-free so both the web bundle and real-Core contract tests
 * execute the exact same payload builder without drift.
 */

export type TaskRole = 'user' | 'agent';

export type TodoMutationKind =
  | 'claim'
  | 'complete'
  | 'block'
  | 'resume'
  | 'defer'
  | 'resolve'
  | 'archive'
  | 'edit'
  | 'run_now';

export type GateDecisionOutcome = 'approve' | 'reject' | 'cancel';

export interface TodoMutationRequest {
  goalId: string;
  todoId: string;
  role: TaskRole;
  taskClass?: string | null;
  kind: TodoMutationKind;
  summary: string;
  agentId?: string | null;
  note?: string | null;
  resumeWhen?: string | null;
  text?: string | null;
  /** undefined preserves priority; null explicitly clears it. */
  priority?: string | null;
  reviewBasis?: Record<string, unknown> | null;
  decision?: GateDecisionOutcome;
}

export function isUserGateTask(taskClass: string | null | undefined): boolean {
  return taskClass === 'user_gate';
}

/** Tomorrow's local 09:00 as a timezone-aware resume_at condition (matches Dashboard attention-actions). */
export function nextMorningResumeWhen(now: Date = new Date()): string {
  const target = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1, 9, 0, 0, 0);
  const pad = (value: number) => String(Math.abs(value)).padStart(2, '0');
  const offset = -target.getTimezoneOffset();
  const zone = `${offset >= 0 ? '+' : '-'}${pad(Math.trunc(offset / 60))}:${pad(offset % 60)}`;
  return `resume_at:${target.getFullYear()}-${pad(target.getMonth() + 1)}-${pad(target.getDate())}T09:00:00${zone}`;
}

/** Resolve the canonical actor agent_id for a Todo mutation (matches Dashboard attention-actions). */
export function defaultTodoActorAgent(
  todo: { role: TaskRole; taskClass?: string | null; owner?: string | null; boundAgent?: string | null; blocksAgent?: string | null },
  availableAgents: readonly string[],
  hasExplicitRegisteredAgents = false,
): string {
  // Never fall back to a stale bound/blocked agent when the Goal explicitly declares zero registered agents.
  if (hasExplicitRegisteredAgents && availableAgents.length === 0) {
    return '';
  }
  if (todo.role === 'user') {
    const preferred = isUserGateTask(todo.taskClass)
      ? (todo.blocksAgent ?? todo.boundAgent)
      : (todo.boundAgent ?? todo.blocksAgent);
    return preferred ?? availableAgents[0] ?? '';
  }
  return todo.owner ?? todo.boundAgent ?? availableAgents[0] ?? '';
}

export type TodoScopeErrorKind = 'actor_scope' | 'owner_mismatch' | 'lease_required';

/** Classify canonical Todo owner/registration admission errors without weakening Core diagnostics. */
export function classifyTodoScopeError(message: string | null | undefined): TodoScopeErrorKind | null {
  if (!message) return null;
  if (/outside the actor's registered owner\/binding scope|requires a registered actor|is not registered for this goal|Todo is bound to another agent|claiming agent is excluded/i.test(message)) {
    return 'actor_scope';
  }
  if (/cannot edit another claim owner's work|already claimed by another agent/i.test(message)) {
    return 'owner_mismatch';
  }
  if (/requires an active execution lease|handoff_mode_requires_lease/i.test(message)) {
    return 'lease_required';
  }
  return null;
}

export function buildTodoMutationPayload(
  request: TodoMutationRequest,
): { action_kind: string; normalized_parameters: Record<string, unknown> } {
  const agentId = request.agentId?.trim() || undefined;
  const note = request.note?.trim() || undefined;
  if (
    request.role === 'user' && (
      request.kind === 'resolve' ||
      (isUserGateTask(request.taskClass) && request.kind === 'complete')
    )
  ) {
    const decision: GateDecisionOutcome = request.decision ?? 'approve';
    const params: Record<string, unknown> = { goal_id: request.goalId, todo_id: request.todoId, decision };
    if (agentId) params.agent_id = agentId;
    if (note) params.note = note;
    return { action_kind: 'gate.resolve', normalized_parameters: params };
  }
  const params: Record<string, unknown> = { goal_id: request.goalId, todo_id: request.todoId };
  switch (request.kind) {
    case 'claim':
      params.operation = 'reassign';
      if (agentId) params.agent_id = agentId;
      break;
    case 'complete':
      params.operation = 'complete';
      if (agentId) params.agent_id = agentId;
      if (note) params.note = note;
      break;
    case 'block':
      params.operation = 'block';
      if (agentId) params.agent_id = agentId;
      if (note) params.note = note;
      break;
    case 'resume':
      params.operation = 'edit';
      params.status = 'open';
      if (agentId) params.agent_id = agentId;
      if (note) params.note = note;
      break;
    case 'defer': {
      const condition = request.resumeWhen?.trim();
      // Core gates monitor waits by generation. Leave the current status and successor checks to Core.
      const monitorWait = request.role === 'agent' && condition?.toLowerCase().startsWith('monitor_changed:');
      params.operation = monitorWait ? 'edit' : 'defer';
      if (agentId) params.agent_id = agentId;
      if (condition) params.resume_when = condition;
      if (note) params.note = note;
      break;
    }
    case 'archive':
      params.operation = 'archive';
      params.role = request.role;
      break;
    case 'edit':
      params.operation = 'edit';
      if (agentId) params.agent_id = agentId;
      if (request.text?.trim()) params.text = request.text.trim();
      if (request.priority !== undefined) params.priority = request.priority;
      if (note) params.note = note;
      if (request.reviewBasis) params.review_basis = request.reviewBasis;
      break;
    case 'resolve': {
      const decision: GateDecisionOutcome = request.decision ?? 'cancel';
      const gateParams: Record<string, unknown> = { goal_id: request.goalId, todo_id: request.todoId, decision };
      if (agentId) gateParams.agent_id = agentId;
      if (note) gateParams.note = note;
      return { action_kind: 'gate.resolve', normalized_parameters: gateParams };
    }
    case 'run_now': {
      const monitorParams: Record<string, unknown> = {
        goal_id: request.goalId,
        todo_id: request.todoId,
        operation: 'run_now',
      };
      if (agentId) monitorParams.agent_id = agentId;
      return { action_kind: 'monitor.update', normalized_parameters: monitorParams };
    }
  }
  return { action_kind: 'todo.update', normalized_parameters: params };
}
