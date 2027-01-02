import {
  FEISHU_CARD_MAX_BYTES,
  FEISHU_CARD_MAX_COMPONENTS,
  type FeishuCardLevel,
  type FeishuCardPayload,
  type FeishuHeaderTemplate,
  type RenderedFeishuCard,
  boundedFallback,
  buttonRow,
  callbackButton,
  cardByteLength,
  chunkMarkdownSafe,
  clipCardTitle,
  clipMarkdownSafe,
  clipRunes,
  collapsiblePanel,
  countCardComponents,
  finalizeCard,
  fitsFeishuCardBudget,
  formatDurationZh,
  hrElement,
  makeCard,
  maskFeishuEmails,
  maskFeishuSecrets,
  mdElement,
  metricColumnSet,
  noteElement,
  oneLine,
  openUrlButton,
  renderMarkdownElements,
  renderTableElements,
  rowSplitColumnSet,
  safeHttpUrl,
  splitMarkdownSafe,
  type ApprovalCardInput,
  type InputCardInput,
  type ResolvedApprovalCardInput,
  type ResolvedInputCardInput,
  approvalOptionLabel,
  buildApprovalCard,
  buildInputCard,
  buildResolvedApprovalCard,
  buildResolvedInputCard,
  redactToolParams,
} from '@loopx/lark';

export {
  FEISHU_CARD_MAX_BYTES,
  FEISHU_CARD_MAX_COMPONENTS,
  type FeishuCardLevel,
  type FeishuCardPayload,
  type FeishuHeaderTemplate,
  type RenderedFeishuCard,
  type ApprovalCardInput,
  type InputCardInput,
  type ResolvedApprovalCardInput,
  type ResolvedInputCardInput,
  approvalOptionLabel,
  buildApprovalCard,
  buildInputCard,
  buildResolvedApprovalCard,
  buildResolvedInputCard,
  cardByteLength,
  clipCardTitle,
  clipMarkdownSafe,
  clipRunes,
  countCardComponents,
  fitsFeishuCardBudget,
  formatDurationZh,
  maskFeishuEmails,
  maskFeishuSecrets,
  oneLine,
  redactToolParams,
  renderMarkdownElements,
  splitMarkdownSafe,
};

const LEAD_ANSWER_THRESHOLD = 2_400;
const LEAD_ANSWER_MAX_CHARS = 1_200;
const DEGRADE_PANEL_CAPS = [16_000, 10_000, 6_000, 3_000, 1_500, 800, 400] as const;

export interface AnswerCardInput {
  title: string;
  answer: string;
  outcome: 'ok' | 'error' | 'cancelled' | 'interrupted';
  errorMessage?: string;
  threadUrl?: string;
  durationMs?: number;
  agentLabel?: string;
  toolCount?: number;
}

/**
 * Builds the semantic Card 2.0 final answer card with 3-tier deterministic size degradation
 * (<= 28 KB, <= 200 components), code-fence-safe folding, email masking, and Markdown fallback.
 */
