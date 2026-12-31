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
  sessionRetrievalEvidence?: string[];
  sessionRetrievalGatedHints?: GoalContextRetrievalHints;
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
  const lines = [
    '<loopx-context kind="loop">',
    '这是 LoopX Goal 的执行会话。沿用当前 Goal 的待办和回传路径。',
    `Goal：${state?.title ?? binding.goalId}（${binding.goalId}）`,
    `权限：${PERMISSION_TEXT[binding.permission]}`,
    `工作目录：${binding.workspace}`,
  ];
  if (state) {
    lines.push(`状态：${state.status}${state.waitingOn ? `，等待 ${state.waitingOn}` : ''}`);
    if (state.summary) lines.push(`下一步建议：${state.summary}`);
    lines.push(...todoLines('Agent 待办', state.agentTodos), ...todoLines('用户待办', state.userTodos));
  } else {
    lines.push(`Goal 状态暂时读不到（${unavailable ?? '未知原因'}）。不要凭记忆说明进度，需要时请用户刷新。`);
  }
  const peerEligible = Boolean(
    binding.goalInstanceId && !binding.goalMissing && (binding.basis === 'workbench' || binding.basis === 'core'),
  );
  const promptMode: SessionRetrievalPromptMode = !opts.sessionRetrievalEnabled
    ? 'off'
    : (opts.sessionRetrievalPromptMode ?? 'off');
  if (state && peerEligible && promptMode === 'auto_short' && opts.sessionRetrievalEvidence?.length) {
    lines.push(...opts.sessionRetrievalEvidence);
  }
  const passive = promptMode === 'passive';
  const hints = promptMode === 'gated' ? opts.sessionRetrievalGatedHints : undefined;
  if (peerEligible && (passive || hints?.peers)) {
    lines.push('依赖同一 Goal 的其他会话且摘要不足时，用 `loopx-context session locate --scope peers --execute` 核对已授权的结果。后续 timeline、search、read-slice 保留 --scope peers 和返回的会话或执行绑定。');
  }
  if (passive || hints?.workers) {
    const locate = passive ? 'loopx-context session locate' : 'loopx-context session locate --scope workers --execute';
    lines.push(`重派子任务前若失败原因不清，用 \`${locate}\` 回查已试方案。后续 timeline、search、read-slice 保留返回的 --binding-ref。${passive ? '默认预览，加 --execute 只读检索。' : ''}`);
  }
  if (hints?.handover) {
    lines.push('接手或反复失败时，若不清楚哪些方案已被排除，用 `loopx-context session locate --scope handover --execute` 回查。后续 timeline、search、read-slice 保留 --scope handover 和返回的会话或执行绑定。');
  }
  lines.push(
    'Goal 的待办、验收和状态由核心维护，这里不要直接改；需要改动时说明你的建议，由用户在 Goal 页确认。',
    '</loopx-context>',
    '',
  );
  return lines.join('\n');
}
