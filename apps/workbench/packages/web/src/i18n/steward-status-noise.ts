/**
 * Multilingual protocol-acknowledgement / heartbeat status labels emitted by Core `agent.phase`
 * events that carry zero incremental user-facing delta, plus redundant actor prefixes.
 * Lives under `src/i18n/` because it matches zh/en/ja Core strings across locales.
 */

export const STEWARD_NOISE_STATUS_LABELS: ReadonlySet<string> = new Set([
  // Chinese protocol acks / heartbeats
  'agent 返回了处理状态',
  '返回了处理状态',
  'agent 已收到消息',
  '已收到消息',
  'agent 已开始处理',
  '已开始处理',
  'agent 回合已结束',
  '回合已结束',
  '心跳',
  // English protocol acks / heartbeats
  'agent returned status',
  'agent returned processing status',
  'returned processing status',
  'returned status',
  'processing status',
  'status update',
  'item completed',
  'agent received message',
  'agent received the message',
  'message received',
  'received message',
  'agent started',
  'agent started processing',
  'started processing',
  'turn started',
  'turn completed',
  'agent turn completed',
  'agent turn ended',
  'heartbeat',
  'ack',
  'ping',
  // Japanese protocol acks / heartbeats
  'agent が処理ステータスを返しました',
  'エージェントが処理ステータスを返しました',
  '処理ステータスを返しました',
  'agent がメッセージを受信しました',
  'エージェントがメッセージを受信しました',
  'メッセージを受信しました',
  'agent が処理を開始しました',
  'エージェントが処理を開始しました',
  '処理を開始しました',
  'agent のターンが終了しました',
  'エージェントのターンが終了しました',
  'ターンが終了しました',
  'ハートビート',
]);

/** Strips redundant leading "Agent " / "エージェントが" prefixes from status headlines. */
export function stripStewardStatusActorPrefix(clean: string): string {
  if (/^Agent\s+(?=正在|已|收到|等待|会话)/i.test(clean)) {
    return clean.replace(/^Agent\s+/i, '');
  }
  if (/^Agent\s+is\s+/i.test(clean)) {
    const rest = clean.replace(/^Agent\s+is\s+/i, '');
    return rest ? rest.charAt(0).toUpperCase() + rest.slice(1) : clean;
  }
  if (/^(?:Agent|エージェント)\s*が\s*/i.test(clean)) {
    return clean.replace(/^(?:Agent|エージェント)\s*が\s*/i, '');
  }
  return clean;
}
