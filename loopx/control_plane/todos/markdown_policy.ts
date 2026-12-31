/** Single TypeScript owner for LoopX Todo CLI markdown rendering. */
import {shellQuote} from "../quota/turn_envelope_codec.ts";
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {compactPythonWhitespace, stripPythonWhitespace} from "../coordination/python_whitespace.ts";

export const TODO_MARKDOWN_RENDER_REQUEST_SCHEMA = "todo_markdown_render_request_v0";
export const TODO_MARKDOWN_RENDER_RESULT_SCHEMA = "todo_markdown_render_result_v0";

const CONFLICT_DIAGNOSTIC_FIELDS = [
  "current_status",
  "lease_owner",
  "lease_version",
  "lease_expires_at",
  "provider_revision",
  "next_action_command",
] as const;

const LEASE_RECOVERY_STEPS = ["claim", "inspect", "acquire", "retry", "release"] as const;

const THIN_TODO_METADATA_KEYS = [
  "todo_id",
  "status",
  "claimed_by",
  "blocks_agent",
  "next_due_at",
] as const;

const FULL_TODO_METADATA_KEYS = [
  "todo_id",
  "status",
  "task_class",
  "action_kind",
  "task_domain",
  "task_repository",
  "continuation_policy",
  "claimed_by",
  "bound_agent",
  "goal_bound",
  "blocks_agent",
  "global_gate",
  "excluded_agents",
  "target_key",
  "cadence",
  "next_due_at",
  "expires_at",
] as const;

const QUEUE_SUMMARY_CELL_KEYS = [
  "role",
  "priority",
  "status",
  "claimed_by",
  "title",
  "todo_id",
] as const;

const SETTLEMENT_PLAN_SCHEMA_VERSIONS: ReadonlySet<string> = new Set([
  "quota_settlement_plan_v1",
  "quota_settlement_plan_v2",
]);

function isRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function pyTruthy(value: unknown): boolean {
  if (value === null || value === undefined) return false;
  if (typeof value === "boolean") return value;
  if (typeof value === "number") return value !== 0 && !Number.isNaN(value);
  if (typeof value === "string") return value.length > 0;
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") return Object.keys(value).length > 0;
  return Boolean(value);
}

function pyRepr(value: unknown): string {
  if (value === null || value === undefined) return "None";
  if (typeof value === "boolean") return value ? "True" : "False";
  if (typeof value === "number") return String(value);
  if (Array.isArray(value)) return "[" + value.map(pyRepr).join(", ") + "]";
  if (typeof value === "object") {
    return (
      "{" +
      Object.entries(value as JsonObject)
        .map(([key, item]) => `${pyRepr(key)}: ${pyRepr(item)}`)
        .join(", ") +
      "}"
    );
  }
  const text = String(value);
  const quote = text.includes("'") && !text.includes('"') ? '"' : "'";
  return (
    quote +
    Array.from(text)
      .map((point) => {
        if (point === quote || point === "\\") return "\\" + point;
        if (point === "\n") return "\\n";
        if (point === "\r") return "\\r";
        if (point === "\t") return "\\t";
        if (point !== " " && /[\p{C}\p{Z}]/u.test(point)) {
          const code = point.codePointAt(0)!;
          return code <= 255
            ? "\\x" + code.toString(16).padStart(2, "0")
            : code <= 65535
              ? "\\u" + code.toString(16).padStart(4, "0")
              : "\\U" + code.toString(16).padStart(8, "0");
        }
        return point;
      })
      .join("") +
    quote
  );
}

function pyStr(value: unknown): string {
  if (typeof value === "string") return value;
  return pyRepr(value);
}

