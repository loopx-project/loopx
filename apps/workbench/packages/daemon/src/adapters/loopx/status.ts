import { goalQuota } from './goal-progress.js';
import { execFile } from 'node:child_process';

/** What the Goal bar and the per-turn context need from `loopx status`, never more than the core said. */
export interface GoalState {
  goalId: string;
  title: string;
  status: string;
  summary?: string;
  waitingOn?: string;
  activation?: string;
  agentTodos: TodoGroup;
  userTodos: TodoGroup;
  updatedAt?: string;
  quota?: ReturnType<typeof goalQuota>;
  acceptanceObservation?: Record<string, unknown>;
}
export interface TodoGroup {
  total: number;
  open: number;
  items: { id: string; text: string; status: string }[];
  /** False when the core listed fewer items than it counted. */
  complete: boolean;
}

export interface LoopxCli {
  /** argv prefix, e.g. ['loopx'] or ['python3', '-m', 'loopx.cli'] */
  command: string[];
  cwd?: string;
  registry?: string;
  runtimeRoot?: string;
}

export function cliSourceArgs(cli: LoopxCli): string[] {
  const option = (flag: string, value: string) => value.startsWith('-') ? [`${flag}=${value}`] : [flag, value];
  return [
    ...(cli.registry ? option('--registry', cli.registry) : []),
    ...(cli.runtimeRoot ? option('--runtime-root', cli.runtimeRoot) : []),
  ];
}

export class ControllerProfileContextConflict extends Error {
  static readonly code = 'codex_role_context_strategy_incompatible';
}

export const OAR_MANAGED_WORKBENCH_RUNTIMES = {
  claude: 'claude',
  pi: 'pi',
  opencode: 'opencode',
  agy: 'antigravity',
} as const;
export type OarManagedWorkbenchRuntime =
  (typeof OAR_MANAGED_WORKBENCH_RUNTIMES)[keyof typeof OAR_MANAGED_WORKBENCH_RUNTIMES];

export function oarRuntimeForAdapter(adapterId: string): OarManagedWorkbenchRuntime | null {
  return (OAR_MANAGED_WORKBENCH_RUNTIMES as Record<string, OarManagedWorkbenchRuntime | undefined>)[adapterId] ?? null;
}

export type ControllerProfileInput = {
  goalId: string; agentId: string; project: string; workspace: string; deadline: number; contextStrategy?: 'off';
  oarRuntime?: OarManagedWorkbenchRuntime;
} & ({ validator: string; todoId?: never; instance?: never } | { todoId: string; instance: string; validator?: never });

export function roleArguments(input: ControllerProfileInput) {
  const hostArgs = input.oarRuntime
    ? ['--host', 'oar', '--oar-runtime', input.oarRuntime]
    : ['--host', 'codex-cli', '--codex-controller-worker-preview', input.workspace, '--codex-sandbox', 'workspace-write'];
  return ['--goal-id', input.goalId, '--agent-id', input.agentId, '--project', input.project,
    ...hostArgs, '--timeout-seconds', String(input.deadline),
    ...(input.todoId === undefined ? ['--validation-command-json', JSON.stringify([input.validator])]
      : ['--todo-id', input.todoId, '--turn-instance-id', input.instance, '--validation-from-task']),
    ...(input.contextStrategy === 'off' ? ['--context-strategy-mode', 'off'] : [])];
}

function hasNoTurnEffects(effects?: Record<string, unknown>): boolean {
  return effects?.host_invoked === false && effects.state_written === false
    && effects.quota_spent === false && effects.scheduler_acknowledged === false;
}

export interface ControllerEffectiveLaunchConfig {
  schemaVersion: 'loopx_effective_launch_config_v0';
  startupFingerprint: string | null;
  startupFingerprintShort: string | null;
  fold: {
    configuredMode: 'off' | 'high_watermark';
    effectiveMode: 'keep_raw' | 'high_watermark';
    source: string;
    hostId: string | null;
    hostTier: string | null;
    hostSupportsFold: boolean;
    keepRawFallback: boolean;
    fallbackReason: 'fold_disabled' | 'host_unsupported' | null;
    highWatermarkRatio: number | null;
    highWatermarkTokens: number | null;
  };
  workspaceIsolation: {
    mode: 'git_worktree' | 'non_git_degraded';
    rollbackSafe: boolean;
    nonGitDegraded: boolean;
  };
}

