/**
 * TypeScript single-authority policy for human reward compaction, coordination,
 * Progress Ledger writeback formatting, and Markdown rendering
 * (`runtime.reward_rendering.project`).
 *
 * Public-safety text classification stays owned in Python
 * (`validate_public_safe_text` via `TEXT_OWNER_CATEGORIES`); this module owns
 * structured lesson/reward compaction, coordination summaries, YAML frontmatter
 * timestamp updates, Progress Ledger insertion, effect descriptions, and
 * Markdown report rendering.
 */

import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  requireJsonObject,
  requireStringLiteral,
  type JsonObject,
} from "../runtime_decode.ts";

export const REWARD_RENDERING_POLICY_REQUEST_SCHEMA =
  "reward_rendering_policy_request_v0";
export const REWARD_RENDERING_POLICY_RESULT_SCHEMA =
  "reward_rendering_policy_result_v0";

export const REWARD_VALUES = new Set<string>([
  "positive",
  "negative",
  "mixed",
  "neutral",
]);

export const LESSON_KINDS = new Set<string>([
  "route",
  "priority",
  "benchmark_protocol",
  "safety_boundary",
  "operating_rule",
]);

const POLICY_OPERATIONS = [
  "compact_reward_lesson_scope_value",
  "compact_reward_lesson",
  "compact_reward",
  "build_reward_coordination",
  "build_active_state_entry",
  "update_frontmatter_timestamp",
  "insert_progress_ledger_entry",
  "describe_active_state_effect",
  "describe_run_overlay_effect",
  "render_reward_markdown",
] as const;

function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asObject(value: unknown): JsonObject {
  return isPlainObject(value) ? value : {};
}

function isPythonTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === "") {
    return false;
  }
  if (typeof value === "number") return value !== 0 && !Number.isNaN(value);
  if (Array.isArray(value)) return value.length > 0;
  if (isPlainObject(value)) return Object.keys(value).length > 0;
  return true;
}

function pyStr(value: unknown): string {
  if (value === null || value === undefined) return "None";
  if (typeof value === "boolean") return value ? "True" : "False";
  if (typeof value === "string") return value;
  if (typeof value === "number") return String(value);
  return JSON.stringify(value);
}

function pyStrOrEmpty(value: unknown): string {
  if (value === null || value === undefined || value === false || value === "") {
    return "";
  }
  return pyStr(value);
}

function splitLines(text: string): string[] {
  if (!text) return [];
  const raw = text.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  const lines = raw.split("\n");
  if (raw.endsWith("\n")) {
    lines.pop();
  }
  return lines;
}

export function compactScopeValue(
  value: unknown,
): string | string[] | JsonObject | null {
  if (
    value === null ||
    value === undefined ||
    value === "" ||
    (Array.isArray(value) && value.length === 0)
  ) {
    return null;
  }
  if (typeof value === "string") {
    const cleaned = value.trim();
    return cleaned.length > 0 ? cleaned : null;
  }
  if (Array.isArray(value)) {
    const items: string[] = [];
    for (const entry of value) {
      const cleaned = pyStrOrEmpty(entry).trim();
      if (!cleaned) continue;
      if (!items.includes(cleaned)) items.push(cleaned);
    }
    return items.length > 0 ? items.slice(0, 10) : null;
  }
  if (isPlainObject(value)) {
    const nested: JsonObject = {};
    for (const [key, entry] of Object.entries(value)) {
      if (entry === null || entry === undefined || entry === "") continue;
      const compacted = compactScopeValue(entry);
      if (compacted !== null) nested[key] = compacted;
    }
    return Object.keys(nested).length > 0 ? nested : null;
  }
  return null;
}