function pyCompactJson(value: unknown): string {
  if (value === null || value === undefined) return "null";
  if (typeof value === "boolean" || typeof value === "number") return JSON.stringify(value);
  if (typeof value === "string") {
    const encoded = JSON.stringify(value);
    return /[\u007f-\uffff]/.test(encoded)
      ? encoded.replace(/[\u007f-\uffff]/g, (ch) => "\\u" + ch.charCodeAt(0).toString(16).padStart(4, "0"))
      : encoded;
  }
  if (Array.isArray(value)) {
    return "[" + value.map((item) => pyCompactJson(item)).join(", ") + "]";
  }
  if (typeof value === "object") {
    return (
      "{" +
      Object.entries(value as JsonObject)
        .map(([key, item]) => `${pyCompactJson(key)}: ${pyCompactJson(item)}`)
        .join(", ") +
      "}"
    );
  }
  return JSON.stringify(value);
}

function rstripPythonWhitespace(value: string): string {
  let end = value.length;
  while (end > 0 && stripPythonWhitespace(value[end - 1]) === "") {
    end -= 1;
  }
  return value.slice(0, end);
}

function todoMarkerForStatus(status: unknown): string {
  const candidate = typeof status === "string" ? stripPythonWhitespace(status).toLowerCase() : "";
  if (candidate === "deferred") return "-";
  if (candidate === "done") return "x";
  return " ";
}

function renderConflictDiagnostics(payload: JsonObject): string[] {
  const lines: string[] = [];
  for (const field of CONFLICT_DIAGNOSTIC_FIELDS) {
    const value = payload[field];
    if (value !== undefined && value !== null) {
      lines.push(`- ${field}: \`${pyStr(value)}\``);
    }
  }
  return lines;
}

// The CLI emits a shlex.join label. Keep its quoted executable verbatim,
// including spaces and escaped apostrophes. Only cli_args carries the full
// invocation (registry, runtime, original operation and caller arguments).
function leaseCommand(instruction: JsonObject): string {
  const label = pyStr(instruction.command);
  const args = instruction.cli_args;
  if (!Array.isArray(args) || !args.every(arg => typeof arg === "string")) return label;
  const program = /^(?:[A-Za-z0-9_@%+=:,./-]+|'[^']*'(?:"'"'[^']*')*)(?= |$)/u.exec(label);
  return program ? [program[0], ...args.map(shellQuote)].join(" ") : label;
}

function renderLeaseRecovery(payload: JsonObject): string[] {
  const recovery = payload.recovery;
  if (!isRecord(recovery) || !pyTruthy(recovery.reason) || !pyTruthy(payload.handoff_mode)) {
    return [];
  }
  const retry = recovery.retry;
  const retryArgs = isRecord(retry) && Array.isArray(retry.cli_args) ? retry.cli_args : [];
  let completeClaimRecovery = false;
  if (recovery.action === "claim_task" && retryArgs.length >= 2) {
    for (let i = 0; i < retryArgs.length - 1; i += 1) {
      if (retryArgs[i] === "todo" && retryArgs[i + 1] === "complete") {
        completeClaimRecovery = true;
        break;
      }
    }
  }
  const lines: string[] = completeClaimRecovery ? [] : [`- handoff_mode: \`${pyStr(payload.handoff_mode)}\``];
  lines.push(`- recovery: ${pyStr(recovery.reason)}`);
  for (const step of LEASE_RECOVERY_STEPS) {
    const instruction = recovery[step];
    if (!isRecord(instruction) || !pyTruthy(instruction.command)) continue;
    const command = leaseCommand(instruction);
    lines.push(`- ${step}: \`${command}\``);
    if (pyTruthy(instruction.requires_flags) && Array.isArray(instruction.requires_flags)) {
      lines.push(`  - supply: \`${instruction.requires_flags.map(pyStr).join(", ")}\``);
    }
    if (pyTruthy(instruction.remove_flags) && Array.isArray(instruction.remove_flags)) {
      lines.push(`  - remove if supplied: \`${instruction.remove_flags.map(pyStr).join(", ")}\``);
    }
  }
  return lines;
}

