/**
 * TypeScript single-authority policy for human reward validation shaping,
 * active-state coordination, frontmatter/progress-ledger updates, and
 * Markdown rendering (`loopx reward`).
 */

type JsonRecord = Record<string, unknown>;

export interface CompactRewardLessonStep {
  readonly kind: "error" | "validate";
  readonly message?: string;
  readonly label?: string;
  readonly value?: string;
}

export interface CompactRewardLessonResult {
  readonly steps: CompactRewardLessonStep[];
  readonly payload: JsonRecord | null;
}

export interface RewardCoordinationResult {
  readonly active_state_summary: string;
  readonly project_agent_visibility: JsonRecord;
}

export interface InsertProgressLedgerResult {
  readonly text: string;
  readonly inserted: boolean;
}

function asRecord(value: unknown): JsonRecord {
  if (typeof value === "object" && value !== null && !Array.isArray(value)) {
    return value as JsonRecord;
  }
  return {};
}

function isPlainRecord(value: unknown): value is JsonRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function pyTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === 0 || value === "") {
    return false;
  }
  if (Array.isArray(value)) {
    return value.length > 0;
  }
  if (typeof value === "object") {
    return Object.keys(value as JsonRecord).length > 0;
  }
  return true;
}

function pyStr(value: unknown): string {
  if (value === null || value === undefined) {
    return "None";
  }
  if (typeof value === "boolean") {
    return value ? "True" : "False";
  }
  if (typeof value === "string") {
    return value;
  }
  if (typeof value === "number") {
    return String(value);
  }
  return JSON.stringify(value);
}

function pyStrOrEmpty(value: unknown): string {
  return pyTruthy(value) ? pyStr(value) : "";
}

function pySplitLines(text: string): string[] {
  if (text.length === 0) {
    return [];
  }
  const lines: string[] = [];
  let start = 0;
  let i = 0;
  while (i < text.length) {
    const ch = text[i];
    if (ch === "\r") {
      lines.push(text.slice(start, i));
      if (i + 1 < text.length && text[i + 1] === "\n") {
        i += 2;
      } else {
        i += 1;
      }
      start = i;
    } else if (ch === "\n") {
      lines.push(text.slice(start, i));
      i += 1;
      start = i;
    } else {
      i += 1;
    }
  }
  if (start < text.length) {
    lines.push(text.slice(start));
  }
  return lines;
}

export function publicSafeTextGuidance(params: JsonRecord): string {
  const label = typeof params.label === "string" ? params.label : pyStr(params.label);
  const normalized = label.toLowerCase().replaceAll("-", "_");
  if (normalized.includes("next_action") || normalized.includes("recommended_action")) {
    return (
      "this field is usually local-control state; use validate_local_control_text " +
      "for private project routing, or a public-safe alias only on exported surfaces"
    );
  }
  if (normalized.includes("todo")) {
    return (
      "use a compact public-safe todo alias or summary here; keep raw local " +
      "paths, private URLs, task bodies, and logs in evidence/private payloads"
    );
  }
  if (normalized.includes("evidence")) {
    return (
      "use a compact public-safe evidence pointer here; keep raw logs, local " +
      "paths, and private URLs in private payloads"
    );
  }
  return (
    "use a public-safe summary or alias here; keep raw local paths, private " +
    "URLs, and raw evidence in private payloads"
  );
}