function parseEffectiveLaunchConfig(raw: unknown): ControllerEffectiveLaunchConfig | undefined {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined;
  const obj = raw as Record<string, unknown>;
  if (obj.schema_version !== 'loopx_effective_launch_config_v0') return undefined;
  const fold = obj.fold && typeof obj.fold === 'object' && !Array.isArray(obj.fold)
    ? obj.fold as Record<string, unknown> : null;
  const ws = obj.workspace_isolation && typeof obj.workspace_isolation === 'object' && !Array.isArray(obj.workspace_isolation)
    ? obj.workspace_isolation as Record<string, unknown> : null;
  if (!fold || !ws) return undefined;
  const configuredMode = fold.configured_mode === 'high_watermark' ? 'high_watermark'
    : fold.configured_mode === 'off' ? 'off' : null;
  const effectiveMode = fold.effective_mode === 'high_watermark' ? 'high_watermark'
    : fold.effective_mode === 'keep_raw' ? 'keep_raw' : null;
  const wsMode = ws.mode === 'git_worktree' ? 'git_worktree'
    : ws.mode === 'non_git_degraded' ? 'non_git_degraded' : null;
  if (!configuredMode || !effectiveMode || !wsMode
    || typeof fold.host_supports_fold !== 'boolean' || typeof fold.keep_raw_fallback !== 'boolean'
    || typeof ws.rollback_safe !== 'boolean' || typeof ws.non_git_degraded !== 'boolean') {
    return undefined;
  }
  const startupFingerprint = typeof obj.startup_fingerprint === 'string' && /^[a-f0-9]{64}$/.test(obj.startup_fingerprint)
    ? obj.startup_fingerprint : null;
  const startupFingerprintShort = typeof obj.startup_fingerprint_short === 'string' && /^[a-f0-9]{12}$/.test(obj.startup_fingerprint_short)
    ? obj.startup_fingerprint_short : (startupFingerprint ? startupFingerprint.slice(0, 12) : null);
  const fallbackReason = fold.fallback_reason === 'fold_disabled' || fold.fallback_reason === 'host_unsupported'
    ? fold.fallback_reason : null;
  return {
    schemaVersion: 'loopx_effective_launch_config_v0',
    startupFingerprint,
    startupFingerprintShort,
    fold: {
      configuredMode,
      effectiveMode,
      source: typeof fold.source === 'string' && fold.source.trim() ? fold.source.trim() : 'default',
      hostId: typeof fold.host_id === 'string' && fold.host_id.trim() ? fold.host_id.trim() : null,
      hostTier: typeof fold.host_tier === 'string' && fold.host_tier.trim() ? fold.host_tier.trim() : null,
      hostSupportsFold: fold.host_supports_fold,
      keepRawFallback: fold.keep_raw_fallback,
      fallbackReason,
      highWatermarkRatio: typeof fold.high_watermark_ratio === 'number' && Number.isFinite(fold.high_watermark_ratio)
        ? fold.high_watermark_ratio : null,
      highWatermarkTokens: typeof fold.high_watermark_tokens === 'number' && Number.isSafeInteger(fold.high_watermark_tokens)
        ? fold.high_watermark_tokens : null,
    },
    workspaceIsolation: {
      mode: wsMode,
      rollbackSafe: ws.rollback_safe,
      nonGitDegraded: ws.non_git_degraded,
    },
  };
}

