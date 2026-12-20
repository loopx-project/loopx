/**
 * TypeScript single-authority renderer for heartbeat task-body assembly,
 * exact-turn settlement binding, and heartbeat-prompt markdown formatting.
 * Mode selection and interface budget calculation remain owned by
 * `builder.py` and `budget.py`.
 */

import {hasPythonNonWhitespaceText} from "../coordination/python_whitespace.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireJsonObject, type JsonObject} from "../runtime_decode.ts";
import templateBundle from "./task_body_templates.json" with {type: "json"};

const rules = templateBundle.rules;
const templates = templateBundle.templates;

export const fineGrainedTurnRulePointer: string =
  templateBundle.fine_grained_turn_rule_pointer;

export interface TaskBodyRenderParams {
  readonly goal_id: string;
  readonly active_state: string;
  readonly cli_preflight?: string;
  readonly pr_review_pre_quota_command?: string;
  readonly quota_guard_command: string;
  readonly quota_spend_command?: string;
  readonly refresh_state_command?: string;
  readonly progress_refresh_state_command?: string;
  readonly material_queue_rule?: string;
  readonly permission_rule?: string;
  readonly cli_bin?: string;
  readonly agent_scope_instruction?: string;
  readonly expanded_prompt_command?: string;
  readonly compact_prompt_command?: string;
  readonly brief_prompt_command?: string;
  readonly thin_prompt_command?: string;
  readonly reward_memory_rule?: string;
  readonly antigravity_app?: boolean;
  readonly captured_context?: boolean;
  readonly resumed_codex_session?: boolean;
  readonly rules_in_guard?: boolean;
  readonly turn_bootstrap?: string;
  readonly windows_host?: boolean;
}

export interface GoalTaskBodyRenderParams {
  readonly goal_id: string;
  readonly active_state: string;
  readonly host_preamble: string;
  readonly completion_subject: string;
  readonly pr_review_pre_quota_command?: string;
  readonly quota_guard_command: string;
  readonly material_queue_rule?: string;
  readonly permission_rule?: string;
  readonly agent_scope_instruction?: string;
  readonly host_wait_rule?: string;
  readonly work_rule?: string;
  readonly captured_context?: boolean;
}

function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function replaceAllLiteral(
  haystack: string,
  needle: string,
  replacement: string,
): string {
  if (needle.length === 0) {
    return haystack;
  }
  return haystack.split(needle).join(replacement);
}

function replaceFirstLiteral(
  haystack: string,
  needle: string,
  replacement: string,
): string {
  if (needle.length === 0) {
    return haystack;
  }
  const index = haystack.indexOf(needle);
  if (index === -1) {
    return haystack;
  }
  return haystack.slice(0, index) + replacement + haystack.slice(index + needle.length);
}

function renderTemplate(
  template: string,
  variables: Readonly<Record<string, string>>,
): string {
  return template.replace(/\{\{([a-z0-9_]+)\}\}/g, (match, key: string) =>
    Object.prototype.hasOwnProperty.call(variables, key) ? variables[key] : match,
  );
}

function defaultTurnBootstrap(value = "<current_time_iso>", windowsHost = false): string {
  return windowsHost ? `$LOOPX_TURN = "${value}"` : `LOOPX_TURN=${value}`;
}

function isPythonTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === "") {
    return false;
  }
  if (typeof value === "number") {
    return value !== 0 && !Number.isNaN(value);
  }
  if (Array.isArray(value)) {
    return value.length > 0;
  }
  if (isPlainObject(value)) {
    return Object.keys(value).length > 0;
  }
  return true;
}

function rstripChars(value: string, chars: string): string {
  const points = Array.from(value);
  const stripSet = new Set(Array.from(chars));
  let end = points.length;
  while (end > 0 && stripSet.has(points[end - 1])) {
    end -= 1;
  }
  return end === points.length ? value : points.slice(0, end).join("");
}

