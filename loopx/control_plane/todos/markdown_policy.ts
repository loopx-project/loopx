/**
 * TypeScript single-authority owner for rendering LoopX Todo CLI payloads to Markdown.
 */
import {compactPythonWhitespace} from "../coordination/todo_agents.ts";
import type {JsonObject} from "../effect_program.ts";

const SHLEX_UNSAFE_PATTERN = /[^A-Za-z0-9_@%+=:,./-]/;

function isRecord(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function pyTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === 0 || value === "") {
    return false;
  }
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") return Object.keys(value as JsonObject).length > 0;
  return true;
}

function pyRepr(value: unknown): string {
  if (value === null || value === undefined) return "None";
  if (typeof value === "boolean") return value ? "True" : "False";
  if (typeof value === "number") return String(value);
  if (typeof value === "string") {
    const escaped = value
      .replaceAll("\\", "\\\\")
      .replaceAll("\n", "\\n")
      .replaceAll("\r", "\\r")
      .replaceAll("\t", "\\t");
    if (escaped.includes("'") && !escaped.includes('"')) {
      return `"${escaped}"`;
    }
    return `'${escaped.replaceAll("'", "\\'")}'`;
  }
  if (Array.isArray(value)) {
    return `[${value.map((entry) => pyRepr(entry)).join(", ")}]`;
  }
  if (isRecord(value)) {
    const entries = Object.entries(value).map(([k, v]) => `${pyRepr(k)}: ${pyRepr(v)}`);
    return `{${entries.join(", ")}}`;
  }
  return String(value);
}

function pyStr(value: unknown): string {
  if (typeof value === "string") return value;
  return pyRepr(value);
}

function pyJsonCompact(value: unknown): string {
  if (value === null || value === undefined) return "null";
  if (typeof value === "boolean" || typeof value === "number" || typeof value === "string") {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((entry) => pyJsonCompact(entry)).join(", ")}]`;
  }
  if (isRecord(value)) {
    const entries = Object.entries(value).map(
      ([k, v]) => `${JSON.stringify(k)}: ${pyJsonCompact(v)}`,
    );
    return `{${entries.join(", ")}}`;
  }
  return JSON.stringify(value);
}

function shlexQuote(value: string): string {
  if (!value) return "''";
  if (!SHLEX_UNSAFE_PATTERN.test(value)) return value;
  return `'${value.replaceAll("'", "'\"'\"'")}'`;
}

function shlexFirstToken(command: string): string | null {
  let idx = 0;
  const n = command.length;
  while (idx < n && /\s/.test(command[idx]!)) idx += 1;
  if (idx >= n) return null;
  let token = "";
  let quote: "'" | '"' | null = null;
  while (idx < n) {
    const ch = command[idx]!;
    if (quote === "'") {
      if (ch === "'") {
        quote = null;
      } else {
        token += ch;
      }
      idx += 1;
      continue;
    }
    if (quote === '"') {
      if (ch === '"') {
        quote = null;
        idx += 1;
        continue;
      }
      if (ch === "\\" && idx + 1 < n && (command[idx + 1] === '"' || command[idx + 1] === "\\" || command[idx + 1] === "$" || command[idx + 1] === "`")) {
        token += command[idx + 1]!;
        idx += 2;
        continue;
      }
      token += ch;
      idx += 1;
      continue;
    }
    if (/\s/.test(ch)) break;
    if (ch === "'" || ch === '"') {
      quote = ch;
      idx += 1;
      continue;
    }
    if (ch === "\\") {
      if (idx + 1 >= n) return null;
      token += command[idx + 1]!;
      idx += 2;
      continue;
    }
    token += ch;
    idx += 1;
  }
  if (quote !== null) return null;
  return token;
}

function todoMarkerForStatus(status: unknown): string {
  const normalized = typeof status === "string" ? status.trim().toLowerCase() : "";
  switch (normalized) {
    case "deferred":
      return "-";
    case "done":
      return "x";
    default:
      return " ";
  }
}