function renderSettlementPlan(plan: unknown): string[] {
  if (!isRecord(plan) || typeof plan.schema_version !== "string" || !SETTLEMENT_PLAN_SCHEMA_VERSIONS.has(plan.schema_version)) {
    return [];
  }
  const lines = ["", "## Same-Turn settlement plan", ""];
  const steps = Array.isArray(plan.ordered_steps) ? plan.ordered_steps : [];
  for (const step of steps) {
    if (!isRecord(step)) continue;
    const condition = pyTruthy(step.command_condition)
      ? pyStr(step.command_condition)
      : pyTruthy(step.conditional)
        ? "conditional"
        : "";
    lines.push(`- ${pyStr(step.kind)}: ${pyStr(step.precondition)}`);
    if (pyTruthy(step.command_template)) {
      const suffix = condition ? ` (${condition})` : "";
      lines.push(`  - command${suffix}: \`${pyStr(step.command_template)}\``);
    }
    if (pyTruthy(step.semantic_closeout_command_template)) {
      lines.push(`  - semantic closeout: \`${pyStr(step.semantic_closeout_command_template)}\``);
    }
  }
  return lines;
}

function renderTodoDetail(payload: JsonObject): string {
  const metadata: JsonObject = {};
  for (const [key, value] of Object.entries(payload)) {
    if (key !== "todo") metadata[key] = value;
  }
  const lines = [
    "# LoopX Todo Detail",
    "",
    "## Read metadata",
    "",
    "```json",
    JSON.stringify(metadata, null, 2),
    "```",
  ];
  const todo = payload.todo;
  if (isRecord(todo)) {
    const todoMetadata: JsonObject = {};
    for (const [key, value] of Object.entries(todo)) {
      if (key !== "text") todoMetadata[key] = value;
    }
    lines.push(
      "",
      "## Original Todo",
      "",
      pyStr(todo.text),
      "",
      "## Todo metadata",
      "",
      "```json",
      JSON.stringify(todoMetadata, null, 2),
      "```",
    );
  }
  return lines.join("\n");
}

function renderTodoProjection(payload: JsonObject): string {
  const lines = [
    "# LoopX Todo Markdown Projection",
    "",
    `- ok: \`${pyStr(payload.ok)}\``,
    `- goal_id: \`${pyStr(payload.goal_id)}\``,
    `- dry_run: \`${pyStr(payload.dry_run)}\``,
    `- executed: \`${pyStr(payload.executed)}\``,
    `- changed: \`${pyStr(payload.changed)}\``,
    `- source_authority: \`${pyStr(payload.source_authority)}\``,
    `- provider_revision: \`${pyStr(payload.provider_revision)}\``,
    `- todo_count: \`${pyStr(payload.todo_count)}\``,
    `- parse_render_parity: \`${pyStr(payload.parse_render_parity)}\``,
    `- narrative_preserved: \`${pyStr(payload.narrative_preserved)}\``,
    pyTruthy(payload.error) ? `- error: \`${pyStr(payload.error)}\`` : "",
  ];
  return rstripPythonWhitespace(lines.join("\n"));
}

