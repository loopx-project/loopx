import { delimiter, resolve } from 'node:path';
import type { MemoryDocument, MemoryIndex } from '@calli/extension-api';
import type { ImageInput } from '../attachments.js';
import type { EmittedEvent, StoredEvent } from '../events.js';
import type { GoalControl, GoalSnapshot } from './native-goal.js';
import type { VoiceContext, VoiceTransport } from '../voice-sessions.js';
import type { ObservedHostSubagent } from '../subagent-tool.js';

/** What the user sent in one turn. `text` may be empty when there are images. */
export interface TurnInput {
  text: string;
  images: ImageInput[];
}

export type WorkMode = 'execute' | 'plan';
export interface UserQuestion {
  id: string;
  question: string;
  header?: string;
  options: Array<{ value: string; label: string; description?: string }>;
  multiple?: boolean;
  freeText?: boolean;
  /** Schema field that receives custom text instead of enum selections. */
  customFieldId?: string;
  /** Original JSON Schema type; absent on native lists and old split events. */
  schemaType?: 'string' | 'array' | 'boolean';
  required?: boolean;
}
export interface UserInputRequest {
  /** Native request identity, used to coalesce reannouncements and cancellations. */
  id?: string;
  title: string;
  kind?: 'question' | 'plan';
  plan?: string;
  questions: UserQuestion[];
  /**
   * Nothing is really being asked: the decision this carries has already been made on the user's
   * behalf by their settings (full access approves a plan gate itself). The request is recorded in
   * the thread like any other — the plan stays readable — but no sheet ever waits for a person.
   */
  auto?: UserInputAnswer;
}
export type UserInputAnswer = { answers: Record<string, string[]> } | { cancelled: true };

export interface PermissionOption {
  optionId: string;
  name: string;
  /** ACP-style kind: allow_once | allow_always | reject_once | reject_always */
  kind: string;
}

export interface ApprovalRequest {
  /** Ends the card when the native request loses its turn or tool call. */
  signal?: AbortSignal;
  title: string;
  options: PermissionOption[];
  /** Raw tool-call payload from the agent, shown to the user as-is. */
  toolCall: Record<string, unknown>;
}

export type ApprovalDecision = { optionId: string } | { cancelled: true };

/**
 * Session-level callbacks for turns the agent starts by itself, such as a voice conversation
 * dispatching work. They live for the whole session: a prompted turn finishing never clears them,
 * and they never claim the prompted-turn queue.
 */
export interface SessionHooks {
  /**
   * The agent began a turn nobody prompted. Returns the hooks that turn runs with. `background`
   * marks work the agent took up on its own, such as a finished background task, not speech.
   */
  turnStarted(nativeTurnId: string, opts?: { background?: boolean }): TurnHooks;
  /** That turn ended, in the adapter's own stop-reason vocabulary. */
  turnFinished(nativeTurnId: string, result: { stopReason: string; error?: string }): void;
}

/** Callbacks an adapter uses while a turn is running. */
export interface TurnHooks {
  emit(event: EmittedEvent): void;
  requestApproval(req: ApprovalRequest): Promise<ApprovalDecision>;
  requestInput?(req: UserInputRequest): Promise<UserInputAnswer>;
  cancelInput?(nativeId: string): void;
}

export interface TurnResult {
  stopReason: 'end_turn' | 'cancelled' | 'error' | string;
  error?: string;
  /**
   * Set for errors the UI can explain better than a raw message.
   * `permission_refused`: the agent could not ask for approval, so it refused `refused` and stopped.
   */
  errorCode?: 'permission_refused';
  refused?: string[];
}

/** Public display fields shared with the Core Chat OAR status response. */
export interface OarSessionObservation {
  kind: 'idle' | 'running';
  phase?: 'waiting_model' | 'thinking' | 'responding' | 'compacting' | 'tool';
  last_outcome?: 'completed' | 'aborted' | 'failed';
  context_percent?: number;
  model?: string;
  effort?: string;
  persistence_degraded?: true;
  failed_record_count?: number;
}