export function buildAnswerCard(input: AnswerCardInput): RenderedFeishuCard {
  const url = safeHttpUrl(input.threadUrl);
  const title = clipCardTitle(input.title || 'LoopX');
  const subtitleParts = [
    input.agentLabel ? oneLine(input.agentLabel) : '',
    input.durationMs !== undefined && input.durationMs >= 1000 ? formatDurationZh(input.durationMs) : '',
    input.toolCount && input.toolCount > 0 ? `${input.toolCount} 步工具` : '',
  ].filter(Boolean);
  const subtitle = subtitleParts.join(' · ') || undefined;

  if (input.outcome === 'cancelled') {
    const bodyText = '这一轮已停止。';
    const elements: Array<Record<string, unknown>> = [mdElement(bodyText)];
    if (url) elements.push(openUrlButton('在 LoopX 中查看', url));
    const card = makeCard(title, 'neutral', elements, { subtitle, tag: '已停止', summary: `${title} · 已停止` });
    return finalizeCard(card, '[LoopX] 已停止。', 0);
  }

  if (input.outcome === 'error' || input.outcome === 'interrupted') {
    const tag = input.outcome === 'interrupted' ? '已中断' : '未完成';
    const detail = input.errorMessage ? clipRunes(oneLine(maskFeishuEmails(input.errorMessage)), 500) : '';
    const bodyText = detail ? `这一轮没跑完：${detail}` : '这一轮没跑完，请检查会话状态。';
    const elements: Array<Record<string, unknown>> = [mdElement(bodyText)];
    if (url) elements.push(openUrlButton('在 LoopX 中查看', url));
    const card = makeCard(title, 'error', elements, { subtitle, tag, summary: `${title} · ${tag}` });
    const fallback = `[LoopX] 这一轮没跑完${detail ? `：${detail}` : ''}${url ? `\n\n打开：${url}` : ''}`;
    return finalizeCard(card, fallback, 0);
  }

  const rawAnswer = maskFeishuEmails(input.answer.trim() || '（没有文字回答）');
  const fallback = boundedFallback(rawAnswer, url ?? undefined);
  const summary = `${title}：${clipRunes(oneLine(rawAnswer), 60)}`;

  const renderCandidate = (maxFoldChars: number | null, includeFold: boolean, parseNativeBlocks: boolean): FeishuCardPayload => {
    const toElements = (text: string): Array<Record<string, unknown>> =>
      parseNativeBlocks ? renderMarkdownElements(text) : [mdElement(text)];
    const elements: Array<Record<string, unknown>> = [];
    const totalRunes = [...rawAnswer].length;
    if (includeFold && totalRunes <= LEAD_ANSWER_THRESHOLD && maxFoldChars === null) {
      elements.push(...toElements(rawAnswer));
    } else {
      const leadBudget = maxFoldChars === null ? LEAD_ANSWER_MAX_CHARS : Math.min(LEAD_ANSWER_MAX_CHARS, Math.max(400, Math.floor(maxFoldChars / 2)));
      const { head, tail } = splitMarkdownSafe(rawAnswer, leadBudget);
      const visibleLead = head || clipMarkdownSafe(rawAnswer, leadBudget, '…');
      elements.push(...toElements(visibleLead));
      if (includeFold && tail) {
        const panelText = maxFoldChars === null ? tail : clipMarkdownSafe(tail, maxFoldChars, '\n…（已截断）');
        const { chunks, clipped } = chunkMarkdownSafe(panelText, 4_000, 6);
        const panelElements = chunks.flatMap(chunk => toElements(chunk));
        if (clipped || maxFoldChars !== null) {
          panelElements.push(noteElement('内容较长，已按上限折叠截断，完整内容请到 LoopX 查看。'));
        }
        elements.push(collapsiblePanel('展开完整回答', panelElements, false));
      } else if (tail) {
        elements.push(noteElement('内容较长，以上为前段摘要，完整内容请到 LoopX 查看。'));
      }
    }
    if (url) {
      elements.push(hrElement());
      elements.push(openUrlButton('在 LoopX 中查看', url));
    }
    return makeCard(title, 'done', elements, { subtitle, tag: '已完成', summary });
  };

  // Tier 0: full answer with native table / hr adaptation (inline if concise, lead + collapsible tail if long).
  const full = renderCandidate(null, true, true);
  if (fitsFeishuCardBudget(full)) return finalizeCard(full, fallback, 0);

  // Tier 0b: full answer in plain Card 2.0 markdown if native table expansion exceeded budget.
  const fullPlain = renderCandidate(null, true, false);
  if (fitsFeishuCardBudget(fullPlain)) return finalizeCard(fullPlain, fallback, 0);

  // Tier 1: deterministically shrink folded panel body while preserving code fences.
  for (const cap of DEGRADE_PANEL_CAPS) {
    const shrunk = renderCandidate(cap, true, false);
    if (fitsFeishuCardBudget(shrunk)) return finalizeCard(shrunk, fallback, 1);
  }

  // Tier 2: summary + web link only (drop collapsible body).
  const summaryOnly = renderCandidate(600, false, false);
  if (fitsFeishuCardBudget(summaryOnly)) return finalizeCard(summaryOnly, fallback, 2);

  // Tier 3: minimal guaranteed-safe fallback card.
  const minimalElements: Array<Record<string, unknown>> = [
    mdElement('回答内容较长，请前往 LoopX 查看完整结果。'),
  ];
  if (url) minimalElements.push(openUrlButton('在 LoopX 中查看', url, 'primary_filled'));
  const minimal = makeCard(clipRunes(title, 24), 'done', minimalElements, { tag: '已完成', summary: `${clipRunes(title, 24)} · 已完成` });
  return finalizeCard(minimal, fallback, 3);
}