function renderThinTodoList(payload: JsonObject): string {
  const fieldProjection = isRecord(payload.todo_list_field_projection)
    ? payload.todo_list_field_projection
    : {};
  const coldPaths =
    Array.isArray(fieldProjection.full_detail_cold_paths) && fieldProjection.full_detail_cold_paths.length > 0
      ? fieldProjection.full_detail_cold_paths
      : [];
  const lines = [
    "# LoopX Todo List",
    "",
    `- goal_id: \`${pyStr(payload.goal_id)}\``,
    `- role: \`${pyStr(payload.role)}\``,
    `- status_filter: \`${pyStr(payload.status_filter)}\``,
    `- todo_count: \`${pyStr(payload.todo_count)}\``,
    `- matched_todo_count: \`${pyStr(payload.matched_todo_count)}\``,
    `- returned_todo_count: \`${pyStr(payload.returned_todo_count)}\``,
    `- omitted_todo_count: \`${pyStr(payload.omitted_todo_count)}\``,
    `- item_limit_per_role: \`${pyStr(fieldProjection.item_limit_per_role)}\``,
    `- view: \`${pyStr(fieldProjection.view)}\``,
    `- full_detail_cold_path: \`${coldPaths.length > 0 ? pyStr(coldPaths[0]) : "todo list without --thin"}\``,
  ];
  const todos = Array.isArray(payload.todos) ? payload.todos : [];
  for (const [key, heading, expectedRole] of [
    ["user_todos", "User Todo", "user"],
    ["agent_todos", "Agent Todo", "agent"],
  ] as const) {
    if (!isRecord(payload[key])) continue;
    lines.push("", `## ${heading}`, "");
    const items = todos.filter((item): item is JsonObject => isRecord(item) && item.role === expectedRole);
    if (items.length === 0) {
      lines.push("- none");
      continue;
    }
    for (const item of items) {
      const marker = todoMarkerForStatus(pyTruthy(item.status) ? item.status : "open");
      const text = pyTruthy(item.text) ? pyStr(item.text) : pyTruthy(item.title) ? pyStr(item.title) : "";
      const metadata: string[] = [];
      for (const metadataKey of THIN_TODO_METADATA_KEYS) {
        if (pyTruthy(item[metadataKey])) {
          metadata.push(`${metadataKey}=${pyStr(item[metadataKey])}`);
        }
      }
      const suffix = metadata.length > 0 ? ` <!-- ${metadata.join(" ")} -->` : "";
      lines.push(`- [${marker}] ${text}${suffix}`);
    }
  }
  return lines.join("\n");
}

function renderQueueSummary(payload: JsonObject): string {
  const projection = isRecord(payload.todo_list_summary_projection) ? payload.todo_list_summary_projection : {};
  const authority = isRecord(payload.authority_read) ? payload.authority_read : {};
  const lines = [
    "# LoopX Todo List Summary",
    "",
    `- goal_id: \`${pyStr(payload.goal_id)}\``,
    `- shown: \`${pyStr(payload.returned_todo_count)}\` / \`${pyStr(payload.matched_todo_count)}\`; omitted: \`${pyStr(payload.omitted_todo_count)}\``,
    `- item_limit_per_role: \`${pyStr(projection.item_limit_per_role)}\``,
    "",
  ];
  const cell = (value: unknown): string =>
    compactPythonWhitespace(value !== null && value !== undefined ? pyStr(value) : "—").replaceAll("|", "\\|");
  const todos = Array.isArray(payload.todos) ? payload.todos : [];
  if (todos.length > 0) {
    lines.push("| Role | Priority | Status | Claimed by | Todo | ID |", "| --- | --- | --- | --- | --- | --- |");
    for (const rawItem of todos) {
      const item = isRecord(rawItem) ? rawItem : {};
      const cells = QUEUE_SUMMARY_CELL_KEYS.map((key) => cell(item[key]));
      if (pyTruthy(item.title_truncated)) {
        cells[4] += " *";
      }
      lines.push("| " + cells.join(" | ") + " |");
    }
  } else {
    lines.push("No matching Todos.");
  }
  if (todos.some((item) => isRecord(item) && pyTruthy(item.title_truncated))) {
    lines.push("", "\\* Title truncated; the exact read retains the full requirement.");
  }
  const coldPaths = Array.isArray(projection.full_detail_cold_paths) ? projection.full_detail_cold_paths : [];
  lines.push(
    "",
    `- source: \`${pyStr(authority.source_authority)}\` @ \`${pyStr(authority.provider_revision)}\``,
    `- full_detail: \`${pyStr(coldPaths[0])}\``,
    `- readback: ${pyStr(projection.readback)}`,
  );
  return lines.join("\n");
}

function renderExecutionManagedClaimLines(payload: JsonObject): string[] {
  const lines = ["", `- claim_operation_id: \`${pyStr(payload.claim_operation_id)}\``];
  if (pyTruthy(payload.lease_expires_at)) {
    lines.push(`- lease_expires_at: \`${pyStr(payload.lease_expires_at)}\``);
  }
  if (payload.lease_ttl_seconds !== undefined && payload.lease_ttl_seconds !== null) {
    lines.push(`- lease_ttl_seconds: \`${pyStr(payload.lease_ttl_seconds)}\``);
  }
  return lines;
}

