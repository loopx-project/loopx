/** Single TypeScript owner for Goal start contract, planner contract, and prompt projection. */
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";

export const GOAL_START_CONTRACT_REQUEST_SCHEMA =
  "goal_start_contract_request_v0";
export const GOAL_START_CONTRACT_RESULT_SCHEMA =
  "goal_start_contract_result_v0";

const GOAL_START_OUTPUT_SCHEMA = "loopx_goal_start_command_v0";

// Shared Agent guidance, not a quality classifier or an admission gate.
const FIRST_DELIVERY_GUIDANCE =
  "Use the strongest feasible approach you know for the first Todo, as in a direct attempt. " +
  "Within budget, combine analysis, implementation, verification and first eligible feedback " +
  "where feasible and authorized. Split for real dependencies, independent outcomes or later iteration. " +
  "Avoid a deliberately weak placeholder or endless preparation. Weigh first-result " +
  "quality, latency and full cost. Explain diagnostic probes under the existing acceptance, " +
  "feedback and authority limits and do not substitute them for the requested deliverable.";

const GOAL_REQUIREMENTS_GUIDANCE =
  "In this first planning step, read the original Goal/task and existing outcome " +
  "requirements, including owner-approved Goal creation completion criteria. As the Agent, " +
  "reuse the existing outcome when it covers the request; declare source-grounded overall requirements through " +
  "goal-acceptance refine only for missing requirements before task Todos, then link the actual authored/reused " +
  "Todo ids and read the canonical declaration back. Preserve explicit user criteria, " +
  "constraints, permissions and Stop; an open-ended objective stays open-ended, and " +
  "a maximum timeout is not a requirement to spend it. Do not invent metrics, minimum " +
  "duration, authority or paid work. Reuse the same outcome and original Goal/Agent " +
  "on continuation; retain cumulative requirements and reconcile conflicts through " +
  "the existing owner. Unchanged declarations need no rewrite. Configure independent " +
  "executable checks only when separately appropriate; they are optional and do not " +
  "enable ordinary requirement retention. Local Todo completion does not close an " +
  "unmet overall requirement: use the existing frontier/replan or accurate wait/Stop. " +
  "The caller supplies raw facts; you author requirements. Retry the original operation " +
  "after response loss; reread and reconcile conflicts. Use this same planning invocation, " +
  "not an additional model call or a setup Todo.";

const REQUIRED_ISSUE_FIX_COMMAND_KEYS = [
  "issue_fix_workflow_plan_template",
  "issue_fix_feasibility_template",
  "issue_fix_reviewer_request_template",
  "issue_fix_pr_lifecycle_template",
] as const;

function isRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function cloneJsonValue(value: JsonValue): JsonValue {
  if (value === null || typeof value !== "object") return value;
  if (Array.isArray(value)) return value.map(cloneJsonValue);
  const copy: JsonObject = {};
  for (const [key, item] of Object.entries(value)) {
    if (item !== undefined) copy[key] = cloneJsonValue(item);
  }
  return copy;
}

function optionalNullableString(value: unknown, label: string): string | null {
  if (value === null || value === undefined) return null;
  if (typeof value !== "string") {
    throw new EffectRuntimeRequestError(`${label} must be a string or null`);
  }
  return value;
}

function requireString(value: unknown, label: string): string {
  if (typeof value !== "string") {
    throw new EffectRuntimeRequestError(`${label} must be a string`);
  }
  return value;
}

function requireBool(value: unknown, label: string): boolean {
  if (typeof value !== "boolean") {
    throw new EffectRuntimeRequestError(`${label} must be a boolean`);
  }
  return value;
}