/** Match Python `str.splitlines()` (without keepends). */
export function pythonSplitLines(value: string): string[] {
  if (value.length === 0) {
    return [];
  }
  const lines: string[] = [];
  let start = 0;
  let i = 0;
  while (i < value.length) {
    const code = value.charCodeAt(i);
    if (
      code === 0x0a
      || code === 0x0d
      || code === 0x0b
      || code === 0x0c
      || code === 0x1c
      || code === 0x1d
      || code === 0x1e
      || code === 0x85
      || code === 0x2028
      || code === 0x2029
    ) {
      lines.push(value.slice(start, i));
      if (code === 0x0d && i + 1 < value.length && value.charCodeAt(i + 1) === 0x0a) {
        i += 2;
      } else {
        i += 1;
      }
      start = i;
    } else {
      i += 1;
    }
  }
  if (start < value.length) {
    lines.push(value.slice(start));
  }
  return lines;
}

function pyStringRepr(value: string): string {
  const quote = value.includes("'") && !value.includes('"') ? '"' : "'";
  let out = quote;
  for (const ch of value) {
    if (ch === "\\") {
      out += "\\\\";
    } else if (ch === quote) {
      out += `\\${quote}`;
    } else if (ch === "\n") {
      out += "\\n";
    } else if (ch === "\r") {
      out += "\\r";
    } else if (ch === "\t") {
      out += "\\t";
    } else {
      const code = ch.codePointAt(0) ?? 0;
      if (code < 0x20 || code === 0x7f) {
        out += `\\x${code.toString(16).padStart(2, "0")}`;
      } else {
        out += ch;
      }
    }
  }
  out += quote;
  return out;
}

