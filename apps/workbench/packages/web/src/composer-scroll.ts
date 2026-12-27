/**
 * Chrome-style composer collapse while reading conversation history.
 *
 * Conversations begin anchored at the bottom (`nearBottom = true`), so scrolling
 * away from the bottom to read earlier messages collapses the floating composer
 * and gives the transcript the full bottom area. Reaching the bottom again,
 * focusing/typing, opening a dock drawer/voice session, or tapping the restore
 * button brings the composer back. Programmatic scrolls (streaming tokens,
 * layout changes) preserve the current collapsed state instead of yanking the
 * composer open mid-read.
 */

export const COMPOSER_SCROLL_THRESHOLD_PX = 16;
export const COMPOSER_MIN_SCROLLABLE_PX = 160;
export const COMPOSER_FOCUS_SELECTOR = 'textarea, input, select, [contenteditable="true"], .command-menu, .coord-mention-menu, .action-sheet, .pop-panel';
export const COMPOSER_DRAFT_NON_TEXT_SELECTOR = '.composer .attachments, .composer .context-references, .composer .notes';

export interface ComposerScrollState {
  collapsed: boolean;
  lastScrollTop: number;
}

export interface ComposerScrollOptions {
  userInitiated: boolean;
  keepOpen: boolean;
  nearBottom: boolean;
  maxScrollTop: number;
}

export interface ComposerForceOpenOptions {
  mainDockOpen: boolean;
  voiceActive: boolean;
  voiceError: boolean;
  waitingOnAction: boolean;
  needsUserGate: boolean;
  handoffActive: boolean;
  pendingNote: boolean;
  pendingReference: boolean;
  pendingDiscussion?: boolean;
}

export interface ComposerKeepOpenOptions extends ComposerForceOpenOptions {
  focused: boolean;
  hasDraft: boolean;
  hasOpenOverlay: boolean;
}

export function shouldForceComposerOpen(options: ComposerForceOpenOptions): boolean {
  return (
    options.mainDockOpen
    || options.voiceActive
    || options.voiceError
    || options.waitingOnAction
    || options.needsUserGate
    || options.handoffActive
    || options.pendingNote
    || options.pendingReference
    || Boolean(options.pendingDiscussion)
  );
}

export function shouldKeepComposerOpen(options: ComposerKeepOpenOptions): boolean {
  return (
    shouldForceComposerOpen(options)
    || options.focused
    || options.hasDraft
    || options.hasOpenOverlay
  );
}

export function decideComposerCollapse(
  previous: ComposerScrollState,
  nextScrollTop: number,
  options: ComposerScrollOptions,
): ComposerScrollState {
  const maxTop = Number.isFinite(options.maxScrollTop) ? Math.max(0, options.maxScrollTop) : 0;
  const clamped = Number.isFinite(nextScrollTop) ? Math.max(0, Math.min(nextScrollTop, maxTop)) : 0;

  if (options.keepOpen || options.nearBottom || maxTop < COMPOSER_MIN_SCROLLABLE_PX) {
    return { collapsed: false, lastScrollTop: clamped };
  }
  if (!options.userInitiated) {
    return { collapsed: previous.collapsed, lastScrollTop: clamped };
  }
  const delta = clamped - previous.lastScrollTop;
  if (Math.abs(delta) < COMPOSER_SCROLL_THRESHOLD_PX) {
    return previous;
  }
  return { collapsed: true, lastScrollTop: clamped };
}