export function previewControllerProfile(
  cli: LoopxCli, input: ControllerProfileInput, codexHome?: string,
): Promise<{
  iterationContext: 'fresh';
  operatorInput: boolean;
  workSelected: boolean;
  fingerprint?: string;
  effectiveLaunchConfig?: ControllerEffectiveLaunchConfig;
}> {
  if (!cli.registry) return Promise.reject(new Error('controller_profile_unavailable'));
  const [exe, ...prefix] = cli.command;
  const args = [...prefix, ...cliSourceArgs(cli), '--format', 'json', 'turn', 'run-once', ...roleArguments(input)];
  return new Promise((resolve, reject) => {
    execFile(exe, args, { cwd: cli.cwd, timeout: 20000, maxBuffer: 256 * 1024,
      env: { ...process.env, ...(codexHome ? { CODEX_HOME: codexHome } : {}), LOOPX_USAGE_PING: '0' } }, (err, stdout) => {
      try {
        const preview = JSON.parse(stdout);
        if (preview?.schema_version !== 'loopx_turn_execution_v0' || !hasNoTurnEffects(preview.effects)) {
          throw new Error('controller_profile_unavailable');
        }
        if (err && typeof err.code === 'number' && preview.mode === 'run_once' && preview.ok === false
          && preview.error_code === ControllerProfileContextConflict.code && input.contextStrategy === undefined) {
          return reject(new ControllerProfileContextConflict());
        }
        const config = preview.codex_role_configuration;
        const oarManaged = Boolean(input.oarRuntime);
        if (err || preview.ok !== true
          || preview.dry_run !== true || preview.status !== 'preview'
          || typeof preview.route?.would_invoke_host !== 'boolean') {
          throw new Error('controller_profile_unavailable');
        }
        if (oarManaged) {
          const previewHostKind = typeof preview.host === 'string' ? preview.host : preview.host?.kind;
          if (preview.route?.host !== 'oar' && previewHostKind !== 'oar') {
            throw new Error('controller_profile_unavailable');
          }
        } else if (
          config?.host !== 'codex-cli'
          || config.execution_mode !== 'isolated-headless' || config.iteration_context !== 'fresh'
          || typeof config.operator_input !== 'boolean'
        ) {
          throw new Error('controller_profile_unavailable');
        }
        const fingerprint = preview.role_launch_fingerprint;
        if (input.todoId && preview.route.would_invoke_host) {
          if (preview.route.selected_todo_id !== input.todoId) {
            throw new Error('controller_profile_unavailable');
          }
          if (!oarManaged && (typeof fingerprint !== 'string' || !/^[a-f0-9]{64}$/.test(fingerprint))) {
            throw new Error('controller_profile_unavailable');
          }
        }
        const effectiveLaunchConfig = parseEffectiveLaunchConfig(preview.effective_launch_config);
        resolve({
          iterationContext: 'fresh',
          operatorInput: oarManaged ? false : Boolean(config.operator_input),
          workSelected: preview.route.would_invoke_host,
          ...(input.todoId && preview.route.would_invoke_host && typeof fingerprint === 'string' ? { fingerprint } : {}),
          ...(effectiveLaunchConfig ? { effectiveLaunchConfig } : {}),
        });
      } catch {
        reject(new Error('controller_profile_unavailable'));
      }
    });
  });
}

export function startControllerRole(
  cli: LoopxCli, input: ControllerProfileInput, fingerprint: string, codexHome?: string,
): Promise<'review_changed' | null> {
  if (!cli.registry) return Promise.reject(new Error('controller_profile_unavailable'));
  const [exe, ...prefix] = cli.command;
  const args = [...prefix, ...cliSourceArgs(cli), '--format', 'json', 'turn', 'run-once',
    ...roleArguments(input),
    ...(fingerprint ? ['--expect-role-launch-fingerprint', fingerprint] : []),
    '--execute'];
  return new Promise((resolve, reject) => {
    execFile(exe, args, { cwd: cli.cwd, maxBuffer: 512 * 1024,
      env: { ...process.env, ...(codexHome ? { CODEX_HOME: codexHome } : {}), LOOPX_USAGE_PING: '0' } },
    (error, stdout) => {
      if (!error) return resolve(null);
      if (error.code === 1) {
        try {
          const reply = JSON.parse(stdout);
          if (reply?.schema_version === 'loopx_turn_execution_v0' && reply.mode === 'run_once'
            && reply.ok === false && reply.error_code === 'codex_role_review_changed'
            && reply.effects_scope === 'current_invocation' && hasNoTurnEffects(reply.effects)) {
            return resolve('review_changed');
          }
        } catch { /* An unknown response still needs journal readback. */ }
      }
      reject(error);
    });
  });
}