function renderLeaseRecovery(payload: JsonObject): string[] {
  const recovery = payload.recovery;
  if (!isRecord(recovery) || !pyTruthy(recovery.reason) || !pyTruthy(payload.handoff_mode)) {
    return [];
  }
  const retry = recovery.retry;
  const retryArgs = isRecord(retry) && Array.isArray(retry.cli_args) ? retry.cli_args : [];
  let hasTodoComplete = false;
  for (let i = 0; i < retryArgs.length - 1; i += 1) {
    if (retryArgs[i] === "todo" && retryArgs[i + 1] === "complete") {
      hasTodoComplete = true;
      break;
    }
  }
  const completeClaimRecovery = recovery.action === "claim_task" && hasTodoComplete;
  const lines = completeClaimRecovery ? [] : [`- handoff_mode: \`${pyStr(payload.handoff_mode)}\``];
  lines.push(`- recovery: ${pyStr(recovery.reason)}`);
  for (const step of ["claim", "inspect", "acquire", "retry", "release"] as const) {
    const instruction = recovery[step];
    if (!isRecord(instruction) || !pyTruthy(instruction.command)) continue;
    const args = instruction.cli_args;
    let command = pyStr(instruction.command);
    if (Array.isArray(args)) {
      const program = shlexFirstToken(command);
      if (program !== null) {
        command = [program, ...args.map((a) => pyStr(a))].map(shlexQuote).join(" ");
      }
    }
    lines.push(`- ${step}: \`${command}\``);
    if (Array.isArray(instruction.requires_flags) && instruction.requires_flags.length > 0) {
      lines.push(`  - supply: \`${instruction.requires_flags.map((f) => pyStr(f)).join(", ")}\``);
    }
    if (Array.isArray(instruction.remove_flags) && instruction.remove_flags.length > 0) {
      lines.push(`  - remove if supplied: \`${instruction.remove_flags.map((f) => pyStr(f)).join(", ")}\``);
    }
  }
  return lines;
}

function renderSettlementPlan(plan: unknown): string[] {
  if (!isRecord(plan)) return [];
  if (
    plan.schema_version !== "quota_settlement_plan_v1" &&
    plan.schema_version !== "quota_settlement_plan_v2"
  ) {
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
      lines.push(
        `  - command${condition ? ` (${condition})` : ""}: \`${pyStr(step.command_template)}\``,
      );
    }
    if (pyTruthy(step.semantic_closeout_command_template)) {
      lines.push(`  - semantic closeout: \`${pyStr(step.semantic_closeout_command_template)}\``);
    }
  }
  return lines;
}

function renderTodoDetail(payload: JsonObject): string {
  const metadata: JsonObject = {};
  for (const [k, v] of Object.entries(payload)) {
    if (k !== "todo") metadata[k] = v;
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
    const todoMeta: JsonObject = {};
    for (const [k, v] of Object.entries(todo)) {
      if (k !== "text") todoMeta[k] = v;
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
      JSON.stringify(todoMeta, null, 2),
      "```",
    );
  }
  return lines.join("\n");
}

function renderTodoProjection(payload: JsonObject): string {
  return [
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
  ]
    .join("\n")
    .trimEnd();
}

function renderThinTodoList(payload: JsonObject): string {
  const fp = isRecord(payload.todo_list_field_projection)
    ? payload.todo_list_field_projection
    : {};
  const coldPaths = Array.isArray(fp.full_detail_cold_paths) ? fp.full_detail_cold_paths : [];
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
    `- item_limit_per_role: \`${pyStr(fp.item_limit_per_role)}\``,
    `- view: \`${pyStr(fp.view)}\``,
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
      for (const mk of ["todo_id", "status", "claimed_by", "blocks_agent", "next_due_at"] as const) {
        if (pyTruthy(item[mk])) metadata.push(`${mk}=${pyStr(item[mk])}`);
      }
      const suffix = metadata.length > 0 ? ` <!-- ${metadata.join(" ")} -->` : "";
      lines.push(`- [${marker}] ${text}${suffix}`);
    }
  }
  return lines.join("\n");
}

function renderQueueSummary(payload: JsonObject): string {
  const projection = isRecord(payload.todo_list_summary_projection)
    ? payload.todo_list_summary_projection
    : {};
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
    lines.push(
      "| Role | Priority | Status | Claimed by | Todo | ID |",
      "| --- | --- | --- | --- | --- | --- |",
    );
    for (const rawItem of todos) {
      const item = isRecord(rawItem) ? rawItem : {};
      const cells = (["role", "priority", "status", "claimed_by", "title", "todo_id"] as const).map(
        (key) => cell(item[key]),
      );
      if (pyTruthy(item.title_truncated)) cells[4] += " *";
      lines.push(`| ${cells.join(" | ")} |`);
    }
  } else {
    lines.push("No matching Todos.");
  }
  if (todos.some((item) => isRecord(item) && pyTruthy(item.title_truncated))) {
    lines.push("", "\\* Title truncated; the exact read retains the full requirement.");
  }
  const coldPaths = Array.isArray(projection.full_detail_cold_paths)
    ? projection.full_detail_cold_paths
    : [];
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
  if (payload.lease_ttl_seconds !== null && payload.lease_ttl_seconds !== undefined) {
    lines.push(`- lease_ttl_seconds: \`${pyStr(payload.lease_ttl_seconds)}\``);
  }
  return lines;
}

