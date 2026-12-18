/**
 * Universal Feishu/Lark Card 2.0 renderer for `agent_hitl_v1` DecisionRequests.
 *
 * Three views share one layout:
 *   - renderDecisionCard        live card with interactive controls
 *   - renderResolvedDecisionCard locked card with the operator's choice
 *   - renderExpiredDecisionCard  locked card for expired/unknown decisions
 *
 * Locked views never contain buttons, forms, inputs or selectors.
 */

import { HITL_PROTOCOL, normalizeDecisionRequest } from './hitl-protocol.mjs';
import { renderTableElements } from './table-card.mjs';

const HEADER_TEMPLATES = Object.freeze({
  red: 'red',
  orange: 'orange',
  blue: 'blue',
  green: 'green',
  grey: 'grey',
});

/**
 * Three-tier adaptive button layout for Feishu Desktop + Mobile.
 *
 * Feishu Desktop squeezes 3-4 buttons placed side-by-side in one
 * `column_set` and clips long labels; Feishu Mobile renders a `button` on a
 * single line with ellipsis after roughly 14-16 CJK characters. Options are
 * therefore resolved into one of three layouts:
 *
 *   - `row_split` (Pattern A1): any option has a non-empty `description` OR
 *     any `label` exceeds `MOBILE_BUTTON_MAX_VISUAL_WIDTH` (28 units, i.e.
 *     14 CJK / 28 ASCII chars). Each option becomes a 2-column row: a
 *     multi-line left markdown description (weight 4) and a right-side short
 *     button (width `"auto"` / button `width: "default"`), separated by `hr`.
 *   - `horizontal`: `<= 2` options whose labels are all `<= 20` visual units,
 *     rendered inside one horizontal `column_set` flow row.
 *   - `vertical`: everything else (`3-4` short/medium options, or `2` options
 *     with labels 21..28 units) as one direct `width: "fill"` button per row.
 */
export const HORIZONTAL_BUTTON_MAX_COUNT = 2;
export const HORIZONTAL_BUTTON_MAX_VISUAL_WIDTH = 20;
export const MOBILE_BUTTON_MAX_VISUAL_WIDTH = 28;
const ROW_SPLIT_INDEX_LABELS = Object.freeze(['①', '②', '③', '④']);
const IMAGE_KEY_RE = /^img_[A-Za-z0-9._-]+$/;

/**
 * Build a strict Card 2.0 `img` element.
 *
 * @param {object} params
 * @param {string} params.img_key Feishu uploaded image key (`img_...`)
 * @param {string} [params.alt] plain_text alt/accessibility text
 * @param {string} [params.mode] `fit_horizontal` (default), `large`, ...
 * @param {boolean} [params.preview]
 * @returns {{tag: 'img', img_key: string, alt: {tag: 'plain_text', content: string}, mode: string, preview: boolean}}
 */
export function buildImageElement({
  img_key: imgKey,
  alt,
  mode = 'fit_horizontal',
  preview = true,
} = {}) {
  if (
    typeof imgKey !== 'string' ||
    !IMAGE_KEY_RE.test(imgKey) ||
    imgKey.includes('..') ||
    imgKey.length > 256
  ) {
    throw new RangeError(
      'buildImageElement requires a valid img_key starting with "img_" (allowed: [A-Za-z0-9._-], max 256 chars).',
    );
  }
  if (typeof mode !== 'string' || !/^[A-Za-z0-9_-]+$/.test(mode)) {
    throw new RangeError('buildImageElement requires a valid img mode string.');
  }
  const altText = typeof alt === 'string' && alt.trim() !== '' ? alt.trim() : 'image';
  return {
    tag: 'img',
    img_key: imgKey,
    alt: { tag: 'plain_text', content: altText },
    mode,
    preview: preview !== false,
  };
}

/**
 * Count visual width units: ASCII printable code points (<= 0x7F) are 1 unit,
 * CJK / fullwidth / non-ASCII / emoji code points are 2 units.
 *
 * @param {unknown} text
 * @returns {number}
 */
