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
}

export function submitControllerInput(
  cli: LoopxCli, goalId: string, agentId: string, turnKey: string, controllerSessionId: string,
  input: { workerSequence: number; operationId: string; text: string },
) {
  if (!cli.registry) return Promise.reject(new Error('controller_input_unavailable'));
  const [exe, ...prefix] = cli.command;
  const args = [...prefix, '--registry', cli.registry, '--format', 'json',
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
  cli: LoopxCli, controllerSessionId: string, subject?: { goalId: string; agentId: string; turnKey: string },
  codexHome?: string,
) {
  if (!cli.registry) return Promise.reject(new Error('original_turn_unavailable'));
  const [exe, ...prefix] = cli.command;
  const args = [...prefix, '--registry', cli.registry, '--format', 'json',
    'turn', 'inspect-journal',
    ...(subject ? ['--goal-id', subject.goalId, '--agent-id', subject.agentId, '--turn-key', subject.turnKey] : []),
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
        const scope = subject ?? { goalId: payload.controller_turn?.goal_id,
          agentId: payload.controller_turn?.agent_id, turnKey: payload.controller_turn?.turn_key };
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

export function cliFromEnv(env: NodeJS.ProcessEnv = process.env): LoopxCli {
  const command = (env.LOOPX_WORKBENCH_LOOPX_CMD || env.LOOCHAT_LOOPX_CMD || 'loopx').split(/\s+/).filter(Boolean);
  const cwd = env.LOOPX_WORKBENCH_LOOPX_CWD || env.LOOCHAT_LOOPX_CWD;
  const registry = env.LOOPX_WORKBENCH_LOOPX_REGISTRY || env.LOOCHAT_LOOPX_REGISTRY;
  return { command, ...(cwd ? { cwd } : {}), ...(registry ? { registry } : {}) };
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
  constructor(readonly goalTitle?: string) { super('goal_status_unavailable'); }
}

/** Projects the `loopx status --goal-id` payload. A missing or foreign goal is an error, not a guess. */
export function projectGoalState(payload: any, goalId: string): GoalState {
  if (payload?.goal_filter !== goalId || !Array.isArray(payload?.attention_queue?.items)) throw new Error('invalid_status_scope');
  const goal = Array.isArray(payload.run_history?.goals) ? payload.run_history.goals.find((g: any) => g?.id === goalId) : undefined;
  if (goal && (goal.registry_member === false || goal.status === 'legacy-runtime')) throw new Error('goal_not_found');
  const row = payload.attention_queue.items.find((i: any) => i?.goal_id === goalId && i?.status !== 'status_collection_failed');
  if (!row) {
    if (goal?.registry_member === true) throw new GoalStatusUnavailable(typeof goal.display_name === 'string' && goal.display_name.trim() ? goal.display_name : goalId);
    if (payload.attention_queue.items.some((i: any) => i?.goal_id === goalId)) throw new GoalStatusUnavailable();
    throw new Error('goal_not_found');
  }
  const channel = row.goal_channel_projection;
  return {
    goalId,
    title: channel?.display_name || goalId,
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
  const args = [...prefix, ...(cli.registry ? ['--registry', cli.registry] : []), '--format', 'json', 'status', '--goal-id', goalId, '--limit', '1'];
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
  private readonly entries = new Map<string, { at: number; value?: GoalState; pending?: Promise<GoalState> }>();
  constructor(private readonly read: (goalId: string) => Promise<GoalState>, private readonly ttlMs = 10000, private readonly now = Date.now) {}

  get(goalId: string, fresh = false): Promise<GoalState> {
    const entry = this.entries.get(goalId);
    if (entry?.pending) return entry.pending;
    if (!fresh && entry?.value && this.now() - entry.at < this.ttlMs) return Promise.resolve(entry.value);
    const pending = this.read(goalId).then((value) => { this.entries.set(goalId, { at: this.now(), value }); return value; },
      (err) => { this.entries.delete(goalId); throw err; });
    this.entries.set(goalId, { at: entry?.at ?? 0, value: entry?.value, pending });
    return pending;
  }
}