export interface ProgressCardInput {
  title: string;
  phase: 'starting' | 'thinking' | 'tool' | 'responding' | 'waiting';
  toolCount: number;
  recentSteps: readonly string[];
  elapsedMs: number;
  threadId: string;
  threadUrl?: string;
}

const PHASE_LABELS: Record<ProgressCardInput['phase'], string> = {
  starting: '正在启动',
  thinking: '正在思考分析',
  tool: '正在执行工具',
  responding: '正在整理回答',
  waiting: '等待你的确认',
};

/** Builds the live blue status card updated in place during long-running turns. */
export function buildProgressCard(input: ProgressCardInput): RenderedFeishuCard {
  const title = `正在处理 · ${clipCardTitle(input.title, '对话')}`;
  const phaseLabel = PHASE_LABELS[input.phase];
  const elapsedText = formatDurationZh(input.elapsedMs);
  const stats = [
    `当前阶段：${phaseLabel}`,
    `已耗时 ${elapsedText}`,
    ...(input.toolCount > 0 ? [`已执行 ${input.toolCount} 步工具`] : []),
  ].join(' · ');

  const metrics: Array<{ label: string; value: string }> = [
    { label: '当前阶段', value: phaseLabel },
    { label: '已耗时', value: elapsedText },
    ...(input.toolCount > 0 ? [{ label: '工具进度', value: `已执行 ${input.toolCount} 步工具` }] : []),
  ];
  const elements: Array<Record<string, unknown>> = [metricColumnSet(metrics)];
  if (input.recentSteps.length > 0) {
    const bullets = input.recentSteps
      .slice(-4)
      .map(step => `- ${clipRunes(oneLine(maskFeishuEmails(step)), 60)}`)
      .join('\n');
    elements.push(hrElement());
    elements.push(mdElement(`**最近进展**\n${bullets}`));
  }

  const actions: Array<Record<string, unknown>> = [
    callbackButton('停止这一轮', { a: 'stop', tid: input.threadId }, 'danger', 'default'),
  ];
  const url = safeHttpUrl(input.threadUrl);
  if (url) actions.push(openUrlButton('打开 LoopX', url));
  const row = buttonRow(actions);
  if (row) {
    elements.push(hrElement());
    elements.push(row);
  }
  elements.push(noteElement('进度会自动原地更新；发送 /stop 可随时中止。'));

  const card = makeCard(title, 'working', elements, { tag: '进行中', summary: `${title} · ${phaseLabel}` });
  const fallback = `[LoopX] ${title}\n${stats}${url ? `\n打开：${url}` : ''}`;
  return finalizeCard(card, fallback, 0);
}

export interface ProgressSettledCardInput {
  title: string;
  /** Whether the answer reached the chat as a message of its own. */
  answered: boolean;
  threadUrl?: string;
}

/** Replaces a progress card that could not become the answer, so it stops saying the turn is still running. */
export function buildProgressSettledCard(input: ProgressSettledCardInput): RenderedFeishuCard {
  const title = `已结束 · ${clipCardTitle(input.title, '对话')}`;
  const body = input.answered ? '这一轮已结束，回答见下方的消息。' : '这一轮已结束，但回答没能发到这里，请到 LoopX 查看。';
  const elements: Array<Record<string, unknown>> = [mdElement(body)];
  const url = safeHttpUrl(input.threadUrl);
  if (url) {
    elements.push(hrElement());
    elements.push(openUrlButton('在 LoopX 中查看', url));
  }
  const card = makeCard(title, 'neutral', elements, { tag: '已结束', summary: `${title} · 回答见下方` });
  return finalizeCard(card, `[LoopX] ${title}\n${body}`, 0);
}

export interface ThreadListItem {
  index: number;
  id: string;
  title: string;
  agent: string;
  status: string;
  waitingReason: 'approval' | 'question' | 'plan' | null;
  queuedCount: number;
  active: boolean;
}

