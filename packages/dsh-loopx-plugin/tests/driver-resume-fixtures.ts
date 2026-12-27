import { execFile, spawnSync } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { existsSync, readdirSync, statSync } from 'node:fs'
import { readFile } from 'node:fs/promises'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { promisify } from 'node:util'
import type { Agent, AgentStatus } from '@deepseek-ai/dsh-agent'
import { SessionSeq } from '@deepseek-ai/dsh-session'
import type { SessionEvent, SessionId, UserMessage } from '@deepseek-ai/dsh-session'
import type { FileRunner } from '../src/cli.ts'

const execFileAsync = promisify(execFile)
const PACKAGE_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const BUILT_DRIVER_PATH = join(PACKAGE_ROOT, 'lib', 'driver.js')

export const GOAL_ID = 'goal-diag-resume'
export const AGENT_ID = 'agent-diag-resume'
export const UNVERIFIED_PAUSE_SYMBOL = Symbol.for('loopx.dsh.unverified-error-pause.v1')

export interface TestSessionFixture {
  readonly agent: Agent
  readonly session: Agent['session']
  readonly nextTurn: UserMessage[]
  readonly nextStep: UserMessage[]
  appendEvent(event: SessionEvent): void
  setStatus(status: AgentStatus): void
}

export function makeSkillInvocationEvent(seq = 1): SessionEvent {
  return {
    type: 'user/message',
    seq: SessionSeq(seq),
    time: 1,
    data: {
      id: randomUUID(),
      role: 'user',
      content: [{ type: 'text', text: 'Loaded loopx.' }],
      source: { kind: 'skill-invocation', name: 'loopx', form: 'instructions' },
    },
  } as unknown as SessionEvent
}

export function makeUserEvent(seq: number, text = 'continue'): SessionEvent {
  return {
    type: 'user/message',
    seq: SessionSeq(seq),
    time: seq,
    data: {
      id: randomUUID(),
      role: 'user',
      content: [{ type: 'text', text }],
      source: { kind: 'user' },
    },
  } as unknown as SessionEvent
}

export function makeTurnEndEvent(
  seq: number,
  reason: 'completed' | 'aborted' | 'max-tokens' | 'error',
): SessionEvent {
  return {
    type: 'turn/end',
    seq: SessionSeq(seq),
    time: seq,
    data: {
      turn: 0,
      reason: { kind: reason },
    },
  } as unknown as SessionEvent
}

export function makeGoalChangeEvent(seq: number, phase: 'active' | 'paused'): SessionEvent {
  return {
    type: 'goal/change',
    seq: SessionSeq(seq),
    time: seq,
    data: {
      goal: { phase },
    },
  } as unknown as SessionEvent
}

export function makeTestAgent(
  id: string,
  options: {
    readonly cwd?: string
    readonly headerId?: string
    readonly origin?: string
    readonly events?: SessionEvent[]
    readonly status?: AgentStatus
  } = {},
): TestSessionFixture {
  const nextTurn: UserMessage[] = []
  const nextStep: UserMessage[] = []
  let status: AgentStatus = options.status ?? 'idle'
  const sessionEvents: SessionEvent[] = [...(options.events ?? [])]
  const session = {
    id: id as SessionId,
    header: {
      version: 0,
      id: (options.headerId ?? id) as SessionId,
      createdAt: 1,
      cwd: options.cwd ?? '/fixture/project',
      seedLength: 0,
      ...(options.origin !== undefined ? { origin: options.origin } : {}),
    },
    snapshotEvents: () => [...sessionEvents],
    surface: { nodes: [] as never[] },
  } as unknown as Agent['session']

  const inbox = {
    nextTurn,
    nextStep,
    get hasPending() { return nextTurn.length > 0 || nextStep.length > 0 },
    remove(messageId: UserMessage['id']) {
      for (const queue of [nextStep, nextTurn]) {
        const index = queue.findIndex(item => item.id === messageId)
        if (index >= 0) {
          queue.splice(index, 1)
          return true
        }
      }
      return false
    },
  }

  const agent = {
    id: id as SessionId,
    options: {},
    session,
    inbox,
    get status() { return status },
    followup(message: UserMessage) { nextTurn.push(message) },
    send(message: UserMessage, queue: 'next-step' | 'next-turn' = 'next-turn') {
      if (queue === 'next-step') nextStep.push(message)
      else nextTurn.push(message)
    },
    cancel() {},
    whenIdle: () => Promise.resolve(),
    runMaintenance<T>(operation: (signal: AbortSignal) => Promise<T>): Promise<T> {
      return operation(new AbortController().signal)
    },
  } as unknown as Agent

  return {
    agent,
    session,
    nextTurn,
    nextStep,
    appendEvent(event) { sessionEvents.push(event) },
    setStatus(nextStatus) { status = nextStatus },
  }
}