export function measureVisualWidth(text) {
  let width = 0;
  for (const char of Array.from(String(text ?? ''))) {
    width += (char.codePointAt(0) ?? 0) <= 0x7f ? 1 : 2;
  }
  return width;
}

function hasNonEmptyDescription(option) {
  return (
    typeof option?.description === 'string' && option.description.trim() !== ''
  );
}

/**
 * Resolve the adaptive layout tier for an options list.
 *
 * @param {Array<{label?: string, description?: string}>} options
 * @returns {'horizontal' | 'vertical' | 'row_split'}
 */
export function resolveButtonLayoutMode(options) {
  const list = Array.isArray(options) ? options : [];
  if (
    list.some(
      (option) =>
        hasNonEmptyDescription(option) ||
        measureVisualWidth(option?.label) > MOBILE_BUTTON_MAX_VISUAL_WIDTH,
    )
  ) {
    return 'row_split';
  }
  if (
    list.length <= HORIZONTAL_BUTTON_MAX_COUNT &&
    list.every(
      (option) =>
        measureVisualWidth(option?.label) <= HORIZONTAL_BUTTON_MAX_VISUAL_WIDTH,
    )
  ) {
    return 'horizontal';
  }
  return 'vertical';
}

/**
 * True only for the vertical tier of `resolveButtonLayoutMode` (direct
 * full-width `width: "fill"` buttons). `row_split` is reported separately
 * because it renders 2-column left-markdown / right-short-button rows.
 *
 * @param {Array<{label?: string, description?: string}>} options
 * @returns {boolean}
 */
export function shouldStackButtonsVertically(options) {
  return resolveButtonLayoutMode(options) === 'vertical';
}

/**
 * Header colour precedence:
 *   critical urgency or action_trigger -> red
 *   warning urgency or approval       -> orange
 *   single_choice / default           -> blue
 */
export function headerTemplateFor(request) {
  const kind = request?.kind;
  const urgency = request?.urgency;
  if (kind === 'action_trigger' || urgency === 'critical') {
    return HEADER_TEMPLATES.red;
  }
  if (kind === 'approval' || urgency === 'warning') {
    return HEADER_TEMPLATES.orange;
  }
  return HEADER_TEMPLATES.blue;
}

const UTC_TIME_ZONE_NAMES = new Set(['utc', 'etc/utc', 'gmt', 'etc/gmt']);
const HOST_TIME_ZONE_FALLBACK = Object.freeze({ timeZone: 'UTC', utc: true });

function normalizeTimeZoneOption(value) {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  return trimmed === '' ? null : trimmed;
}

function isValidTimeZone(timeZone) {
  if (typeof timeZone !== 'string' || timeZone === '') return false;
  try {
    new Intl.DateTimeFormat('en-US', { timeZone }).format(new Date(0));
    return true;
  } catch {
    return false;
  }
}

function timeZoneInfo(timeZone) {
  return {
    timeZone,
    utc: UTC_TIME_ZONE_NAMES.has(timeZone.toLowerCase()),
  };
}

function resolveHostLocalTimeZone() {
  try {
    const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    const normalized = normalizeTimeZoneOption(timeZone);
    if (normalized !== null && isValidTimeZone(normalized)) {
      return timeZoneInfo(normalized);
    }
  } catch {
    // fall through to UTC
  }
  return HOST_TIME_ZONE_FALLBACK;
}

/**
 * Resolve the display timezone for card timestamps.
 * Order: explicit `options.timeZone` -> `AGENT_LARK_TIMEZONE` -> host local
 * timezone -> UTC. Invalid values never throw; they fall back to the host
 * local timezone.
 */
function resolveDisplayTimeZone(options) {
  const explicit = normalizeTimeZoneOption(options?.timeZone);
  if (explicit !== null) {
    if (isValidTimeZone(explicit)) return timeZoneInfo(explicit);
    return resolveHostLocalTimeZone();
  }
  const envZone = normalizeTimeZoneOption(process.env.AGENT_LARK_TIMEZONE);
  if (envZone !== null && isValidTimeZone(envZone)) {
    return timeZoneInfo(envZone);
  }
  return resolveHostLocalTimeZone();
}

