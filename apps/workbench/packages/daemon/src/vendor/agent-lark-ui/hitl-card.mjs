/**
 * Shared Card 2.0 layout primitives used by the vendored table renderer and
 * by LoopX Workbench's own card builders.
 *
 * Source: agent-lark-ui v0.7.0 (https://github.com/JustinIanAI/agent-lark-ui).
 * The standalone HITL decision protocol renderer (hitl-protocol.mjs /
 * renderDecisionCard) was trimmed from this vendored copy: Workbench emits
 * its own native callback values and never renders agent_hitl_v1 DecisionRequests.
 * Only the helpers below are consumed (see vendor/agent-lark-ui/index.mjs).
 *
 * Pure functions only: no I/O, no credentials.
 */

export const HORIZONTAL_BUTTON_MAX_COUNT = 2;
export const HORIZONTAL_BUTTON_MAX_VISUAL_WIDTH = 20;
export const MOBILE_BUTTON_MAX_VISUAL_WIDTH = 28;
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
