import type {WorkspaceMessage} from "./personal-workspace-model";

/** A local text snapshot of the visible conversation, never a full session archive. */
export function conversationSnapshot(items: readonly WorkspaceMessage[], incomplete: boolean, exportedAt: string) {
  return {
    exported_at: exportedAt,
    scope: "loaded_conversation_text",
    history_incomplete: incomplete,
    attachments_included: false,
    messages: items.map(message => ({
      id: message.id,
      session_id: message.sourceSessionId ?? null,
      message_id: message.sourceMessageId ?? null,
      turn_id: message.sourceTurnId ?? null,
      role: message.role,
      created_at: message.createdAt ?? null,
      pending: Boolean(message.pending),
      preparing: Boolean(message.preparing),
      queued: Boolean(message.queued),
      queue_input_cancelled: Boolean(message.queueInputCancelled),
      text: message.text,
    })),
  };
}

export function conversationMarkdown(snapshot: ReturnType<typeof conversationSnapshot>): string {
  const header = `# Loaded conversation text\n\nExported: ${snapshot.exported_at}\n\nHistory incomplete: ${snapshot.history_incomplete}\n\nText only. Attachments, tool activity and unread history are not included. This may contain private content.\n`;
  return header + snapshot.messages.map((message, index) => {
    const {text, ...identity} = message;
    const metadata = JSON.stringify(identity);
    // Longer than every source backtick run: original Markdown cannot close its container.
    let length = 3;
    for (const match of `${metadata}\n${text}`.matchAll(/`+/g)) length = Math.max(length, match[0].length + 1);
    const fence = "`".repeat(length);
    return `\n## Message ${index + 1}\n\n${fence}json\n${metadata}\n${fence}\n\n${fence}text\n${text}\n${fence}\n`;
  }).join("");
}