export function buildThreadListCard(items: readonly ThreadListItem[]): RenderedFeishuCard {
  if (items.length === 0) {
    return buildNoticeCard({
      title: '最近会话',
      body: '目前还没有活跃会话。直接发一条消息即可创建新对话。',
      level: 'info',
    });
  }

  const stateLabelOf = (item: ThreadListItem): string => {
    if (item.waitingReason === 'approval') return '待审批';
    if (item.waitingReason === 'question') return '待回答';
    if (item.waitingReason === 'plan') return '计划待确认';
    if (item.status === 'running') return '运行中';
    if (item.status === 'error') return '异常';
    return '空闲';
  };

  const elements: Array<Record<string, unknown>> = [];
  const visibleItems = items.slice(0, 10);
  visibleItems.forEach((item, idx) => {
    if (idx > 0) elements.push(hrElement());
    const activeMark = item.active ? ' **[当前]**' : '';
    const queueText = item.queuedCount > 0 ? ` · 排队 ${item.queuedCount}` : '';
    const shortId = item.id.slice(0, 8);
    const titleText = clipRunes(oneLine(maskFeishuEmails(item.title || '未命名会话')), 36);
    const leftMd = `**${item.index}. ${titleText}**${activeMark}\n<font color='grey'>${stateLabelOf(item)}${queueText} · ${item.agent} · \`${shortId}\`</font>`;
    const rightEl = item.active
      ? mdElement(`<font color='blue'>**当前**</font>`)
      : callbackButton('切换', { a: 'use_thread', tid: item.id }, 'default', 'default');
    elements.push(rowSplitColumnSet(leftMd, rightEl));
  });
  if (items.length > visibleItems.length) {
    elements.push(noteElement(`另有 ${items.length - visibleItems.length} 个会话，可发送 \`/use <序号>\` 直接切换。`));
  }
  elements.push(hrElement());
  elements.push(noteElement('发送 `/use <序号>` 或 `/use <ID前缀>` 切换当前会话，发送 `/new` 开启新对话。'));

  const card = makeCard(`最近会话（${items.length}）`, 'info', elements, { tag: '会话列表', summary: `最近会话（${items.length}）` });
  const fallback = [
    `[LoopX] 最近会话（${items.length}）`,
    ...items.map(item => `${item.index}. ${item.active ? '[当前] ' : ''}${item.title} (${item.status}, ${item.id.slice(0, 8)})`),
    '发送 /use <序号> 切换会话，或 /new 开启新对话。',
  ].join('\n');
  return finalizeCard(card, fallback, 0);
}

export interface StatusCardInput {
  activeThread: {
    id: string;
    title: string;
    agent: string;
    status: string;
    waitingReason: 'approval' | 'question' | 'plan' | null;
    queuedCount: number;
    pendingApprovals: number;
    pendingInputs: number;
    threadUrl?: string;
  } | null;
  defaultAgent: string;
}