export function renderTodoMarkdown(
  payload: JsonObject,
  options: {
    renderedRecoveryCommand?: string | null;
    settlementProgressLines?: string[] | null;
  } = {},
): string {
  if (pyTruthy(payload.todo_detail_projection)) return renderTodoDetail(payload);
  if (payload.command === "project-markdown") return renderTodoProjection(payload);
  if (payload.command === "list") {
    if (pyTruthy(payload.summary)) return renderQueueSummary(payload);
    if (pyTruthy(payload.thin)) return renderThinTodoList(payload);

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
    const listMetaKeys = [
      "todo_id", "status", "task_class", "action_kind", "task_domain",
      "task_repository", "continuation_policy", "claimed_by", "bound_agent",
      "goal_bound", "blocks_agent", "global_gate", "excluded_agents",
      "target_key", "cadence", "next_due_at", "expires_at",
    ] as const;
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
        for (const mk of listMetaKeys) {
          if (pyTruthy(item[mk])) metadata.push(`${mk}=${pyStr(item[mk])}`);
        }
        const suffix = metadata.length > 0 ? ` <!-- ${metadata.join(" ")} -->` : "";
        lines.push(`- [${marker}] ${text}${suffix}`);
      }
    }
    if (pyTruthy(payload.error)) lines.push(`- error: ${pyStr(payload.error)}`);
    if (isRecord(payload.operator_action) && pyTruthy(payload.operator_action)) {
      const action = payload.operator_action;
      lines.push(
        `- error_code: \`${pyStr(payload.error_code)}\``,
        `- operator_action: action=${pyStr(action.action)} holder_pid=${pyTruthy(action.holder_pid) ? pyStr(action.holder_pid) : "unknown"} retry_mode=${pyStr(action.retry_mode)}`,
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
    if (options.renderedRecoveryCommand) {
      lines.push(
        "",
        "Read the original operation receipt:",
        "```sh",
        options.renderedRecoveryCommand,
        "```",
      );
    }
    if (payload.error_code === "todo_claim_invalid_arguments" && isRecord(payload.recovery)) {
      const recovery = payload.recovery;
      const reqFlags = Array.isArray(recovery.requires_flags)
        ? recovery.requires_flags.map((f) => pyStr(f)).join(", ")
        : "";
      const remFlags = Array.isArray(recovery.remove_flags)
        ? recovery.remove_flags.map((f) => pyStr(f)).join(", ")
        : "";
      lines.push(
        `- recovery: ${pyStr(recovery.reason)}`,
        `- requires_flags: \`${reqFlags || "none"}\``,
        `- remove_flags: \`${remFlags || "none"}\``,
        "- cli_args (append required values before running):",
        "```json",
        pyJsonCompact(recovery.cli_args),
        "```",
      );
    }
    lines.push(...renderLeaseRecovery(payload));
    lines.push(...renderSettlementPlan(payload.settlement_plan));
    if (isRecord(payload.operator_action) && pyTruthy(payload.operator_action)) {
      const action = payload.operator_action;
      lines.push(
        `- error_code: \`${pyStr(payload.error_code)}\``,
        `- operator_action: action=${pyStr(action.action)} holder_pid=${pyTruthy(action.holder_pid) ? pyStr(action.holder_pid) : "unknown"} retry_mode=${pyStr(action.retry_mode)}`,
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
    if (pyTruthy(payload.instruction)) lines.push("", pyStr(payload.instruction));
    lines.push(...renderSettlementPlan(payload.settlement_plan));
  }
  if (!hasError && pyTruthy(payload.execution_managed)) {
    lines.push(...renderExecutionManagedClaimLines(payload));
  }
  if (!hasError && Array.isArray(options.settlementProgressLines)) {
    lines.push(...options.settlementProgressLines);
  }
  if (!hasError && (pyTruthy(payload.execution_managed) || pyTruthy(payload.settlement_progress))) {
    const nextActions = Array.isArray(payload.next_cli_actions) ? payload.next_cli_actions : [];
    for (const command of nextActions) {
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
    if (pyTruthy(validation.summary)) lines.push(`- summary: ${pyStr(validation.summary)}`);
  }
  return lines.join("\n");
}

export function dispatchTodoMarkdownRender(params: JsonObject): string {
  const payload = isRecord(params.payload) ? params.payload : {};
  return renderTodoMarkdown(payload, {
    renderedRecoveryCommand:
      typeof params.rendered_recovery_command === "string"
        ? params.rendered_recovery_command
        : null,
    settlementProgressLines: Array.isArray(params.settlement_progress_lines)
      ? params.settlement_progress_lines.map((line) => pyStr(line))
      : null,
  });
}