export function compactRewardLesson(
  lesson: JsonObject,
  structuredScopeFields: readonly string[],
): JsonObject {
  const kind = pyStrOrEmpty(lesson.kind).trim();
  const summary = pyStrOrEmpty(lesson.summary).trim();
  if (!LESSON_KINDS.has(kind)) {
    const allowed = Array.from(LESSON_KINDS).sort().join(", ");
    throw new EffectRuntimeRequestError(`lesson kind must be one of: ${allowed}`);
  }
  if (!summary) {
    throw new EffectRuntimeRequestError(
      "lesson summary is required when lesson metadata is provided",
    );
  }
  const payload: JsonObject = {
    schema_version: "human_reward_lesson_v0",
    kind,
    summary,
  };
  for (const field of ["avoid", "prefer"] as const) {
    const rawValue = lesson[field];
    let rawItems: unknown[];
    if (
      rawValue === null ||
      rawValue === undefined ||
      rawValue === false ||
      rawValue === ""
    ) {
      rawItems = [];
    } else if (typeof rawValue === "string") {
      rawItems = [rawValue];
    } else if (Array.isArray(rawValue)) {
      rawItems = rawValue;
    } else {
      throw new EffectRuntimeRequestError(`lesson ${field} must be iterable`);
    }
    const items: string[] = [];
    for (const rawItem of rawItems) {
      const item = pyStrOrEmpty(rawItem).trim();
      if (!item) continue;
      if (!items.includes(item)) items.push(item);
    }
    if (items.length > 0) {
      payload[field] = items.slice(0, 5);
    }
  }
  for (const field of structuredScopeFields) {
    if (Object.prototype.hasOwnProperty.call(lesson, field)) {
      const compacted = compactScopeValue(lesson[field]);
      if (compacted !== null) {
        payload[field] = compacted;
      }
    }
  }
  return payload;
}

export function compactReward(rawParams: JsonObject): JsonObject {
  const reward = typeof rawParams.reward === "string" ? rawParams.reward : "";
  if (!REWARD_VALUES.has(reward)) {
    const allowed = Array.from(REWARD_VALUES).sort().join(", ");
    throw new EffectRuntimeRequestError(`reward must be one of: ${allowed}`);
  }
  const recordedAt =
    typeof rawParams.recorded_at === "string" && rawParams.recorded_at.length > 0
      ? rawParams.recorded_at
      : typeof rawParams.fallback_recorded_at === "string"
        ? rawParams.fallback_recorded_at
        : "";
  const payload: JsonObject = {
    recorded_at: recordedAt,
    decision: typeof rawParams.decision === "string" ? rawParams.decision : "",
    reward,
    reason_summary:
      typeof rawParams.reason_summary === "string"
        ? rawParams.reason_summary
        : "",
  };
  if (typeof rawParams.follow_up === "string" && rawParams.follow_up.length > 0) {
    payload.follow_up = rawParams.follow_up;
  }
  if (isPlainObject(rawParams.lesson) && Object.keys(rawParams.lesson).length > 0) {
    const scopeFields = Array.isArray(rawParams.structured_scope_fields)
      ? rawParams.structured_scope_fields.filter(
          (f): f is string => typeof f === "string",
        )
      : [];
    payload.lesson = compactRewardLesson(rawParams.lesson, scopeFields);
  }
  return payload;
}

export function buildRewardCoordination(rawParams: JsonObject): JsonObject {
  const goalId = String(rawParams.goal_id ?? "");
  const selectedRun = asObject(rawParams.selected_run);
  const reward = asObject(rawParams.reward);
  const dryRun = rawParams.dry_run === true;
  const runGeneratedAt = pyStrOrEmpty(selectedRun.generated_at) || "unknown-run";
  const rewardValue = pyStrOrEmpty(reward.reward) || "unknown";
  const decision = pyStrOrEmpty(reward.decision) || "unknown_decision";
  const verb = dryRun ? "dry-run：将记录" : "已记录";
  let summary =
    `${verb}目标 \`${goalId}\` 的 run \`${runGeneratedAt}\` ` +
    `human_reward=${rewardValue}，decision=\`${decision}\`。` +
    "权威来源是 run-bound `human_reward` overlay；" +
    "active state 只摘要这个指针和下一步。";
  if (isPythonTruthy(reward.reason_summary)) {
    summary = `${summary} reason_summary：${pyStr(reward.reason_summary)}`;
  }
  if (isPythonTruthy(reward.follow_up)) {
    summary = `${summary} follow_up：${pyStr(reward.follow_up)}`;
  }
  const lesson = asObject(reward.lesson);
  const hasLesson = Object.keys(lesson).length > 0;
  if (hasLesson) {
    summary = `${summary} lesson[${pyStr(lesson.kind)}]: ${pyStr(lesson.summary)}`;
  }
  const visibility: JsonObject = {
    source_of_truth: "run_bound_human_reward_overlay",
    history_command: `loopx history --goal-id ${goalId} --limit 3`,
    active_state_role: "summary_only",
    review_packet_role: "optional_handoff_only",
  };
  if (hasLesson) {
    visibility.lesson_role = "route_warning_only_not_write_control";
  }
  return {
    active_state_summary: summary,
    project_agent_visibility: visibility,
  };
}