function pyRepr(value: unknown): string {
  if (value === null || value === undefined) {
    return "None";
  }
  if (typeof value === "boolean") {
    return value ? "True" : "False";
  }
  if (typeof value === "number") {
    return String(value);
  }
  if (typeof value === "string") {
    return pyStringRepr(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => pyRepr(item)).join(", ")}]`;
  }
  if (isPlainObject(value)) {
    const entries = Object.entries(value).map(
      ([k, v]) => `${pyStringRepr(k)}: ${pyRepr(v)}`,
    );
    return `{${entries.join(", ")}}`;
  }
  return pyStringRepr(String(value));
}

function pyStr(value: unknown): string {
  if (value === null || value === undefined) {
    return "None";
  }
  if (typeof value === "string") {
    return value;
  }
  if (typeof value === "boolean") {
    return value ? "True" : "False";
  }
  if (typeof value === "number") {
    return String(value);
  }
  return pyRepr(value);
}

function strParam(value: unknown, fallback = ""): string {
  if (value === undefined || value === null) {
    return fallback;
  }
  return typeof value === "string" ? value : pyStr(value);
}

function optionalStrParam(value: unknown): string | undefined {
  if (value === undefined) {
    return undefined;
  }
  if (value === null) {
    return "";
  }
  return typeof value === "string" ? value : pyStr(value);
}

export function renderCompactPolicyTail(
  materialQueueRule: string,
  permissionRule: string,
): string {
  const parts: string[] = [
    materialQueueRule === rules.default_material_queue_rule
      ? "No learning queue unless asked."
      : materialQueueRule,
  ];
  if (permissionRule !== rules.default_permission_rule) {
    parts.push(permissionRule);
  }
  return parts.join(" ");
}

export function bindExactTurnSettlementTaskBody(
  taskBody: string,
  turnInstanceId: string | null | undefined,
  options?: {readonly turnBootstrapBound?: string | null; readonly windowsHost?: boolean},
): string {
  if (turnInstanceId === null || turnInstanceId === undefined) {
    return taskBody;
  }
  const replacement =
    options?.turnBootstrapBound !== undefined && options?.turnBootstrapBound !== null
      ? options.turnBootstrapBound
      : defaultTurnBootstrap(turnInstanceId, options?.windowsHost === true);
  let bound = taskBody;
  for (const placeholder of [
    "LOOPX_TURN=<current_time_iso>",
    '$LOOPX_TURN = "<current_time_iso>"',
  ]) {
    bound = replaceAllLiteral(bound, placeholder, replacement);
  }
  if (bound !== taskBody) {
    bound = replaceFirstLiteral(bound, `${rules.heartbeat_turn_bootstrap_rule}\n`, "");
  }
  return `${bound}${templates.exact_turn_settlement_footer}`;
}

function heartbeatPolicyTail(params: TaskBodyRenderParams): string {
  if (params.rules_in_guard) {
    const queue = params.material_queue_rule === rules.default_material_queue_rule
      ? " No learning queue unless asked."
      : "";
    return "Apply --heartbeat-guidance from the start of this wake." + queue;
  }
  return renderCompactPolicyTail(params.material_queue_rule ?? "", params.permission_rule ?? "");
}

export function renderHeartbeatTaskBody(params: TaskBodyRenderParams): string {
  const agentScopeInstruction = params.agent_scope_instruction ?? "";
  const prReviewPreQuotaCommand = params.pr_review_pre_quota_command ?? "";
  const scopeBlock = agentScopeInstruction ? `\n${agentScopeInstruction}\n` : "";
  const prReviewPreQuotaBlock = prReviewPreQuotaCommand
    ? `${prReviewPreQuotaCommand}\n`
    : "";
  const policyTail = heartbeatPolicyTail(params);
  const schedulerRule = params.antigravity_app
    ? rules.antigravity_scheduler_hint_application_rule
    : rules.scheduler_hint_application_rule;
  const rewardMemoryRule =
    params.reward_memory_rule !== undefined
      ? params.reward_memory_rule
      : rules.reward_memory_outcome_rule;
  const turnBootstrap =
    params.turn_bootstrap !== undefined
      ? params.turn_bootstrap
      : defaultTurnBootstrap("<current_time_iso>", params.windows_host === true);

  return renderTemplate(templates.heartbeat_full, {
    goal_id: params.goal_id,
    active_state: params.active_state,
    scope_block: scopeBlock,
    cli_preflight: params.cli_preflight ?? "",
    turn_bootstrap: turnBootstrap,
    pr_review_pre_quota_block: prReviewPreQuotaBlock,
    quota_guard_command: params.quota_guard_command,
    scheduler_rule: schedulerRule,
    reward_memory_rule: rewardMemoryRule,
    cli_bin: params.cli_bin ?? "",
    policy_tail: policyTail,
  });
}

export function renderBriefHeartbeatTaskBody(params: TaskBodyRenderParams): string {
  const agentScopeInstruction = params.agent_scope_instruction ?? "";
  const prReviewPreQuotaCommand = params.pr_review_pre_quota_command ?? "";
  const scopeBlock = agentScopeInstruction ? `\n${agentScopeInstruction}\n` : "";
  const prReviewPreQuotaBlock = prReviewPreQuotaCommand
    ? `${prReviewPreQuotaCommand}\n`
    : "";
  const policyTail = heartbeatPolicyTail(params);
  const schedulerRule = params.antigravity_app
    ? rules.antigravity_scheduler_hint_thin_rule
    : rules.scheduler_hint_thin_rule;
  const rewardMemoryRule =
    params.reward_memory_rule !== undefined
      ? params.reward_memory_rule
      : rules.reward_memory_outcome_compact_rule;
  const turnBootstrap =
    params.turn_bootstrap !== undefined
      ? params.turn_bootstrap
      : defaultTurnBootstrap("<current_time_iso>", params.windows_host === true);

  return renderTemplate(templates.heartbeat_brief, {
    goal_id: params.goal_id,
    active_state: params.active_state,
    compact_prompt_command: params.compact_prompt_command ?? "",
    scope_block: scopeBlock,
    cli_preflight: params.cli_preflight ?? "",
    turn_bootstrap: turnBootstrap,
    pr_review_pre_quota_block: prReviewPreQuotaBlock,
    quota_guard_command: params.quota_guard_command,
    scheduler_rule: schedulerRule,
    reward_memory_rule: rewardMemoryRule,
    policy_tail: policyTail,
  });
}

export function renderCompactHeartbeatTaskBody(params: TaskBodyRenderParams): string {
  const agentScopeInstruction = params.agent_scope_instruction ?? "";
  const prReviewPreQuotaCommand = params.pr_review_pre_quota_command ?? "";
  const scopeBlock = agentScopeInstruction ? `\n${agentScopeInstruction}\n` : "";
  const prReviewPreQuotaBlock = prReviewPreQuotaCommand
    ? `${prReviewPreQuotaCommand}\n`
    : "";
  const policyTail = heartbeatPolicyTail(params);
  const schedulerRule = params.antigravity_app
    ? rules.antigravity_scheduler_hint_compact_rule
    : rules.scheduler_hint_compact_rule;
  const rewardMemoryRule =
    params.reward_memory_rule !== undefined
      ? params.reward_memory_rule
      : rules.reward_memory_outcome_compact_rule;
  const turnBootstrap =
    params.turn_bootstrap !== undefined
      ? params.turn_bootstrap
      : defaultTurnBootstrap("<current_time_iso>", params.windows_host === true);

  return renderTemplate(templates.heartbeat_compact, {
    goal_id: params.goal_id,
    active_state: params.active_state,
    expanded_prompt_command: params.expanded_prompt_command ?? "",
    scope_block: scopeBlock,
    cli_preflight: params.cli_preflight ?? "",
    turn_bootstrap: turnBootstrap,
    pr_review_pre_quota_block: prReviewPreQuotaBlock,
    quota_guard_command: params.quota_guard_command,
    scheduler_rule: schedulerRule,
    reward_memory_rule: rewardMemoryRule,
    cli_bin: params.cli_bin ?? "",
    policy_tail: policyTail,
  });
}

export function renderGoalTaskBody(params: GoalTaskBodyRenderParams): string {
  const agentScopeInstruction = params.agent_scope_instruction ?? "";
  const prReviewPreQuotaCommand = params.pr_review_pre_quota_command ?? "";
  const scopeBlock = agentScopeInstruction ? `\n${agentScopeInstruction}\n` : "";
  const prequotaBlock = prReviewPreQuotaCommand
    ? `Run \`${prReviewPreQuotaCommand}\` first.\n`
    : "";
  const policyTail = renderCompactPolicyTail(
    params.material_queue_rule ?? "",
    params.permission_rule ?? "",
  );
  const hostWaitRule = params.host_wait_rule ?? "";
  if (params.captured_context) {
    const waitRule =
      hostWaitRule === rules.codex_native_goal_unchanged_wait_rule
        ? templates.goal_captured_codex_wait_rule
        : hostWaitRule;
    return renderTemplate(templates.goal_captured, {
      goal_id: params.goal_id,
      host_preamble: params.host_preamble,
      scope_block: scopeBlock,
      prequota_block: prequotaBlock,
      quota_guard_command: params.quota_guard_command,
      completion_subject: params.completion_subject,
      wait_rule: waitRule,
      policy_tail: policyTail,
    });
  }
  const workRule =
    params.work_rule !== undefined ? params.work_rule : rules.scope_bounded_work_rule;
  return renderTemplate(templates.goal_standard, {
    goal_id: params.goal_id,
    active_state: params.active_state,
    host_preamble: params.host_preamble,
    scope_block: scopeBlock,
    prequota_block: prequotaBlock,
    quota_guard_command: params.quota_guard_command,
    work_rule: workRule,
    completion_subject: params.completion_subject,
    host_wait_rule: hostWaitRule,
    policy_tail: policyTail,
  });
}