/** A live agent session bound to one thread. */
export interface AgentSession {
  /** Stable id on the agent side, used to resume the session after a restart. */
  readonly agentSessionId: string;
  /** Reads the already-open session without creating, resuming or prompting a runtime. */
  oarStatus?(): OarSessionObservation | null | Promise<OarSessionObservation | null>;
  /** Changes the permission level of a live session. Only called when the adapter lists modes. */
  setPermissionMode?(mode: PermissionMode): Promise<void>;
  setWorkMode?(mode: WorkMode): Promise<void>;
  setSpeed?(speed: string | null): Promise<boolean>;
  /** Returns true if the change applied to the live session; false means the session must restart. */
  setModel?(model: string): Promise<boolean>;
  /** Returns true if the change applied to the live session; false means the session must restart. */
  setEffort?(effort: EffortLevel): Promise<boolean>;
  prompt(input: TurnInput, hooks: TurnHooks): Promise<TurnResult>;
  /** Let native continuations yield to Workbench-owned delivery. Carries no message content. */
  setQueuedInput?(pending: boolean): void;
  /** Submit text and/or validated images to the live turn. Undefined means nothing was sent. */
  steer?(input: TurnInput): Promise<void> | undefined;
  /** A detached child still owns work, even after its foreground reply ended. */
  readonly hasParkedChild?: boolean;
  /** Only the exact, detached schedule wait. Cancellation must be acknowledged by its host. */
  readonly parkedSchedule?: { cancel: () => Promise<boolean> };
  /** Native controls that can run without queueing behind the current goal. */
  controlGoal?(action: GoalControl): Promise<string>;
  /** The native goal right now, for the goal card. Null when there is none. */
  goalState?(): Promise<GoalSnapshot | null>;
  /** Hooks for agent-initiated turns (voice). Set once per session; present only where the adapter implements them. */
  setSessionHooks?(hooks: SessionHooks): void;
  /**
   * A one-use native voice channel on this session's own connection. Null when the session's
   * process is gone: the caller refuses instead of respawning it silently.
   */
  voiceTransport?(context?: VoiceContext): VoiceTransport | null;
  /** Explicit Stop also disarms native continuation, even after host settlement. */
  cancel(options?: { stopContinuation?: boolean }): Promise<void>;
  close(): Promise<void>;
}

/**
 * Permission levels shared by the UI and the daemon. Each adapter maps these to its own modes.
 * - ask: every action that needs approval asks the user
 * - auto_edit: file edits are approved automatically, other actions still ask
 * - full_access: no approval prompts
 */
export const PERMISSION_MODES = ['ask', 'auto_edit', 'full_access'] as const;
export type PermissionMode = (typeof PERMISSION_MODES)[number];

/** Thinking effort, shared by the UI. Each adapter lists the subset it supports. */
export const EFFORT_LEVELS = ['off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'] as const;
export type EffortLevel = (typeof EFFORT_LEVELS)[number];

/** Where an agent looks for skills: a folder of skill folders (each with a SKILL.md). */
export interface SkillDir {
  /** Absolute path, resolved from the instance's own environment. */
  path: string;
  /** `personal` is the agent's own config dir; `shared` is the cross-agent `~/.agents/skills`. */
  scope: 'personal' | 'shared';
}

/** Runtime discovery may return useful entries while reporting an incomplete scan. */
export interface ReadOnlyInventory<T> {
  items: T[];
  partial: boolean;
}

/** A read-only skill reported by a runtime's own inventory, never treated as a writable directory. */
export interface ReadOnlySkillInfo {
  name: string;
  description: string;
  /** Optional file or directory path reported by the runtime (read-only). */
  path?: string;
  source?: string;
  scope?: 'builtin' | 'user' | 'project' | 'managed' | 'other';
  plugin?: string;
  enabled?: boolean;
  userInvocable?: boolean;
  disableModelInvocation?: boolean;
  observedAt?: string;
}

/**
 * An MCP server as the agent's own config states it. `config` is the server object exactly as it
 * stands there, so it can be shown, copied and reinstalled without the hub understanding every
 * field a given agent adds around `command`/`args`/`env` or `url`.
 */
export interface McpServerInfo {
  name: string;
  config: Record<string, unknown>;
  /** The config file the entry was read from, shown on the page. Empty or provenance label for read-only inventories. */
  sourcePath: string;
  /** True when reported by a runtime's read-only inventory without raw editable config files. */
  readOnly?: boolean;
}

/** A slash command the agent understands, shown when the user types "/" in the composer. */
export interface SlashCommand {
  /** Without the leading slash. */
  name: string;
  description: string;
  /** What to type after the command, as the agent describes it. */
  hint?: string;
  /** Set only when the agent says what the command is. Claude does not; pi does. */
  kind?: 'command' | 'prompt' | 'skill';
}

/** One window of a plan's usage, as the agent itself reports it. */
export interface QuotaWindow {
  /** Short chip label, such as "5H" or "7D". */
  label: string;
  /** What the window covers, when the agent splits by model group or model. */
  scope?: string;
  /** Exact model IDs covered by this scoped window; absent means the scope is unmapped. */
  modelIds?: string[];
  /** How much of the window is used, 0 to 100. */
  usedPercent: number;
  /** When the window resets, if the agent said so. ISO. */
  resetsAt?: string;
  /** How busy the model behind this window is right now; above 100 means overloaded. */
  loadPercent?: number;
}

