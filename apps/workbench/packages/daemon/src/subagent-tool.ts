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

function label(value: unknown, limit: number) {
  if (typeof value !== 'string' || /[\\/]/.test(value)) return undefined;
  return value.trim().replace(/\s+/g, ' ').slice(0, limit) || undefined;
}

export function conversationIdOf(output: unknown): string | undefined {
  if (typeof output === 'string') {
    if (output.length > 65536) return;
    const field = /^[ \t]*conversationId:[ \t]*([A-Za-z0-9._:-]{6,128})[ \t]*$/m.exec(output);
    if (field) return field[1];
    try { output = JSON.parse(output); } catch { return; }
  }
  if (!output || typeof output !== 'object' || Array.isArray(output)) return;
  const row = output as Record<string, unknown>;
  const id = row.conversationId ?? row.conversation_id;
  return typeof id === 'string' && /^[A-Za-z0-9._:-]{6,128}$/.test(id) ? id : undefined;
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
  if (start ? data.tool !== 'invoke_subagent' : !previous || previous.callId !== data.id) return;
  if (typeof data.id !== 'string' || !data.id.trim() || data.id.length > 256 || /[\\/]/.test(data.id)) return;
  const status = data.status === 'canceled' ? 'cancelled' : data.status ?? previous?.status ?? 'in_progress';
  if (status !== 'in_progress' && status !== 'completed' && status !== 'failed' && status !== 'cancelled') return;
  const role = label(data.input?.Role, 80);
  const typeName = label(data.input?.TypeName, 40);
  const conversationId = conversationIdOf(data.output) ?? contentId(data.output) ?? contentId(data.output?.content) ?? contentId(data.content);
  return {
    ...previous, callId: data.id, status, startedAt: previous?.startedAt ?? ts, updatedAt: ts,
    ...(role && { role }), ...(typeName && { typeName }), ...(conversationId && { conversationId }),
  };
}