export function renderVisibleGoalTaskBody(params: TaskBodyRenderParams): string {
  return renderGoalTaskBody({
    goal_id: params.goal_id,
    active_state: params.active_state,
    host_preamble: templates.visible_goal_host_preamble,
    completion_subject: "visible Goal",
    pr_review_pre_quota_command: params.pr_review_pre_quota_command ?? "",
    quota_guard_command: params.quota_guard_command,
    material_queue_rule: params.material_queue_rule ?? "",
    permission_rule: params.permission_rule ?? "",
    agent_scope_instruction: params.agent_scope_instruction ?? "",
    host_wait_rule: rules.codex_native_goal_unchanged_wait_rule,
    captured_context: params.captured_context === true,
  });
}

export function renderTraexVisibleGoalTaskBody(params: TaskBodyRenderParams): string {
  return renderGoalTaskBody({
    goal_id: params.goal_id,
    active_state: params.active_state,
    host_preamble: templates.traex_visible_goal_host_preamble,
    completion_subject: "visible Goal",
    pr_review_pre_quota_command: params.pr_review_pre_quota_command ?? "",
    quota_guard_command: params.quota_guard_command,
    material_queue_rule: params.material_queue_rule ?? "",
    permission_rule: params.permission_rule ?? "",
    agent_scope_instruction: params.agent_scope_instruction ?? "",
    host_wait_rule: "",
    work_rule: replaceAllLiteral(rules.scope_bounded_work_rule, "Heartbeat/", "Scheduled/"),
  });
}