export function readControllerLaunch(cli: LoopxCli, input: ControllerProfileInput) {
  if (!cli.registry || !input.instance) return Promise.resolve(null);
  const [exe, ...prefix] = cli.command;
  return new Promise<{ turnKey: string; status: string } | null>(resolve => {
    execFile(exe, [...prefix, ...cliSourceArgs(cli), '--format', 'json', 'turn', 'inspect-journal',
      '--goal-id', input.goalId, '--agent-id', input.agentId, '--turn-instance-id', input.instance!],
    { cwd: cli.cwd, timeout: 10000, maxBuffer: 512 * 1024, env: { ...process.env, LOOPX_USAGE_PING: '0' } },
    (error, stdout) => {
      if (error) return resolve(null);
      try {
        const reply = JSON.parse(stdout);
        const address = reply.turn_address;
        if (reply.schema_version === 'loopx_turn_journal_inspection_v1' && reply.ok === true
          && reply.journal_consistent === true && address?.goal_id === input.goalId
          && address.agent_id === input.agentId && address.turn_instance_id === input.instance
          && typeof address.turn_key === 'string' && /^sha256:[a-f0-9]{64}$/.test(address.turn_key)
          && ['in_progress', 'committed', 'stopped', 'failed'].includes(reply.journal_status)) {
          return resolve({ turnKey: address.turn_key, status: reply.journal_status });
        }
      } catch { /* No qualified readback yet. */ }
      resolve(null);
    });
  });
}

export function submitControllerInput(
  cli: LoopxCli, goalId: string, agentId: string, turnKey: string, controllerSessionId: string,
  input: { workerSequence: number; operationId: string; text: string },
) {
  if (!cli.registry) return Promise.reject(new Error('controller_input_unavailable'));
  const [exe, ...prefix] = cli.command;
  const args = [...prefix, ...cliSourceArgs(cli), '--format', 'json',
    'turn', 'submit-controller-input', '--goal-id', goalId, '--agent-id', agentId, '--turn-key', turnKey,
    '--match-codex-controller-session', controllerSessionId, '--worker-sequence', String(input.workerSequence),
    '--operation-id', input.operationId, '--execute'];
  return new Promise<{ operationId: string; workerSequence: number; queued: true; replayed: boolean }>((resolve, reject) => {
    const child = execFile(exe, args, {
      cwd: cli.cwd, timeout: 10000, maxBuffer: 128 * 1024, env: { ...process.env, LOOPX_USAGE_PING: '0' },
    }, (err, stdout) => {
      try {
        const receipt = JSON.parse(stdout);
        if (['controller_input_occupied', 'controller_input_worker_changed', 'controller_input_queue_full'].includes(receipt?.error_code)) {
          return reject(new Error(receipt.error_code));
        }
        if (err || receipt?.ok !== true || receipt.schema_version !== 'loopx_controller_input_v0'
          || receipt.turn_key !== turnKey || receipt.operation_id !== input.operationId
          || receipt.worker_sequence !== input.workerSequence || receipt.queued !== true
          || typeof receipt.replayed !== 'boolean') throw new Error('controller_input_unavailable');
        resolve({ operationId: input.operationId, workerSequence: input.workerSequence, queued: true, replayed: receipt.replayed });
      } catch {
        reject(new Error('controller_input_unavailable'));
      }
    });
    child.stdin?.on('error', () => {}); // The child result reports a failed handoff.
    child.stdin?.end(input.text, 'utf8');
  });
}

/** The original Turn's durable readback. An unobserved result carries no liveness claim. */
interface ControllerInput {
  operationId: string;
  workerSequence: number;
  dispatched: boolean;
  text?: string;
  answer?: string;
}

interface ControllerTurnReadback {
  goalId: string;
  agentId: string;
  turnKey: string;
  status: string;
  attempt: number;
  calls: { role: string; sequence: number; returned: boolean }[];
  configuration?: { iterationContext: 'fresh' | 'resume'; operatorInput: boolean };
  inputEnabled?: true;
  executionLost?: true;
  goalActivation?: { state: 'active' | 'stopped'; title: string; sourceFingerprint: string };
  input?: ControllerInput;
  inputs?: ControllerInput[];
  inputHasCapacity?: boolean;
}