export function buildGoalPlannerContract(fineGrained = false): JsonObject {
  const planner: JsonObject = {
    required_before_todo_write: true,
    default_profile: "open_ended_product_direction",
    profile_selection:
      "Use open_ended_product_direction when the user's goal is a broad, " +
      "fuzzy product direction or new initiative. Use clear_bounded_problem " +
      "when the target is a concrete task with a clear success condition. " +
      "In both cases, let the model produce a real ordered plan before writes.",
    profiles: {
      open_ended_product_direction: {
        suggested_items_min: 2,
        suggested_items_max: 5,
        intent:
          "turn an ambiguous product direction into public-safe, ranked " +
          "todo options before execution",
      },
      clear_bounded_problem: {
        item_count_policy: "planner_sized",
        may_reuse_current_todo_when_it_already_represents_the_plan: true,
        intent:
          "make the approach explicit with enough concise ordered todos, " +
          "without arbitrary caps or management-only filler",
      },
    },
    allowed_priorities: ["P0", "P1", "P2"],
    default_role: "agent",
    default_task_class: "advancement_task",
    required_fields: ["priority", "text", "task_class", "action_kind"],
    public_safe_only: true,
    budget_policy:
      "minimum sufficient plan: next step and decisive validation; no fixed-count " +
      "filler or exhaustive decomposition. Diagnostics and feedback may come first " +
      "to strengthen delivery; replan uncertain later work.",
    first_delivery_guidance: FIRST_DELIVERY_GUIDANCE,
    goal_requirements_guidance: GOAL_REQUIREMENTS_GUIDANCE,
  };
  if (fineGrained) {
    planner.fine_grained_plan_horizon =
      "write one current runnable checkpoint; keep later options as evidence-linked " +
      "planning notes until the existing replan path qualifies the successor";
    planner.maximum_runnable_todos_written_ahead = 1;
  }
  return planner;
}

export interface GoalStartContractInput {
  goal_text: string | null;
  selected_capability_route: JsonObject | null;
  connected: boolean;
  agent_type: string;
  issue_fix_commands: Record<string, string>;
  fine_grained: boolean;
}

export function buildGoalStartContract(
  input: GoalStartContractInput,
): JsonObject {
  const hasIssueFixCommands = Object.keys(input.issue_fix_commands).length > 0;
  let domainRouteHints: JsonObject = {};
  if (hasIssueFixCommands) {
    for (const key of REQUIRED_ISSUE_FIX_COMMAND_KEYS) {
      if (typeof input.issue_fix_commands[key] !== "string") {
        throw new EffectRuntimeRequestError(
          `goal.start_contract.project missing issue_fix_commands.${key}`,
        );
      }
    }
    domainRouteHints = {
      issue_fix_workflow: {
        when:
          "selected_capability_route.capability_id is explicitly " +
          "set to issue-fix",
        preview_command:
          input.issue_fix_commands.issue_fix_workflow_plan_template!,
        decision_command:
          input.issue_fix_commands.issue_fix_feasibility_template!,
        post_pr_reviewer_request_command:
          input.issue_fix_commands.issue_fix_reviewer_request_template!,
        post_pr_monitor_command:
          input.issue_fix_commands.issue_fix_pr_lifecycle_template!,
        writeback:
          "persist candidate preflight; only proceed enters feasibility and writes " +
          "its successor; keep private/external/publish/destructive/production gates; " +
          "after PR creation verify reviewer-request, then monitor one PR state bucket",
      },
    };
  }

  const contract: JsonObject = {
    schema_version: GOAL_START_OUTPUT_SCHEMA,
    behavior_authority:
      "ordered_steps + goal_start_contract; skill passes raw arguments after host " +
      "detection, executes packet",
    slash_syntax: "/loopx <goal text>",
    goal_text: input.goal_text,
    selected_capability_route:
      input.selected_capability_route === null
        ? null
        : (cloneJsonValue(input.selected_capability_route) as JsonObject),
    explicit_invocation_confirms_project_local_state_writes: true,
    connect_if_needed: true,
    bootstrap_policy:
      "create project-local LoopX state only when no matching registry goal exists",
    planner: buildGoalPlannerContract(input.fine_grained),
    priority_ordering: {
      bucket_order: ["P0", "P1", "P2"],
      same_priority_tie_breaker: "planner_order_then_todo_write_order",
      prompt_constraint: "priority then exact write order",
      storage_contract: "Todo index is same-priority rank; no extra field",
    },
    execution_invariants:
      "identity: fresh public-safe agent after verified/active; explicit takeover; " +
      "bind/readback before Todo; no peer inference; unknown: " +
      "loopx agent-onboard --list-agent-types | route: selected_capability_route only; " +
      "never infer from text/URLs; #/activation+#/stop_conditions; review/pasteable " +
      "gates | Todo/writeback: Agent advancement_task; User owner/private; business Todo " +
      "before work; current evidence + next Todo; refresh/quota; chat not durable | " +
      "returned typed quota_guard; one bounded validation+writeback or exact blocker; " +
      "optional need/preview/explicit apply",
    activation: {
      after_write: ["refresh-state", "host_loop_activation", "quota should-run"],
      host_loop_required_after_todo_writeback: true,
      agent_type: input.agent_type,
      agent_type_discovery: "loopx agent-onboard --list-agent-types",
      host_surfaces: {
        "codex-app": "Codex App heartbeat automation",
        trae_app: "Trae App heartbeat automation",
        "codex-cli": "visible Codex CLI `/goal <task_body>`",
        "claude-code":
          "Claude Code native `/loop` after `/loopx <task>` arms LoopX",
        opencode: "OpenCode `loopx_goal_activate`",
        pi: "Pi `loopx_goal_activate`",
        "gemini-cli":
          "agent-driven Gemini CLI loop; every turn enters through quota should-run",
        "cursor-agent":
          "agent-driven cursor-agent loop; every turn enters through quota should-run",
        zcode: "agent-driven ZCode loop; turns enter through quota should-run",
        agy: "agy native /goal loop with schedule wakes; quota entry advisory",
        "antigravity-app":
          "Antigravity App native schedule timer closed loop + sidecar.json heartbeat",
        "kiro-cli": "Kiro CLI native /goal loop; quota entry advisory",
        "deepseek-harness-native":
          "DeepSeek Harness same-session plugin driver; every turn enters through quota should-run",
        manual: "external scheduler or manual quota/status loop",
        "other-agent":
          "custom host loop driver using the returned task body and quota guard",
      },
      missing_host_loop_policy:
        "Do not claim autonomous setup complete from registry/quota identity alone. " +
        "If the host cannot mutate its loop surface, report the exact pasteable gate.",
      low_cost_recheck_policy: "missing/unknown/stale/type-changed only",
      begin_automation_when_quota_allows: true,
      spend_quota_after_writeback: true,
    },
    domain_route_hints: domainRouteHints,
    connected_at_preview_time: input.connected,
    stop_conditions: [
      "private material requested before a public-safe todo can be written",
      "credentials or secrets are required",
      "destructive git or production operation would be needed",
      "the host cannot execute shell/CLI/tool calls or persist LoopX state",
      "the host cannot activate or expose the required host loop and no concrete pasteable gate can be shown",
    ],
  };
  if (input.fine_grained) {
    contract.turn_mode = "fine_grained";
    contract.fine_grained = {
      todo_granularity: "small_checkpoint",
      turn_work_budget: "coherent_slice",
      turn_boundary: "settle_after_coherent_slice",
      replan: "direction_change_or_bounded_chain",
      checkpoint_accounting: "advancement_only",
    };
  }
  return contract;
}