export function renderThinHeartbeatTaskBody(params: TaskBodyRenderParams): string {
  const policyTail = heartbeatPolicyTail(params);
  const agentScopeInstruction = params.agent_scope_instruction ?? "";
  const scopeSentence = agentScopeInstruction ? `\n${agentScopeInstruction}` : "";
  const prReviewPreQuotaCommand = params.pr_review_pre_quota_command ?? "";
  const prReviewPreQuotaInstruction = prReviewPreQuotaCommand
    ? `${prReviewPreQuotaCommand}\n`
    : "";
  const schedulerRule = params.antigravity_app
    ? rules.antigravity_scheduler_hint_thin_rule
    : rules.scheduler_hint_thin_rule;
  const rewardMemoryRule =
    params.reward_memory_rule !== undefined
      ? params.reward_memory_rule
      : rules.reward_memory_outcome_compact_rule;
  const policySections = [rewardMemoryRule, policyTail]
    .filter((section) => section.length > 0)
    .map((section) => `\n\n${section}`)
    .join("");
  const turnBootstrap =
    params.turn_bootstrap !== undefined
      ? params.turn_bootstrap
      : defaultTurnBootstrap("<current_time_iso>", params.windows_host === true);

  if (params.resumed_codex_session) {
    return renderTemplate(templates.thin_resumed_codex, {
      goal_id: params.goal_id,
      scope_sentence: scopeSentence,
      turn_bootstrap: turnBootstrap,
      pr_review_pre_quota_instruction: prReviewPreQuotaInstruction,
      quota_guard_command: params.quota_guard_command,
      policy_sections: policySections,
    });
  }
  return renderTemplate(templates.thin_standard, {
    goal_id: params.goal_id,
    active_state: params.active_state,
    scope_sentence: scopeSentence,
    turn_bootstrap: turnBootstrap,
    pr_review_pre_quota_instruction: prReviewPreQuotaInstruction,
    quota_guard_command: params.quota_guard_command,
    scheduler_rule: schedulerRule,
    policy_sections: policySections,
  });
}

function renderPeerAgentScopeInstructionThin(
  agentId: unknown,
  agentScopes: unknown,
): string {
  const scopesList = Array.isArray(agentScopes)
    ? agentScopes.map((item) => pyStr(item))
    : [];
  const hasAgentId = isPythonTruthy(agentId);
  if (!hasAgentId && scopesList.length === 0) {
    return "";
  }
  const identity = hasAgentId ? pyStr(agentId) : "<registered-agent-id>";
  const rawScopeText =
    scopesList.length > 0 ? scopesList.join("; ") : "registered peer lane";
  const scopeText = rstripChars(rawScopeText, ".!?");
  return renderTemplate(templates.peer_agent_scope_thin, {
    identity,
    scope_text: scopeText,
  });
}

export function renderObservedAppWake(
  payload: JsonObject,
  options?: {
    readonly turnBootstrap?: string;
    readonly windowsHost?: boolean;
    readonly agentScopeInstruction?: string;
  },
): string {
  const turnBootstrap =
    options?.turnBootstrap !== undefined
      ? options.turnBootstrap
      : defaultTurnBootstrap("<current_time_iso>", options?.windowsHost === true);
  const prequota = payload.pr_review_pre_quota_command;
  const commands = [turnBootstrap, prequota, payload.quota_guard_command]
    .filter((entry) => isPythonTruthy(entry))
    .map((entry) => pyStr(entry))
    .join("\n");
  const scope =
    options?.agentScopeInstruction !== undefined
      ? options.agentScopeInstruction
      : renderPeerAgentScopeInstructionThin(payload.agent_id, payload.agent_scopes);
  const policies = renderCompactPolicyTail(
    strParam(payload.material_queue_rule),
    strParam(payload.permission_rule),
  );
  return renderTemplate(templates.observed_app_wake, {
    goal_id: pyStr(payload.goal_id),
    scope,
    policies,
    commands,
  });
}

