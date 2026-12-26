export type ObservedHostSubagentStatus = 'running' | 'completed' | 'failed' | 'cancelled';

/** Prompt-redacted projection of an agent host's native subagent lifecycle. */
export interface ObservedHostSubagent {
  callId: string;
  conversationId?: string;
  role?: string;
  typeName?: string;
  status: ObservedHostSubagentStatus;
  startedAt?: string;
  updatedAt?: string;
}

/** Shared by the history writer and the live Workbench event reader. */
export interface ProjectedSubagentTool {
  callId: string;
  role?: string;
  typeName?: string;
  conversationId?: string;
  status: 'in_progress' | 'completed' | 'failed' | 'cancelled';
  startedAt?: string;
  updatedAt?: string;
}

const SUBAGENT_REFRESH_TOOLS = new Set([
  'invoke_subagent', 'collabAgentToolCall', 'collab_tool_call', 'spawn_agent', 'spawnAgent',
  'send_input', 'sendInput', 'resume_agent', 'resumeAgent', 'wait', 'wait_agent', 'waitAgent',
  'close_agent', 'closeAgent', 'send_message', 'sendMessage', 'followup_task', 'followupTask',
  'interrupt_agent', 'interruptAgent', 'list_agents', 'listAgents',
]);

/**
 * Normalize a tool name across namespace separators (`ns/tool`, `prefix:tool`, `ctx · tool`).
 * Mirrors Python `_oar_subagent_conversation_id`'s namespace stripping.
 */
export function normalizeSubagentToolName(tool: unknown): string {
  if (typeof tool !== 'string') return '';
  const dotParts = tool.trim().split(/\s*·\s*/);
  const segment = (dotParts[dotParts.length - 1] ?? tool).trim();
  const slashIdx = segment.lastIndexOf('/');
  const afterSlash = slashIdx >= 0 ? segment.slice(slashIdx + 1) : segment;
  const colonIdx = afterSlash.lastIndexOf(':');
  return (colonIdx >= 0 ? afterSlash.slice(colonIdx + 1) : afterSlash).trim().toLowerCase();
}

export function isSubagentSpawnTool(tool: unknown): boolean {
  const name = normalizeSubagentToolName(tool);
  return name === 'invoke_subagent' || name === 'spawn_agent' || name === 'spawnagent';
}

export function isSubagentRefreshTool(tool: unknown): boolean {
  return typeof tool === 'string' && SUBAGENT_REFRESH_TOOLS.has(tool);
}

export function isAsyncSubagentHost(agent: string): boolean {
  return agent === 'agy' || agent.startsWith('agy:') || agent === 'codex' || agent.startsWith('codex:');
}

export function sanitizeSubagentLabel(value: unknown, limit: number): string | undefined {
  if (typeof value !== 'string' || !Number.isFinite(limit) || limit <= 0) return undefined;
  const text = value.trim().replace(/\s+/g, ' ');
  if (!text) return undefined;
  if (/\\|\bfile:\/\//i.test(text) || /^[a-z][a-z0-9+.-]*:/i.test(text)) return undefined;
  if (/(?:^|\s)(?:\/|~\/|\.\.\/|\.\/|[a-z]:)/i.test(text)) return undefined;
  const slashes = (text.match(/\//g) ?? []).length;
  if (slashes > 1) return undefined;
  if (/(?:^|\s)\/(?:data\d*|home|users|var|tmp|root|opt|mnt|etc|usr|proc|dev|private)\b/i.test(text)) return undefined;
  if (/\b[\w.-]+\/[\w.-]+\.[a-z][a-z0-9]{0,7}\b/i.test(text)) return undefined;
  return text.slice(0, Math.floor(limit)) || undefined;
}

export function conversationIdOf(output: unknown): string | undefined {
  if (typeof output === 'string') {
    if (output.length > 65536) return;
    let text = output;
    for (let i = 0; i < 4; i++) {
      const next = text.replace(/^(?:Created At|Completed At):\s*[^\r\n]*\r?\n/, '');
      if (next === text) break;
      text = next;
    }
    const created = /^Created the following subagent:\s*([\s\S]+)$/.exec(text.trim());
    if (created) {
      // AGY can append this protocol notice outside the JSON. Never search arbitrary prose for an id.
      const payload = created[1]!.replace(/\r?\nThe subagent will send you a message when it has completed its task or requires guidance\. There is no need to poll for its response\.$/, '');
      try { output = JSON.parse(payload); } catch { return; }
    } else {
      const field = /^[ \t]*conversationId:[ \t]*([A-Za-z0-9._:-]{6,128})[ \t]*$/m.exec(text);
      if (field) return field[1];
      try { output = JSON.parse(text); } catch { return; }
    }
  }
  if (!output || typeof output !== 'object' || Array.isArray(output)) return;
  const row = output as Record<string, unknown>;
  const id = row.conversationId ?? row.conversation_id ?? row.agentId ?? row.agent_id;
  if (id !== undefined && id !== null) return typeof id === 'string' && /^[A-Za-z0-9._:-]{6,128}$/.test(id) ? id : undefined;
  const receivers = row.receiverThreadIds ?? row.receiver_thread_ids;
  return Array.isArray(receivers)
    ? receivers.find((value): value is string => typeof value === 'string' && /^[A-Za-z0-9._:-]{6,128}$/.test(value))
    : undefined;
}

function contentId(content: unknown) {
  if (!Array.isArray(content)) return;
  for (const item of content.slice(0, 32)) {
    const part = item?.type === 'content' ? item.content : item;
    const id = part?.type === 'text' && conversationIdOf(part.text);
    if (id) return id;
  }
}

export function projectSubagentTool(type: string, data: Record<string, any>, ts: string, previous?: ProjectedSubagentTool): ProjectedSubagentTool | undefined {
  const start = type === 'tool.start';
  if (start ? !isSubagentSpawnTool(data.tool) : !previous || previous.callId !== data.id) return;
  if (typeof data.id !== 'string' || !data.id.trim() || data.id.length > 256 || /[\\/]/.test(data.id)) return;
  const status = data.status === 'canceled' ? 'cancelled' : data.status ?? previous?.status ?? 'in_progress';
  if (status !== 'in_progress' && status !== 'completed' && status !== 'failed' && status !== 'cancelled') return;
  const role = sanitizeSubagentLabel(data.input?.Role ?? data.input?.role ?? data.input?.nickname, 80);
  const typeName = sanitizeSubagentLabel(data.input?.TypeName ?? data.input?.typeName ?? data.input?.agentType ?? data.input?.agent_type, 40);
  const conversationId = conversationIdOf(data.output) ?? conversationIdOf(data.input) ?? contentId(data.output) ?? contentId(data.output?.content) ?? contentId(data.content);
  return {
    ...previous, callId: data.id, status, startedAt: previous?.startedAt ?? ts, updatedAt: ts,
    ...(role && { role }), ...(typeName && { typeName }), ...(conversationId && { conversationId }),
  };
}