export function makeRunner(options: {
  readonly shouldRun?: boolean
  readonly bindingStatus?: (threadId: string, callIndex: number) => 'bound' | 'missing' | 'changed'
  readonly lifecycleState?: (goalId: string) => 'active' | 'stopped' | 'fault'
} = {}): FileRunner {
  const bindingCalls = new Map<string, number>()
  return async (_file, args) => {
    if (args.at(-1) === '--version') {
      return { exitCode: 0, stdout: 'loopx 2.4.0\n', stderr: '' }
    }
    if (args.includes('resolve-agent-thread')) {
      const threadId = args[args.indexOf('--thread-id') + 1] ?? ''
      const seen = bindingCalls.get(threadId) ?? 0
      bindingCalls.set(threadId, seen + 1)
      const mode = options.bindingStatus?.(threadId, seen) ?? 'bound'
      if (mode === 'missing') {
        return {
          exitCode: 0,
          stdout: JSON.stringify({
            schema_version: 'loopx_thread_agent_binding_resolution_v0',
            ok: true,
            status: 'missing',
            host_surface: 'deepseek-harness-native',
            thread_id: threadId,
            goal_id: null,
            agent_id: null,
            matches: [],
          }),
          stderr: '',
        }
      }
      const boundAgent = mode === 'changed' ? `${AGENT_ID}-other` : AGENT_ID
      return {
        exitCode: 0,
        stdout: JSON.stringify({
          schema_version: 'loopx_thread_agent_binding_resolution_v0',
          ok: true,
          status: 'bound',
          host_surface: 'deepseek-harness-native',
          thread_id: threadId,
          goal_id: GOAL_ID,
          agent_id: boundAgent,
          matches: [{ goal_id: GOAL_ID, agent_id: boundAgent }],
        }),
        stderr: '',
      }
    }
    if (args.includes('goal-lifecycle')) {
      const goalId = args[args.indexOf('--goal-id') + 1] ?? GOAL_ID
      const state = options.lifecycleState?.(goalId) ?? 'active'
      if (state === 'fault') {
        return { exitCode: 1, stdout: '', stderr: 'lifecycle unavailable' }
      }
      return {
        exitCode: 0,
        stdout: JSON.stringify({
          schema_version: 'loopx_goal_activation_transition_v1',
          goal_id: goalId,
          ok: true,
          dry_run: true,
          execute: false,
          written: false,
          partial_write: false,
          before_state: state,
          after_state: 'stopped',
          changed: state === 'active',
          readback: {
            schema_version: 'loopx_goal_activation_readback_v1',
            status: state === 'active' ? 'not_executed' : 'not_required',
            verified: state === 'stopped',
          },
        }),
        stderr: '',
      }
    }
    if (args.includes('quota') && args.includes('should-run')) {
      const turnInstanceId = args[args.indexOf('--turn-instance-id') + 1] ?? 'turn-1'
      const shouldRun = options.shouldRun ?? true
      return {
        exitCode: shouldRun ? 0 : 1,
        stdout: JSON.stringify({
          ok: true,
          mode: 'should-run',
          goal_id: GOAL_ID,
          should_run: shouldRun,
          effective_action: shouldRun ? 'run_next_turn' : 'wait_for_human',
          agent_identity: {
            agent_id: AGENT_ID,
            registered: true,
          },
          ...(shouldRun
            ? {
                heartbeat_receipt: {
                  schema_version: 'heartbeat_quota_receipt_v0',
                  turn_instance_id: turnInstanceId,
                  status: 'committed',
                },
                scheduler_hint: { action: 'run_now' },
              }
            : {
                scheduler_hint: {
                  action: 'stop_until_explicit_resume',
                  unchanged_poll: { local_scheduler: 'stop' },
                },
              }),
        }),
        stderr: '',
      }
    }
    if (args.includes('heartbeat-prompt')) {
      const turnInstanceId = args[args.indexOf('--turn-instance-id') + 1] ?? 'turn-1'
      return {
        exitCode: 0,
        stdout: JSON.stringify({
          ok: true,
          schema_version: 'heartbeat_agent_input_v1',
          goal_id: GOAL_ID,
          agent_id: AGENT_ID,
          turn_instance_id: turnInstanceId,
          task_body: `LOOPX_TURN=${turnInstanceId}\nAdvance the active Todo.`,
        }),
        stderr: '',
      }
    }
    throw new Error(`Unexpected CLI args: ${args.join(' ')}`)
  }
}

export async function readDiagnosticRecords(home: string): Promise<Record<string, unknown>[]> {
  const raw = await readFile(join(home, 'logs', 'dsh-loopx-driver.jsonl'), 'utf8')
  return raw.trim().split('\n').filter(Boolean).map(line => JSON.parse(line) as Record<string, unknown>)
}

