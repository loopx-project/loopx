import type { SessionRetrievalPromptMode } from '../../worker-session-retrieval.js';
import type { GoalState } from './status.js';
import type { LoopxBinding } from './binding.js';

export interface GoalContextRetrievalHints {
  workers?: boolean;
  peers?: boolean;
  handover?: boolean;
}

export interface GoalContextOptions {
  sessionRetrievalEnabled?: boolean;
  sessionRetrievalPromptMode?: SessionRetrievalPromptMode;
  sessionRetrievalGatedHints?: GoalContextRetrievalHints;
  stopped?: boolean;
  stoppedTitle?: string;
}

const PERMISSION_TEXT: Record<LoopxBinding['permission'], string> = {
  full_access: '完全访问（无沙箱）：可以在工作区外读写并执行命令。操作仍须符合用户授权。',
  read_only: '只读：可以读取项目和 Goal 状态，不能写任何文件，也不要尝试执行会改动环境的命令。',
  workspace_auto: '工作区内自动：只改 Goal 的项目目录，不要写目录之外的任何东西。',
};

function todoLines(label: string, group: GoalState['agentTodos']): string[] {
  const open = group.items.filter((t) => t.status === 'open').slice(0, 8);
  return [`${label}：未完成 ${group.open}/${group.total}${group.complete ? '' : '（列表不完整）'}`, ...open.map((t) => `- ${t.text}`)];
}

/**
 * The block attached to each message of a Goal conversation (hidden in the UI). It takes the place of
 * what the core's own chat gives its Goal sessions: the Goal's identity, its current state and the
 * boundary the conversation runs under. A state that could not be read is said so, never filled in.
 */
export function goalContextBlock(
  binding: LoopxBinding,
  state: GoalState | null,
  unavailable?: string,
  opts: GoalContextOptions = {},
): string {
  const isStopped = state?.activation === 'stopped' || opts.stopped === true;
  const displayTitle = state?.title ?? (isStopped ? opts.stoppedTitle : undefined) ?? binding.goalId;
  const lines = [
    '<loopx-context kind="loop">',
    '这是 LoopX Goal 的执行会话。沿用当前 Goal 的待办和回传路径。',
    `Goal：${displayTitle}（${binding.goalId}）`,
    `权限：${PERMISSION_TEXT[binding.permission]}`,
    `工作目录：${binding.workspace}`,
  ];
  if (state) {
    lines.push(`状态：${state.status}${state.waitingOn ? `，等待 ${state.waitingOn}` : ''}`);
    if (isStopped) {
      lines.push('激活状态：已停止/结项');
    }
    if (state.summary) lines.push(`下一步建议：${state.summary}`);
    lines.push(...todoLines('Agent 待办', state.agentTodos), ...todoLines('用户待办', state.userTodos));
  } else if (isStopped) {
    lines.push('激活状态：已停止/结项');
  } else {
    lines.push(`Goal 状态暂时读不到（${unavailable ?? '未知原因'}）。不要凭记忆说明进度，需要时请用户刷新。`);
  }
  const peerEligible = Boolean(
    binding.goalInstanceId && !binding.goalMissing && (binding.basis === 'workbench' || binding.basis === 'core'),
  );
  const promptMode: SessionRetrievalPromptMode = !opts.sessionRetrievalEnabled
    ? 'off'
    : (opts.sessionRetrievalPromptMode ?? 'off');
  if (promptMode === 'passive') {
    if (peerEligible) {
      lines.push('同一 Goal 实例中，使用 `loopx-context session locate --scope peers --execute` 查看已授权的对话引用。后续 timeline、search、read-slice 均保留 --scope peers 和返回的会话或执行绑定。');
    }
    lines.push('需要查看已派子任务的历史证据时，使用 `loopx-context session locate`。后续 timeline、search、read-slice 保留返回的 --binding-ref。默认预览，加 --execute 只读检索。');
  } else if (promptMode === 'gated') {
    const hints = opts.sessionRetrievalGatedHints;
    if (peerEligible && hints?.peers) {
      lines.push('同一 Goal 实例中，使用 `loopx-context session locate --scope peers --execute` 查看已授权的对话引用。后续 timeline、search、read-slice 均保留 --scope peers 和返回的会话或执行绑定。');
    }
    if (hints?.workers) {
      lines.push('需要查看已派子任务的历史证据时，使用 `loopx-context session locate --scope workers --execute`。后续 timeline、search、read-slice 保留返回的 --binding-ref。');
    }
    if (hints?.handover) {
      lines.push('需要回查交接前任或前序失败轮次的历史证据时，使用 `loopx-context session locate --scope handover --execute`。后续 timeline、search、read-slice 均保留 --scope handover 和返回的会话或执行绑定。');
    }
  }
  lines.push(
    isStopped
      ? 'Goal 当前已停止。除非用户明确要求恢复，否则不要继续推进、不要重复催用户验收或输出 [进度] 待验收。'
      : 'Goal 的待办、验收和状态由核心维护，这里不要直接改；需要改动时说明你的建议，由用户在 Goal 页确认。用户已确认验收时，不要重复催验或重复输出 [进度] 待验收，提示用户在 Goal 页或对话底部点击「验收结项」即可。',
    '</loopx-context>',
    '',
  );
  return lines.join('\n');
}