// Keep the selected command copyable. Only describe a variant when the
// displayed edit reproduces its complete command, including transport flags.
function regenerationLines(payload: JsonObject, mode: unknown): string[] {
  const source = payload.compact === true ? "compact_prompt_command" : "expanded_prompt_command";
  const base = payload[source];
  const selected = payload.compact === true ? "compact" : "full";
  const original = `heartbeat-prompt --${selected}`;
  const canShare = payload.ok === true && mode === selected
    && typeof base === "string" && !/[`\r\n]/.test(base)
    && base.includes(` ${original} --goal-id `) && base.split("heartbeat-prompt").length === 2;

  return ["full", "compact", "brief", "thin"].map((target) => {
    const key = target === "full" ? "expanded_prompt_command" : `${target}_prompt_command`;
    const command = payload[key];
    const literal = `- ${key}: \`${pyStr(command)}\``;
    if (!canShare || target === selected) return literal;

    const replacement = `heartbeat-prompt --${target}`;
    const variant = base.replace(original, replacement);
    let hint = `- ${key}: in \`${source}\`, replace \`${original}\` with \`${replacement}\``;
    if (target === "thin" && command === variant + " --context-delivery auto") {
      hint += " and append `--context-delivery auto`";
    } else if (command !== variant) {
      return literal;
    }
    return hint.length < literal.length ? hint : literal;
  });
}

export function renderHeartbeatGeneratorInputsMarkdown(payload: JsonObject): string {
  const rawBudget = payload.interface_budget;
  const interfaceBudget: JsonObject = isPlainObject(rawBudget) ? rawBudget : {};
  const activeState = payload.active_state;
  const resolvedActiveState = payload.resolved_active_state;
  const stateLines: string[] = [
    `- active_state: \`${pyStr(activeState)}\``,
    `- active_state_source: \`${pyStr(payload.active_state_source)}\``,
  ];
  if (
    activeState !== null
    && activeState !== undefined
    && activeState === resolvedActiveState
  ) {
    // Only point at an exact route already printed by the standard thin prompt.
    const opening = renderTemplate(templates.thin_standard.split("\n", 1)[0], {
      goal_id: pyStr(payload.goal_id),
      active_state: pyStr(activeState),
    });
    const inBody = payload.ok === true && payload.thin === true &&
      typeof activeState === "string" && activeState.length > 0 && opening.includes(activeState) &&
      typeof payload.task_body === "string" && payload.task_body.split("\n", 1)[0] === opening;
    const route = inBody ? "in task body (first line)" : `\`${pyStr(activeState)}\``;
    stateLines[0] = `- active_state = resolved_active_state: ${route}`;
  } else {
    stateLines.push(`- resolved_active_state: \`${pyStr(resolvedActiveState)}\``);
  }
  const lines: string[] = [
    "## Generator Inputs",
    "",
    `- goal_id: \`${pyStr(payload.goal_id)}\``,
    ...stateLines,
    `- compact: \`${pyStr(payload.compact)}\``,
    `- brief: \`${pyStr(payload.brief)}\``,
    `- thin: \`${pyStr(payload.thin)}\``,
    `- cli_bin: \`${pyStr(payload.cli_bin)}\``,
    `- agent_id: \`${pyStr(payload.agent_id)}\``,
    `- agent_model: \`${pyStr(payload.agent_model)}\``,
    `- agent_role: \`${pyStr(payload.agent_role)}\``,
    `- agent_scopes: \`${pyStr(payload.agent_scopes)}\``,
  ];
  if (payload.thin === true) {
    lines.push(`- thin_prompt_command: \`${pyStr(payload.thin_prompt_command)}\``);
  } else if (payload.brief === true) {
    lines.push(`- brief_prompt_command: \`${pyStr(payload.brief_prompt_command)}\``);
  } else {
    lines.push(...regenerationLines(payload, interfaceBudget.mode));
  }
  const taskBody = payload.task_body;
  const bodyLines =
    payload.ok !== false && typeof taskBody === "string"
      ? pythonSplitLines(taskBody)
      : [];
  const bodyLineSet = new Set(bodyLines);
  for (const key of ["pr_review_pre_quota_command", "quota_guard_command"] as const) {
    const command = payload[key];
    if (
      key === "pr_review_pre_quota_command"
      && (command === null || command === undefined)
    ) {
      continue;
    }
    if (
      typeof command === "string"
      && hasPythonNonWhitespaceText(command)
      && bodyLineSet.has(command)
    ) {
      lines.push(`- ${key}: in task body`);
    } else {
      lines.push(`- ${key}: \`${pyStr(command)}\``);
    }
  }
  lines.push(
    `- quota_spend_command: \`${pyStr(payload.quota_spend_command)}\``,
    `- cli_preflight: \`${pyStr(payload.cli_preflight)}\``,
    "- interface_budget: "
      + `mode=\`${pyStr(interfaceBudget.mode)}\` `
      + `budget_chars=\`${pyStr(interfaceBudget.budget_char_count)}\` `
      + `max_chars=\`${pyStr(interfaceBudget.max_chars)}\` `
      + `within_budget=\`${pyStr(interfaceBudget.within_budget)}\``,
    "",
  );
  return lines.join("\n");
}