/** Money left on a pay-as-you-go key, as the vendor states it; never turned into a percentage. */
export interface QuotaBalance {
  /** Whose balance: the provider or account behind it. */
  scope: string;
  /** The amount with its currency, as reported, such as "¥60.52". */
  amount: string;
  /** Exact model IDs billed from this balance; absent means unmapped. */
  modelIds?: string[];
}

/** Plan usage of an agent instance, read outside any session so nothing is left behind. */
export interface PlanQuota {
  windows: QuotaWindow[];
  /** Balances of keys billed per use, next to the plans' windows. */
  balances?: QuotaBalance[];
  /** An adapter's explanation of missing or limited quota data. */
  note?: string;
  /**
   * The subscription the account is on: `id` as the agent reports it, `label` as shown. Absent when
   * the agent does not say; never guessed.
   */
  plan?: { id: string; label: string };
  /** When the agent was last asked. ISO. */
  checkedAt: string;
}

export interface ModelOption {
  /** Value sent back when the user picks this model. */
  id: string;
  label: string;
  /** Short note from the agent, such as the concrete version behind an alias. */
  description?: string;
  /** What tells this model from another that carries the same label, such as a gateway's model ID. Left out when it adds nothing to the label. */
  fullName?: string;
  /** How busy this model is right now; above 100 means overloaded. */
  loadPercent?: number;
  /** Total queued requests when reported. Null means unavailable, not zero; absent means no queue metadata. */
  queueSize?: number | null;
  /** Observed request position, not total queue size. Zero means observed nonqueued; null means unknown/stale. */
  queuePosition?: number | null;
  /** Queue observation time in epoch milliseconds; absent when no valid observation exists. */
  queueObservedAt?: number;
  /** The upstream load query failed; distinguish a failed read from unreported metadata. */
  loadError?: boolean;
  /**
   * Thinking effort levels this model accepts. An empty list means the model has no effort setting.
   * Left out when the agent does not say, in which case the agent-wide list applies.
   */
  efforts?: EffortLevel[];
  /** Native speed tiers for this model. Missing or empty means no speed control. */
  speeds?: Array<{ id: string; label: string; description?: string; isFast?: boolean }>;
  /** False when the model cannot read images. Left out when the agent does not say. */
  images?: boolean;
  /**
   * For a model that cannot read images, how they reach it anyway, such as a tool that hands them to a
   * vision model. Images are then accepted for this model.
   */
  imagesVia?: string;
  /** The model the agent uses when the thread does not pick one. */
  isDefault?: boolean;
}

/** A conversation the agent has on record, whether or not the hub knows about it. */
export interface AgentSessionSummary {
  id: string;
  cwd: string;
  title: string;
  /** ISO time of the last activity, when the agent says. */
  updatedAt: string | null;
}

/** The whole prompt a conversation runs with, as the agent itself persisted it. */
export interface SystemPrompt {
  text: string;
  /** What was read, for a caption: the agent names its own shape ("Claude Code 会话文件"). */
  source: string;
}

/** One past exchange, in the shape a live turn would have produced. */
export interface HistoryTurn {
  text: string;
  images: ImageInput[];
  events: EmittedEvent[];
  /**
   * What forkSession needs to copy the conversation as it stood when this turn ended. Only from
   * adapters with capabilities.forkAt, and missing where the agent cannot stop a copy: an adapter
   * may leave it off the last turn, whose copy is the whole conversation anyway.
   */
  forkRef?: string;
  /**
   * What copying a conversation needs to stop *before* this turn: the new session holds what came
   * before it and none of it. Only where the agent can name that boundary (a user message it can
   * fork from, or a turn it can fork before); first turns have no earlier turn to borrow from.
   */
  forkBeforeRef?: string;
}

/** An account of an adapter that is already signed in on this host, ready to become an instance. */
export interface DiscoveredAccount {
  /** The account's login, as the agent itself reports it, to tell accounts apart. */
  email: string;
  /** Instance env that makes an adapter use this account. Built by the adapter, opaque to the UI. */
  env: Record<string, string>;
  /** The account an instance without its own env would use; the registry skips it when one exists. */
  isDefault?: boolean;
}

/** An existing native timer. It can only trigger a new admission check on its owner. */
export type NativeGoalOwner = { threadId: string; sessionId: string; cwd: string; goalId: string };