function parseDisplayDate(timestamp) {
  if (timestamp instanceof Date) {
    const copy = new Date(timestamp.getTime());
    return Number.isFinite(copy.getTime()) ? copy : null;
  }
  try {
    const date = new Date(timestamp);
    return Number.isFinite(date.getTime()) ? date : null;
  } catch {
    return null;
  }
}

function formatDateParts(date, timeZone) {
  const formatter = new Intl.DateTimeFormat('en-GB', {
    timeZone,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  });
  const parts = {};
  for (const part of formatter.formatToParts(date)) {
    if (part.type !== 'literal') parts[part.type] = part.value;
  }
  let hour = Number(parts.hour);
  if (!Number.isFinite(hour)) throw new RangeError('unformattable hour');
  // Some ICU builds emit "24" for midnight even with hourCycle h23; normalize.
  if (hour === 24) hour = 0;
  if (hour < 0 || hour > 23) throw new RangeError('invalid hour');
  return {
    date: `${String(parts.year).padStart(4, '0')}-${String(parts.month).padStart(2, '0')}-${String(parts.day).padStart(2, '0')}`,
    time: `${String(hour).padStart(2, '0')}:${String(parts.minute).padStart(2, '0')}`,
  };
}

function localDateParts(date) {
  return {
    date: `${String(date.getFullYear()).padStart(4, '0')}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`,
    time: `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`,
  };
}

function utcDateParts(date) {
  return {
    date: `${String(date.getUTCFullYear()).padStart(4, '0')}-${String(date.getUTCMonth() + 1).padStart(2, '0')}-${String(date.getUTCDate()).padStart(2, '0')}`,
    time: `${String(date.getUTCHours()).padStart(2, '0')}:${String(date.getUTCMinutes()).padStart(2, '0')}`,
  };
}

function fallbackDisplayParts(date, zone) {
  if (!zone.utc) {
    try {
      return { parts: localDateParts(date), utc: false };
    } catch {
      // fall through to UTC
    }
  }
  return { parts: utcDateParts(date), utc: true };
}

export function formatClock(timestamp, options = {}) {
  const date = timestamp ? parseDisplayDate(timestamp) : new Date();
  if (date === null) return '--:--';
  const zone = resolveDisplayTimeZone(options);
  try {
    const parts = formatDateParts(date, zone.timeZone);
    return zone.utc ? `${parts.time} UTC` : parts.time;
  } catch {
    const fallback = fallbackDisplayParts(date, zone);
    return fallback.utc
      ? `${fallback.parts.time} UTC`
      : fallback.parts.time;
  }
}

function formatStamp(timestamp, options = {}) {
  const date = parseDisplayDate(timestamp);
  if (date === null) return null;
  const zone = resolveDisplayTimeZone(options);
  try {
    const parts = formatDateParts(date, zone.timeZone);
    return `${parts.date} ${parts.time}${zone.utc ? ' UTC' : ''}`;
  } catch {
    const fallback = fallbackDisplayParts(date, zone);
    return `${fallback.parts.date} ${fallback.parts.time}${fallback.utc ? ' UTC' : ''}`;
  }
}

function safeTimestampFallback(value) {
  const text = String(value)
    .replace(/[\r\n\t\u2028\u2029]+/g, ' ')
    .replace(/[\u0000-\u001f\u007f-\u009f]/g, ' ');
  return escapeMarkdownText(text);
}

function shortRequestId(requestId) {
  if (typeof requestId !== 'string') return '';
  return requestId.length <= 32 ? requestId : `${requestId.slice(0, 31)}…`;
}