export interface RenderTodoMarkdownOptions {
  readonly renderedRecoveryCommand?: string | null;
  readonly settlementProgressLines?: readonly string[];
}

export function renderTodoMarkdown(
  payload: JsonObject,
  options: RenderTodoMarkdownOptions = {},
): string {
  if (pyTruthy(payload.todo_detail_projection)) {
    return renderTodoDetail(payload);
  }
  if (payload.command === "project-markdown") {
    return renderTodoProjection(payload);
  }
  if (payload.command === "list") {
    if (pyTruthy(payload.summary)) {
      return renderQueueSummary(payload);
    }
    if (pyTruthy(payload.thin)) {
      return renderThinTodoList(payload);
    }
    const lines = [
      "# LoopX Todo List",
      "",
      `- ok: \`${pyStr(payload.ok)}\``,
      `- read_only: \`${pyStr(payload.read_only)}\``,
      `- goal_id: \`${pyStr(payload.goal_id)}\``,
      `- role: \`${pyStr(payload.role)}\``,
      `- status_filter: \`${pyStr(payload.status_filter)}\``,
      `- source: \`${pyStr(payload.source)}\``,
      `- todo_count: \`${pyStr(payload.todo_count)}\``,
      `- state_file: \`${pyStr(payload.state_file)}\``,
    ];
    if (pyTruthy(payload.agent_id_filter)) {
      lines.push(
        `- agent_id_filter: \`${pyStr(payload.agent_id_filter)}\``,
        `- unfiltered_todo_count: \`${pyStr(payload.unfiltered_todo_count)}\``,
        `- filter_semantics: \`${pyStr(payload.filter_semantics)}\``,
      );
    }
    if (isRecord(payload.todo_list_projection)) {
      lines.push(`- returned_todo_count: \`${pyStr(payload.returned_todo_count)}\``);
    }
    for (const [key, heading] of [
      ["user_todos", "User Todo"],
      ["agent_todos", "Agent Todo"],
    ] as const) {
      const summary = payload[key];
      if (!isRecord(summary)) continue;
      lines.push("", `## ${heading}`, "");
      const items = Array.isArray(summary.items) ? summary.items : [];
      if (items.length === 0) {
        lines.push("- none");
        continue;
      }
      for (const item of items) {
        if (!isRecord(item)) continue;
        const marker = todoMarkerForStatus(pyTruthy(item.status) ? item.status : "open");
        const text = pyTruthy(item.text) ? pyStr(item.text) : pyTruthy(item.title) ? pyStr(item.title) : "";
        const metadata: string[] = [];
        for (const metadataKey of FULL_TODO_METADATA_KEYS) {
          if (pyTruthy(item[metadataKey])) {
            metadata.push(`${metadataKey}=${pyStr(item[metadataKey])}`);
          }
        }
        const suffix = metadata.length > 0 ? ` <!-- ${metadata.join(" ")} -->` : "";
        lines.push(`- [${marker}] ${text}${suffix}`);
      }
    }
    if (pyTruthy(payload.error)) {
      lines.push(`- error: ${pyStr(payload.error)}`);
    }
    if (pyTruthy(payload.operator_action) && isRecord(payload.operator_action)) {
      const action = payload.operator_action;
      lines.push(`- error_code: \`${pyStr(payload.error_code)}\``);
      lines.push(
        `- operator_action: action=${pyStr(action.action)} ` +
          `holder_pid=${pyTruthy(action.holder_pid) ? pyStr(action.holder_pid) : "unknown"} ` +
          `retry_mode=${pyStr(action.retry_mode)}`,
      );
    }
    return lines.join("\n");
  }

  const lines = [
    "# LoopX Todo",
    "",
    `- ok: \`${pyStr(payload.ok)}\``,
    `- dry_run: \`${pyStr(payload.dry_run)}\``,
    `- goal_id: \`${pyStr(payload.goal_id)}\``,
    `- role: \`${pyStr(payload.role)}\``,
    `- section: \`${pyStr(payload.section)}\``,
    `- state_file: \`${pyStr(payload.state_file)}\``,
  ];
  if (Object.hasOwn(payload, "moved_count")) {
    lines.push(
      `- changed: \`${pyStr(payload.changed)}\``,
      `- archive_section: \`${pyStr(payload.archive_section)}\``,
      `- active_done_before: \`${pyStr(payload.active_done_before)}\``,
      `- active_done_after: \`${pyStr(payload.active_done_after)}\``,
      `- max_active_done: \`${pyStr(payload.max_active_done)}\``,
      `- moved_count: \`${pyStr(payload.moved_count)}\``,
    );
  } else {
    lines.push(
      `- changed: \`${pyStr(payload.changed)}\``,
      `- added: \`${pyStr(payload.added)}\``,
      `- already_exists: \`${pyStr(payload.already_exists)}\``,
      `- todo_id: \`${pyStr(payload.todo_id)}\``,
      `- status: \`${pyStr(payload.status)}\``,
      `- required_capabilities: \`${pyStr(payload.required_capabilities)}\``,
      `- target_capabilities: \`${pyStr(payload.target_capabilities)}\``,
      `- claimed_by: \`${pyStr(payload.claimed_by)}\``,
      `- bound_agent: \`${pyStr(payload.bound_agent)}\``,
      `- goal_bound: \`${pyStr(payload.goal_bound)}\``,
      `- blocks_agent: \`${pyStr(payload.blocks_agent)}\``,
      `- excluded_agents: \`${pyStr(payload.excluded_agents)}\``,
      `- global_gate: \`${pyStr(payload.global_gate)}\``,
      `- resume_when: \`${pyStr(payload.resume_when)}\``,
      `- target_key: \`${pyStr(payload.target_key)}\``,
      `- cadence: \`${pyStr(payload.cadence)}\``,
      `- next_due_at: \`${pyStr(payload.next_due_at)}\``,
      `- expires_at: \`${pyStr(payload.expires_at)}\``,
    );
  }

  const hasError = pyTruthy(payload.error);
  if (hasError) {
    lines.push(`- error: ${pyStr(payload.error)}`);
    if (pyTruthy(options.renderedRecoveryCommand)) {
      lines.push("", "Read the original operation receipt:", "```sh", String(options.renderedRecoveryCommand), "```");
    }
    if (payload.error_code === "todo_claim_invalid_arguments" && isRecord(payload.recovery)) {
      const recovery = payload.recovery;
      const requiresFlags = Array.isArray(recovery.requires_flags)
        ? recovery.requires_flags.map(pyStr).join(", ") || "none"
        : "none";
      const removeFlags = Array.isArray(recovery.remove_flags)
        ? recovery.remove_flags.map(pyStr).join(", ") || "none"
        : "none";
      lines.push(
        `- recovery: ${pyStr(recovery.reason)}`,
        `- requires_flags: \`${requiresFlags}\``,
        `- remove_flags: \`${removeFlags}\``,
        "- cli_args (append required values before running):",
        "```json",
        pyCompactJson(recovery.cli_args),
        "```",
      );
    }
    lines.push(...renderLeaseRecovery(payload));
    lines.push(...renderConflictDiagnostics(payload));
    lines.push(...renderSettlementPlan(payload.settlement_plan));
    if (pyTruthy(payload.operator_action) && isRecord(payload.operator_action)) {
      const action = payload.operator_action;
      lines.push(`- error_code: \`${pyStr(payload.error_code)}\``);
      lines.push(
        `- operator_action: action=${pyStr(action.action)} ` +
          `holder_pid=${pyTruthy(action.holder_pid) ? pyStr(action.holder_pid) : "unknown"} ` +
          `retry_mode=${pyStr(action.retry_mode)}`,
      );
    }
  } else if (Object.hasOwn(payload, "todo")) {
    const marker = todoMarkerForStatus(pyTruthy(payload.status) ? payload.status : "open");
    lines.push("", "## Todo", "", `- [${marker}] ${pyStr(payload.todo)}`);
  }

  const replanTransition = isRecord(payload.replan_transition) ? payload.replan_transition : {};
  const settlementProgress = isRecord(payload.settlement_progress) ? payload.settlement_progress : {};
  if (
    !hasError &&
    pyTruthy(payload.settlement_plan) &&
    (replanTransition.turn_boundary === "settle_original_turn_before_end" ||
      settlementProgress.next_step === "durable_writeback")
  ) {
    if (pyTruthy(payload.instruction)) {
      lines.push("", pyStr(payload.instruction));
    }
    lines.push(...renderSettlementPlan(payload.settlement_plan));
  }
  if (!hasError && pyTruthy(payload.execution_managed)) {
    lines.push(...renderExecutionManagedClaimLines(payload));
  }
  if (!hasError && Array.isArray(options.settlementProgressLines) && options.settlementProgressLines.length > 0) {
    lines.push(...options.settlementProgressLines);
  }
  if (!hasError && (pyTruthy(payload.execution_managed) || pyTruthy(payload.settlement_progress))) {
    const nextCliActions = Array.isArray(payload.next_cli_actions) ? payload.next_cli_actions : [];
    for (const command of nextCliActions) {
      lines.push("", "```sh", pyStr(command), "```");
    }
  }

  if (isRecord(payload.local_state_write_correctness)) {
    const correctness = payload.local_state_write_correctness;
    const intent = isRecord(correctness.write_intent) ? correctness.write_intent : {};
    const applyResult = isRecord(correctness.apply_result) ? correctness.apply_result : {};
    lines.push(
      "",
      "## Local State Write Correctness",
      "",
      `- schema_version: \`${pyStr(correctness.schema_version)}\``,
      `- write_id: \`${pyStr(intent.write_id)}\``,
      `- write_class: \`${pyStr(intent.write_class)}\``,
      `- idempotency_key: \`${pyStr(intent.idempotency_key)}\``,
      `- status: \`${pyStr(applyResult.status)}\``,
    );
  }

  if (isRecord(payload.validation)) {
    const validation = payload.validation;
    lines.push(
      "",
      "## Validation",
      "",
      `- validation_blocked_completion: \`${pyStr(payload.validation_blocked_completion)}\``,
      `- command_label: \`${pyStr(validation.command_label)}\``,
      `- passed: \`${pyStr(validation.passed)}\``,
      `- status: \`${pyStr(validation.status)}\``,
      `- exit_code: \`${pyStr(validation.exit_code)}\``,
    );
    if (pyTruthy(validation.summary)) {
      lines.push(`- summary: ${pyStr(validation.summary)}`);
    }
  }

  return lines.join("\n");
}

export function evaluateTodoMarkdownRender(params: JsonObject): JsonObject {
  if (!isRecord(params) || params.schema_version !== TODO_MARKDOWN_RENDER_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      `todo.markdown.render requires schema_version=${TODO_MARKDOWN_RENDER_REQUEST_SCHEMA}`,
    );
  }
  if (!isRecord(params.payload)) {
    throw new EffectRuntimeRequestError("todo.markdown.render requires payload object");
  }
  const renderedRecoveryCommand =
    typeof params.rendered_recovery_command === "string" ? params.rendered_recovery_command : null;
  const settlementProgressLines: string[] = [];
  if (Array.isArray(params.settlement_progress_lines)) {
    for (const line of params.settlement_progress_lines) {
      if (typeof line === "string") {
        settlementProgressLines.push(line);
      }
    }
  }
  const markdown = renderTodoMarkdown(params.payload, {
    renderedRecoveryCommand,
    settlementProgressLines,
  });
  return {
    schema_version: TODO_MARKDOWN_RENDER_RESULT_SCHEMA,
    markdown: markdown as JsonValue,
  };
}