export type PausedGoal = { sessionKey: string; generation: number; goalId: string; agentId: string };

export interface NativeGoalWake {
  threadId: string;
  sessionKey: string;
  goalId: string;
  agentId: string;
  generation: number;
  dueAt: number;
}

export interface StartOptions {
  workbenchThreadId?: string;
  goalWake?: NativeGoalWake;
  /** Internal metadata probes must not take the shortcuts used to create a real conversation. */
  probe?: boolean;
  /** Native capability requested for an isolated LoopX tool job, absent on ordinary threads. */
  borrowedTool?: string;
  workMode?: WorkMode;
  onWorkMode?: (mode: WorkMode) => void;
  onSpeed?: (speed: string) => void;
  /** The native goal changed, or was cleared with null. */
  onGoal?: (goal: GoalSnapshot | null) => void;
  /** Ephemeral loopx-context connection context. Never persisted in agent configuration. */
  coordinationEnv?: Record<string, string>;
  cwd: string;
  /** Agent-side session id to resume, if the thread already has one. */
  resumeId?: string;
  /** Title to persist with a new native Goal conversation before publishing its id. */
  newSessionTitle?: string;
  /** A lazily created native conversation announced its id during a real prompt. */
  onSessionId?: (id: string) => void;
  /** Permission level for this session. Adapters without permission modes ignore it. */
  permissionMode?: PermissionMode;
  model?: string;
  effort?: EffortLevel;
  speed?: string | null;
}

export interface MemoryReader {
  /** Canonical identity used only inside the daemon to merge shared stores. */
  root(): Promise<string>;
  list(): Promise<MemoryIndex>;
  read(id: string): Promise<MemoryDocument>;
}

/** Compatibility information for an opt-in bridge that patches a private runtime copy. */
export interface StreamBridgeCapability {
  platform: string;
  temporaryMegabytes: number;
}

export type CliInstallGuide =
  | { name: string; install: string; verify: string; docs: string }
  | { name: string; configuredExecutable: string };

/** Only complete reads may settle children absent from the returned rows. */
export interface SubagentObservation {
  rows: ObservedHostSubagent[];
  complete: boolean;
}

/** Bounded, read-only transcript preview of one observed host subagent. */
export interface SubagentHistory {
  events: StoredEvent[];
  truncated: boolean;
  unavailable?: string;
}