export function buildStatusCard(input: StatusCardInput): RenderedFeishuCard {
  if (!input.activeThread) {
    const defaultAgent = input.defaultAgent || '未配置';
    const body = [
      '**当前会话**：未绑定（下一条消息将自动新建对话）',
      `**默认智能体**：${defaultAgent}`,
      '',
      '常用命令：`/list` 查看会话 · `/new` 开新对话 · `/help` 查看帮助',
    ].join('\n');
    const elements: Array<Record<string, unknown>> = [
      metricColumnSet([
        { label: '当前会话', value: '未绑定（发消息自动新建）' },
        { label: '默认智能体', value: defaultAgent },
      ]),
      hrElement(),
      noteElement('常用命令：`/list` 查看会话 · `/new` 开新对话 · `/help` 查看帮助'),
    ];
    const card = makeCard('LoopX 会话状态', 'info', elements, { tag: '待命', summary: 'LoopX 会话状态 · 未绑定' });
    return finalizeCard(card, `[LoopX] ${body}`, 0);
  }

  const t = input.activeThread;
  const level: FeishuCardLevel = t.waitingReason ? 'action' : t.status === 'running' ? 'working' : t.status === 'error' ? 'error' : 'done';
  const statusText = t.waitingReason === 'approval'
    ? '等待审批'
    : t.waitingReason === 'question'
      ? '等待回答'
      : t.waitingReason === 'plan'
        ? '计划待确认'
        : t.status === 'running'
          ? '运行中'
          : t.status === 'error'
            ? '上次未完成'
            : '空闲';
  const safeTitle = clipRunes(oneLine(maskFeishuEmails(t.title)), 60);
  const pendingTotal = t.pendingApprovals + t.pendingInputs;
  const lines = [
    `**当前会话**：${safeTitle} (\`${t.id.slice(0, 8)}\`)`,
    `**智能体**：${t.agent}`,
    `**状态**：${statusText}`,
    `**排队消息**：${t.queuedCount} · **待处理审批/提问**：${pendingTotal}`,
  ];
  const elements: Array<Record<string, unknown>> = [
    mdElement(`**${safeTitle}**  \`${t.id.slice(0, 8)}\``),
    metricColumnSet([
      { label: '状态', value: statusText },
      { label: '智能体', value: t.agent },
      { label: '排队 / 待处理', value: `${t.queuedCount} / ${pendingTotal}` },
    ]),
  ];
  const actions: Array<Record<string, unknown>> = [];
  if (t.status === 'running') {
    actions.push(callbackButton('停止当前轮次', { a: 'stop', tid: t.id }, 'danger', 'default'));
  }
  const url = safeHttpUrl(t.threadUrl);
  if (url) actions.push(openUrlButton('打开 LoopX', url));
  const row = buttonRow(actions);
  if (row) {
    elements.push(hrElement());
    elements.push(row);
  }
  elements.push(noteElement('常用命令：`/new` 新对话 · `/list` 列表 · `/use <序号>` 切换 · `/stop` 停止 · `/help` 帮助'));

  const card = makeCard('LoopX 会话状态', level, elements, { tag: statusText, summary: `${t.title} · ${statusText}` });
  return finalizeCard(card, `[LoopX] 会话状态\n${lines.join('\n')}${url ? `\n打开：${url}` : ''}`, 0);
}

export function buildHelpCard(): RenderedFeishuCard {
  const commands = [
    { cmd: '/new [首句]', desc: '开启全新对话' },
    { cmd: '/stop（/cancel）', desc: '中止当前运行中的轮次' },
    { cmd: '/list（/threads）', desc: '查看最近活跃会话列表' },
    { cmd: '/use <序号|ID>', desc: '切换当前绑定的会话' },
    { cmd: '/status', desc: '查看当前会话与待处理数' },
    { cmd: '/approve /deny', desc: '批准或拒绝待处理审批' },
    { cmd: '/help', desc: '显示本命令清单' },
  ];
  const tableElements = renderTableElements({
    columns: [
      { name: 'cmd', display_name: '命令', data_type: 'text', horizontal_align: 'left' },
      { name: 'desc', display_name: '说明', data_type: 'text', horizontal_align: 'left' },
    ],
    rows: commands,
    page_size: commands.length,
    row_height: 'low',
  });
  const elements: Array<Record<string, unknown>> = [
    mdElement('**直接发消息**：自动续接当前活跃会话（引用历史消息可切回原会话）。'),
    ...tableElements,
    noteElement('支持发送纯文本、富文本（含内嵌图）与图片消息。'),
  ];
  const fallbackLines = [
    '**直接发消息**：自动续接当前活跃会话（引用历史消息可切回原会话）。',
    '',
    ...commands.map(c => `- \`${c.cmd}\` — ${c.desc}`),
    '',
    '支持发送**纯文本、富文本（含内嵌图）与图片消息**。',
  ];
  const card = makeCard('LoopX 飞书快捷命令', 'info', elements, { tag: '帮助', summary: 'LoopX 飞书快捷命令' });
  return finalizeCard(card, `[LoopX] 飞书快捷命令\n${fallbackLines.join('\n')}`, 0);
}

export interface NoticeCardInput {
  title: string;
  body: string;
  level?: FeishuCardLevel;
  tag?: string;
  threadUrl?: string;
}

