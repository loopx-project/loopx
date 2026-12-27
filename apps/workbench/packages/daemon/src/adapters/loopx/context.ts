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

/** What `loopx` on this session's PATH reaches: the daemon's own Core, when it has one. */
export interface GoalContextOptions {
  sessionRetrievalEnabled?: boolean;
  coreCli?: boolean;
}

/**
 * The LoopX commands a Goal conversation can run. Reading needs only the Core; advancing Todos needs
 * Core to have recorded this conversation as an Agent lane, and a permission that writes.
 */
function capabilityLines(binding: LoopxBinding, coreCli: boolean): string[] {
  if (!coreCli) return [];
  const goal = `--goal-id ${binding.goalId}`;
  const lines = [
    'LoopX 能力：本会话 PATH 上的 `loopx` 就是工作台连接的核心，读到的状态和待办与 Goal 页一致。',
    `- 看状态：\`loopx status ${goal}\``,
    `- 看待办：\`loopx todo list ${goal} --role agent --status open\``,
  ];
  const lane = binding.coreBinding;
  if (lane?.status !== 'recorded' || binding.permission === 'read_only') return lines;
  const agent = `--agent-id ${lane.agentId}`;
  lines.push(
    `本会话已作为 \`${lane.agentId}\` 登记到这个 Goal，可以推进待办：`,
    `- 认领：\`loopx todo claim ${goal} --todo-id <todo-id> ${agent} --claimed-by ${lane.agentId}\`，记下返回的 claim_operation_id`,
    `- 完成：\`loopx todo complete ${goal} --todo-id <todo-id> ${agent} --claim-operation-id <claim_operation_id> --evidence '<证据或结果>'\``,
  );
  return lines;
}

/**
 * The block attached to each message of a Goal conversation (hidden in the UI). It takes the place of
 * what the core's own chat gives its Goal sessions: the Goal's identity, its current state, the
 * boundary the conversation runs under and the LoopX commands it can run. A state that could not be
 * read is said so, never filled in.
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
  lines.push(...capabilityLines(binding, opts.coreCli === true));
  if (binding.coreBinding?.status === 'recorded' && binding.permission !== 'read_only' && opts.coreCli) {
    lines.push('Goal 的待办、验收和状态由核心维护：只通过上面的命令读写，不直接改状态文件；要增删待办或改验收，说明你的建议，由用户在 Goal 页确认。');
  } else {
    lines.push('Goal 的待办、验收和状态由核心维护，这里不要直接改；需要改动时说明你的建议，由用户在 Goal 页确认。');
  }
  lines.push('</loopx-context>', '');
  return lines.join('\n');
}