export function buildActiveStateEntry(rawParams: JsonObject): string {
  const reward = asObject(rawParams.reward);
  const recordedAt =
    pyStrOrEmpty(reward.recorded_at) ||
    (typeof rawParams.fallback_recorded_at === "string"
      ? rawParams.fallback_recorded_at
      : "");
  const activeSummary = String(rawParams.active_state_summary ?? "");
  const visibility = asObject(rawParams.project_agent_visibility);
  const lines = [`- ${recordedAt}: ${activeSummary}`];
  if (isPythonTruthy(visibility.history_command)) {
    lines.push(
      `  - project_agent_visibility: \`${pyStr(visibility.history_command)}\``,
    );
  }
  return lines.join("\n");
}

export function updateFrontmatterTimestamp(
  text: string,
  updatedAt: string,
): string {
  if (!text.startsWith("---\n")) return text;
  const end = text.indexOf("\n---", 4);
  if (end < 0) return text;
  let frontmatter = text.slice(0, end);
  const body = text.slice(end);
  const pattern = /^updated_at:\s*.*$/m;
  if (pattern.test(frontmatter)) {
    frontmatter = frontmatter.replace(/^updated_at:\s*.*$/gm, () => `updated_at: ${updatedAt}`);
  } else {
    frontmatter = `${frontmatter}\nupdated_at: ${updatedAt}`;
  }
  return frontmatter + body;
}

export function insertProgressLedgerEntry(
  rawText: string,
  entry: string,
  updatedAt: string,
): { text: string; inserted: boolean } {
  const text = updateFrontmatterTimestamp(rawText, updatedAt);
  if (text.includes(entry)) {
    return { text, inserted: false };
  }
  const lines = splitLines(text);
  for (let index = 0; index < lines.length; index += 1) {
    if (lines[index].trim() !== "## Progress Ledger") continue;
    let insertAt = index + 1;
    while (insertAt < lines.length && lines[insertAt].trim().length === 0) {
      insertAt += 1;
    }
    const entryLines = splitLines(entry);
    lines.splice(insertAt, 0, ...entryLines, "");
    return { text: `${lines.join("\n").trimEnd()}\n`, inserted: true };
  }
  const separator = text.endsWith("\n") ? "" : "\n";
  return {
    text: `${text}${separator}\n## Progress Ledger\n\n${entry}\n`,
    inserted: true,
  };
}

export function describeActiveStateEffect(
  stateUpdate: JsonObject,
  dryRun: boolean,
): string {
  if (Object.keys(stateUpdate).length === 0 || !isPythonTruthy(stateUpdate.requested)) {
    return "未请求 active-state 摘要写回";
  }
  const stateFile = isPythonTruthy(stateUpdate.state_file)
    ? pyStr(stateUpdate.state_file)
    : "unknown state file";
  if (isPythonTruthy(stateUpdate.already_present)) {
    return `摘要已存在，未重复写入 \`${stateFile}\``;
  }
  if (dryRun && isPythonTruthy(stateUpdate.would_write)) {
    return `预览：会把摘要写入 \`${stateFile}\` 的 Progress Ledger`;
  }
  if (isPythonTruthy(stateUpdate.written)) {
    return `已把摘要写入 \`${stateFile}\` 的 Progress Ledger`;
  }
  return `未写入 active state；检查 \`${stateFile}\``;
}

