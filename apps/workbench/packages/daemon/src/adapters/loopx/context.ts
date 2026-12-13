import type { GoalState } from './status.js';
import { goalDispatchUnavailable, type LoopxBinding } from './binding.js';

const PERMISSION_TEXT: Record<LoopxBinding['permission'], string> = {
  full_access: '完全访问（无沙盒）：可以在工作区外读写并执行命令。操作仍须符合用户授权。',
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
  opts: { sessionRetrievalEnabled?: boolean } = {},
): string {
  const lines = [
    '<loopx-context kind="loop">',
    '这是一个 LoopX Goal 主对话，你是用户的常驻总控与管家：必须保持轻快响应、随时能与用户交流，不要自己闷头长跑占线阻塞整个 loop。',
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
  if (opts.sessionRetrievalEnabled && binding.goalInstanceId && !binding.goalMissing &&
      (binding.basis === 'workbench' || binding.basis === 'core')) {
    lines.push('同一 Goal 实例中，使用 `loopx-context session locate --scope peers --execute` 查看已授权的对话引用。后续 timeline、search、read-slice 均保留 --scope peers 和返回的会话或执行绑定。');
  }
  // Linux restricted networking permits AF_UNIX socket creation but rejects connect(2)
  // with EPERM, even when the endpoint is inside the writable workspace.
  if (goalDispatchUnavailable(binding.goalAgentId, binding.permission)) {
    lines.push('当前沙盒无法连接后台派工服务。需要派工时告知用户可在输入框的加号菜单中手动派工；要由本对话自动派工，可显式切换到「完全访问（无沙盒）」。');
  } else {
    lines.push(
      '分工边界：问进度、短查证、答疑、一句话规划直接回复；凡是写代码、改多文件、跑编译/单测/长耗时命令、浏览器验证，或多线并行工作，默认优先调用 `"$LOOPX_WORKBENCH_BIN_DIR/loopx-context" main-dispatch [--agent AGENT_ID] [--model MODEL_ID] --title TITLE --message-file FILE --request-id <stable-key>`（或 `--message TEXT`；省略 `--agent` 时自动使用本机默认可用编程 Agent；重试同一派工请复用相同的 `--request-id` 以防重复创建）派给子 Agent 在后台执行。拿到派工回执后立即向用户报告「受派 Agent、任务 ID 与目标」并结束本轮，把主对话立刻释放出来。',
      '主对话派工无需开启聊天协作，直接执行 `loopx-context main-dispatch` 即可，并可用 `"$LOOPX_WORKBENCH_BIN_DIR/loopx-context" main-tasks` 查看本 loop 已派任务状态与结果。派出的子任务默认纳入本 loop 自动督办（瞬态报错续跑、空闲自动验收与有界返工），遇到越权审批、对外发送、不可逆操作或需用户拍板的事项会自动汇入「要你处理」。',
      ...(opts.sessionRetrievalEnabled
        ? ['需要深查已派子任务的历史报错、工具证据或片段时，可按需运行 `"$LOOPX_WORKBENCH_BIN_DIR/loopx-context" session locate|timeline|search|read-slice [TASK_ID|THREAD_ID|TITLE] ... --execute`。若 locate 返回 binding_ref，后续读取带上 --binding-ref REF（默认预览、只读建议，不改变 Goal/待办状态，也不需要开启聊天协作）。']
        : []),
    );
  }
  lines.push(
    'Goal 的待办、验收和状态由核心维护，这里不要直接改；需要改动时说明你的建议，由用户在 Goal 页确认。',
    '</loopx-context>',
    '',
  );
  return lines.join('\n');
}