export interface AgentAdapter {
  /** Why a discovered runtime cannot run in this host, distinct from a missing CLI. */
  readonly unavailableReason?: string;
  /** A detected CLI version that cannot run can still be diagnosed for updates. */
  readonly unsupportedVersion?: { readonly reason: string };
  /** Optional task capabilities exposed through LoopX's on-demand CLI. */
  readonly borrowedTools?: readonly import('./borrowed-tools.js').BorrowedTool[];
  readonly id: string;
  readonly label: string;
  /** The agent's mark: the path of a 24×24 drawing, filled with the even-odd rule. See icons.ts. */
  readonly icon?: string;
  /** Command or guide to install this agent when it is not yet on PATH. */
  readonly installGuide?: string;
  /** The session emits turn.phase(prompt_sent) itself, at the moment the prompt really leaves (after
   *  any preparation inside prompt). Otherwise the manager emits it just before calling prompt. */
  readonly reportsPromptSent?: boolean;
  readonly capabilities: {
    /** Priority input can be submitted directly to an active turn. */
    steering?: boolean;
    oarSessionStatus?: boolean;
    /** The adapter can inspect existing generated memory; this does not imply generation is enabled. */
    memory?: boolean;
    workModes?: readonly WorkMode[];
    speed?: boolean;
    /** Accepts runtime-only loopx-context CLI connection context. */
    coordination?: boolean;
    /** Changing model preserves the native conversation, including through a resumed process. */
    modelSwitch?: boolean;
    /** False when the native CLI has no model catalog; keep its defaults without a picker. */
    modelCatalog?: boolean;
    /** Installation guidance for the machine that owns the adapter. Commands are presentation only. */
    cliInstall?: CliInstallGuide;
    /** User-controlled experimental streaming bridge, not a native protocol capability. */
    streamBridge?: StreamBridgeCapability;
    resume: boolean;
    approvals: boolean;
    /** Permission levels this agent supports. Empty means the UI shows no permission picker. */
    permissionModes: readonly PermissionMode[];
    /** The level a new thread starts at when none is chosen. Without one, `auto_edit`. */
    defaultPermissionMode?: PermissionMode;
    /** Thinking effort levels this agent supports. Empty means the UI shows no effort picker. */
    effortLevels: readonly EffortLevel[];
    /** Whether a turn may carry images. A model can still opt out through ModelOption.images. */
    images: boolean;
    /** Whether the agent's own copy of a session can be removed when a thread is deleted for good. */
    deleteSession: boolean;
    /** Whether existing conversations can be listed and their history read, for importing. */
    history: boolean;
    /** Whether plan usage can be read outside a session, for the quota panel. */
    quota: boolean;
    /** Whether /compact can compress the current context. */
    compact?: boolean;
    /** Native goal controls supported while a turn is running. */
    goal?: { controls: readonly GoalControl[]; actions?: readonly ('set' | 'show' | 'pause' | 'resume' | 'clear')[]; /** The hub can follow the goal's state live, so the card replaces the menu commands. */
      live?: boolean };
    /** Whether a conversation can be copied into a new, independent one. */
    fork: boolean;
    /** Whether that copy can stop at an earlier turn instead of taking everything. Needs fork and history. */
    forkAt: boolean;
    /**
     * Whether an earlier user message can be edited and sent again, by copying the conversation up
     * to just before it. Needs forkAt; a turn whose boundary the agent cannot name is refused then.
     */
    editMessage?: boolean;
    /** Whether more accounts of this agent can be linked, each as its own instance with its own login. */
    multiAccount: boolean;
    /** Can create an independent account directory from this instance's configuration. */
    createAccount?: boolean;
    /** Whether that copy can go on in another directory, a new worktree of the same repository. Needs fork. */
    forkInto: boolean;
    /** Whether the whole prompt the model runs with can be read from the agent's session file. */
    systemPrompt?: boolean;
    /**
     * Whether the adapter implements native realtime voice sessions on a live session
     * (`voiceTransport`). This says the code exists; login and protocol support are probed live
     * per install (`realtimeSupport`) and per session start, never assumed from the name.
     */
    realtimeVoice?: boolean;
  };
  /** Effective setting, including this instance's environment and an inherited hub default. */
  readonly streamBridgeEnabled?: boolean;
  /**
   * Save the adapter-owned setting environment. Enabling never fails on an incompatible
   * installation; `incompatible` explains why turns will run without the bridge instead.
   */
  streamBridgeEnvironment?(enabled: boolean): Promise<{ environment: Record<string, string>; incompatible?: string }>;
  memoryReader?(): MemoryReader;
  /** Whether the agent can be started on this host. Refresh bypasses a cached installation result. */
  available(refresh?: boolean): Promise<boolean>;
  /** Read-only protocol probe; account authorization is checked again when voice starts. */
  realtimeSupport?(): Promise<{ supported: boolean; reason?: string; login?: 'ready' | 'required' }>;
  /** Models the user can pick from. A diagnostic can reuse its already checked installation. */
  models(refresh?: boolean, options?: { reuseInstallation?: boolean }): Promise<ModelOption[]>;
  /** A background catalog or capability probe changed the last published list. */
  onModelsChanged?: (models: ModelOption[]) => void;
  /** Plan usage observed in-band as the agent answers (Claude Code's rate_limit_event): free and
   *  fresher than any probe, so it feeds the between-turn quota decisions and the cache it reads. */
  onQuotaObserved?: (quota: PlanQuota) => void;
  /** Resolve deferred image capabilities before accepting an image attachment. */
  modelForImages?(model: string | null): Promise<ModelOption | undefined>;
  /** Read-only runtime identity; no prompt, login or config write. */
  diagnose?(): Promise<import('./diagnostics.js').RuntimeDiagnostic>;
  /**
   * Slash commands the agent reports. Project-level commands depend on the directory, so pass the
   * thread's cwd when there is one. May be empty until the agent has announced them.
   */
  commands(cwd?: string): Promise<SlashCommand[]>;
  /** The command that continues this session in a terminal, to be run from the thread's directory. */
  resumeCommand(agentSessionId: string): string;
  /**
   * Whether a failed turn's message says the account's plan has run out (a session or usage limit),
   * so the hub can offer another agent to take over. Agents word this differently; each says its own.
   */
  planExhausted?(message: string): boolean;
  /** Read an armed timer without opening a conversation or opting a user into auto-resume. */
  pendingGoalWake?(owner: NativeGoalOwner): Promise<NativeGoalWake | null>;
  /** Read-only native goal state without starting an agent process. */
  goalState?(agentSessionId: string, cwd: string): Promise<GoalSnapshot | null>;
  /** Read-only location of this instance's native session, without starting an agent. */
  sessionLocation?(agentSessionId: string | null, cwd: string): Promise<{
    configDir: string;
    sessionPath: string | null;
    /** Which front end owns the store where this session lives (`app` vs `cli`), when known. */
    origin?: 'app' | 'cli' | null;
    /** Account-scoped command, to run in the thread's working directory. */
    resumeCommand?: string;
    /** Alternate host session ids this adapter registers in Core bindings (e.g. path-digested keys). */
    coreSessionIds?: string[];
    /** Adapter-verified manual pause of this exact host session. Never expose the bridge itself. */
    pausedGoal?: PausedGoal;
    /** Durable host-bridge Goal clue discovered alongside the session file. */
    loopxGoalHint?: { goalId: string; kind: 'bootstrap' | 'activation'; agentId?: string } | null;
  }>;
  /** True when a companion desktop app is installed on this host even if the CLI binary is absent. */
  externalAppAvailable?(): Promise<boolean>;
  /**
   * Copies a session file of another instance of the same agent (another account) into this
   * instance's own store, under a new id, and returns that id. The copy resumes here with the whole
   * conversation; the original is left as it was. Agents that cannot resume a conversation
   * another account wrote leave this out.
   */
  importSession?(sourcePath: string): Promise<string>;
  /** Removes the agent's own record of a session. Present only when capabilities.deleteSession is true. */
  deleteSession?(agentSessionId: string, cwd: string): Promise<void>;
  /**
   * The whole system prompt of one conversation, read from the agent's own session file without
   * starting anything. With capabilities.systemPrompt. Null when there is no session yet or the
   * file holds no prompt; never throws for a missing file.
   */
  readSystemPrompt?(agentSessionId: string, cwd: string): Promise<SystemPrompt | null>;
  /**
   * Which front end started a native session, from the session file's first line: `app` for the
   * agent's desktop app, `cli` for its terminal client, null when the record does not say.
   */
  sessionOrigin?(firstLine: string): 'app' | 'cli' | null;
  /** Every conversation the agent has on record, in any directory. With capabilities.history. */
  listSessions?(): Promise<AgentSessionSummary[]>;
  /** Read one session's metadata without listing every session or loading its turns. */
  getSession?(agentSessionId: string): Promise<AgentSessionSummary | null>;
  /** The past turns of a conversation. Reading must not change the conversation. With capabilities.history. */
  loadHistory?(agentSessionId: string, cwd: string): Promise<HistoryTurn[]>;
  /** Read a native host's subagent lifecycle without starting or changing its session. */
  observeSubagents?(agentSessionId: string, cwd: string): Promise<SubagentObservation>;
  /** Read a bounded, read-only transcript of an observed host subagent without mutating or starting anything. */
  readSubagentHistory?(
    conversationId: string,
    cwd: string,
    opts?: { threadId?: string; maxEvents?: number; running?: boolean },
  ): Promise<SubagentHistory>;
  /**
   * Folders outside the thread's directory where the agent keeps files it made for this session.
   * Images in them may be shown in the thread, like images in the thread's own directory.
   */
  artifactDirs?(agentSessionId: string): string[];