/** A failed read alone does not tell us whether this installation supports that operation. */
function controllerReadbackUnsupported(cli: LoopxCli): Promise<boolean> {
  const [exe, ...prefix] = cli.command;
  return new Promise(resolve => {
    execFile(exe, [...prefix, '--format', 'json', 'commands'], {
      cwd: cli.cwd, timeout: 5000, maxBuffer: 256 * 1024, env: { ...process.env, LOOPX_USAGE_PING: '0' },
    }, (err, stdout) => {
      if (err) return resolve(false);
      try {
        const catalog = JSON.parse(stdout);
        resolve(catalog?.schema_version === 'loopx_command_reference_v0' && catalog.ok === true && Array.isArray(catalog.groups)
          && (catalog.features === undefined || catalog.features?.codex_controller_session_readback === false));
      } catch {
        resolve(false);
      }
    });
  });
}

export function readControllerTurn(
  cli: LoopxCli, controllerSessionId: string, subject?: ControllerTurnSubject,
  codexHome?: string,
) {
  if (!cli.registry) return Promise.reject(new Error('original_turn_unavailable'));
  const [exe, ...prefix] = cli.command;
  const args = [...prefix, ...cliSourceArgs(cli), '--format', 'json',
    'turn', 'inspect-journal',
    ...(subject ? ['--goal-id', subject.goalId, '--agent-id', subject.agentId,
      ...(subject.turnInstanceId === undefined ? ['--turn-key', subject.turnKey] : ['--turn-instance-id', subject.turnInstanceId])] : []),
    '--match-codex-controller-session', controllerSessionId];
  return new Promise<ControllerTurnReadback | null>((resolve, reject) => {
    execFile(exe, args, {
      cwd: cli.cwd, timeout: 10000, maxBuffer: 4 * 1024 * 1024,
      env: { ...process.env, ...(codexHome ? { CODEX_HOME: codexHome } : {}), LOOPX_USAGE_PING: '0' },
    }, (err, stdout) => {
      if (err) return reject(new Error('original_turn_unavailable'));
      try {
        const payload = JSON.parse(stdout);
        if (!subject && payload?.schema_version === 'loopx_turn_journal_inspection_v1'
            && payload.ok === true && payload.controller_turn === null) return resolve(null);
        const preview = payload?.codex_role_preview;
        if (payload?.schema_version !== 'loopx_turn_journal_inspection_v1' || payload.ok !== true
          || payload.journal_consistent !== true || typeof payload.journal_status !== 'string'
          || !Number.isSafeInteger(preview?.attempt) || !Array.isArray(preview.observed_roles)
          || !preview.observed_roles.includes('controller')) {
          throw new Error('original_turn_unavailable');
        }
        const calls = ['controller', 'worker'].flatMap(role => {
          const call = preview.native_calls?.[role];
          return Number.isSafeInteger(call?.sequence) && call.sequence > 0 && typeof call.returned === 'boolean'
            ? [{ role, sequence: call.sequence as number, returned: call.returned as boolean }] : [];
        });
        let turnKey = subject?.turnKey ?? payload.controller_turn?.turn_key;
        if (subject?.turnInstanceId !== undefined) {
          const address = payload.turn_address;
          if (address?.goal_id !== subject.goalId || address.agent_id !== subject.agentId
            || address.turn_instance_id !== subject.turnInstanceId) throw new Error('original_turn_unavailable');
          turnKey = address.turn_key;
        }
        const scope = { goalId: subject?.goalId ?? payload.controller_turn?.goal_id,
          agentId: subject?.agentId ?? payload.controller_turn?.agent_id, turnKey };
        if (typeof scope.goalId !== 'string' || typeof scope.agentId !== 'string' || typeof scope.turnKey !== 'string'
          || !/^sha256:[a-f0-9]{64}$/.test(scope.turnKey)) throw new Error('original_turn_unavailable');
        const projected: ControllerTurnReadback = { ...scope, status: payload.journal_status, attempt: preview.attempt, calls };
        const configuration = payload.codex_role_configuration;
        if (configuration?.host === 'codex-cli' && configuration.execution_mode === 'isolated-headless'
            && (configuration.iteration_context === 'fresh' || configuration.iteration_context === 'resume')
            && typeof configuration.operator_input === 'boolean') {
          projected.configuration = {
            iterationContext: configuration.iteration_context,
            operatorInput: configuration.operator_input,
          };
        }
        if (payload.controller_input_enabled === true) projected.inputEnabled = true;
        if (payload.controller_execution_lost === true) projected.executionLost = true;
        const activation = payload.controller_goal_activation;
        if ((activation?.state === 'active' || activation?.state === 'stopped') && typeof activation.title === 'string'
            && typeof activation.source_fingerprint === 'string' && /^[a-f0-9]{64}$/.test(activation.source_fingerprint)) {
          projected.goalActivation = { state: activation.state, title: activation.title, sourceFingerprint: activation.source_fingerprint };
        }
        const readInput = (input: Record<string, unknown>): ControllerInput => {
          if (typeof input?.operation_id !== 'string' || typeof input.worker_sequence !== 'number'
              || !Number.isSafeInteger(input.worker_sequence) || typeof input.dispatched !== 'boolean') {
            throw new Error('original_turn_unavailable');
          }
          return {
            operationId: input.operation_id, workerSequence: input.worker_sequence, dispatched: input.dispatched,
            ...(typeof input.text === 'string' ? { text: input.text } : {}),
            ...(typeof input.answer === 'string' ? { answer: input.answer } : {}),
          };
        };
        if (Array.isArray(payload.controller_inputs) && typeof payload.controller_input_has_capacity === 'boolean') {
          projected.inputs = payload.controller_inputs.map(readInput);
          projected.inputHasCapacity = payload.controller_input_has_capacity;
        }
        if (payload.controller_input) projected.input = readInput(payload.controller_input);
        resolve(projected);
      } catch {
        reject(new Error('original_turn_unavailable'));
      }
    });
  }).catch(async (error: unknown) => {
    if (!subject && await controllerReadbackUnsupported(cli)) return null;
    throw error;
  });
}

