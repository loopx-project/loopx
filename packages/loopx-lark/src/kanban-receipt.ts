/**
 * Canonical Lark Kanban sync receipt compactor and Markdown renderer.
 * Migrated from Python `loopx/extensions/lark/presentation/sync_receipt.py`.
 */

const OUTPUT_LIMIT = 1800;

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function compactText(value: unknown, limit: number): string {
  const text = String(value ?? "").trim().replace(/\s+/g, " ");
  const chars = [...text];
  return chars.length <= limit ? text : chars.slice(0, limit - 1).join("").trimEnd() + "...";
}

function commandError(commandResult: Record<string, unknown>): string {
  const parsed = commandResult.json;
  if (isPlainRecord(parsed)) {
    const err = parsed.error;
    if (isPlainRecord(err)) return String(err.message ?? JSON.stringify(err));
    if (err) return String(err);
    if (parsed.msg && parsed.code !== null && parsed.code !== undefined && parsed.code !== 0) {
      return String(parsed.msg);
    }
  }
  const stderr = String(commandResult.stderr ?? "").trim().replace(/\s+/g, " ");
  const output = stderr || String(commandResult.stdout ?? "").trim().replace(/\s+/g, " ");
  return [...output.slice(0, 2 * OUTPUT_LIMIT)].slice(0, OUTPUT_LIMIT).join("");
}

function pyStr(value: unknown): string {
  if (value === true) return "True";
  if (value === false) return "False";
  if (value === null || value === undefined) return "None";
  return String(value);
}

export function compactLarkKanbanSyncReceipt(
  payload: Record<string, unknown>,
  includeCommandDetails = false,
): Record<string, unknown> {
  const records = Array.isArray(payload.records)
    ? payload.records.filter((i): i is Record<string, unknown> => isPlainRecord(i))
    : [];
  const commands = Array.isArray(payload.commands)
    ? payload.commands.filter((i): i is Record<string, unknown> => isPlainRecord(i))
    : [];
  let recordSuccessCount = 0;
  let recordFailureCount = 0;
  for (const item of records) {
    const cmd = item.command;
    if (isPlainRecord(cmd) && cmd.ok === true) recordSuccessCount += 1;
    else recordFailureCount += 1;
  }
  const result: Record<string, unknown> = {
    ...payload,
    detail_level: includeCommandDetails ? "full" : "compact",
    record_count: records.length,
    record_success_count: recordSuccessCount,
    record_failure_count: recordFailureCount,
    command_count: commands.length,
    command_failure_count: commands.filter((c) => c.ok !== true).length,
  };
  if (includeCommandDetails) return result;
  result.records = records.map((item) => {
    const cmd = isPlainRecord(item.command) ? item.command : {};
    const values = isPlainRecord(item.values) ? item.values : {};
    return {
      todo_id: item.todo_id ?? null,
      record_id: item.record_id ?? null,
      ok: cmd.ok === true,
      executed: Boolean(cmd.executed),
      returncode: cmd.returncode ?? null,
      error: cmd.ok !== true ? commandError(cmd) : null,
      work_item_type: values["Work Item Type"] ?? null,
      repository: values.Repository ?? null,
      issue: values.Issue ?? null,
      pull_request: values["Pull Request"] ?? null,
    };
  });
  delete result.commands;
  return result;
}

export function renderLarkKanbanMarkdown(payload: Record<string, unknown>): string {
  const lines = [
    "# LoopX Lark Kanban",
    "",
    `- ok: \`${pyStr(payload.ok)}\``,
    `- schema_version: \`${pyStr(payload.schema_version)}\``,
  ];
  const summaryKeys = [
    "base_token",
    "table_id",
    "view_id",
    "agent_id",
    "decision",
    "selected_record_id",
    "final_status",
    "detail_level",
    "todo_count",
    "issue_fix_outcome_count",
    "record_count",
    "record_success_count",
    "record_failure_count",
    "command_count",
    "command_failure_count",
  ];
  for (const key of summaryKeys) {
    if (payload[key] !== null && payload[key] !== undefined) {
      lines.push(`- ${key}: \`${pyStr(payload[key])}\``);
    }
  }
  if (payload.error) lines.push(`- error: ${pyStr(payload.error)}`);
  if (Array.isArray(payload.commands)) {
    lines.push("", "## Commands");
    for (const item of payload.commands) {
      if (!isPlainRecord(item)) continue;
      const marker = item.executed ? "ran" : "dry-run";
      lines.push(`- \`${marker}\` \`${pyStr(item.command)}\``);
    }
  }
  if (payload.detail_level === "compact" && Array.isArray(payload.records)) {
    lines.push("", "## Records");
    for (const item of payload.records) {
      if (!isPlainRecord(item)) continue;
      const status = item.ok ? "ok" : "failed";
      let summary = `- \`${String(item.todo_id ?? "")}\` -> \`${String(item.record_id ?? "")}\` status=${status}`;
      if (item.issue) summary += ` issue=${compactText(item.issue, 160)}`;
      if (item.pull_request) summary += ` pr=${compactText(item.pull_request, 160)}`;
      if (item.error) summary += ` error=${compactText(item.error, 220)}`;
      lines.push(summary);
    }
  }
  if (isPlainRecord(payload.writeback)) {
    lines.push("", "## Writeback");
    for (const [key, val] of Object.entries(payload.writeback)) {
      lines.push(`- ${key}: \`${compactText(val, 220)}\``);
    }
  }
  return lines.join("\n");
}

export function kanbanReceiptRpcDispatch(payload: Record<string, unknown>): unknown {
  const op = String(payload.op ?? "");
  switch (op) {
    case "compact":
      return compactLarkKanbanSyncReceipt(
        isPlainRecord(payload.payload) ? payload.payload : {},
        payload.includeCommandDetails === true,
      );
    case "render_markdown":
      return renderLarkKanbanMarkdown(isPlainRecord(payload.payload) ? payload.payload : {});
    default: {
      const err = new Error(`unsupported kanban_receipt operation: ${op}`);
      err.name = "ValueError";
      throw err;
    }
  }
}