  /**
   * Where this instance looks for skills, read from the filesystem without starting the agent.
   * The first `personal` dir is where a synced skill is written for this instance. Agents whose
   * skill locations are not known leave this out; the page then shows no badge for them.
   */
  skillDirs?(): SkillDir[];
  /**
   * Read-only skills reported by the runtime itself (for example via OAR inventory), without
   * exposing writable installation folders. Returns null when this runtime has no skill inventory.
   */
  listSkills?(cwd?: string): Promise<ReadOnlyInventory<ReadOnlySkillInfo> | null>;

  /**
   * The MCP servers this instance is configured with, read from the agent's own config without
   * starting anything. Agents whose MCP config is not known leave this out and simply do not
   * appear on the MCP page. `mcpInstall`/`mcpRemove` are present only where the config can also
   * be written back safely, one entry at a time.
   */
  mcpServers?(): McpServerInfo[];
  /**
   * Read-only MCP servers reported by the runtime itself (for example via OAR inventory), without
   * writable config paths or install/remove handlers. Returns null when unsupported.
   */
  listMcpServers?(cwd?: string): Promise<ReadOnlyInventory<McpServerInfo> | null>;
  mcpInstall?(name: string, config: Record<string, unknown>): void;
  mcpRemove?(name: string): void;

  /** Plan usage, read outside any session. With capabilities.quota. Cached one layer up. */
  fetchQuota?(): Promise<PlanQuota>;
  /**
   * Accounts of this agent already signed in on this host, whatever directories they live in. With
   * capabilities.multiAccount. Never throws: what cannot be read is simply not offered.
   */
  discoverAccounts?(home: string): Promise<DiscoveredAccount[]>;
  /**
   * A shell command that starts this instance's login in a terminal, with the instance's own
   * account environment. Omitted where the CLI has no login step the hub can start.
   */
  loginCommand?(): string;
  createAccount?(directory: string): Promise<Record<string, string>>;
  startLogin?(onSuccess: (account?: string) => Promise<void>): LoginSession;
  /**
   * Copies a conversation and returns the id of the copy. With capabilities.fork. Given a turn's
   * forkRef (with capabilities.forkAt), the copy ends where that turn ended. Given `intoCwd` (with
   * capabilities.forkInto), the copy is one that can be started there instead of in `cwd`.
   */
  forkSession?(agentSessionId: string, cwd: string, forkRef?: string, intoCwd?: string): Promise<string>;
  /**
   * Copies a conversation up to, but not including, the turn `forkBeforeRef` names, and returns the
   * id of the copy. With capabilities.editMessage, for turns the previous turn's forkRef cannot
   * express — the first turn above all.
   */
  forkBeforeSession?(agentSessionId: string, cwd: string, forkBeforeRef: string): Promise<string>;
  start(opts: StartOptions): Promise<AgentSession>;
}