export function buildNoticeCard(input: NoticeCardInput): RenderedFeishuCard {
  const level = input.level ?? 'info';
  const url = safeHttpUrl(input.threadUrl);
  const summary = `${input.title}：${clipRunes(oneLine(input.body), 60)}`;
  const fallback = `[LoopX] ${input.title}\n${input.body}${url ? `\n打开：${url}` : ''}`;
  const build = (bodyElements: Array<Record<string, unknown>>): FeishuCardPayload => {
    const elements: Array<Record<string, unknown>> = [...bodyElements];
    if (url) {
      elements.push(hrElement());
      elements.push(openUrlButton('在 LoopX 中查看', url));
    }
    return makeCard(input.title, level, elements, { tag: input.tag, summary });
  };

  // Tier 0: native Markdown blocks (tables expand into native table components).
  const nativeBody = input.body ? renderMarkdownElements(input.body) : [mdElement(input.body)];
  const native = build(nativeBody);
  if (fitsFeishuCardBudget(native)) return finalizeCard(native, fallback, 0);

  // Tier 1: collapse back to one plain Markdown element so tables do not expand
  // past the 28 KB / 200-component budget.
  const plain = build([mdElement(input.body)]);
  if (fitsFeishuCardBudget(plain)) return finalizeCard(plain, fallback, 1);

  // Tier 2: shrink the single Markdown body through caps while keeping the link.
  for (const cap of DEGRADE_PANEL_CAPS) {
    const candidate = build([mdElement(clipMarkdownSafe(input.body, cap, '\n…'))]);
    if (fitsFeishuCardBudget(candidate)) return finalizeCard(candidate, fallback, 2);
  }

  // Tier 3: minimal guaranteed-safe notice plus the open-in-LoopX link.
  const minimalElements: Array<Record<string, unknown>> = [mdElement('提示内容较长，请前往 LoopX 查看完整内容。')];
  if (url) minimalElements.push(openUrlButton('在 LoopX 中查看', url));
  const minimal = makeCard(clipRunes(input.title, 24), level, minimalElements, {
    tag: input.tag,
    summary: `${clipRunes(input.title, 24)}：${clipRunes(oneLine(input.body), 60)}`,
  });
  return finalizeCard(minimal, fallback, 3);
}

export interface StopConfirmCardInput {
  threadId: string;
  title: string;
  running: boolean;
  queued: number;
  threadUrl?: string;
}

/**
 * The answer to a `/stop` whose quoted message could not be looked up. Nothing has stopped: the
 * active conversation is named, and it stops only when the button meant for it is pressed.
 */
export function buildStopConfirmCard(input: StopConfirmCardInput): RenderedFeishuCard {
  const title = clipRunes(oneLine(maskFeishuEmails(input.title)) || '未命名会话', 60);
  const state = [input.running ? '正在运行' : '空闲', input.queued > 0 ? `排队 ${input.queued} 条` : ''].filter(Boolean).join('，');
  const titleText = '没能确认要停止的会话';
  const body = `这条命令可能引用了一条消息，但暂时查不到它属于哪个会话。为避免停错，命令没有执行，没有任何会话被停止。`;
  const elements: Array<Record<string, unknown>> = [
    mdElement(body),
    mdElement(`当前会话是 **${title}**（${state}）。要停止它，点下面的按钮；要停止别的会话，请稍后重新发送这条命令。`),
  ];
  const actions: Array<Record<string, unknown>> = [
    callbackButton(`停止「${clipRunes(title, 12)}」`, { a: 'stop', tid: input.threadId }, 'danger', 'default'),
  ];
  const url = safeHttpUrl(input.threadUrl);
  if (url) actions.push(openUrlButton('在 LoopX 中查看', url));
  const row = buttonRow(actions);
  if (row) {
    elements.push(hrElement());
    elements.push(row);
  }
  const card = makeCard(titleText, 'action', elements, { tag: '待确认', summary: `${titleText}：当前会话是 ${title}` });
  return finalizeCard(card, `[LoopX] ${titleText}\n${body}\n当前会话：${title}（${state}）`, 0);
}

/** Content-free fallback card sent if Feishu still rejects a payload under 230028 content audit. */
export function buildSensitiveFallbackCard(threadUrl?: string): RenderedFeishuCard {
  const url = safeHttpUrl(threadUrl);
  const body = '回答包含飞书平台受限字段，请前往 LoopX 查看完整内容。';
  const elements: Array<Record<string, unknown>> = [mdElement(body)];
  if (url) elements.push(openUrlButton('在 LoopX 中查看', url, 'primary_filled'));
  const card = makeCard('请在 LoopX 查看', 'action', elements, { tag: '受限提示', summary: body });
  return finalizeCard(card, `[LoopX] ${body}${url ? `\n打开：${url}` : ''}`, 3);
}
