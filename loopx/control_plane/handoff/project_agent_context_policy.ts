/**
 * TypeScript single-authority owner for read-only project-agent handoff context
 * and review-packet handoff context projections.
 */
import {isPythonWhitespaceCode} from "../coordination/python_whitespace.ts";
import {compactPythonWhitespace} from "../coordination/todo_agents.ts";
import type {JsonObject} from "../runtime_decode.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {legacyTodoPriority, todoPriorityRank} from "../todos/priority.ts";

const HANDOFF_MONITOR_TASK_CLASSES = new Set([
  "blocker",
  "continuous_monitor",
  "monitor",
  "user_gate",
]);
const HANDOFF_ADVANCEMENT_TASK_CLASSES = new Set([
  "advancement_task",
  "execution_task",
  "delivery_task",
]);
const HANDOFF_MONITOR_MARKERS = [
  "monitor",
  "observation",
  "readiness",
  "watch",
  "poll",
  "dependency monitor",
  "观察",
  "监控",
  "等待",
] as const;

const LOCAL_ABSOLUTE_PATH_PATTERN =
  /(^|[\s`'"=:(])(?:\/[A-Za-z0-9._-]+(?:\/[^\s`'",)]+)+|[A-Za-z]:[\\/][^\s`'",)]+)/g;

const SHLEX_UNSAFE_PATTERN = /[^A-Za-z0-9_@%+=:,./-]/;

function isRecord(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function pyStr(value: unknown): string {
  if (value === null || value === undefined) return "None";
  if (typeof value === "boolean") return value ? "True" : "False";
  return String(value);
}

function truthyStr(value: unknown): string {
  if (value === null || value === undefined || value === false || value === 0 || value === "") {
    return "";
  }
  return pyStr(value);
}

function pySplitlines(text: string): string[] {
  if (!text) return [];
  const lines = text.split(/\r\n|\n|\r/);
  if (lines.length > 0 && lines[lines.length - 1] === "" && /[\r\n]$/.test(text)) {
    lines.pop();
  }
  return lines;
}

function shlexQuote(value: string): string {
  if (!value) return "''";
  if (!SHLEX_UNSAFE_PATTERN.test(value)) return value;
  return `'${value.replaceAll("'", "'\"'\"'")}'`;
}

export function redactLocalAbsolutePaths(value: string): string {
  return value.replace(LOCAL_ABSOLUTE_PATH_PATTERN, "$1<local-path>");
}

export function compactPacketText(value: unknown, limit = 180): string {
  const compact = compactPythonWhitespace(pyStr(value));
  const codePoints = Array.from(compact);
  if (codePoints.length <= limit) return compact;
  let end = Math.max(0, limit - 1);
  while (end > 0) {
    const code = codePoints[end - 1]?.codePointAt(0);
    if (code === undefined || !isPythonWhitespaceCode(code)) {
      break;
    }
    end -= 1;
  }
  return `${codePoints.slice(0, end).join("")}…`;
}

export function compactShellCommand(command: string): string {
  const parts: string[] = [];
  for (const line of pySplitlines(command)) {
    let part = line.trim();
    if (part.endsWith("\\")) {
      part = part.slice(0, -1).trimEnd();
    }
    if (part) parts.push(part);
  }
  return parts.join(" ");
}

export function commandBlock(command: string | null | undefined, compact = false): string {
  if (!command) return "（当前没有可执行命令；先读取 status/history。）";
  const rendered = compact ? compactShellCommand(command) : command;
  return ["```bash", rendered, "```"].join("\n");
}

export function compactLastBashCommandBlock(text: string): string {
  const lines = pySplitlines(text);
  let start = -1;
  for (let idx = lines.length - 1; idx >= 0; idx -= 1) {
    if (lines[idx] === "```bash") {
      start = idx;
      break;
    }
  }
  if (start < 0) return text;
  const end = lines.indexOf("```", start + 1);
  if (end < 0) return text;
  const command = lines.slice(start + 1, end).join("\n");
  const compactCommand = compactShellCommand(command);
  return [...lines.slice(0, start + 1), compactCommand, ...lines.slice(end)].join("\n");
}

function withinHandoffBudget(text: string, budget?: JsonObject | null): boolean {
  const maxLines =
    isRecord(budget) && typeof budget.max_lines === "number" ? Math.trunc(budget.max_lines) : 16;
  const maxChars =
    isRecord(budget) && typeof budget.max_chars === "number"
      ? Math.trunc(budget.max_chars)
      : 1800;
  return pySplitlines(text).length <= maxLines && text.length <= maxChars;
}

export function normalizeProjectAgentHandoffText(
  text: string,
  budget?: JsonObject | null,
): string {
  if (withinHandoffBudget(text, budget)) return text;
  return compactLastBashCommandBlock(text);
}

export function buildStatusCommand(statusPayload: JsonObject): string {
  const registry = truthyStr(statusPayload.registry) || "<registry>";
  const runtimeRoot = truthyStr(statusPayload.runtime_root) || "<runtime-root>";
  return [
    "loopx \\",
    `  --registry ${shlexQuote(registry)} \\`,
    `  --runtime-root ${shlexQuote(runtimeRoot)} \\`,
    "  --format json \\",
    "  status",
  ].join("\n");
}

export function buildHistoryCommand(statusPayload: JsonObject, goalId: string): string {
  const registry = truthyStr(statusPayload.registry) || "<registry>";
  const runtimeRoot = truthyStr(statusPayload.runtime_root) || "<runtime-root>";
  return [
    "loopx \\",
    `  --registry ${shlexQuote(registry)} \\`,
    `  --runtime-root ${shlexQuote(runtimeRoot)} \\`,
    "  history \\",
    `  --goal-id ${shlexQuote(goalId)} \\`,
    "  --limit 3",
  ].join("\n");
}

export function buildReadOnlyMapCommand(statusPayload: JsonObject, goalId: string): string {
  const registry = truthyStr(statusPayload.registry) || "<registry>";
  const runtimeRoot = truthyStr(statusPayload.runtime_root) || "<runtime-root>";
  return [
    "loopx \\",
    `  --registry ${shlexQuote(registry)} \\`,
    `  --runtime-root ${shlexQuote(runtimeRoot)} \\`,
    "  read-only-map \\",
    `  --goal-id ${shlexQuote(goalId)} \\`,
    "  --dry-run",
  ].join("\n");
}

export function buildQuotaShouldRunCommand(statusPayload: JsonObject, goalId: string): string {
  const registry = truthyStr(statusPayload.registry) || "<registry>";
  return [
    "loopx",
    `--registry ${shlexQuote(registry)}`,
    "--format json",
    "quota should-run",
    `--goal-id ${shlexQuote(goalId)}`,
    "--runtime-profile generic_cli",
  ].join(" ");
}

export function findGoal(statusPayload: JsonObject, goalId: string): JsonObject | null {
  const runHistory = statusPayload.run_history;
  if (!isRecord(runHistory)) return null;
  const goals = Array.isArray(runHistory.goals) ? runHistory.goals : [];
  for (const goal of goals) {
    if (isRecord(goal) && goal.id === goalId) return goal;
  }
  return null;
}

export function findQueueItem(statusPayload: JsonObject, goalId: string): JsonObject | null {
  const attentionQueue = statusPayload.attention_queue;
  if (!isRecord(attentionQueue)) return null;
  const items = Array.isArray(attentionQueue.items) ? attentionQueue.items : [];
  for (const item of items) {
    if (isRecord(item) && item.goal_id === goalId) return item;
  }
  return null;
}

export function latestRun(goal: JsonObject | null): JsonObject | null {
  if (!isRecord(goal)) return null;
  const runs = goal.latest_runs;
  if (Array.isArray(runs) && runs.length > 0 && isRecord(runs[0])) return runs[0];
  return null;
}

export function handoffFollowthroughSummary(item: JsonObject | null): string | null {
  if (!isRecord(item)) return null;
  const readiness = isRecord(item.handoff_readiness) ? item.handoff_readiness : {};
  const latest = isRecord(readiness.post_handoff_latest_run)
    ? readiness.post_handoff_latest_run
    : {};
  if (Object.keys(latest).length === 0) return null;
  const classification = truthyStr(latest.classification).trim() || "unknown";
  const scale = truthyStr(latest.delivery_batch_scale).trim() || "unknown";
  const generatedAt = truthyStr(latest.generated_at).trim();
  const streak = readiness.post_handoff_small_scale_streak;
  const streakText =
    typeof streak === "number" && Number.isInteger(streak) ? `, small_streak=${streak}` : "";
  const suffix = generatedAt ? `, at=${generatedAt}` : "";
  return compactPacketText(
    `post_handoff_run=${classification}, scale=${scale}${streakText}${suffix}`,
    440,
  );
}

export function authorityMaterialSummary(goal: JsonObject | null): string | null {
  if (!isRecord(goal)) return null;
  const registry = goal.authority_registry;
  if (!isRecord(registry) || !registry.declared) return null;
  const materialTotal = Math.trunc(Number(registry.project_material_count || 0));
  const topicCount = Math.trunc(Number(registry.topic_authority_count || 0));
  if (materialTotal <= 0 && topicCount <= 0) return null;
  const parts = [
    `topics=${topicCount}`,
    `materials=${materialTotal}`,
    `repositories=${Math.trunc(Number(registry.project_material_repository_count || 0))}`,
    `owner_review_required=${Math.trunc(Number(registry.project_material_owner_review_required_count || 0))}`,
    `stale=${Math.trunc(Number(registry.project_material_stale_count || 0))}`,
    `current_authority=${Math.trunc(Number(registry.project_material_current_authority_count || 0))}`,
    `risk=${truthyStr(registry.conflict_risk) || "unknown"}`,
  ];
  return `authority/material: ${parts.join(", ")}`;
}

export function inferActionKind(item: JsonObject | null, goal: JsonObject | null): string {
  const run = latestRun(goal);
  let missingGates = isRecord(item) ? item.missing_gates : null;
  if (!Array.isArray(missingGates) && isRecord(run)) {
    const readiness = run.controller_readiness;
    missingGates = isRecord(readiness) ? readiness.missing_gates : null;
  }
  const missingGateSet = new Set<string>();
  if (Array.isArray(missingGates)) {
    for (const gate of missingGates) {
      if (gate) missingGateSet.add(pyStr(gate));
    }
  }
  if (isRecord(item) && item.severity === "high") return "health";
  if (missingGateSet.has("human_reward_capture")) return "reward";
  const waitingOn = isRecord(item) ? pyStr(item.waiting_on) : "";
  if (waitingOn === "controller" || waitingOn === "user_or_controller") return "controller";
  if (waitingOn === "external_evidence") return "evidence";
  if (waitingOn === "codex") {
    const quota = isRecord(item) && isRecord(item.quota) ? item.quota : {};
    const asset = isRecord(item) && isRecord(item.project_asset) ? item.project_asset : {};
    const assetQuota = isRecord(asset.quota) ? asset.quota : {};
    if (quota.state === "focus_wait" || assetQuota.state === "focus_wait") return "focus_wait";
    return "codex";
  }
  return "status";
}

export function operatorGateApprovedHandoff(
  item: JsonObject | null,
  goal: JsonObject | null,
): boolean {
  if (!isRecord(item) || !item.agent_command) return false;
  if (truthyStr(item.status) === "operator_gate_approved") return true;
  const run = latestRun(goal);
  const operatorGate = isRecord(run) ? run.operator_gate : null;
  return (
    isRecord(operatorGate) &&
    operatorGate.decision === "approve" &&
    Boolean(operatorGate.agent_command)
  );
}

export function connectedDeliveryHandoff(
  item: JsonObject | null,
  goal: JsonObject | null = null,
): boolean {
  if (!isRecord(item)) return false;
  let adapterStatus = truthyStr(item.adapter_status).trim();
  if (adapterStatus !== "connected-delivery" && isRecord(goal)) {
    adapterStatus = truthyStr(goal.adapter_status).trim();
  }
  if (adapterStatus !== "connected-delivery") return false;
  if (truthyStr(item.waiting_on) !== "codex") return false;
  const quota = isRecord(item.quota) ? item.quota : {};
  return truthyStr(quota.state) === "eligible";
}

export function projectAgentCommand(
  statusPayload: JsonObject,
  goalId: string,
  kind: string,
  item: JsonObject | null,
  goal: JsonObject | null = null,
): string {
  if (kind === "reward") return buildHistoryCommand(statusPayload, goalId);
  if (
    isRecord(item) &&
    item.agent_command &&
    (kind === "controller" || kind === "codex" || operatorGateApprovedHandoff(item, goal))
  ) {
    return pyStr(item.agent_command);
  }
  if (kind === "controller") return buildReadOnlyMapCommand(statusPayload, goalId);
  if (kind === "codex") {
    if (connectedDeliveryHandoff(item, goal)) {
      return buildQuotaShouldRunCommand(statusPayload, goalId);
    }
    return buildHistoryCommand(statusPayload, goalId);
  }
  if (kind === "focus_wait") return buildHistoryCommand(statusPayload, goalId);
  return buildStatusCommand(statusPayload);
}

export function targetGoalGuard(goalId: string): string {
  return (
    `目标校验：本段只适用于 goal_id=\`${goalId}\`；如果与你当前 active goal ` +
    "或 registry entry 不一致，停止并回报目标不匹配。"
  );
}

export function agentContextRule(): string {
  return (
    "上下文规则：本段只携带最小当前指令；如需核验上下文，只读目标 active " +
    "state/status/history 和本命令输出，不要从旧聊天或旧 packet 拼当前状态。"
  );
}

export function projectAgentSection(params: {
  kind: string;
  command: string;
  goalId: string;
  agentTodoText?: string | null;
  agentTodoItems?: string[] | null;
  authoritySummary?: string | null;
  projectAssetSourceText?: string | null;
  agentMemberText?: string | null;
  handoffFollowthroughText?: string | null;
  handoffDeliveryContractText?: string | null;
  replanContext?: JsonObject | null;
  approvedOperatorGate?: boolean;
  connectedDelivery?: boolean;
  connectedDeliveryBoundaryLine?: string | null;
  budget?: JsonObject | null;
}): string {
  const goalGuard = targetGoalGuard(params.goalId);
  const contextRule = agentContextRule();
  const todoLine = params.agentTodoText ? `Agent 待办：${params.agentTodoText}` : null;
  const extraTodoLines: string[] = [];
  const extraItems = (params.agentTodoItems ?? []).slice(1, 3);
  for (let idx = 0; idx < extraItems.length; idx += 1) {
    const text = extraItems[idx];
    if (text) extraTodoLines.push(`Agent 待办候选 ${idx + 2}：${text}`);
  }
  const authorityLine = params.authoritySummary
    ? `材料上下文：${params.authoritySummary}；只用这些脱敏计数判断 freshness / owner gap，不要要求内部链接或原文。`
    : null;
  const sourceLine = params.projectAssetSourceText
    ? `项目资产来源：${params.projectAssetSourceText}`
    : null;
  const memberLine = params.agentMemberText ? `Agent 成员：${params.agentMemberText}` : null;
  const followthroughLine = params.handoffFollowthroughText
    ? `交付观测：${params.handoffFollowthroughText}`
    : null;
  const deliveryContractLine = params.handoffDeliveryContractText
    ? `交付合同：${params.handoffDeliveryContractText}`
    : null;
  const evidenceLines: string[] = [];
  if (isRecord(params.replanContext) && Array.isArray(params.replanContext.evidence)) {
    for (const row of params.replanContext.evidence.slice(0, 1)) {
      if (isRecord(row)) {
        evidenceLines.push(`${pyStr(row.evidence_ref)}: ${pyStr(row.summary)}`);
      }
    }
  }
  const requiredReadLine =
    params.replanContext !== null && params.replanContext !== undefined
      ? `重规划上下文（replan_context）：${evidenceLines.join("；") || "当前 Agent 没有匹配证据。"}`
      : null;
  const contextLines: Array<string | null> = [
    goalGuard,
    contextRule,
    sourceLine,
    memberLine,
    requiredReadLine,
    todoLine,
    ...extraTodoLines,
    authorityLine,
    followthroughLine,
    deliveryContractLine,
  ];
  let lines: Array<string | null>;
  if (params.approvedOperatorGate) {
    lines = [
      ...contextLines,
      "转发条件：operator gate 已记录为 approve；本段只用于把已批准的 agent_command 交给目标项目 Agent。",
      "执行边界：只执行下面命令；这是只读/dry-run 执行，不是写权限、主控接管或生产动作授权。",
      "停止条件：命令失败，或需要写入、run history append、生产动作、更高权限时，停下并用中文回报结果。",
      "",
      commandBlock(params.command),
    ];
  } else if (params.connectedDelivery && params.kind === "codex") {
    lines = [
      ...contextLines,
      "转发条件：目标 registry 已是 connected-delivery，且 quota/owner/gate 显示 codex-ready；本段用于目标项目 Agent 做真实 delivery。",
      params.connectedDeliveryBoundaryLine ||
        "执行边界：先执行下面 quota guard；若 should_run=true，读取 active state/status/execution_profile 后，选择一个 write_scope 内的 bounded delivery segment，可改文件、验证、写回、spend。",
      "停止条件：只能继续 isolated test、surface-only 下游传播，或需要未授权写入范围、生产动作、destructive git、私密材料时，回报 blocker，不 spend。",
      "",
      commandBlock(params.command, true),
    ];
  } else if (params.kind === "reward") {
    lines = [
      ...contextLines,
      "转发条件：只有用户已经真实记录 run-bound human_reward 后，才把本段发给项目 Agent。",
      "执行边界：不要替用户写 reward；active state 只做摘要，reward 的权威来源是 run-bound human_reward overlay。",
      "停止条件：如果 reward 还停留在 dry-run / 草稿 / 口头判断，停下等待用户记录；如果已经记录，只用下面 history 路径读取。",
      "",
      commandBlock(params.command),
    ];
  } else if (params.kind === "controller") {
    lines = [
      ...contextLines,
      "转发条件：只有用户已经明确同意 read-only/controller dry-run 后，才把本段发给项目 Agent。",
      "执行边界：只执行下面只读或 dry-run 项目路径；不要运行用户本地 Gate 记录草稿。",
      "停止条件：需要真实 approval、write-control、run history append、生产动作或命令失败时，停下等明确授权。",
      "",
      commandBlock(params.command),
    ];
  } else if (params.kind === "focus_wait") {
    lines = [
      ...contextLines,
      "转发条件：仅当目标项目 Agent 需要当前等待边界时转发；这不是恢复 delivery 的授权。",
      "执行边界：只读 status/history，确认当前 owner blocker、证据入口和 stop condition；不要继续实现、adapter work、写入或生产动作。",
      "停止条件：没有新的 owner evidence、clean baseline 或外部 eval 时，保持 focus_wait 并用中文回报仍在等待什么。",
      "",
      commandBlock(params.command),
    ];
  } else {
    lines = [
      ...contextLines,
      "转发条件：只有用户已经同意 safe local path 后，才把本段发给项目 Agent。",
      "执行边界：读取本项目 status/history 后，只执行下面只读或 dry-run 路径。",
      "停止条件：需要真实写 reward、approval、write-control、run history append、生产动作或命令失败时，停下等明确授权。",
      "",
      commandBlock(params.command),
    ];
  }
  const joined = lines.filter((line): line is string => Boolean(line)).join("\n");
  return normalizeProjectAgentHandoffText(joined, params.budget);
}

// ---------------------------------------------------------------------------
// Review-packet handoff context read model
// ---------------------------------------------------------------------------

export function handoffTodoPriorityRank(text: string): number {
  return todoPriorityRank(legacyTodoPriority(text).priority);
}

export function handoffTodoTaskRank(item: JsonObject, text: string): number {
  const taskClass = truthyStr(item.task_class).trim().toLowerCase();
  if (HANDOFF_ADVANCEMENT_TASK_CLASSES.has(taskClass)) return 0;
  if (HANDOFF_MONITOR_TASK_CLASSES.has(taskClass)) return 1;
  const lowered = text.toLowerCase();
  for (const marker of HANDOFF_MONITOR_MARKERS) {
    if (lowered.includes(marker)) return 1;
  }
  return 0;
}

export function handoffTodoRank(
  item: JsonObject,
  text: string,
  ordinal: number,
): [number, number, number] {
  const stableIndex =
    typeof item.index === "number" && Number.isInteger(item.index) ? item.index : ordinal;
  return [handoffTodoTaskRank(item, text), handoffTodoPriorityRank(text), stableIndex];
}

export function openTodoTexts(
  todos: unknown,
  limit = 3,
  rankForHandoff = false,
): string[] {
  if (!isRecord(todos)) return [];
  let items = Array.isArray(todos.items) ? todos.items : [];
  if (items.length === 0 && Array.isArray(todos.first_open_items)) {
    items = todos.first_open_items;
  }
  const result: string[] = [];
  const rankedResult: Array<{rank: [number, number, number]; text: string}> = [];
  for (let ordinal = 0; ordinal < items.length; ordinal += 1) {
    const item = items[ordinal];
    if (!isRecord(item) || item.done) continue;
    const text = truthyStr(item.text).trim();
    if (!text) continue;
    const claimedBy = truthyStr(item.claimed_by).trim();
    const displayText = claimedBy ? `${text} claimed_by=${claimedBy}` : text;
    if (rankForHandoff) {
      rankedResult.push({
        rank: handoffTodoRank(item, text, ordinal),
        text: compactPacketText(displayText),
      });
      continue;
    }
    result.push(compactPacketText(displayText));
    if (result.length >= limit) return result;
  }
  if (rankForHandoff) {
    rankedResult.sort(
      (a, b) =>
        a.rank[0] - b.rank[0] || a.rank[1] - b.rank[1] || a.rank[2] - b.rank[2],
    );
    return rankedResult.slice(0, limit).map((entry) => entry.text);
  }
  return result;
}

export function todoTextsFromProjectAsset(
  item: JsonObject | null,
  key: string,
  limit = 3,
): string[] {
  if (!isRecord(item)) return [];
  const projectAsset = isRecord(item.project_asset) ? item.project_asset : {};
  const summary = isRecord(projectAsset[key]) ? (projectAsset[key] as JsonObject) : {};
  const rankForHandoff = key === "agent_todos";
  const summaryItems = openTodoTexts(summary, limit, rankForHandoff);
  if (summaryItems.length > 0) return summaryItems;
  const nextText = truthyStr(summary.next).trim();
  if (nextText) return [compactPacketText(nextText)];
  return openTodoTexts(item[key], limit, rankForHandoff);
}

export function agentLaneTodoText(item: JsonObject | null): string | null {
  if (!isRecord(item)) return null;
  const projectAsset = isRecord(item.project_asset) ? item.project_asset : {};
  const lane = isRecord(projectAsset.agent_lane_next_action)
    ? projectAsset.agent_lane_next_action
    : isRecord(item.agent_lane_next_action)
      ? item.agent_lane_next_action
      : null;
  if (!lane) return null;
  let text = truthyStr(lane.text || lane.title).trim();
  if (!text) return null;
  const claimedBy = truthyStr(lane.claimed_by).trim();
  if (claimedBy) text = `${text} claimed_by=${claimedBy}`;
  return compactPacketText(text);
}

export function agentTodoTextsForHandoff(item: JsonObject | null, limit = 3): string[] {
  const items = todoTextsFromProjectAsset(item, "agent_todos", limit);
  const laneText = agentLaneTodoText(item);
  if (!laneText) return items;
  return [laneText, ...items.filter((text) => text !== laneText)].slice(0, limit);
}

export function agentMemberFromItem(item: JsonObject | null): JsonObject | null {
  if (!isRecord(item)) return null;
  const projectAsset = isRecord(item.project_asset) ? item.project_asset : {};
  let member = isRecord(projectAsset.agent_member) ? projectAsset.agent_member : null;
  if (member === null && isRecord(item.agent_member)) {
    member = item.agent_member;
  }
  return member;
}

export function agentMemberSummary(item: JsonObject | null): string | null {
  const member = agentMemberFromItem(item);
  if (!member) return null;
  const rawClaims = Array.isArray(member.current_claims) ? member.current_claims : [];
  const claims = rawClaims.map((claim) => pyStr(claim).trim()).filter(Boolean);
  const parts = [
    `agent=${pyStr(member.agent_id)}`,
    `agent_model=${pyStr(member.agent_model)}`,
    "authority=advisory_projection",
  ];
  if (member.profile_role) parts.push(`profile_role=${pyStr(member.profile_role)}`);
  if (member.scope_summary) parts.push(`scope=${pyStr(member.scope_summary)}`);
  if (member.worktree_policy) parts.push(`worktree_policy=${pyStr(member.worktree_policy)}`);
  if (claims.length > 0) parts.push(`claims=${claims.slice(0, 5).join(",")}`);
  if (member.handoff_assignment_status) {
    parts.push(`handoff_assignment=${pyStr(member.handoff_assignment_status)}`);
  }
  return compactPacketText(parts.filter(Boolean).join(" "));
}

export function projectAssetSource(item: JsonObject | null): string {
  return isRecord(item) && isRecord(item.project_asset)
    ? "project_asset"
    : "legacy_raw_fallback";
}

export function projectAssetSourceLine(source: string): string {
  if (source === "project_asset") {
    return "project_asset（owner/gate/next/stop 来自 attention_queue.project_asset）";
  }
  return (
    "legacy/raw fallback（未收到 project_asset；summary/action/todos " +
    "来自 raw queue/status 降级判断，不能当 owner/gate/stop authority）"
  );
}

export function dispatchProjectAgentContextPolicy(params: JsonObject): unknown {
  const op = typeof params.op === "string" ? params.op : "";
  switch (op) {
    case "redact_local_absolute_paths":
      return redactLocalAbsolutePaths(pyStr(params.value));
    case "compact_packet_text":
      return compactPacketText(
        params.value,
        typeof params.limit === "number" ? params.limit : 180,
      );
    case "compact_shell_command":
      return compactShellCommand(pyStr(params.command));
    case "command_block":
      return commandBlock(
        typeof params.command === "string" ? params.command : null,
        params.compact === true,
      );
    case "compact_last_bash_command_block":
      return compactLastBashCommandBlock(pyStr(params.text));
    case "normalize_handoff_text":
      return normalizeProjectAgentHandoffText(
        pyStr(params.text),
        isRecord(params.budget) ? params.budget : null,
      );
    case "build_status_command":
      return buildStatusCommand(isRecord(params.status_payload) ? params.status_payload : {});
    case "build_history_command":
      return buildHistoryCommand(
        isRecord(params.status_payload) ? params.status_payload : {},
        pyStr(params.goal_id),
      );
    case "build_read_only_map_command":
      return buildReadOnlyMapCommand(
        isRecord(params.status_payload) ? params.status_payload : {},
        pyStr(params.goal_id),
      );
    case "build_quota_should_run_command":
      return buildQuotaShouldRunCommand(
        isRecord(params.status_payload) ? params.status_payload : {},
        pyStr(params.goal_id),
      );
    case "find_goal":
      return findGoal(
        isRecord(params.status_payload) ? params.status_payload : {},
        pyStr(params.goal_id),
      );
    case "find_queue_item":
      return findQueueItem(
        isRecord(params.status_payload) ? params.status_payload : {},
        pyStr(params.goal_id),
      );
    case "latest_run":
      return latestRun(isRecord(params.goal) ? params.goal : null);
    case "handoff_followthrough_summary":
      return handoffFollowthroughSummary(isRecord(params.item) ? params.item : null);
    case "authority_material_summary":
      return authorityMaterialSummary(isRecord(params.goal) ? params.goal : null);
    case "infer_action_kind":
      return inferActionKind(
        isRecord(params.item) ? params.item : null,
        isRecord(params.goal) ? params.goal : null,
      );
    case "operator_gate_approved_handoff":
      return operatorGateApprovedHandoff(
        isRecord(params.item) ? params.item : null,
        isRecord(params.goal) ? params.goal : null,
      );
    case "connected_delivery_handoff":
      return connectedDeliveryHandoff(
        isRecord(params.item) ? params.item : null,
        isRecord(params.goal) ? params.goal : null,
      );
    case "project_agent_command":
      return projectAgentCommand(
        isRecord(params.status_payload) ? params.status_payload : {},
        pyStr(params.goal_id),
        pyStr(params.kind),
        isRecord(params.item) ? params.item : null,
        isRecord(params.goal) ? params.goal : null,
      );
    case "target_goal_guard":
      return targetGoalGuard(pyStr(params.goal_id));
    case "agent_context_rule":
      return agentContextRule();
    case "project_agent_section":
      return projectAgentSection({
        kind: pyStr(params.kind),
        command: pyStr(params.command),
        goalId: pyStr(params.goal_id),
        agentTodoText: typeof params.agent_todo_text === "string" ? params.agent_todo_text : null,
        agentTodoItems: Array.isArray(params.agent_todo_items)
          ? params.agent_todo_items.map((entry) => pyStr(entry))
          : null,
        authoritySummary:
          typeof params.authority_summary === "string" ? params.authority_summary : null,
        projectAssetSourceText:
          typeof params.project_asset_source_text === "string"
            ? params.project_asset_source_text
            : null,
        agentMemberText:
          typeof params.agent_member_text === "string" ? params.agent_member_text : null,
        handoffFollowthroughText:
          typeof params.handoff_followthrough_text === "string"
            ? params.handoff_followthrough_text
            : null,
        handoffDeliveryContractText:
          typeof params.handoff_delivery_contract_text === "string"
            ? params.handoff_delivery_contract_text
            : null,
        replanContext: isRecord(params.replan_context) ? params.replan_context : null,
        approvedOperatorGate: params.approved_operator_gate === true,
        connectedDelivery: params.connected_delivery === true,
        connectedDeliveryBoundaryLine:
          typeof params.connected_delivery_boundary_line === "string"
            ? params.connected_delivery_boundary_line
            : null,
        budget: isRecord(params.budget) ? params.budget : null,
      });
    case "assemble": {
      const statusPayload = isRecord(params.status_payload) ? params.status_payload : {};
      const goalId = pyStr(params.goal_id);
      const item = findQueueItem(statusPayload, goalId);
      const goal = findGoal(statusPayload, goalId);
      if (item === null && goal === null) {
        throw new EffectRuntimeRequestError(`goal not found in status payload: ${goalId}`);
      }
      const actionKind =
        typeof params.action_kind === "string" && params.action_kind ? params.action_kind : null;
      const kind = actionKind ?? inferActionKind(item, goal);
      const command = redactLocalAbsolutePaths(
        projectAgentCommand(statusPayload, goalId, kind, item, goal),
      );
      return {
        goal_id: goalId,
        item,
        goal,
        kind,
        command,
        agent_todo_items: agentTodoTextsForHandoff(item),
        asset_source: projectAssetSource(item),
        member: agentMemberFromItem(item),
        member_summary: agentMemberSummary(item),
        authority_summary: authorityMaterialSummary(goal),
        followthrough_summary: handoffFollowthroughSummary(item),
        approved_handoff: operatorGateApprovedHandoff(item, goal),
        delivery_handoff: connectedDeliveryHandoff(item, goal) && kind === "codex",
      };
    }
    case "handoff_todo_priority_rank":
      return handoffTodoPriorityRank(pyStr(params.text));
    case "handoff_todo_task_rank":
      return handoffTodoTaskRank(
        isRecord(params.item) ? params.item : {},
        pyStr(params.text),
      );
    case "handoff_todo_rank":
      return handoffTodoRank(
        isRecord(params.item) ? params.item : {},
        pyStr(params.text),
        typeof params.ordinal === "number" ? Math.trunc(params.ordinal) : 0,
      );
    case "open_todo_texts":
      return openTodoTexts(
        params.todos,
        typeof params.limit === "number" ? Math.trunc(params.limit) : 3,
        params.rank_for_handoff === true,
      );
    case "todo_texts_from_project_asset":
      return todoTextsFromProjectAsset(
        isRecord(params.item) ? params.item : null,
        pyStr(params.key),
        typeof params.limit === "number" ? Math.trunc(params.limit) : 3,
      );
    case "agent_lane_todo_text":
      return agentLaneTodoText(isRecord(params.item) ? params.item : null);
    case "agent_todo_texts_for_handoff":
      return agentTodoTextsForHandoff(
        isRecord(params.item) ? params.item : null,
        typeof params.limit === "number" ? Math.trunc(params.limit) : 3,
      );
    case "agent_member_from_item":
      return agentMemberFromItem(isRecord(params.item) ? params.item : null);
    case "agent_member_summary":
      return agentMemberSummary(isRecord(params.item) ? params.item : null);
    case "project_asset_source":
      return projectAssetSource(isRecord(params.item) ? params.item : null);
    case "project_asset_source_line":
      return projectAssetSourceLine(pyStr(params.source));
    default:
      throw new EffectRuntimeRequestError(
        `unsupported handoff.project_agent_context.project op: ${op}`,
      );
  }
}