export type ControllerTurnSubject = { goalId: string; agentId: string } & (
  { turnKey: string; turnInstanceId?: never } | { turnInstanceId: string; turnKey?: never }
);

export function cliFromEnv(env: NodeJS.ProcessEnv = process.env): LoopxCli {
  const command = (env.LOOPX_WORKBENCH_LOOPX_CMD || env.LOOCHAT_LOOPX_CMD || 'loopx').split(/\s+/).filter(Boolean);
  const cwd = env.LOOPX_WORKBENCH_LOOPX_CWD || env.LOOCHAT_LOOPX_CWD;
  const registry = env.LOOPX_WORKBENCH_LOOPX_REGISTRY || env.LOOCHAT_LOOPX_REGISTRY;
  const runtimeRoot = env.LOOPX_WORKBENCH_LOOPX_RUNTIME_ROOT || env.LOOCHAT_LOOPX_RUNTIME_ROOT;
  return { command, ...(cwd ? { cwd } : {}), ...(registry ? { registry } : {}), ...(runtimeRoot ? { runtimeRoot } : {}) };
}

function group(todos: any): TodoGroup {
  const items = Array.isArray(todos?.items) ? todos.items.flatMap((t: any) =>
    typeof t?.todo_id === 'string' && typeof t?.text === 'string' ? [{ id: t.todo_id, text: t.text, status: typeof t.status === 'string' ? t.status : 'unknown' }] : []) : [];
  const total = Number.isInteger(todos?.total_count) ? todos.total_count : items.length;
  const open = Number.isInteger(todos?.open_count) ? todos.open_count : items.filter((t: { status: string }) => t.status === 'open').length;
  return { total, open, items, complete: items.length === total };
}

/** A registered Goal can lack attention details, notably while it is stopped. */
export class GoalStatusUnavailable extends Error {
  constructor(readonly goalTitle?: string, readonly stopped = false) { super('goal_status_unavailable'); }
}