export function renderHeartbeatPromptErrorMarkdown(payload: JsonObject): string {
  const errorText = isPythonTruthy(payload.error)
    ? pyStr(payload.error)
    : "unknown heartbeat-prompt generation error";
  return `# Heartbeat Automation Prompt Error

No heartbeat task body was generated.

## Error

\`\`\`text
${errorText}
\`\`\`

${renderHeartbeatGeneratorInputsMarkdown(payload)}`;
}

export function renderHeartbeatPromptMarkdown(payload: JsonObject): string {
  if (payload.ok === false) {
    return renderHeartbeatPromptErrorMarkdown(payload);
  }
  const taskBodyText = Object.prototype.hasOwnProperty.call(payload, "task_body")
    ? pyStr(payload.task_body)
    : "";
  if (payload.visible_goal_host === "traex-cli") {
    return `# Visible TraeX Goal Prompt

Paste this task body into the visible TraeX \`/goal\` task.

\`\`\`\`text
${taskBodyText}
\`\`\`\`

${renderHeartbeatGeneratorInputsMarkdown(payload)}`;
  }
  let style = "";
  if (isPythonTruthy(payload.thin)) {
    style = "thin ";
  } else if (isPythonTruthy(payload.brief)) {
    style = "brief ";
  } else if (isPythonTruthy(payload.compact)) {
    style = "compact ";
  }
  const runtimeProfile = isPythonTruthy(payload.runtime_profile)
    ? pyStr(payload.runtime_profile)
    : "";
  const hostLabel =
    runtimeProfile === "trae_app"
      ? "Trae App"
      : runtimeProfile === "antigravity_app"
        ? "Antigravity App"
        : "Codex App";
  return `# Heartbeat Automation Prompt

Copy this ${style}task body into a ${hostLabel} heartbeat automation.

\`\`\`\`text
${taskBodyText}
\`\`\`\`

${renderHeartbeatGeneratorInputsMarkdown(payload)}`;
}

function decodeTaskBodyRenderParams(request: JsonObject): TaskBodyRenderParams {
  return {
    goal_id: strParam(request.goal_id),
    active_state: strParam(request.active_state),
    cli_preflight: strParam(request.cli_preflight),
    pr_review_pre_quota_command: strParam(request.pr_review_pre_quota_command),
    quota_guard_command: strParam(request.quota_guard_command),
    quota_spend_command: strParam(request.quota_spend_command),
    refresh_state_command: strParam(request.refresh_state_command),
    progress_refresh_state_command: strParam(request.progress_refresh_state_command),
    material_queue_rule: strParam(request.material_queue_rule),
    permission_rule: strParam(request.permission_rule),
    cli_bin: strParam(request.cli_bin),
    agent_scope_instruction: strParam(request.agent_scope_instruction),
    expanded_prompt_command: strParam(request.expanded_prompt_command),
    compact_prompt_command: strParam(request.compact_prompt_command),
    brief_prompt_command: strParam(request.brief_prompt_command),
    thin_prompt_command: strParam(request.thin_prompt_command),
    reward_memory_rule: optionalStrParam(request.reward_memory_rule),
    antigravity_app: request.antigravity_app === true,
    captured_context: request.captured_context === true,
    resumed_codex_session: request.resumed_codex_session === true,
    rules_in_guard: request.rules_in_guard === true,
    turn_bootstrap: optionalStrParam(request.turn_bootstrap),
    windows_host: request.windows_host === true,
  };
}