function compactRewardLessonScopeValue(
  field: string,
  value: unknown,
  steps: CompactRewardLessonStep[],
): string | string[] | JsonRecord | null {
  if (value === null || value === undefined || value === "") {
    return null;
  }
  if (Array.isArray(value) && value.length === 0) {
    return null;
  }
  if (typeof value === "string") {
    const cleaned = value.trim();
    if (!cleaned) {
      return null;
    }
    steps.push({ kind: "validate", label: `lesson ${field}`, value: cleaned });
    return cleaned;
  }
  if (Array.isArray(value)) {
    const items: string[] = [];
    for (const entry of value) {
      const cleaned = pyStrOrEmpty(entry).trim();
      if (!cleaned) {
        continue;
      }
      steps.push({ kind: "validate", label: `lesson ${field}`, value: cleaned });
      if (!items.includes(cleaned)) {
        items.push(cleaned);
      }
    }
    return items.length > 0 ? items.slice(0, 10) : null;
  }
  if (isPlainRecord(value)) {
    const nested: JsonRecord = {};
    for (const [key, entry] of Object.entries(value)) {
      if (entry === null || entry === undefined || entry === "") {
        continue;
      }
      const cleanedEntry = compactRewardLessonScopeValue(`${field}.${key}`, entry, steps);
      if (cleanedEntry !== null) {
        nested[key] = cleanedEntry;
      }
    }
    return Object.keys(nested).length > 0 ? nested : null;
  }
  return null;
}

export interface CompactRewardLessonScopeValueResult {
  readonly steps: CompactRewardLessonStep[];
  readonly value: string | string[] | JsonRecord | null;
}

export function compactRewardLessonScopeValueEntry(
  params: JsonRecord,
): CompactRewardLessonScopeValueResult {
  const field = typeof params.field === "string" ? params.field : pyStr(params.field);
  const steps: CompactRewardLessonStep[] = [];
  const value = compactRewardLessonScopeValue(field, params.value, steps);
  return { steps, value };
}

export function compactRewardLesson(params: JsonRecord): CompactRewardLessonResult {
  const lesson = asRecord(params.lesson);
  const lessonKinds = Array.isArray(params.lesson_kinds)
    ? params.lesson_kinds.filter((item): item is string => typeof item === "string")
    : [];
  const structuredScopeFields = Array.isArray(params.structured_scope_fields)
    ? params.structured_scope_fields.filter((item): item is string => typeof item === "string")
    : [];

  const steps: CompactRewardLessonStep[] = [];
  const kind = pyStrOrEmpty(lesson.kind).trim();
  const summary = pyStrOrEmpty(lesson.summary).trim();
  if (!lessonKinds.includes(kind)) {
    const sortedKinds = [...lessonKinds].sort();
    steps.push({
      kind: "error",
      message: `lesson kind must be one of: ${sortedKinds.join(", ")}`,
    });
    return { steps, payload: null };
  }
  if (!summary) {
    steps.push({
      kind: "error",
      message: "lesson summary is required when lesson metadata is provided",
    });
    return { steps, payload: null };
  }
  steps.push({ kind: "validate", label: "lesson summary", value: summary });

  const payload: JsonRecord = {
    schema_version: "human_reward_lesson_v0",
    kind,
    summary,
  };

  for (const field of ["avoid", "prefer"] as const) {
    const rawValue = pyTruthy(lesson[field]) ? lesson[field] : [];
    let rawItems: unknown[];
    if (typeof rawValue === "string") {
      rawItems = [rawValue];
    } else if (Array.isArray(rawValue)) {
      rawItems = rawValue;
    } else {
      steps.push({ kind: "error", message: `lesson ${field} must be iterable` });
      return { steps, payload: null };
    }
    const items: string[] = [];
    for (const rawItem of rawItems) {
      const item = pyStrOrEmpty(rawItem).trim();
      if (!item) {
        continue;
      }
      steps.push({ kind: "validate", label: `lesson ${field}`, value: item });
      if (!items.includes(item)) {
        items.push(item);
      }
    }
    if (items.length > 0) {
      payload[field] = items.slice(0, 5);
    }
  }

  for (const field of structuredScopeFields) {
    if (Object.prototype.hasOwnProperty.call(lesson, field)) {
      const compacted = compactRewardLessonScopeValue(field, lesson[field], steps);
      if (compacted !== null) {
        payload[field] = compacted;
      }
    }
  }

  return { steps, payload };
}