export interface GoalStartPromptInput {
  goal_text: string | null;
  goal_id: string;
  agent_id: string | null;
  fine_grained: boolean;
}

export function buildGoalStartPrompt(input: GoalStartPromptInput): string {
  const goalClause = input.goal_text
    ? `Goal text: ${input.goal_text}`
    : "Goal text: use the text after `/loopx`; if it is empty, handle bare `/loopx` instead.";
  const agentClause = input.agent_id
    ? ` Use agent id \`${input.agent_id}\` for quota/claim commands.`
    : "";
  const todoRule = input.fine_grained
    ? "plan the broader direction as evidence-linked notes, but write exactly one " +
      "current independently verifiable Agent advancement_task Todo; do not write a runnable " +
      "successor ahead. Use `[P0]`/`[P1]`/`[P2]`, no `--priority`; User Todo only " +
      "for owner/private gates"
    : "for a broad goal 2-5 public-safe items are a suggestion. For a bounded goal use the minimum sufficient plan. " +
      "`[P0]`/`[P1]`/`[P2]`, no `--priority`, preserve order, prefer Agent " +
      "`advancement_task`, User Todo only for owner/private gates. Write one business " +
      "Todo before work";
  const fineRule = input.fine_grained
    ? "\n8. Fine-grained mode: the current Todo must be an independently verifiable checkpoint. " +
      "Split independent decisions before work. Scope-bounded work may complete " +
      "one or more causally related Agent advancement Todos in the same turn: after each " +
      "completion inspect its fresh evidence before creating or claiming the next Todo, " +
      "and settle only once after the work. Use the existing replan obligation/ACK path " +
      "when evidence changes direction or the bounded-chain review becomes due; never " +
      "prewrite a long runnable chain. Protocol/setup and capability re-entry steps stay " +
      "inline in the guided transaction, are not Todos, and do not count as advancement " +
      "checkpoints or turn settlement."
    : "";

  return (
    `Plan; returned \`ordered_steps\` + \`goal_start_contract\` are authoritative.\n` +
    `\n` +
    `${goalClause}\n` +
    `Goal id: ${input.goal_id}.${agentClause}\n` +
    `\n` +
    `Rules:\n` +
    `1. Identity: use verified binding/active contract; a stable unbound host gets a fresh public-safe agent. Existing lanes require explicit takeover plus bind/readback before Todo; never infer peers from Todo/worktree/arguments. Unknown host: \`loopx agent-onboard --list-agent-types\`.\n` +
    `2. Capability: only \`selected_capability_route\`; run entry/admission and its later \`capability show\`; never infer from text/URLs. Capability state owns facts; generic Todos schedule.\n` +
    `3. Goal requirements and Todos: ${GOAL_REQUIREMENTS_GUIDANCE} ${todoRule}. ${FIRST_DELIVERY_GUIDANCE}\n` +
    `4. Writeback: current Todo evidence + next executable Todo, then \`loopx refresh-state --goal-id ${input.goal_id}\` and quota readback. Chat/model summaries are not durable state.\n` +
    `5. Host loop: after Todo write, activate missing/unknown/stale/type-changed Codex App heartbeat automation, CLI/TraeX \`/goal\`, Claude \`/loop\`, OpenCode bridge, or custom gate. Else surface the exact pasteable gate; never claim autonomy.\n` +
    `6. Run the returned typed \`quota_guard\`; finish one bounded segment with validation + LoopX writeback or an exact blocker. Setup/planning/claim is not delivery.\n` +
    `7. Optional features: need, preview, explicit apply. Respect private data, credentials, destructive git, production authority, and review rules.${fineRule}\n`
  );
}