function escapeMarkdownText(value) {
  return String(value)
    .replace(/[\r\n\t\u2028\u2029]+/g, ' ')
    .replace(/([\\`*_\[\]()<>#|!~])/g, '\\$1');
}

function metadataMarkdown(request) {
  const parts = [];
  if (request.goal_id) parts.push(`**Goal** \`${request.goal_id}\``);
  if (request.subject_id) {
    parts.push(`**Subject** ${escapeMarkdownText(request.subject_id)}`);
  }
  if (request.subject_revision) {
    parts.push(`**Rev** ${escapeMarkdownText(request.subject_revision)}`);
  }
  if (request.item_id !== null && request.item_id !== undefined) {
    parts.push(`**Item #${request.item_id}**`);
  }
  parts.push(`🔖 \`${shortRequestId(request.request_id)}\``);
  if (request.urgency && request.urgency !== 'normal') {
    parts.push(
      request.urgency === 'critical' ? '🚨 **紧急**' : '⚠️ **需关注**',
    );
  }
  return parts.join(' · ');
}

function detailPanel(request) {
  if (typeof request.detail_markdown !== 'string') return null;
  if (request.detail_markdown.trim() === '') return null;
  return {
    tag: 'collapsible_panel',
    element_id: 'detail_panel',
    expanded: false,
    header: {
      title: { tag: 'markdown', content: '**查看完整方案 / Diff 详情**' },
      vertical_align: 'center',
      icon: {
        tag: 'standard_icon',
        token: 'down-small-ccm_outlined',
        size: '16px 16px',
      },
      icon_position: 'right',
      icon_expanded_angle: -180,
    },
    border: { color: 'grey', corner_radius: '5px' },
    elements: [{ tag: 'markdown', content: request.detail_markdown }],
  };
}

function mapButtonType(style) {
  if (style === 'primary') return 'primary';
  if (style === 'danger') return 'danger';
  return 'default';
}

function buttonName(prefix, optionId) {
  const safe = String(optionId).replace(/[^A-Za-z0-9_]/g, '_').slice(0, 18);
  return `${prefix}_${safe}`.slice(0, 40);
}

function optionButton(
  request,
  option,
  { inForm, width = 'default', label = option.label },
) {
  const value = {
    protocol: HITL_PROTOCOL,
    request_id: request.request_id,
    choice_id: option.id,
    source_bot: request.source_bot,
  };
  if (request.item_id !== null && request.item_id !== undefined) {
    value.item_id = request.item_id;
  }
  if (request.goal_id) value.goal_id = request.goal_id;
  if (request.subject_revision) {
    value.subject_revision = request.subject_revision;
  }
  const button = {
    tag: 'button',
    text: { tag: 'plain_text', content: label },
    type: mapButtonType(option.style),
    width,
    value,
    // Card 2.0 (`schema: "2.0"`) dispatches callbacks from `behaviors`;
    // `value` alone is ignored and arrives as an empty `action.value: {}`.
    behaviors: [{ type: 'callback', value }],
  };
  if (inForm) {
    button.name = buttonName('choice', option.id);
    button.form_action_type = 'submit';
  }
  return button;
}

function buttonRow(buttons) {
  return {
    tag: 'column_set',
    flex_mode: 'flow',
    horizontal_align: 'left',
    horizontal_spacing: '8px',
    columns: buttons.map((button) => ({
      tag: 'column',
      width: 'auto',
      vertical_align: 'center',
      elements: [button],
    })),
  };
}

function rowSplitButtonLabel(option, numberLabel) {
  if (
    typeof option.button_label === 'string' &&
    option.button_label.trim() !== ''
  ) {
    return option.button_label;
  }
  return option.style === 'primary'
    ? `⭐ 选 ${numberLabel}`
    : `选 ${numberLabel}`;
}

function buildRowSplitElements(options, { request, inForm }) {
  const elements = [];
  options.forEach((option, index) => {
    const numberLabel = ROW_SPLIT_INDEX_LABELS[index] ?? String(index + 1);
    const markdown = hasNonEmptyDescription(option)
      ? `**${numberLabel} ${option.label}**\n${option.description}`
      : `**${numberLabel}** ${option.label}`;
    const button = optionButton(request, option, {
      inForm,
      width: 'default',
      label: rowSplitButtonLabel(option, numberLabel),
    });
    elements.push({ tag: 'hr' });
    elements.push({
      tag: 'column_set',
      flex_mode: 'none',
      horizontal_spacing: '8px',
      horizontal_align: 'left',
      columns: [
        {
          tag: 'column',
          width: 'weighted',
          weight: 4,
          vertical_align: 'center',
          elements: [{ tag: 'markdown', content: markdown }],
        },
        {
          tag: 'column',
          width: 'auto',
          vertical_align: 'center',
          elements: [button],
        },
      ],
    });
  });
  return elements;
}

/**
 * Build the button elements for a set of options.
 *
 * @param {Array<object>} options
 * @param {{request: object, inForm: boolean}} context
 * @returns {object[]} Card 2.0 elements
 */
function buildButtonElements(options, { request, inForm }) {
  const mode = resolveButtonLayoutMode(options);
  if (mode === 'row_split') {
    return buildRowSplitElements(options, { request, inForm });
  }
  if (mode === 'horizontal') {
    const buttons = options.map((option) =>
      optionButton(request, option, { inForm, width: 'default' }),
    );
    return [buttonRow(buttons)];
  }
  return options.map((option) =>
    optionButton(request, option, { inForm, width: 'fill' }),
  );
}

/**
 * Render the interactive decision controls for one DecisionRequest using the
 * shared three-tier adaptive button renderer (horizontal / vertical / A1
 * row_split / select_static form).
 *
 * @param {object} request DecisionRequest (raw or normalized)
 * @returns {object[]} Card 2.0 elements
 */
export function renderDecisionControls(request) {
  return controlsFor(normalizeDecisionRequest(request));
}

function controlsFor(request) {
  const elements = [];

  if (request.kind === 'single_choice' && request.options.length > 4) {
    const select = {
      tag: 'select_static',
      name: 'selected_choice',
      placeholder: { tag: 'plain_text', content: '请选择一个方案' },
      options: request.options.map((option) => ({
        text: { tag: 'plain_text', content: option.label },
        value: option.id,
      })),
      width: 'fill',
    };
    const submitValue = {
      protocol: HITL_PROTOCOL,
      request_id: request.request_id,
      source_bot: request.source_bot,
      kind: 'single_choice',
      select_field: 'selected_choice',
    };
    if (request.item_id !== null && request.item_id !== undefined) {
      submitValue.item_id = request.item_id;
    }
    if (request.goal_id) submitValue.goal_id = request.goal_id;
    if (request.subject_revision) {
      submitValue.subject_revision = request.subject_revision;
    }
    const submit = {
      tag: 'button',
      name: 'submit_choice',
      form_action_type: 'submit',
      text: { tag: 'plain_text', content: '确认选择' },
      type: 'primary',
      width: 'fill',
      value: submitValue,
      behaviors: [{ type: 'callback', value: submitValue }],
    };
    elements.push({
      tag: 'form',
      name: 'choice_form',
      elements: [select, submit],
    });
    return elements;
  }

  if (request.kind === 'approval' && request.allow_input !== false) {
    elements.push({
      tag: 'markdown',
      content: '> 一键批准/拒绝；也可填写备注后点击按钮提交。',
    });
    elements.push({
      tag: 'form',
      name: 'approval_form',
      elements: [
        {
          tag: 'input',
          name: 'remark',
          placeholder: {
            tag: 'plain_text',
            content: '可选：填写修改意见 / 备注',
          },
          max_length: 500,
          width: 'fill',
        },
        ...buildButtonElements(request.options, { request, inForm: true }),
      ],
    });
    return elements;
  }

  elements.push(
    ...buildButtonElements(request.options, { request, inForm: false }),
  );
  return elements;
}

function baseCard({ request, titlePrefix, template, extraElements, notice }) {
  const elements = [
    { tag: 'markdown', content: metadataMarkdown(request) },
    { tag: 'markdown', content: request.summary },
  ];
  if (Array.isArray(request.images)) {
    for (const image of request.images) {
      elements.push(
        buildImageElement({
          img_key: image.img_key,
          alt: image.alt,
        }),
      );
    }
  }
  if (Array.isArray(request.tables)) {
    for (const table of request.tables) {
      elements.push(...renderTableElements(table));
    }
  }
  if (typeof notice === 'string' && notice.trim() !== '') {
    elements.push({ tag: 'markdown', content: notice.trim() });
  }
  const panel = detailPanel(request);
  if (panel) elements.push(panel);
  if (Array.isArray(extraElements)) elements.push(...extraElements);

  return {
    schema: '2.0',
    config: { wide_screen_mode: true, update_multi: true },
    header: {
      title: {
        tag: 'plain_text',
        content: `${titlePrefix}${request.title}`,
      },
      template,
    },
    body: { elements },
  };
}

/**
 * Live decision card.
 *
 * @param {object} request DecisionRequest (normalized or raw)
 * @param {{notice?: string}} [options] optional banner (e.g. retry hint)
 */
export function renderDecisionCard(request, { notice } = {}) {
  const normalized = normalizeDecisionRequest(request);
  const card = baseCard({
    request: normalized,
    titlePrefix: `[待决策 · ${normalized.source_bot}] `,
    template: headerTemplateFor(normalized),
    notice,
    extraElements: controlsFor(normalized),
  });
  return card;
}

/**
 * Locked in-flight card returned by the fast ACK while the outbound webhook is
 * being delivered in the background. Never contains interactive controls.
 *
 * @param {object} request
 * @param {{choice_label?: string, at?: string, targetLabel?: string, target_label?: string}} [info]
 * @param {{timeZone?: string}} [options]
 */
export function renderProcessingDecisionCard(request, info = {}, options = {}) {
  const normalized = normalizeDecisionRequest(request);
  const label =
    typeof info.choice_label === 'string' && info.choice_label.trim() !== ''
      ? info.choice_label.trim()
      : '所选项';
  const target =
    (typeof info.targetLabel === 'string' && info.targetLabel.trim()) ||
    (typeof info.target_label === 'string' && info.target_label.trim()) ||
    'Agent';
  const clock = formatClock(info.at, options);
  const lines = [
    `**⏳ 已提交：${label}**`,
    '',
    `${clock} · 正在通知 ${target}…`,
  ];
  return baseCard({
    request: normalized,
    titlePrefix: `[处理中 · ${normalized.source_bot}] `,
    template: HEADER_TEMPLATES.blue,
    extraElements: [{ tag: 'markdown', content: lines.join('\n') }],
  });
}

function resolutionOption(request, resolution) {
  const choiceId = resolution?.choice_id;
  return request.options.find((option) => option.id === choiceId) ?? null;
}

function isNegativeChoice(request, resolution) {
  const option = resolutionOption(request, resolution);
  if (resolution?.choice_id === 'reject') return true;
  return option?.style === 'danger';
}

/**
 * Locked card shown after a decision is recorded.
 *
 * @param {object} request
 * @param {{choice_id: string, choice_label?: string, input_text?: string|null, operator_id?: string, resolved_at?: string, event_id?: string}} resolution
 * @param {{timeZone?: string}} [options]
 */
export function renderResolvedDecisionCard(request, resolution, options = {}) {
  const normalized = normalizeDecisionRequest(request);
  const option = resolutionOption(normalized, resolution);
  const label =
    resolution?.choice_label ?? option?.label ?? resolution?.choice_id ?? '已处理';
  const negative = isNegativeChoice(normalized, resolution);
  const icon = negative ? '❌' : '✅';
  const clock = formatClock(resolution?.resolved_at, options);
  const lines = [
    `**${icon} 已选择：${label}**`,
    '',
    `${clock} · 由你确认`,
  ];
  const remark =
    typeof resolution?.input_text === 'string' ? resolution.input_text.trim() : '';
  if (remark !== '') lines.push('', `💬 备注：${remark}`);

  return baseCard({
    request: normalized,
    titlePrefix: `[已决策 · ${normalized.source_bot}] `,
    template: negative ? HEADER_TEMPLATES.grey : HEADER_TEMPLATES.green,
    extraElements: [{ tag: 'markdown', content: lines.join('\n') }],
  });
}

/**
 * Locked card for expired / already-invalid decisions.
 *
 * @param {object} request
 * @param {{reason?: string, at?: string}} [info]
 * @param {{timeZone?: string}} [options]
 */
export function renderExpiredDecisionCard(request, info = {}, options = {}) {
  const normalized = normalizeDecisionRequest(request);
  const reason =
    typeof info.reason === 'string' && info.reason.trim() !== ''
      ? info.reason.trim()
      : '该决策已超过有效期或已被处理。';
  const at = info.at ?? new Date().toISOString();
  const stamp = formatStamp(at, options) ?? safeTimestampFallback(at);
  const lines = [
    '**⚠️ 该决策已处理或已失效**',
    '',
    `${escapeMarkdownText(reason)} · ${stamp}`,
  ];
  return baseCard({
    request: normalized,
    titlePrefix: `[已失效 · ${normalized.source_bot}] `,
    template: HEADER_TEMPLATES.grey,
    extraElements: [{ tag: 'markdown', content: lines.join('\n') }],
  });
}

function infoStamp(info, options = {}) {
  const at = info.at ?? info.invalidated_at ?? info.cancelled_at ?? new Date().toISOString();
  return formatStamp(at, options) ?? safeTimestampFallback(at);
}

/**
 * Locked card shown when a pending decision was invalidated (e.g. a newer
 * subject revision superseded it). Never contains interactive controls.
 *
 * @param {object} request
 * @param {{reason?: string, superseded_by?: string|null, at?: string, invalidated_at?: string}} [info]
 * @param {{timeZone?: string}} [options]
 */
export function renderInvalidatedDecisionCard(request, info = {}, options = {}) {
  const normalized = normalizeDecisionRequest(request);
  const reason =
    typeof info.reason === 'string' && info.reason.trim() !== ''
      ? info.reason.trim()
      : '对象版本已更新，该决策已失效。';
  const supersededBy =
    typeof info.superseded_by === 'string' && info.superseded_by.trim() !== ''
      ? info.superseded_by.trim()
      : null;
  const lines = ['**🚫 该决策已失效（对象版本已更新）**', ''];
  const safeReason = escapeMarkdownText(reason);
  if (supersededBy !== null) {
    lines.push(
      `失效原因：${safeReason} · 已被 ${escapeMarkdownText(supersededBy)} 取代 · ${infoStamp(info, options)}`,
    );
  } else {
    lines.push(`失效原因：${safeReason} · ${infoStamp(info, options)}`);
  }
  return baseCard({
    request: normalized,
    titlePrefix: `[已失效 · ${normalized.source_bot}] `,
    template: HEADER_TEMPLATES.orange,
    extraElements: [{ tag: 'markdown', content: lines.join('\n') }],
  });
}

/**
 * Locked card shown when a pending decision was cancelled before resolution.
 * Never contains interactive controls.
 *
 * @param {object} request
 * @param {{reason?: string, at?: string, cancelled_at?: string}} [info]
 * @param {{timeZone?: string}} [options]
 */
export function renderCancelledDecisionCard(request, info = {}, options = {}) {
  const normalized = normalizeDecisionRequest(request);
  const reason =
    typeof info.reason === 'string' && info.reason.trim() !== ''
      ? info.reason.trim()
      : '该决策已被取消。';
  const lines = [
    '**🚫 该决策已取消**',
    '',
    `取消原因：${escapeMarkdownText(reason)} · ${infoStamp(info, options)}`,
  ];
  return baseCard({
    request: normalized,
    titlePrefix: `[已取消 · ${normalized.source_bot}] `,
    template: HEADER_TEMPLATES.grey,
    extraElements: [{ tag: 'markdown', content: lines.join('\n') }],
  });
}

const RECEIPT_INLINE_MAX_CHARS = 500;

function receiptInlineText(value, maxLength = RECEIPT_INLINE_MAX_CHARS) {
  if (typeof value !== 'string') return '';
  let text = value
    .replace(/[\r\n\t\u2028\u2029]+/g, ' ')
    .replace(/[\u0000-\u001f\u007f-\u009f]/g, ' ')
    .trim();
  if (text.length > maxLength) text = text.slice(0, maxLength);
  return escapeMarkdownText(text);
}

function receiptInfo(info) {
  const source = info && typeof info === 'object' ? info : {};
  const exec =
    source.execution && typeof source.execution === 'object'
      ? source.execution
      : source;
  const pick = (key) =>
    source[key] !== undefined ? source[key] : exec[key];
  return {
    summary: pick('summary'),
    choiceLabel: pick('choice_label'),
    reportedBy: pick('reported_by'),
    executionId: pick('execution_id'),
    at: source.at ?? exec.reported_at ?? exec.at ?? null,
  };
}

/**
 * Locked receipt card shown after execution success (`resolved -> applied`).
 * Never contains interactive controls, stacks or raw errors.
 *
 * @param {object} request DecisionRequest
 * @param {object} [info] execution receipt / display info (injectable `at`)
 * @param {{timeZone?: string}} [options]
 */
export function renderAppliedDecisionCard(request, info = {}, options = {}) {
  const normalized = normalizeDecisionRequest(request);
  const receipt = receiptInfo(info);
  const lines = ['**✅ 已执行**'];
  const choice = receiptInlineText(receipt.choiceLabel);
  const summary = receiptInlineText(receipt.summary);
  if (choice !== '') lines.push(`选择：${choice}`);
  if (summary !== '') lines.push(`结果：${summary}`);
  const reportedBy = receiptInlineText(receipt.reportedBy, 128);
  if (reportedBy !== '') lines.push(`报告人：${reportedBy}`);
  const executionId = receiptInlineText(receipt.executionId, 128);
  if (executionId !== '') lines.push(`回执 ID：${executionId}`);
  lines.push(`回执时间：${formatClock(receipt.at ?? new Date().toISOString(), options)}`);
  return baseCard({
    request: normalized,
    titlePrefix: `[已执行 · ${normalized.source_bot}] `,
    template: HEADER_TEMPLATES.green,
    extraElements: [{ tag: 'markdown', content: lines.join('\n') }],
  });
}

/**
 * Locked receipt card shown after execution failure (`resolved -> failed`).
 * Never contains interactive controls, stacks or raw errors.
 *
 * @param {object} request DecisionRequest
 * @param {object} [info] execution receipt / display info (injectable `at`)
 * @param {{timeZone?: string}} [options]
 */
export function renderFailedDecisionCard(request, info = {}, options = {}) {
  const normalized = normalizeDecisionRequest(request);
  const receipt = receiptInfo(info);
  const lines = ['**⚠️ 执行失败**'];
  const choice = receiptInlineText(receipt.choiceLabel);
  const summary = receiptInlineText(receipt.summary);
  if (choice !== '') lines.push(`选择：${choice}`);
  const reason =
    summary !== ''
      ? summary
      : '执行未成功完成，请联系发起方确认。';
  lines.push(`原因：${reason}`);
  const reportedBy = receiptInlineText(receipt.reportedBy, 128);
  if (reportedBy !== '') lines.push(`报告人：${reportedBy}`);
  const executionId = receiptInlineText(receipt.executionId, 128);
  if (executionId !== '') lines.push(`回执 ID：${executionId}`);
  lines.push(`回执时间：${formatClock(receipt.at ?? new Date().toISOString(), options)}`);
  return baseCard({
    request: normalized,
    titlePrefix: `[执行失败 · ${normalized.source_bot}] `,
    template: HEADER_TEMPLATES.red,
    extraElements: [{ tag: 'markdown', content: lines.join('\n') }],
  });
}