export function evaluateHeartbeatTaskBody(params: JsonObject): JsonObject {
  const request = requireJsonObject(params, "heartbeat.task_body.evaluate params");
  const action = request.action;
  if (typeof action !== "string" || action.length === 0) {
    throw new EffectRuntimeRequestError(
      "heartbeat.task_body.evaluate action must be a non-empty string",
      "invalid_request",
    );
  }

  switch (action) {
    case "render_compact_policy_tail":
      return {
        result: renderCompactPolicyTail(
          strParam(request.material_queue_rule),
          strParam(request.permission_rule),
        ),
      };
    case "bind_exact_turn_settlement_task_body":
      return {
        result: bindExactTurnSettlementTaskBody(
          strParam(request.task_body),
          request.turn_instance_id === null || request.turn_instance_id === undefined
            ? null
            : strParam(request.turn_instance_id),
          {
            turnBootstrapBound:
              request.turn_bootstrap_bound === null || request.turn_bootstrap_bound === undefined
                ? null
                : strParam(request.turn_bootstrap_bound),
            windowsHost: request.windows_host === true,
          },
        ),
      };
    case "render_heartbeat_task_body":
      return {result: renderHeartbeatTaskBody(decodeTaskBodyRenderParams(request))};
    case "render_brief_heartbeat_task_body":
      return {result: renderBriefHeartbeatTaskBody(decodeTaskBodyRenderParams(request))};
    case "render_compact_heartbeat_task_body":
      return {result: renderCompactHeartbeatTaskBody(decodeTaskBodyRenderParams(request))};
    case "render_visible_goal_task_body":
      return {result: renderVisibleGoalTaskBody(decodeTaskBodyRenderParams(request))};
    case "render_traex_visible_goal_task_body":
      return {result: renderTraexVisibleGoalTaskBody(decodeTaskBodyRenderParams(request))};
    case "render_goal_task_body":
      return {
        result: renderGoalTaskBody({
          goal_id: strParam(request.goal_id),
          active_state: strParam(request.active_state),
          host_preamble: strParam(request.host_preamble),
          completion_subject: strParam(request.completion_subject),
          pr_review_pre_quota_command: strParam(request.pr_review_pre_quota_command),
          quota_guard_command: strParam(request.quota_guard_command),
          material_queue_rule: strParam(request.material_queue_rule),
          permission_rule: strParam(request.permission_rule),
          agent_scope_instruction: strParam(request.agent_scope_instruction),
          host_wait_rule: strParam(request.host_wait_rule),
          work_rule: optionalStrParam(request.work_rule),
          captured_context: request.captured_context === true,
        }),
      };
    case "render_thin_heartbeat_task_body":
      return {result: renderThinHeartbeatTaskBody(decodeTaskBodyRenderParams(request))};
    case "render_observed_app_wake": {
      const payload = requireJsonObject(request.payload, "payload");
      return {
        result: renderObservedAppWake(payload, {
          turnBootstrap: optionalStrParam(request.turn_bootstrap),
          windowsHost: request.windows_host === true,
          agentScopeInstruction: optionalStrParam(request.agent_scope_instruction),
        }),
      };
    }
    case "render_heartbeat_generator_inputs_markdown": {
      const payload = requireJsonObject(request.payload, "payload");
      return {result: renderHeartbeatGeneratorInputsMarkdown(payload)};
    }
    case "render_heartbeat_prompt_error_markdown": {
      const payload = requireJsonObject(request.payload, "payload");
      return {result: renderHeartbeatPromptErrorMarkdown(payload)};
    }
    case "render_heartbeat_prompt_markdown": {
      const payload = requireJsonObject(request.payload, "payload");
      return {result: renderHeartbeatPromptMarkdown(payload)};
    }
    default:
      throw new EffectRuntimeRequestError(
        `unsupported heartbeat.task_body.evaluate action: ${action}`,
        "invalid_request",
      );
  }
}