export function describeRunOverlayEffect(
  appended: boolean,
  dryRun: boolean,
  indexPath: string | null,
): string {
  const target = indexPath ? `\`${indexPath}\`` : "run index";
  if (dryRun) return `预览：不会写 ${target}`;
  if (appended) return `已追加 human_reward overlay 到 ${target}`;
  return `未写 ${target}`;
}

export function renderRewardMarkdown(payload: JsonObject): string {
  const lines: string[] = [
    "# LoopX Human Reward",
    "",
    `- ok: \`${pyStr(payload.ok)}\``,
    `- goal: \`${pyStr(payload.goal_id)}\``,
    `- index: \`${pyStr(payload.index_path)}\``,
    `- appended: \`${pyStr(payload.appended)}\``,
    `- dry_run: \`${pyStr(payload.dry_run)}\``,
  ];
  if (isPythonTruthy(payload.error)) {
    lines.push(`- error: ${pyStr(payload.error)}`);
    return lines.join("\n");
  }
  const selected = asObject(payload.selected_run);
  const reward = asObject(payload.human_reward);
  const stateUpdate = asObject(payload.active_state_update);
  const visibility = asObject(payload.project_agent_visibility);
  const indexPath =
    typeof payload.index_path === "string" ? payload.index_path : null;
  const dryRun = isPythonTruthy(payload.dry_run);
  lines.push(
    "",
    "## Write Effect",
    `- selected_run: \`${pyStr(selected.generated_at)}\``,
    `- run_overlay: ${describeRunOverlayEffect(isPythonTruthy(payload.appended), dryRun, indexPath)}`,
    `- active_state: ${describeActiveStateEffect(stateUpdate, dryRun)}`,
  );
  if (isPythonTruthy(visibility.history_command)) {
    lines.push(
      `- project_agent_visibility: \`${pyStr(visibility.history_command)}\``,
    );
  }
  lines.push(
    "",
    "## Selected Run",
    `- generated_at: \`${pyStr(selected.generated_at)}\``,
    `- classification: \`${pyStr(selected.classification)}\``,
    `- artifacts: \`${pyStr(selected.json_exists)}/${pyStr(selected.markdown_exists)}\``,
    "",
    "## Reward",
    `- recorded_at: \`${pyStr(reward.recorded_at)}\``,
    `- actor_kind: \`${pyStr(reward.actor_kind)}\``,
    `- decision: \`${pyStr(reward.decision)}\``,
    `- reward: \`${pyStr(reward.reward)}\``,
    `- reason_summary: ${pyStr(reward.reason_summary)}`,
  );
  if (isPythonTruthy(reward.follow_up)) {
    lines.push(`- follow_up: ${pyStr(reward.follow_up)}`);
  }
  const lesson = asObject(reward.lesson);
  if (Object.keys(lesson).length > 0) {
    lines.push(`- lesson_kind: \`${pyStr(lesson.kind)}\``);
    lines.push(`- lesson_summary: ${pyStr(lesson.summary)}`);
    for (const field of ["avoid", "prefer"] as const) {
      const values = lesson[field];
      if (Array.isArray(values)) {
        const rendered = values.slice(0, 5).map(pyStr).join(", ");
        if (rendered) {
          lines.push(`- lesson_${field}: ${rendered}`);
        }
      }
    }
  }
  if (isPythonTruthy(payload.active_state_summary)) {
    lines.push("", "## Active-State Summary", pyStr(payload.active_state_summary));
  }
  if (Object.keys(stateUpdate).length > 0) {
    lines.push(
      "",
      "## Active-State Writeback",
      `- requested: \`${pyStr(stateUpdate.requested)}\``,
      `- state_file: \`${pyStr(stateUpdate.state_file)}\``,
      `- would_write: \`${pyStr(stateUpdate.would_write)}\``,
      `- written: \`${pyStr(stateUpdate.written)}\``,
      `- already_present: \`${pyStr(stateUpdate.already_present)}\``,
    );
  }
  if (Object.keys(visibility).length > 0) {
    lines.push(
      "",
      "## Project-Agent Visibility",
      `- source_of_truth: \`${pyStr(visibility.source_of_truth)}\``,
      `- history_command: \`${pyStr(visibility.history_command)}\``,
      `- active_state_role: \`${pyStr(visibility.active_state_role)}\``,
      `- review_packet_role: \`${pyStr(visibility.review_packet_role)}\``,
    );
  }
  return lines.join("\n");
}