export async function waitFor(predicate: () => boolean): Promise<void> {
  for (let attempt = 0; attempt < 200; attempt += 1) {
    if (predicate()) return
    await new Promise<void>(resolvePromise => setTimeout(resolvePromise, 5))
  }
  throw new Error('condition was not reached')
}

export function clearInProcessUnverifiedPauseLatch(): void {
  const latchHost = globalThis as typeof globalThis & {
    [UNVERIFIED_PAUSE_SYMBOL]?: Map<string, unknown>
  }
  latchHost[UNVERIFIED_PAUSE_SYMBOL]?.clear()
}

function newestMtimeMs(dir: string): number {
  let newest = 0
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name)
    if (entry.isDirectory()) {
      newest = Math.max(newest, newestMtimeMs(full))
    } else if (entry.isFile()) {
      newest = Math.max(newest, statSync(full).mtimeMs)
    }
  }
  return newest
}

export function ensureBuiltDriverModuleUrl(): string {
  const srcRoot = join(PACKAGE_ROOT, 'src')
  const needsBuild = !existsSync(BUILT_DRIVER_PATH)
    || statSync(BUILT_DRIVER_PATH).mtimeMs < newestMtimeMs(srcRoot)
  if (needsBuild) {
    const result = spawnSync(process.execPath, [join(PACKAGE_ROOT, 'scripts', 'build.mjs')], {
      cwd: PACKAGE_ROOT,
      encoding: 'utf8',
      stdio: 'pipe',
    })
    if (result.status !== 0) {
      throw new Error(`Failed to build lib/driver.js:\n${result.stderr || result.stdout}`)
    }
  }
  return pathToFileURL(BUILT_DRIVER_PATH).href
}

export async function runChildColdResume(
  homeDir: string,
  sessionId: string,
  driverModuleUrl: string,
): Promise<string[]> {
  const script = `
    import { LoopXContinuationDriver } from ${JSON.stringify(driverModuleUrl)};
    const home = ${JSON.stringify(homeDir)};
    const sessionId = ${JSON.stringify(sessionId)};
    const session = {
      id: sessionId,
      header: { version: 0, id: sessionId, createdAt: 1, cwd: '/fixture/project', seedLength: 0 },
      snapshotEvents: () => [
        { type: 'user/message', seq: 1, time: 1, data: { id: 'm1', role: 'user', content: [{ type: 'text', text: 'Loaded loopx.' }], source: { kind: 'skill-invocation', name: 'loopx', form: 'instructions' } } },
        { type: 'turn/end', seq: 2, time: 2, data: { turn: 0, reason: { kind: 'completed' } } },
      ],
      surface: { nodes: [] },
    };
    const resolved = [];
    const runner = async (_file, args) => {
      if (args.at(-1) === '--version') return { exitCode: 0, stdout: 'loopx 2.4.0\\n', stderr: '' };
      if (args.includes('resolve-agent-thread')) {
        return { exitCode: 0, stdout: JSON.stringify({ schema_version: 'loopx_thread_agent_binding_resolution_v0', ok: true, status: 'bound', host_surface: 'deepseek-harness-native', thread_id: sessionId, goal_id: 'g1', agent_id: 'a1', matches: [{ goal_id: 'g1', agent_id: 'a1' }] }), stderr: '' };
      }
      if (args.includes('goal-lifecycle')) {
        return { exitCode: 0, stdout: JSON.stringify({ schema_version: 'loopx_goal_activation_transition_v1', goal_id: 'g1', ok: true, dry_run: true, execute: false, written: false, partial_write: false, before_state: 'active', after_state: 'stopped', changed: true, readback: { schema_version: 'loopx_goal_activation_readback_v1', status: 'not_executed', verified: false } }), stderr: '' };
      }
      throw new Error('unexpected args: ' + args.join(' '));
    };
    const driver = new LoopXContinuationDriver({ isLiveAgent: () => false, errorPauseHome: home, diagnosticHome: home, runner, retryDelaysMs: [0, 0] });
    await driver.resumePersistedSessions(
      {
        async listSessions() { return [{ header: session.header, persisted: true }]; },
        async inspectSession(_id, inspect) { return inspect(session); },
      },
      {
        async resolveAgent(id) { resolved.push(String(id)); return { agent: { id, session } }; },
      },
      () => false,
      new AbortController().signal,
    );
    await driver.dispose();
    process.stdout.write(JSON.stringify(resolved));
  `
  const { stdout } = await execFileAsync(process.execPath, [
    '--no-warnings',
    '--input-type=module',
    '-e',
    script,
  ])
  return JSON.parse(stdout) as string[]
}