export function evaluateGoalStartContractPolicy(
  params: JsonObject,
): JsonObject {
  if (
    !isRecord(params) ||
    params.schema_version !== GOAL_START_CONTRACT_REQUEST_SCHEMA
  ) {
    throw new EffectRuntimeRequestError(
      `goal.start_contract.project requires schema_version=${GOAL_START_CONTRACT_REQUEST_SCHEMA}`,
    );
  }
  const operation = params.operation;
  if (operation === "goal_planner_contract") {
    const fineGrained =
      params.fine_grained === undefined
        ? false
        : requireBool(params.fine_grained, "fine_grained");
    return {
      schema_version: GOAL_START_CONTRACT_RESULT_SCHEMA,
      planner: buildGoalPlannerContract(fineGrained),
    };
  }
  if (operation === "build_goal_start_contract") {
    const goalText = optionalNullableString(params.goal_text, "goal_text");
    let selectedCapabilityRoute: JsonObject | null = null;
    if (
      params.selected_capability_route !== null &&
      params.selected_capability_route !== undefined
    ) {
      if (!isRecord(params.selected_capability_route)) {
        throw new EffectRuntimeRequestError(
          "selected_capability_route must be an object or null",
        );
      }
      selectedCapabilityRoute = params.selected_capability_route;
    }
    const connected = requireBool(params.connected, "connected");
    const agentType = requireString(params.agent_type, "agent_type");
    if (!isRecord(params.issue_fix_commands)) {
      throw new EffectRuntimeRequestError(
        "issue_fix_commands must be an object",
      );
    }
    const issueFixCommands: Record<string, string> = {};
    for (const [key, val] of Object.entries(params.issue_fix_commands)) {
      if (typeof val !== "string") {
        throw new EffectRuntimeRequestError(
          `issue_fix_commands.${key} must be a string`,
        );
      }
      issueFixCommands[key] = val;
    }
    const fineGrained = requireBool(params.fine_grained, "fine_grained");
    return {
      schema_version: GOAL_START_CONTRACT_RESULT_SCHEMA,
      contract: buildGoalStartContract({
        goal_text: goalText,
        selected_capability_route: selectedCapabilityRoute,
        connected,
        agent_type: agentType,
        issue_fix_commands: issueFixCommands,
        fine_grained: fineGrained,
      }),
    };
  }
  if (operation === "build_goal_start_prompt") {
    const goalText = optionalNullableString(params.goal_text, "goal_text");
    const goalId = requireString(params.goal_id, "goal_id");
    const agentId = optionalNullableString(params.agent_id, "agent_id");
    const fineGrained = requireBool(params.fine_grained, "fine_grained");
    return {
      schema_version: GOAL_START_CONTRACT_RESULT_SCHEMA,
      prompt: buildGoalStartPrompt({
        goal_text: goalText,
        goal_id: goalId,
        agent_id: agentId,
        fine_grained: fineGrained,
      }),
    };
  }
  throw new EffectRuntimeRequestError(
    `goal.start_contract.project unsupported operation: ${String(operation)}`,
  );
}