export interface LoginState {
  status: 'starting' | 'waiting' | 'submitting' | 'success' | 'error' | 'cancelled';
  url?: string;
  input?: 'code-or-url' | 'none';
  userCode?: string;
  error?: 'failed' | 'expired' | 'unavailable' | 'verification';
}

export interface LoginSession {
  state(): LoginState;
  submit(code: string): void;
  cancel(): void;
}

/** Preserve account environment and its PATH while exposing the runtime CLI. */
export function sessionEnvironment(base: Record<string, string>, context?: Record<string, string>): NodeJS.ProcessEnv {
  // A daemon launched from another agent must never lend that agent's scoped credentials
  // to a new session. Undefined also masks inherited keys in adapters that merge env again.
  const env: NodeJS.ProcessEnv = {
    ...process.env, ...base,
    LOOPX_WORKBENCH_TEAM_SOCKET: undefined, LOOPX_WORKBENCH_TEAM_KEY: undefined, LOOPX_WORKBENCH_BIN_DIR: undefined,
    LOOPX_WORKBENCH_HANDOVER_SOCKET: undefined, LOOPX_WORKBENCH_HANDOVER_KEY: undefined,
    LOOPX_WORKBENCH_TODO_SOCKET: undefined, LOOPX_WORKBENCH_TODO_KEY: undefined,
    LOOPX_WORKBENCH_TOOLS_SOCKET: undefined, LOOPX_WORKBENCH_TOOLS_KEY: undefined, LOOPX_WORKBENCH_TOKEN: undefined,
    LOOPX_WORKBENCH_STEWARD_CREDENTIAL: undefined, LOOPX_WORKBENCH_STEWARD_SOCKET: undefined,
    LOOPX_WORKBENCH_MAIN_SOCKET: undefined, LOOPX_WORKBENCH_MAIN_TOKEN: undefined,
    LOOCHAT_TEAM_SOCKET: undefined, LOOCHAT_TEAM_KEY: undefined, LOOCHAT_BIN_DIR: undefined,
    LOOCHAT_HANDOVER_SOCKET: undefined, LOOCHAT_HANDOVER_KEY: undefined,
    LOOCHAT_TODO_SOCKET: undefined, LOOCHAT_TODO_KEY: undefined,
    LOOCHAT_TOOLS_SOCKET: undefined, LOOCHAT_TOOLS_KEY: undefined, LOOCHAT_TOKEN: undefined,
    LOOCHAT_STEWARD_SOCKET: undefined, LOOCHAT_MAIN_SOCKET: undefined, LOOCHAT_MAIN_TOKEN: undefined,
    CALLI_TEAM_SOCKET: undefined, CALLI_TEAM_KEY: undefined, CALLI_BIN_DIR: undefined,
    CALLI_HANDOVER_SOCKET: undefined, CALLI_HANDOVER_KEY: undefined,
    CALLI_TODO_SOCKET: undefined, CALLI_TODO_KEY: undefined,
    CALLI_TOOLS_SOCKET: undefined, CALLI_TOOLS_KEY: undefined, CALLI_TOKEN: undefined,
    LIMI_SOCKET: undefined, LIMI_KEY: undefined, RAH_TOKEN: undefined,
    ...context,
    LOOPX_WORKBENCH_HUB_TOKEN: undefined, LOOCHAT_HUB_TOKEN: undefined, CALLI_HUB_TOKEN: undefined, LOOPX_OAR_HOST_TOKEN: undefined,
    LOOPX_WORKBENCH_OAR_CORE_ROOT: undefined, LOOPX_WORKBENCH_OAR_CORE_HOST_ENTRY: undefined, LOOPX_WORKBENCH_OAR_CORE_ENV: undefined,
    LOOPX_WORKBENCH_OAR_CORE_PYTHON: undefined, LOOPX_WORKBENCH_OAR_CORE_ENTRY: undefined,
    LOOCHAT_OAR_CORE_ROOT: undefined, LOOCHAT_OAR_CORE_HOST_ENTRY: undefined, LOOCHAT_OAR_CORE_ENV: undefined,
    LOOCHAT_OAR_CORE_PYTHON: undefined, LOOCHAT_OAR_CORE_ENTRY: undefined,
  };
  for (const key of Object.keys(env)) {
    const upper = key.toUpperCase();
    if (
      upper === 'LOOPX_OAR_HOST_TOKEN' ||
      upper === 'LOOPX_WORKBENCH_HUB_TOKEN' ||
      upper === 'LOOPX_WORKBENCH_TOKEN' ||
      upper === 'LOOCHAT_HUB_TOKEN' ||
      upper === 'CALLI_HUB_TOKEN' ||
      upper === 'LOOCHAT_TOKEN' ||
      upper === 'CALLI_TOKEN' ||
      upper.startsWith('LOOPX_WORKBENCH_OAR_CORE_') ||
      upper.startsWith('LOOCHAT_OAR_CORE_') ||
      upper.startsWith('LOOPX_OAR_QUOTA_BRIDGE_')
    ) {
      env[key] = undefined;
    }
  }
  // A daemon started from a managed LoopX release carries release-bootstrap Python
  // variables in process.env. Never leak them into child agent sessions (where they
  // can shadow a project worktree's own `loopx` checkout in `sys.path`), while still
  // honoring explicit base/context overrides and unrelated user PYTHONPATH entries.
  const inheritedReleaseRoot = process.env.LOOPX_RELEASE_ROOT?.trim();
  if (inheritedReleaseRoot) {
    const hasExplicitKey = (name: string): boolean =>
      Object.prototype.hasOwnProperty.call(base, name) ||
      (context !== undefined && Object.prototype.hasOwnProperty.call(context, name));
    if (!hasExplicitKey('LOOPX_RELEASE_ROOT')) env.LOOPX_RELEASE_ROOT = undefined;
    if (!hasExplicitKey('LOOPX_PYTHON')) env.LOOPX_PYTHON = undefined;
    if (!hasExplicitKey('PYTHONPATH') && typeof env.PYTHONPATH === 'string') {
      const normalizedReleaseRoot = resolve(inheritedReleaseRoot);
      const retained = env.PYTHONPATH
        .split(delimiter)
        .map((entry) => entry.trim())
        .filter((entry) => entry.length > 0 && resolve(entry) !== normalizedReleaseRoot);
      env.PYTHONPATH = retained.length > 0 ? retained.join(delimiter) : undefined;
    }
  }
  const binDir = context?.LOOPX_WORKBENCH_BIN_DIR ?? context?.LOOCHAT_BIN_DIR;
  if (binDir) env.PATH = `${binDir}${process.platform === 'win32' ? ';' : ':'}${base.PATH ?? process.env.PATH ?? ''}`;
  return env;
}

/**
 * Names the session store an instance's conversations live in: instances of one adapter whose
 * store-picking env matches (or sets none) share their sessions, so the local-session scan asks
 * one of them and a session never appears under two instances. Which env picks the store is an
 * agent difference, so it lives here with the adapters.
 */
export function sessionStoreKey(instance: { adapter: string; env?: Record<string, string> }): string {
  switch (instance.adapter) {
    case 'agy':
      return `agy:${instance.env?.LOOPX_WORKBENCH_AGY_HOME ?? instance.env?.LOOCHAT_AGY_HOME ?? instance.env?.HOME ?? ''}`;
    case 'claude':
      return `claude:${instance.env?.CLAUDE_CONFIG_DIR ?? ''}`;
    case 'codex':
      return `codex:${instance.env?.CODEX_HOME ?? ''}`;
    case 'traex':
      return `traex:${instance.env?.LOOPX_WORKBENCH_TRAEX_HOME ?? instance.env?.LOOCHAT_TRAEX_HOME ?? instance.env?.CODEX_HOME ?? ''}`;
    default:
      return instance.adapter;
  }
}