export function buildRewardCoordination(params: JsonRecord): RewardCoordinationResult {
  const goalId = pyStr(params.goal_id);
  const selectedRun = asRecord(params.selected_run);
  const reward = asRecord(params.reward);
  const dryRun = pyTruthy(params.dry_run);

  const runGeneratedAt = pyTruthy(selectedRun.generated_at)
    ? pyStr(selectedRun.generated_at)
    : "unknown-run";
  const rewardValue = pyTruthy(reward.reward) ? pyStr(reward.reward) : "unknown";
  const decision = pyTruthy(reward.decision) ? pyStr(reward.decision) : "unknown_decision";
  const verb = dryRun ? "dry-run：将记录" : "已记录";
  let summary =
    `${verb}目标 \`${goalId}\` 的 run \`${runGeneratedAt}\` ` +
    `human_reward=${rewardValue}，decision=\`${decision}\`。` +
    "权威来源是 run-bound `human_reward` overlay；" +
    "active state 只摘要这个指针和下一步。";

  if (pyTruthy(reward.reason_summary)) {
    summary = `${summary} reason_summary：${pyStr(reward.reason_summary)}`;
  }
  if (pyTruthy(reward.follow_up)) {
    summary = `${summary} follow_up：${pyStr(reward.follow_up)}`;
  }
  const lesson = asRecord(reward.lesson);
  const hasLesson = Object.keys(lesson).length > 0;
  if (hasLesson) {
    summary = `${summary} lesson[${pyStr(lesson.kind)}]: ${pyStr(lesson.summary)}`;
  }
  const visibility: JsonRecord = {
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

export function buildActiveStateEntry(params: JsonRecord): string {
  const reward = asRecord(params.reward);
  const activeStateSummary = pyStr(params.active_state_summary);
  const visibility = asRecord(params.project_agent_visibility);
  const fallbackRecordedAt =
    typeof params.fallback_recorded_at === "string" ? params.fallback_recorded_at : "";
  const recordedAt = pyTruthy(reward.recorded_at)
    ? pyStr(reward.recorded_at)
    : fallbackRecordedAt;
  const lines = [`- ${recordedAt}: ${activeStateSummary}`];
  if (pyTruthy(visibility.history_command)) {
    lines.push(`  - project_agent_visibility: \`${pyStr(visibility.history_command)}\``);
  }
  return lines.join("\n");
}

export function updateFrontmatterTimestamp(params: JsonRecord): string {
  const text = typeof params.text === "string" ? params.text : "";
  const updatedAt = typeof params.updated_at === "string" ? params.updated_at : pyStr(params.updated_at);
  if (!text.startsWith("---\n")) {
    return text;
  }
  const end = text.indexOf("\n---", 4);
  if (end < 0) {
    return text;
  }
  let frontmatter = text.slice(0, end);
  const body = text.slice(end);
  if (/^updated_at:\s*.*$/m.test(frontmatter)) {
    frontmatter = frontmatter.replace(/^updated_at:\s*.*$/gm, () => `updated_at: ${updatedAt}`);
  } else {
    frontmatter = `${frontmatter}\nupdated_at: ${updatedAt}`;
  }
  return frontmatter + body;
}

export function insertProgressLedgerEntry(params: JsonRecord): InsertProgressLedgerResult {
  const rawText = typeof params.text === "string" ? params.text : "";
  const entry = typeof params.entry === "string" ? params.entry : "";
  const updatedAt = typeof params.updated_at === "string" ? params.updated_at : "";

  const text = updateFrontmatterTimestamp({ text: rawText, updated_at: updatedAt });
  if (text.includes(entry)) {
    return { text, inserted: false };
  }

  const lines = pySplitLines(text);
  for (let index = 0; index < lines.length; index += 1) {
    if (lines[index].trim() !== "## Progress Ledger") {
      continue;
    }
    let insertAt = index + 1;
    while (insertAt < lines.length && !lines[insertAt].trim()) {
      insertAt += 1;
    }
    lines.splice(insertAt, 0, ...pySplitLines(entry), "");
    return { text: `${lines.join("\n").trimEnd()}\n`, inserted: true };
  }

  const separator = text.endsWith("\n") ? "" : "\n";
  return { text: `${text}${separator}\n## Progress Ledger\n\n${entry}\n`, inserted: true };
}

export function describeActiveStateEffect(params: JsonRecord): string {
  const stateUpdate = asRecord(params.state_update);
  const dryRun = pyTruthy(params.dry_run);
  if (Object.keys(stateUpdate).length === 0 || !pyTruthy(stateUpdate.requested)) {
    return "未请求 active-state 摘要写回";
  }
  const stateFile = pyTruthy(stateUpdate.state_file)
    ? pyStr(stateUpdate.state_file)
    : "unknown state file";
  if (pyTruthy(stateUpdate.already_present)) {
    return `摘要已存在，未重复写入 \`${stateFile}\``;
  }
  if (dryRun && pyTruthy(stateUpdate.would_write)) {
    return `预览：会把摘要写入 \`${stateFile}\` 的 Progress Ledger`;
  }
  if (pyTruthy(stateUpdate.written)) {
    return `已把摘要写入 \`${stateFile}\` 的 Progress Ledger`;
  }
  return `未写入 active state；检查 \`${stateFile}\``;
}

export function describeRunOverlayEffect(params: JsonRecord): string {
  const appended = pyTruthy(params.appended);
  const dryRun = pyTruthy(params.dry_run);
  const rawIndexPath = params.index_path;
  const indexPath = typeof rawIndexPath === "string" && rawIndexPath.length > 0 ? rawIndexPath : null;
  const target = indexPath ? `\`${indexPath}\`` : "run index";
  if (dryRun) {
    return `预览：不会写 ${target}`;
  }
  if (appended) {
    return `已追加 human_reward overlay 到 ${target}`;
  }
  return `未写 ${target}`;
}

export function renderRewardMarkdown(params: JsonRecord): string {
  const payload = asRecord(params.payload);
  const lines = [
    "# LoopX Human Reward",
    "",
    `- ok: \`${pyStr(payload.ok)}\``,
    `- goal: \`${pyStr(payload.goal_id)}\``,
    `- index: \`${pyStr(payload.index_path)}\``,
    `- appended: \`${pyStr(payload.appended)}\``,
    `- dry_run: \`${pyStr(payload.dry_run)}\``,
  ];
  if (pyTruthy(payload.error)) {
    lines.push(`- error: ${pyStr(payload.error)}`);
    return lines.join("\n");
  }

  const selected = asRecord(payload.selected_run);
  const reward = asRecord(payload.human_reward);
  const stateUpdate = asRecord(payload.active_state_update);
  const visibility = asRecord(payload.project_agent_visibility);
  const rawIndexPath = payload.index_path;
  const indexPath = typeof rawIndexPath === "string" ? rawIndexPath : null;
  const dryRun = pyTruthy(payload.dry_run);

  lines.push(
    "",
    "## Write Effect",
    `- selected_run: \`${pyStr(selected.generated_at)}\``,
    "- run_overlay: " +
      describeRunOverlayEffect({
        appended: pyTruthy(payload.appended),
        dry_run: dryRun,
        index_path: indexPath,
      }),
    `- active_state: ${describeActiveStateEffect({ state_update: stateUpdate, dry_run: dryRun })}`,
  );
  if (pyTruthy(visibility.history_command)) {
    lines.push(`- project_agent_visibility: \`${pyStr(visibility.history_command)}\``);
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
  if (pyTruthy(reward.follow_up)) {
    lines.push(`- follow_up: ${pyStr(reward.follow_up)}`);
  }
  const lesson = asRecord(reward.lesson);
  if (Object.keys(lesson).length > 0) {
    lines.push(`- lesson_kind: \`${pyStr(lesson.kind)}\``);
    lines.push(`- lesson_summary: ${pyStr(lesson.summary)}`);
    for (const field of ["avoid", "prefer"] as const) {
      const values = lesson[field];
      if (Array.isArray(values)) {
        const rendered = values.slice(0, 5).map((value) => pyStr(value)).join(", ");
        if (rendered) {
          lines.push(`- lesson_${field}: ${rendered}`);
        }
      }
    }
  }
  if (pyTruthy(payload.active_state_summary)) {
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