export function evaluateRewardRenderingPolicy(rawRequest: unknown): JsonObject {
  const request = requireJsonObject(
    rawRequest,
    "runtime.reward_rendering.project params",
  );
  if (request.schema_version !== REWARD_RENDERING_POLICY_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      "Reward rendering policy request schema mismatch",
    );
  }
  const operation = requireStringLiteral(
    request.operation,
    POLICY_OPERATIONS,
    "operation",
    "unsupported reward rendering operation",
  );
  if (operation === "compact_reward_lesson_scope_value") {
    return {
      schema_version: REWARD_RENDERING_POLICY_RESULT_SCHEMA,
      operation,
      value: compactScopeValue(request.value),
    };
  }
  if (operation === "compact_reward_lesson") {
    const scopeFields = Array.isArray(request.structured_scope_fields)
      ? request.structured_scope_fields.filter(
          (f): f is string => typeof f === "string",
        )
      : [];
    return {
      schema_version: REWARD_RENDERING_POLICY_RESULT_SCHEMA,
      operation,
      lesson: compactRewardLesson(
        requireJsonObject(request.lesson, "lesson"),
        scopeFields,
      ),
    };
  }
  if (operation === "compact_reward") {
    return {
      schema_version: REWARD_RENDERING_POLICY_RESULT_SCHEMA,
      operation,
      reward: compactReward(request),
    };
  }
  if (operation === "build_reward_coordination") {
    return {
      schema_version: REWARD_RENDERING_POLICY_RESULT_SCHEMA,
      operation,
      coordination: buildRewardCoordination(request),
    };
  }
  if (operation === "build_active_state_entry") {
    return {
      schema_version: REWARD_RENDERING_POLICY_RESULT_SCHEMA,
      operation,
      entry: buildActiveStateEntry(request),
    };
  }
  if (operation === "update_frontmatter_timestamp") {
    return {
      schema_version: REWARD_RENDERING_POLICY_RESULT_SCHEMA,
      operation,
      text: updateFrontmatterTimestamp(
        String(request.text ?? ""),
        String(request.updated_at ?? ""),
      ),
    };
  }
  if (operation === "insert_progress_ledger_entry") {
    return {
      schema_version: REWARD_RENDERING_POLICY_RESULT_SCHEMA,
      operation,
      ...insertProgressLedgerEntry(
        String(request.text ?? ""),
        String(request.entry ?? ""),
        String(request.updated_at ?? ""),
      ),
    };
  }
  if (operation === "describe_active_state_effect") {
    return {
      schema_version: REWARD_RENDERING_POLICY_RESULT_SCHEMA,
      operation,
      description: describeActiveStateEffect(
        asObject(request.state_update),
        request.dry_run === true,
      ),
    };
  }
  if (operation === "describe_run_overlay_effect") {
    return {
      schema_version: REWARD_RENDERING_POLICY_RESULT_SCHEMA,
      operation,
      description: describeRunOverlayEffect(
        request.appended === true,
        request.dry_run === true,
        typeof request.index_path === "string" ? request.index_path : null,
      ),
    };
  }
  return {
    schema_version: REWARD_RENDERING_POLICY_RESULT_SCHEMA,
    operation,
    markdown: renderRewardMarkdown(requireJsonObject(request.payload, "payload")),
  };
}