/** Projects the `loopx status --goal-id` payload. A missing or foreign goal is an error, not a guess. */
export function projectGoalState(payload: any, goalId: string): GoalState {
  if (payload?.goal_filter !== goalId || !Array.isArray(payload?.attention_queue?.items)) throw new Error('invalid_status_scope');
  const goal = Array.isArray(payload.run_history?.goals) ? payload.run_history.goals.find((g: any) => g?.id === goalId) : undefined;
  if (goal && (goal.registry_member === false || goal.status === 'legacy-runtime')) throw new Error('goal_not_found');
  const row = payload.attention_queue.items.find((i: any) => i?.goal_id === goalId && i?.status !== 'status_collection_failed');
  if (!row) {
    if (goal?.registry_member === true) {
      const title = typeof goal.display_name === 'string' && goal.display_name.trim() ? goal.display_name : goalId;
      throw new GoalStatusUnavailable(title, goal.activation_state === 'stopped');
    }
    if (payload.attention_queue.items.some((i: any) => i?.goal_id === goalId)) throw new GoalStatusUnavailable();
    throw new Error('goal_not_found');
  }
  const channel = row.goal_channel_projection;
  const quota = goalQuota(row.quota ?? goal?.quota);
  return {
    goalId,
    title: channel?.display_name || goal?.display_name || goalId,
    ...(quota && { quota }),
    ...(goal?.acceptance_observation?.goal_id === goalId && { acceptanceObservation: goal.acceptance_observation }),
    status: typeof row.status === 'string' ? row.status : 'unknown',
    ...(typeof row.recommended_action === 'string' ? { summary: row.recommended_action } : {}),
    ...(typeof row.waiting_on === 'string' ? { waitingOn: row.waiting_on } : {}),
    ...(typeof row.activation_state === 'string' ? { activation: row.activation_state } : {}),
    agentTodos: group(row.agent_todos),
    userTodos: group(row.user_todos),
    ...(channel?.source_refs?.active_state_updated_at ? { updatedAt: channel.source_refs.active_state_updated_at } : {}),
  };
}

export function readGoalState(goalId: string, cli: LoopxCli = cliFromEnv(), timeoutMs = 20000): Promise<GoalState> {
  const [exe, ...prefix] = cli.command;
  const args = [...prefix, ...cliSourceArgs(cli), '--format', 'json', 'status', '--goal-id', goalId, '--limit', '1'];
  return new Promise((resolve, reject) => {
    execFile(exe, args, { cwd: cli.cwd, timeout: timeoutMs, maxBuffer: 8 * 1024 * 1024, env: { ...process.env, LOOPX_USAGE_PING: '0' } }, (err, stdout) => {
      // status may exit nonzero for unrelated contract warnings; only a valid scoped payload counts.
      try { resolve(projectGoalState(JSON.parse(stdout), goalId)); }
      catch (parse) { reject(err && !stdout ? new Error(`loopx_unavailable: ${err.message}`) : parse); }
    });
  });
}

/** One read at a time per goal, and a short memory: the bar and each turn ask in quick succession. */
export class GoalStateCache {
  private readonly entries = new Map<string, {
    at: number;
    value?: GoalState;
    pending?: Promise<GoalState>;
    refresh?: Promise<GoalState>;
    title?: string;
  }>();
  constructor(private readonly read: (goalId: string) => Promise<GoalState>, private readonly ttlMs = 10000, private readonly now = Date.now) {}

  syncTitle(goalId: string, title: string): void {
    const entry = this.entries.get(goalId);
    if (entry?.value) entry.value = { ...entry.value, title };
    // A CLI read already in flight must not reinstall the pre-rename title.
    if (entry?.pending) entry.title = title;
  }

  get(goalId: string, fresh = false): Promise<GoalState> {
    const entry = this.entries.get(goalId);
    if (entry?.pending) {
      if (!fresh) return entry.refresh ?? entry.pending;
      // A read started before a Stop cannot authorize a later join. Share one
      // follow-up even if the old read fails or another caller starts it first.
      const refresh = () => this.entries.get(goalId)?.pending ?? this.get(goalId, true);
      return entry.refresh ??= entry.pending.then(refresh, refresh);
    }
    if (!fresh && entry?.value && this.now() - entry.at < this.ttlMs) return Promise.resolve(entry.value);
    const pending = this.read(goalId).then((result) => {
      const title = this.entries.get(goalId)?.title;
      const value = title ? { ...result, title } : result;
      this.entries.set(goalId, { at: this.now(), value });
      return value;
    },
      (err) => { this.entries.delete(goalId); throw err; });
    this.entries.set(goalId, { at: entry?.at ?? 0, value: entry?.value, pending });
    return pending;
  }
}
