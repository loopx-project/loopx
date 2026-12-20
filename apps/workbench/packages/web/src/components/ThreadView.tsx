import type { TurnActions } from './GoalInlineTurns';
import { referencePreview, splitReferences, withReferences } from '../context-references';
import { parseReferenceDraft } from '../reference-drafts';
import { ReferenceChips } from './ContextReferences';
import { captureReadingAnchor, restoreReadingAnchor, type ReadingAnchor } from '../scroll-anchor';
import { MessageActionButton, MessageMore, PointMessageMenu, SelectMessage, useMessageGestures, type MessageAction } from './MessageActions';
import { SentNotes } from './NoteMarks';
import { HistoryMore, ResourceStatus, RUN_FOLD_MIN, WorkRun } from './WorkTimeline';
import { channelRows, hydrateHistoryFiles } from '../timeline';
import { normalizeUserQuestions } from '../user-questions';
import { ApiError, type AgentInfo, type Api } from '../api';
import { hydrateWork, HistoryClient, type HistoryDetail, type HistoryWork, type ResourceKind, type WorkFiles } from '../history';
import { Children, createContext, Fragment, isValidElement, memo, useCallback, useContext, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore, type ComponentProps, type KeyboardEvent, type ReactNode } from 'react';
import Markdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { buildEntityLinkIndex, entityLinks, pathLinks, threadLinkIndex, threadMentions, trimAutolinkJunk, type EntityLinkIndex, type EntityLinkItem, type ThreadLinkIndex } from '../markdown-links';
import type { ClassifiedLoopTask } from '../loopx/supervision';
import { interleaveTimelineOverlays } from '../loopx/timeline-stream';
import { EntityJump, entityLinkLabel, type EntityTarget } from './EntityMarkdown';
import { renderTimelineOverlayEntries } from './TimelineLoopCards';
import { usePathLinks, type AskPaths } from '../path-presence';
import { OPTIMISTIC_THREAD_PREFIX } from '../optimistic';
import { findMessageRefs, findPathRefs, splitAtRefs, uniquePaths } from '../path-refs';
import { MARKDOWN_REHYPE_PLUGINS, MARKDOWN_SANITIZE_PLUGINS, preserveNonHtmlTags } from '../markdown-html';
import { remarkLatexMath } from '../markdown-math';
import { placeImages, stripPaths } from '../image-places';
import { highlightLanguage, languageName } from '../code-language';
import { enlargeMermaidDiagram, renderMermaidDiagram } from '../mermaid';
import { conversationPointer, copiedQuoteText, copyRich, copyText, quoteMarkdown, rememberCopiedQuote } from '../clipboard';
import { useReferenceMachine } from '../reference-input';
import { flushSync } from 'react-dom';
import { createRoot } from 'react-dom/client';
import { diffLines, numberLines } from '../diff';
import { pictureUrl, svgPicture } from '../images';
import { SentVideo } from './VideoPreview';
import { PlanList, PlanRing, planProgress } from './PlanPanel';
import { HTML_FILE, IMAGE_FILE, linkTarget, nameAttachments, relativePath, shortenPaths } from '../paths';
import { fileRef } from '../files';
import {
  buildTimeline,
  childTaskReportStatusLabel,
  childTaskReportSummary,
  diffsOf,
  type ChildTaskReport,
  type ChildTaskReportEntry,
  type ChildTaskReportStatus,
  type DetailRef,
  clockLabel,
  compactionLabel,
  durationLabel,
  firstSentence,
  withoutProgress,
  groupByTurn,
  imagePlaces,
  liveWorkFromEvents,
  progressState,
  splitThinking,
  splitNotes,
  withNotes,
  splitUserQuote,
  stepActive,
  stepCommand,
  stepTitle,
  stepStatusLabel,
  noteImageKey,
  workHasFollowingOutput,
  workWaitDuration,
  workSections,
  mergeWorkEntries,
  type ApprovalOption,
  type CoordinationNote,
  type DeliveredState,
  type FileChange,
  type FileDiff,
  type ImageRef,
  type Item,
  type Note,
  type NoteImage,
  type Step,
  type Thought,
  type WorkSection,
} from '../timeline';
import { VoiceCloud } from './VoiceOrb';
import { Lightbox, type LightboxImage } from './Lightbox';
import { ImageStrip } from './ImageStrip';
import { ImageQuoteOverlay, PictureQuotes } from './NoteImageThumb';
import { extractWorkImagePaths } from '../work-images';
import { PlanCopyButton, PlanDownloadButton } from './plan-tools';
import { IconBell, ActivityIcon, IconArrowRight, IconCheck, IconChevron, IconClipboard, IconClose, IconCompact, IconCopy, IconEdit, IconExternal, IconFile, IconFork, IconHand, IconHandover, IconPaperclip, IconQuote, IconRead, IconSparkle, IconTray, IconWorktree } from './icons';
import { t } from '../i18n';
import { ChatMessagePreview, TurnResultMessage } from './ChatMessagePreview';

// The daemon's confirmation marker is replaced by the localized notice label.
const PERSONAL_CONFIRMATION_TEXT = '待你确认';

interface Props {
  /** Where a matter waiting for confirmation is looked at, when not the plans page: her desk's new finds. */
  onOpenFinds?: () => void;
  beforeItems?: ReactNode;
  observeOlder?: boolean;
  olderLabel?: string;
  olderError?: string;
  historyApi?: Api;
  historyThreadId?: string;
  historyTitle?: string;
  items: Item[];
  /** Every spelling of the thread's directory (as stored, and resolved), so paths can be shown relative to it. */
  roots: string[];
  /** Fetches an attached image. Must keep the same identity while the thread stays the same. */
  loadImage: (id: string) => Promise<Blob>;
  /** Fetches an image file from the thread's directory by path; rejects when there is no such image. Same identity rule. */
  loadFile: (path: string) => Promise<Blob>;
  /** Opens a file an answer links to in the file viewer. Rejects when the thread cannot show it. */
  onOpenFile?: (path: string) => Promise<void>;
  /** Renders a page the agent wrote, from the thread's directory. HTML and SVG files. */
  onPreview?: (path: string) => void;
  /** The thread's log continues below what is in memory: one more history page can be fetched. */
  hasOlder?: boolean;
  revealTurnId?: string;
  loadingOlder?: boolean;
  onLoadOlder?: () => void;
  /** Codex-style 1-click native fork (omitting turnId on the latest reply), falling back to handoff while running. */
  onFork?: (turnId?: string) => void;
  /** Opens the "Continue in new chat" composer sheet from the reply's overflow / context menu. */
  onHandoff?: () => void;
  onQuote?: (text: string, turnId: string, threadId?: string) => void;
  /** Quotes an image out of the conversation into the active composer. */
  onQuoteImage?: (image: NoteImage) => void;
  /** Maps `noteImageKey(img)` -> 1-based note index for images currently quoted in the draft. */
  quotedImageNumbers?: Map<string, number>;
  onMessageContext?: (text: string, turnId: string, threadId?: string) => Promise<void>;
  onAskGoalSteward?: (text: string) => void;
  onHandToAssistant?: (text: string, turnId: string, threadId?: string) => Promise<void>;
  /**
   * When the last turn failed because the agent's plan ran out: hand the thread to another agent.
   * `label` names the quota-aware one-click target when one is available; `choose` opens the handover to pick another.
   */
  takeover?: { label?: string; go?: () => void; choose: () => void; busy?: boolean } | null;
  /**
   * When the last turn failed because the agent's plan ran out: wait for the quota to reset and
   * continue with the same agent. `armed` mirrors the daemon's watch; `onArm`/`onCancel` toggle it.
   */
  resume?: { armed: boolean; resetsAt?: string | null; onArm: () => void; onCancel: () => void; busy?: boolean; error?: string } | null;
  /**
   * When the last turn failed on a transient provider error: the daemon resends the ask by
   * itself, a few times with spacing. `attempts` counts the ones made, `nextAt` when the next
   * one is due; `onCancel` is the person's stop on the error card.
   */
  autoRetry?: { attempts: number; max: number; nextAt: string; onCancel: () => void; busy?: boolean } | null;
  /** The agent can end a copy at any finished turn, so every answer gets the button, not only the last. */
  forkAnyTurn?: boolean;
  /**
   * Edits one of the user's own earlier messages and sends it again from there. `revision` is the
   * history the page read; the daemon refuses when it has moved since. Missing where the agent
   * cannot copy a conversation up to just before a message.
   */
  onEdit?: (turnId: string, edit: { text: string; images: string[]; revision: number; requestId: string }) => Promise<void>;
  /**
   * A delivery names the member who sent it; this maps that name to the member's own thread, so
   * the body's footer can offer a way in. `null` when the name is not on the team any more, and
   * the button stays away.
   */
  memberThreadId?: (name: string) => string | null;
  /** Opens a member's thread, resolved above, as the person's own navigation would. */
  onOpenMemberThread?: (threadId: string) => void;
  /**
   * The threads a message may name in passing (a corner-bracketed title with a short id after
   * it, or a whole id): enough to turn such mentions into jump links. Absent where nothing can
   * be opened (a peek, a panel).
   */
  threads?: Array<{ id: string; title: string }>;
  /** Opens the thread such a mention names, as the person's own navigation would. */
  onOpenThread?: (threadId: string) => void;
  /** Active context entities (tasks, todos, goals, threads) eligible for unique-match auto-linking. */
  entities?: readonly EntityLinkItem[];
  /** Opens a task://, todo://, or goal:// entity in the in-place detail drawer/sheet. */
  onOpenEntity?: (target: EntityTarget) => void;
  /** Existing local task receipts interleaved chronologically into the conversation. */
  loopOverlays?: {
    parentThreadId?: string | null;
    goalTurns?: Pick<TurnActions, 'control' | 'onExpand'>;
    tasks: readonly ClassifiedLoopTask[];
    agents: readonly AgentInfo[];
    onOpenChildThread: (threadId: string) => void;
    onOpenApprovals?: () => void;
  } | null;
  /** The history this view was built from; an edit is sent against it. */
  revision?: number;
}

/** Lines of one diff shown before the rest is folded away. */
const MAX_DIFF_LINES = 400;

/** How many turns stay rendered before the rest folds into "N earlier messages". */
const RECENT_TURNS = 30;
/** Scrolling up to within this distance of the top unfolds or fetches the earlier turns. */
const NEAR_TOP_PX = 600;
/** Nearest scrollable container for a thread: panel scrollers first, falling back to the main page scroller. */
const THREAD_SCROLLER = '.chat-flow, .agent-panel-body, .thread-peek-body, .side-chat-body, .scroller';

export function ThreadView({ onOpenFinds, observeOlder = true, beforeItems, olderLabel, olderError, revealTurnId, historyApi, historyThreadId, historyTitle, items: originalItems, roots, loadImage, loadFile, onOpenFile, onPreview, hasOlder, loadingOlder, onLoadOlder, onFork, onHandoff, onQuote, onQuoteImage, quotedImageNumbers, onMessageContext, onHandToAssistant, onAskGoalSteward, forkAnyTurn, onEdit, revision = 0, takeover, resume, autoRetry, memberThreadId, onOpenMemberThread, threads, onOpenThread, entities, onOpenEntity, loopOverlays }: Props) {
  const machineId = useReferenceMachine(historyApi?.demo ? null : historyApi);
  const sourceTitle = historyTitle ?? threads?.find(thread => thread.id === historyThreadId)?.title ?? historyThreadId ?? '';
  const [selection, setSelection] = useState<{ text: string; turnId: string } | null>(null);
  const [contextMenu, setContextMenu] = useState<{ text: string; turnId: string; element: HTMLElement; x: number; y: number; nonce: number } | null>(null);
  useEffect(() => { setSelection(null); setContextMenu(null); }, [historyThreadId]);
  const actionsFor = (text: string, turnId: string, element?: HTMLElement): MessageAction[] => [
    { key: 'copy', label: t('view.copyAnswer'), icon: IconCopy, run: async () => { if (!await copyText(text)) throw new Error(t('view.copyFailed')); } },
    { key: 'copyQuote', label: t('view.copyQuote'), icon: IconClipboard, run: async () => {
      if (historyThreadId && !machineId) throw new Error(t('references.copyUnavailable'));
      const quote = { text, turnId, host: historyApi?.host ?? null, ...(historyThreadId ? { threadId: historyThreadId } : {}), ...(machineId ? { machineId } : {}) };
      const pointer = historyThreadId && machineId ? conversationPointer({ id: historyThreadId, title: sourceTitle }, turnId, machineId) : undefined;
      if (!await copyRich(copiedQuoteText(quote, sourceTitle), quoteHtml(text, pointer))) throw new Error(t('view.copyFailed'));
      rememberCopiedQuote(quote);
    } },
    ...(onQuote ? [{ key: 'quote', label: t('references.quote'), icon: IconQuote, run: () => onQuote(text, turnId, historyThreadId) }] : []),
    ...(onAskGoalSteward ? [{ key: 'goal-steward', label: t('loopx.goalSteward.withMessage'), icon: IconSparkle, run: () => onAskGoalSteward(text) }] : []),
    ...(onHandToAssistant ? [{ key: 'assistant', label: t('messageActions.assistant'), icon: IconSparkle, run: () => onHandToAssistant(text, turnId, historyThreadId) }] : []),
    ...(onMessageContext ? [{ key: 'context', label: t('messageActions.context'), icon: IconPaperclip, run: () => onMessageContext(text, turnId, historyThreadId) }] : []),
    ...(onHandoff ? [{ key: 'handoff', label: t('actions.handoffContinue'), icon: IconHandover, run: () => onHandoff() }] : []),
    { key: 'select', label: t('messageActions.select'), icon: IconRead, run: () => setSelection({ text, turnId }) },
    ...(element?.querySelector('.message-edit-btn') ? [{ key: 'edit', label: t('view.editMessage'), icon: IconEdit, run: () => element.querySelector<HTMLButtonElement>('.message-edit-btn')?.click() }] : []),
  ];
  const gestures = useMessageGestures((element, x, y) => {
    const item = originalItems.find(item => item.key === element.dataset.messageKey);
    if (!item || (item.kind !== 'user' && item.kind !== 'assistant') || (item.kind === 'assistant' && !item.done)) return;
    const parsed = splitReferences(item.text);
    const text = [...parsed.references.map(reference => reference.title), parsed.body].filter(Boolean).join('\n\n');
    setContextMenu({ text, turnId: item.turnId, element, x, y, nonce: Date.now() });
  });
  const [loadedFiles, setLoadedFiles] = useState<{ client?: HistoryClient; files: Map<string, WorkFiles> }>({ files: new Map() });
  // The thread list changes as threads come and go; the index built from it keeps a stable shape,
  // so parsed messages are not parsed again for every unrelated refresh.
  const threadLinks = useMemo(() => (threads?.length ? threadLinkIndex(threads) : null), [threads]);
  const entityIndex = useMemo(() => (entities?.length ? buildEntityLinkIndex(entities) : null), [entities]);
  // Where the paths a message names are asked about: this machine, this conversation. The demo has no files.
  const pathSource = useMemo(() => historyApi && historyThreadId && !historyApi.demo && !historyThreadId.startsWith(OPTIMISTIC_THREAD_PREFIX)
    ? { scope: `${historyApi.host ?? ''}\n${historyThreadId}`, ask: (paths: string[]) => historyApi.threadPaths(historyThreadId, paths) }
    : null, [historyApi, historyThreadId]);
  const jump = useMemo(() => (onOpenThread ? { open: onOpenThread } : null), [onOpenThread]);
  const entityJump = useMemo(() => (onOpenEntity ? { open: onOpenEntity } : null), [onOpenEntity]);
  const historyClient = useMemo(() => {
    if (!historyApi || !historyThreadId) return undefined;
    const client = new HistoryClient(historyApi, historyThreadId, (ref, work) => {
      if (work.files) setLoadedFiles(previous => ({ client, files: new Map(previous.client === client ? previous.files : []).set(`${ref.turnId}:e${ref.id}`, work.files!) }));
    });
    return client;
  }, [historyApi, historyThreadId]);
  const items = useMemo(() => loadedFiles.client === historyClient ? hydrateHistoryFiles(originalItems, loadedFiles.files) : originalItems, [originalItems, loadedFiles, historyClient]);
  // Seed the first render for SSR and before effects; each WorkGroup then owns its live/loaded state.
  const workActivity = useMemo(() => new TurnWorkActivity(items), [historyThreadId]);
  const [lightbox, setLightbox] = useState<{ url?: string; name?: string; quoteImage?: NoteImage; images?: LightboxImage[]; initialIndex?: number } | null>(null);
  const show = useCallback((url: string, name?: string, quoteImage?: NoteImage) => setLightbox({ url, name, quoteImage }), []);
  const openGallery = useCallback((images: LightboxImage[], initialIndex = 0) => setLightbox({ images, initialIndex }), []);
  // A picture opened from a link in an answer is fetched for the occasion, and let go of when it is closed.
  const fetched = useRef<string | null>(null);
  const release = () => {
    if (fetched.current) URL.revokeObjectURL(fetched.current);
    fetched.current = null;
  };
  const closeLightbox = useCallback(() => {
    setLightbox(null);
    release();
  }, []);
  const openPicture = useCallback(
    async (path: string) => {
      const url = await pictureUrl(await loadFile(path));
      release();
      fetched.current = url;
      setLightbox({ url, name: path, quoteImage: { kind: 'file', path } });
    },
    [loadFile],
  );
  useEffect(() => release, []);
  const pictures = useMemo(() => ({ openFile: openPicture, show, openText: onOpenFile, openPreview: onPreview }), [openPicture, show, onOpenFile, onPreview]);
  const pictureQuotes = useMemo(() => ({ quoteImage: onQuoteImage, quotedImageNumbers }), [onQuoteImage, quotedImageNumbers]);
  const isQuoted = useCallback((image: NoteImage) => Boolean(quotedImageNumbers?.has(noteImageKey(image))), [quotedImageNumbers]);
  const groups = useMemo(() => groupByTurn(items), [items]);
  // "Show everything" is remembered per thread; switching threads starts folded again. Not keyed
  // on the first item: an earlier page put in front would fold away what is being read.
  const threadKey = historyThreadId ?? items[0]?.key ?? '';
  const [expandedFor, setExpandedFor] = useState<{ key: string; value: boolean }>({ key: '', value: false });
  const expanded = expandedFor.key === threadKey && expandedFor.value;
  useLayoutEffect(() => {
    if (revealTurnId) setExpandedFor({ key: threadKey, value: true });
  }, [revealTurnId, threadKey]);
  const folded = !expanded && !revealTurnId && groups.length > RECENT_TURNS;
  const shown = folded ? groups.slice(groups.length - RECENT_TURNS) : groups;
  const hiddenCount = folded ? groups.length - shown.length : 0;
  const hiddenMessages = folded ? groups.slice(0, -RECENT_TURNS).reduce((n, g) => n + g.items.length, 0) : 0;
  const overlayPlan = useMemo(
    () => (loopOverlays ? interleaveTimelineOverlays(shown, loopOverlays.tasks, loopOverlays.goalTurns?.control.turns,
      loopOverlays.parentThreadId ?? historyThreadId) : null),
    [loopOverlays, shown, historyThreadId],
  );

  // Scrolling up near the top brings in what is above, like Codex: first the folded turns, then
  // the pages the daemon has not sent yet. Only upward movement counts, so opening a thread (which
  // starts at the top and is pinned down) and the scroll restore after a load trigger nothing.
  const threadRef = useRef<HTMLDivElement | null>(null);
  const restoreFromBottom = useRef<number | null>(null);
  const expandAnchor = useRef<ReadingAnchor | null>(null);
  const expand = () => {
    const scroller = threadRef.current?.closest<HTMLElement>(THREAD_SCROLLER);
    if (scroller) { expandAnchor.current = captureReadingAnchor(scroller); restoreFromBottom.current = scroller.scrollHeight - scroller.scrollTop; }
    setExpandedFor({ key: threadKey, value: true });
  };
  const reachTop = useRef(() => {});
  reachTop.current = () => {
    if (!observeOlder || olderError) return;
    if (folded) expand();
    else if (hasOlder && !loadingOlder) onLoadOlder?.();
  };
  // Unfolded turns land above the viewport; keep the same content in view.
  useLayoutEffect(() => {
    const scroller = threadRef.current?.closest<HTMLElement>(THREAD_SCROLLER);
    if (scroller && restoreFromBottom.current !== null && restoreReadingAnchor(scroller, expandAnchor.current) === null) scroller.scrollTop = scroller.scrollHeight - restoreFromBottom.current;
    expandAnchor.current = null;
    restoreFromBottom.current = null;
  }, [expanded]);
  useEffect(() => {
    const scroller = threadRef.current?.closest<HTMLElement>(THREAD_SCROLLER);
    if (!scroller) return;
    let lastTop = scroller.scrollTop;
    let touchY = 0;
    let upward = false;
    // A prepend or collapsing a long handover can move the scrollbar too. Only user navigation
    // may cross another segment; consume each gesture before inserting the next page.
    const reach = () => {
      upward = false;
      reachTop.current();
    };
    const onScroll = () => {
      const top = scroller.scrollTop;
      if (top < lastTop && top < NEAR_TOP_PX) reach();
      lastTop = top;
    };
    const onWheel = (e: WheelEvent) => {
      if (e.deltaY >= 0) return;
      upward = true;
      if (scroller.scrollTop < NEAR_TOP_PX) reach();
    };
    const onTouchStart = (e: TouchEvent) => void (touchY = e.touches[0]?.clientY ?? 0);
    const onTouchMove = (e: TouchEvent) => {
      const y = e.touches[0]?.clientY;
      if (y === undefined) return;
      if (y < touchY) { touchY = y; return; }
      if (y <= touchY + 10) return;
      upward = true;
      if (scroller.scrollTop < NEAR_TOP_PX) reach();
    };
    const onKeyDown = (e: globalThis.KeyboardEvent) => {
      if (['ArrowUp', 'PageUp', 'Home'].includes(e.key)) {
        upward = true;
        if (scroller.scrollTop < NEAR_TOP_PX) reach();
      }
    };
    const onPointerDown = (e: PointerEvent) => { if (e.target === scroller) upward = true; };
    scroller.addEventListener('scroll', onScroll, { passive: true });
    scroller.addEventListener('wheel', onWheel, { passive: true });
    scroller.addEventListener('touchstart', onTouchStart, { passive: true });
    scroller.addEventListener('touchmove', onTouchMove, { passive: true });
    scroller.addEventListener('keydown', onKeyDown);
    scroller.addEventListener('pointerdown', onPointerDown);
    return () => {
      scroller.removeEventListener('scroll', onScroll);
      scroller.removeEventListener('wheel', onWheel);
      scroller.removeEventListener('touchstart', onTouchStart);
      scroller.removeEventListener('touchmove', onTouchMove);
      scroller.removeEventListener('keydown', onKeyDown);
      scroller.removeEventListener('pointerdown', onPointerDown);
    };
  }, []);
  // A fork from the last answer copies the whole thread (or opens handoff while a newer turn is
  // running). Where the agent can end a copy at an earlier turn, every answer offers one.
  const lastActionsKey = [...items].reverse().find((it) => it.kind === 'actions')?.key ?? null;

  const renderItems = (list: Item[]) =>
    list.map((item, idx) => {
      switch (item.kind) {
        case 'voice-recap': return <VoiceRecap key={item.key} item={item} render={renderItems} />;
        case 'handover-summary': return <HandoverSummary key={item.key} item={item} />;
        case 'notice': {
          const title = item.confirmation ? item.text.replace(new RegExp(`^${PERSONAL_CONFIRMATION_TEXT}[：:]?`), '') : item.text;
          // In her own conversation a matter to confirm is looked at on the desk, among the new finds.
          const go = onOpenFinds ? <button type="button" className="agent-notice-link" onClick={onOpenFinds}>{t('personal.openFinds')}</button> : <a href="#/todos">{t('personal.openPlans')}</a>;
          return <div key={item.key} className="agent-notice"><IconBell size={14} /><span>{item.confirmation ? (title ? t('personal.confirmTitle', title) : t('personal.confirm')) : <>{t('personal.notice')} {title}</>}{item.confirmation && <> · {go}</>}</span></div>;
        }
        case 'model-switch': return <div key={item.key} className="context-compaction handover-divider">{t('auto.switched', item.model, item.previous, t(item.reason === 'exhausted' ? 'auto.exhausted' : 'auto.near'))}</div>;
        case 'quota-resume': return <div key={item.key} className="context-compaction handover-divider">{t('auto.resumed')}</div>;
        case 'turn-retry': return <div key={item.key} className="context-compaction handover-divider">{t('auto.retried', item.attempt, item.max)}</div>;
        case 'user': {
          if (item.handoverCollapsed) return null;
          // Nobody wrote this turn: the agent picked up work on its own, e.g. a finished background task.
          // A hairline across the thread with the word in the middle, like the fork mark but quiet.
          if (item.background) return (
            <div key={item.key} className="row turn-note" data-turn={item.turnId} role="separator" aria-label={t('view.backgroundTurn')}>
              <span className="turn-note-label">{t('view.backgroundTurn')}</span>
            </div>
          );
          // Nobody said this either: a channel handed over what it read. A quiet line, not a bubble.
          if (item.channel) return channelRows(item.channel, item.text).map((row, index) => row.kind === 'person'
            ? <div key={`${item.key}:${index}`} className="row user" data-turn={item.turnId}><div className="bubble">{row.text}</div></div>
            : <div key={`${item.key}:${index}`} className="row channel-note" data-turn={item.turnId}><IconTray size={13} /><span>{row.text}</span></div>);
          if (item.childTaskReport) {
            return (
              <ChildTaskReportNote
                key={item.key}
                turnId={item.turnId}
                report={item.childTaskReport}
                onOpenChildThread={loopOverlays?.onOpenChildThread ?? onOpenThread}
              />
            );
          }
          if (item.coordination) return <DeliveredNote key={item.key} turnId={item.turnId} note={item.coordination} text={item.text} memberThreadId={memberThreadId} onOpenMemberThread={onOpenMemberThread} />;
          // Notes (and the older single quote) ride in the message text; drawn apart here.
          const draft = parseReferenceDraft(item.text);
          const { quote, body } = draft.notes.length ? { quote: null, body: draft.text } : splitUserQuote(draft.text);
          return (
            <div key={item.key} className={`row user${item.voice ? ' voice' : ''}${item.streaming ? ' draft' : ''}`} data-turn={item.turnId} data-message-key={item.key} {...(item.optimistic ? { 'data-optimistic': 'true' } : {})}>
              {item.images.length > 0 && (
                <div className="sent-images">
                  {item.images.map((img) => {
                    const quoted: NoteImage = { kind: 'attachment', id: img.id };
                    return <SentImage key={img.id} image={img} load={loadImage} onOpen={url => show(url, undefined, quoted)} onQuoteImage={onQuoteImage} quotedNumber={quotedImageNumbers?.get(noteImageKey(quoted))} />;
                  })}
                </div>
              )}
              <ReferenceChips references={draft.references} />
              {draft.notes.length > 0 && <SentNotes notes={draft.notes} loadFile={loadFile} loadImage={loadImage} onOpen={show} />}
              {item.videos?.map(video => <SentVideo key={video.id} video={video} load={loadImage} />)}
              {quote !== null && (
                <div className="bubble-quote" title={quote}>
                  {quote}
                </div>
              )}
              {body && (
                <div className="bubble">
                  {item.fromTerminal && <span className="term-chip" title={t('view.fromTerminal')}>{t('term.title')}</span>}
                  {item.scheduled && <span className="term-chip" title={t('view.fromSchedule')}>{t('view.scheduled')}</span>}
                  {item.workMode === 'plan' && <span className="term-chip">{t('view.plan')}</span>}
                  <UserMessageText text={body} paths={pathSource} />
                </div>
              )}
              {!body && (item.fromTerminal || item.scheduled) && (
                <div className="bubble">
                  {item.fromTerminal && <span className="term-chip" title={t('view.fromTerminal')}>{t('term.title')}</span>}
                  {item.scheduled && <span className="term-chip" title={t('view.fromSchedule')}>{t('view.scheduled')}</span>}
                </div>
              )}
              <div className="user-message-actions">
              {item.at && Number.isFinite(Date.parse(item.at)) && (
                <time className="message-time" dateTime={item.at} title={new Date(item.at).toLocaleString()}>{clockLabel(item.at)}</time>
              )}
              {onEdit && (body || item.images.length > 0 || draft.references.length > 0 || draft.notes.length > 0) && !item.optimistic && !item.steered && !item.voice && !item.fromTerminal && !item.scheduled && !item.coordination && (
                <EditMessage
                  text={item.text}
                  imageIds={item.images.map((img) => img.id)}
                  revision={revision}
                  onSend={(edit) => onEdit(item.turnId, edit)}
                />
              )}
              {!item.streaming && item.text.trim() && <MessageMore actions={actionsFor(referencePreview(item.text), item.turnId)} />}
              </div>
            </div>
          );
        }
        case 'input':
          // A native plan approval shows its plan as the card; the decision itself is asked in the
          // sheet, and answered or not, the card stays where it stood.
          if (item.inputKind === 'plan' && item.plan) {
            return (
              <Fragment key={item.key}>
                <ProposalCard text={item.plan} />
                <TraceLine mark={planTrace(item)} />
              </Fragment>
            );
          }
          // An ordinary question leaves just a trace once it has been answered; while it waits,
          // the sheet at the bottom is where it is asked.
          return <TraceLine key={item.key} mark={questionTrace(item)} />;
        case 'proposal':
          return <ProposalCard key={item.key} text={item.text} streaming={!item.done} />;
        case 'assistant':
          if (!item.text) return null;
          return <AssistantMessage key={item.key} messageKey={item.key} text={item.text} done={item.done} roots={roots} loadFile={loadFile} onOpenGallery={openGallery} threadLinks={threadLinks} entityIndex={entityIndex} paths={pathSource} />;
        case 'plan':
          return <PlanCard key={item.key} item={item} />;
        case 'work':
          return <WorkGroup key={item.key} item={item} activity={workActivity} roots={roots} loadFile={loadFile} onOpenGallery={openGallery} thoughtLive={!item.done && !workHasFollowingOutput(list, idx, item.turnId)} />;
        case 'waiting':
          return <TurnWaiting key={item.key} item={item} />;
        case 'approval':
          return <TraceLine key={item.key} mark={approvalTrace(item, roots)} />;
        case 'changes':
          return <ChangesCard key={item.key} item={item} roots={roots} onPreview={onPreview} />;
        case 'stopped': {
          const time = item.timed ? durationLabel(item.startedAt, item.endedAt) : '';
          return (
            <div key={item.key} className="row work">
              <div className="work-toggle stopped">{stoppedLabel(time)}</div>
            </div>
          );
        }
        case 'actions':
          return (
            <div key={item.key} className="row message-actions">
              <CopyButton text={item.text} label={t('view.copyAnswer')} />
              {onQuote && <button type="button" className="quiet-btn" aria-label={t('references.quote')} title={t('references.quote')} onClick={() => onQuote(item.text, item.turnId, historyThreadId)}><IconQuote size={15} /></button>}
              {actionsFor(item.text, item.turnId).filter(action => action.key === 'assistant' || action.key === 'context').map(action => <MessageActionButton key={action.key} action={action} />)}
              {onFork && (forkAnyTurn || item.key === lastActionsKey) && (
                <button
                  type="button"
                  className="quiet-btn"
                  aria-label={t('sidebar.fork')}
                  title={item.key === lastActionsKey ? t('view.forkLast') : t('view.forkHere')}
                  onClick={() => onFork(item.key === lastActionsKey ? undefined : item.turnId)}
                >
                  <IconFork size={15} />
                </button>
              )}
              <MessageMore actions={actionsFor(item.text, item.turnId)} />
              {item.at && (
                <time className="message-time" dateTime={item.at} title={new Date(item.at).toLocaleString('zh-CN')}>
                  {clockLabel(item.at)}
                </time>
              )}
            </div>
          );
        case 'error': return (
          <ErrorNotice key={item.key} item={item}>
            {item.planExhausted && item === items[items.length - 1] && (takeover || resume) && <div className="exhausted-actions">
              {takeover?.go && takeover.label && <button className="exhausted-hand" onClick={takeover.go} disabled={takeover.busy}>
                {takeover.busy ? t('actions.forking') : t('view.forkContinueWith', takeover.label)}
                <IconArrowRight size={14} />
              </button>}
              {takeover && <button className="exhausted-quiet" onClick={takeover.choose} disabled={takeover.busy}>{t('view.chooseOtherShort')}</button>}
              {resume && !resume.armed && <button className="exhausted-quiet" onClick={resume.onArm} disabled={resume.busy}>{t('view.resumeArm')}</button>}
              {resume?.armed && <>
                <span role="status">{resume.resetsAt ? t('view.resumeArmedAt', resetClock(resume.resetsAt)) : t('view.resumeArmedAny')}</span>
                <button className="exhausted-quiet" onClick={resume.onCancel} disabled={resume.busy}>{t('view.resumeCancel')}</button>
              </>}
              {resume?.error && <small className="exhausted-error">{resume.error}</small>}
            </div>}
            {autoRetry && item === items[items.length - 1] && <div className="error-retry">
              <span role="status">{t('view.autoRetryStatus', autoRetry.attempts + 1, autoRetry.max, resetClock(autoRetry.nextAt))}</span>
              <button onClick={autoRetry.onCancel} disabled={autoRetry.busy}>{t('view.autoRetryCancel')}</button>
            </div>}
          </ErrorNotice>
        );
        case 'fork':
          return (
            <div key={item.key} className="row fork-mark" role="separator" aria-label={item.branch ? t('view.forkedInWorktree', item.branch) : t('view.forkedHere')}>
              <span className="fork-mark-label">
                {item.branch ? <IconWorktree size={15} /> : <IconFork size={15} />}
                {t('view.forkedHere')}
                {item.branch && <span className="fork-mark-branch">{item.branch}</span>}
              </span>
            </div>
          );
      }
    });

  const overlayRenderOpts = loopOverlays
    ? {
        goalTurns: loopOverlays.goalTurns && {
          ...loopOverlays.goalTurns, onOpenFile, onOpenChildThread: loopOverlays.onOpenChildThread,
          onOpenTask: onOpenEntity ? (id: string) => onOpenEntity({ kind: 'task', id }) : undefined,
        },
        agents: loopOverlays.agents,
        onOpenChildThread: loopOverlays.onOpenChildThread,
        onOpenEntity,
        onOpenApprovals: loopOverlays.onOpenApprovals,
      }
    : null;

  return (
    <div className="thread" ref={threadRef} {...gestures}>
      <HistoryContext.Provider key={historyClient?.identity ?? historyThreadId} value={historyClient}>
      <ThreadJump.Provider value={jump}>
      <EntityJump.Provider value={entityJump}>
      <PictureQuotes.Provider value={pictureQuotes}>
      <Pictures.Provider value={pictures}>
        {/* Scrolling up loads these on its own; the buttons stay for keyboards and screen readers. */}
        {folded && (
          <div className="row">
            <button className="older-messages" onClick={expand}>
              {t('view.older', hiddenMessages)}
            </button>
          </div>
        )}
        {!folded && hasOlder && (
          <div className="row older-row">
            {olderError && <span className="history-status" role="alert">{olderError}</span>}
            {loadingOlder ? (
              <span className="spinner" role="status" aria-label={t('view.loadingOlder')} />
            ) : (
              <button className="older-messages" onClick={onLoadOlder}>
                {olderError ? t('common.retry') : olderLabel ?? t('view.loadOlder')}
              </button>
            )}
          </div>
        )}
        {beforeItems}
        {overlayRenderOpts && overlayPlan && renderTimelineOverlayEntries(overlayPlan.beforeFirst, overlayRenderOpts)}
        {shown.map((g, gIdx) => (
          <Fragment key={g.items[0]?.key ?? `turn:${g.turnId}:${gIdx}`}>
            {renderItems(g.items)}
            {overlayRenderOpts && overlayPlan && renderTimelineOverlayEntries(overlayPlan.afterGroup.get(gIdx), overlayRenderOpts)}
          </Fragment>
        ))}
      </Pictures.Provider>
      </PictureQuotes.Provider>
      </EntityJump.Provider>
      </ThreadJump.Provider>
      </HistoryContext.Provider>
      {lightbox && (
        <Lightbox
          url={lightbox.url}
          name={lightbox.name}
          images={lightbox.images}
          initialIndex={lightbox.initialIndex}
          quoteImage={lightbox.quoteImage}
          onQuote={onQuoteImage}
          isQuoted={quotedImageNumbers ? isQuoted : undefined}
          onClose={closeLightbox}
        />
      )}
      {contextMenu && <PointMessageMenu key={contextMenu.nonce} point={contextMenu} actions={actionsFor(contextMenu.text, contextMenu.turnId, contextMenu.element)} />}
      {selection && <SelectMessage text={selection.text} onClose={() => setSelection(null)} onQuote={onQuote ? text => onQuote(text, selection.turnId, historyThreadId) : undefined} />}
    </div>
  );
}

const HistoryContext = createContext<HistoryClient | undefined>(undefined);

/** The same quiet failure notice in threads, assistant chats and collaboration history. */
function ErrorNotice({ item, children }: { item: Extract<Item, { kind: 'error' }>; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return <div className={`row${item.planExhausted ? ' exhausted-note' : ''}`}>
    <div className="error-box">
      <div className="error-heading">
        <span role="alert">{item.summary ?? t(item.planExhausted ? 'timeline.error.planExhaustedTitle' : 'timeline.error.failedTitle')}</span>
        <button className="error-toggle" aria-expanded={open} aria-controls={id} onClick={() => setOpen(value => !value)}>
          {t(open ? 'timeline.error.hideDetails' : 'timeline.error.showDetails')}
        </button>
      </div>
      <div id={id} hidden={!open} className="error-detail">{open && <>
        <div>{item.message}</div>
        {item.detail && !item.message.includes(item.detail) && <div>{item.detail}</div>}
      </>}</div>
      {children}
    </div>
  </div>;
}

/** A quota reset time as a short local note: "17:00" today, "10/12 17:00" later. Empty when unknown. */
function resetClock(iso: string | null | undefined, now = new Date()): string {
  if (!iso) return '';
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return '';
  const hm = `${String(at.getHours()).padStart(2, '0')}:${String(at.getMinutes()).padStart(2, '0')}`;
  return at.toDateString() === now.toDateString() ? hm : `${at.getMonth() + 1}/${at.getDate()} ${hm}`;
}

function VoiceRecap({ item, render }: { item: Extract<Item, { kind: 'voice-recap' }>; render: (items: Item[]) => ReactNode }) {
  const client = useContext(HistoryContext);
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState<Awaited<ReturnType<Api['voiceHistory']>> | null>(null);
  const [error, setError] = useState(false);
  const [loading, setLoading] = useState(false);
  const load = async (cursor?: number) => {
    if (!client) { setError(true); return; }
    setLoading(true); setError(false);
    try {
      const next = await client.api.voiceHistory(client.threadId, item.sessionId, cursor);
      setValue(previous => ({ ...next, events: cursor ? [...(previous?.events ?? []), ...next.events] : next.events }));
    } catch { setError(true); }
    finally { setLoading(false); }
  };
  return <div className="voice-recap">
    <button className="voice-recap-toggle" aria-expanded={open} onClick={() => { setOpen(!open); if (!open && !value && !loading) void load(); }}>
      <VoiceCloud /><span>{t('voice.recap', Math.floor(item.seconds / 60), item.seconds % 60, item.count)}</span><IconChevron size={14} />
    </button>
    {open && <div className="voice-recap-body">
      {value && (value.events.length ? render(buildTimeline(value.events).items) : <p>{t('voice.empty')}</p>)}
      {loading && <p role="status">{t('common.loading')}</p>}
      {error && <p role="alert">{t('voice.loadFailed')} <button className="text-btn" onClick={() => void load(value?.nextCursor ?? undefined)}>{t('common.retry')}</button></p>}
      {!loading && !error && value?.nextCursor && <button className="text-btn" onClick={() => void load(value.nextCursor!)}>{t('view.loadOlder')}</button>}
    </div>}
  </div>;
}

function HandoverSummary({ item }: { item: Extract<Item, { kind: 'handover-summary' }> }) {
  const client = useContext(HistoryContext);
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState<Awaited<ReturnType<Api['historySummary']>> | null>(null);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    if (!open || !client) return;
    let alive = true;
    setError('');
    const timer = setTimeout(() => {
      void client.api.historySummary(client.threadId, item.turnId).then(v => { if (alive) setValue(v); }).catch(e => { if (alive) setError(String(e)); });
    }, 100);
    return () => { alive = false; clearTimeout(timer); };
  }, [open, client, item.turnId, item.version, retry]);
  return <div className="handover-summary-turn" data-turn={item.turnId}>
    <button className="context-compaction handover-divider" aria-expanded={open} onClick={() => setOpen(!open)}>
      <IconHandover size={16} /><span>{t(item.done ? 'auto.summaryDone' : 'auto.summaryRunning', item.target)}</span><IconChevron size={14} />
    </button>
    {open && <div className="handover-summary-details">
      {error ? <p role="alert">{error} <button className="text-btn" onClick={() => setRetry(v => v + 1)}>{t('common.retry')}</button></p> : !value ? <p role="status">{t('common.loading')}</p> : <>
        <small>{t('auto.summaryPrompt')}</small><pre>{value.prompt}</pre>
        <small>{t('auto.summaryAnswer')}</small><pre>{value.text || t('auto.summaryEmpty')}</pre>
        {value.nextOffset !== null && <button className="text-btn" onClick={() => {
          void client?.api.historySummary(client.threadId, item.turnId, value.nextOffset!, value.snapshotSeq).then(v => setValue({ ...v, text: value.text + v.text })).catch(e => setError(String(e)));
        }}>{t('view.loadOlder')}</button>}
      </>}
    </div>}
  </div>;
}

/** Refresh open live details at most four times a second; closed details perform no I/O. */
function useHistoryResource<T extends HistoryDetail | HistoryWork>(kind: ResourceKind, ref: DetailRef | undefined, enabled: boolean, path?: string) {
  const client = useContext(HistoryContext);
  const latest = useRef(ref); latest.current = ref;
  const [state, setState] = useState<{ value?: T; loading: boolean; error: boolean }>({ loading: false, error: false });
  const [attempt, setAttempt] = useState(0);
  const continuation = useRef(false);
  const mounted = useRef(false);
  const generation = useRef(0);
  useEffect(() => {
    if (!enabled || !ref || !client) return;
    let alive = true; mounted.current = true; generation.current++; continuation.current = false;
    let busy = false;
    let version = -1;
    setState({ loading: true, error: false });
    const update = () => {
      const target = latest.current;
      if (!alive || busy || continuation.current || !target || target.version === version) return;
      busy = true; version = target.version;
      setState(old => ({ ...old, loading: true, error: false }));
      client.load<T>(kind, target, path).then(value => {
        if (alive) setState({ value, loading: false, error: false });
      }).catch(() => {
        if (alive) setState(old => ({ ...old, loading: false, error: true }));
      }).finally(() => { busy = false; });
    };
    update();
    const timer = setInterval(update, 250);
    return () => { alive = false; mounted.current = false; generation.current++; continuation.current = false; clearInterval(timer); };
  }, [client, kind, ref?.turnId, ref?.id, enabled, attempt, path]);
  const more = async () => {
    if (!ref || !client || !state.value || state.value.nextCursor === null || state.loading || continuation.current) return;
    const previous = state.value;
    const target = ref;
    const epoch = generation.current;
    continuation.current = true;
    setState(old => ({ ...old, loading: true, error: false }));
    try {
      const next = await client.load<T>(kind, { ...target, version: previous.version }, path, previous.nextCursor!);
      // A work page the server answered after the turn advanced still merges: the entry list only
      // grows, so the window is unchanged, and `next` carries the server's current version. Only a
      // different block or an unmounted resource discards the fetch.
      if (epoch !== generation.current || !mounted.current || latest.current?.id !== target.id || latest.current?.turnId !== target.turnId) return;
      const value = ('events' in previous && 'events' in next
        ? { ...next, events: [...previous.events, ...next.events.filter(e => e.type !== 'turn.started')] }
        : { ...previous, ...next, input: (previous as HistoryDetail).input, content: (previous as HistoryDetail).content,
          text: ((previous as HistoryDetail).text ?? '') + ((next as HistoryDetail).text ?? ''),
          output: ((previous as HistoryDetail).output ?? '') + ((next as HistoryDetail).output ?? '') }) as T;
      client.remember(kind, target, value, path);
      setState({ value, loading: false, error: false });
    } catch { if (mounted.current && epoch === generation.current) setState(old => ({ ...old, loading: false, error: true })); }
    finally { if (epoch === generation.current) continuation.current = false; }
  };
  return { ...state, more, retry: () => { if (ref) client?.invalidate(kind, ref, path); setAttempt(n => n + 1); } };
}

function ResourceMore({ resource }: { resource: { value?: { nextCursor: number | null }; loading: boolean; more: () => void } }) {
  if (resource.value?.nextCursor == null) return null;
  return <HistoryMore disabled={resource.loading} onClick={resource.more} />;
}

function DeferredFileDiff({ detail, path }: { detail: DetailRef; path: string }) {
  const resource = useHistoryResource<HistoryDetail>('file', detail, true, path);
  const diffs = useMemo(() => diffsOf(resource.value?.content).filter(d => d.path === path), [resource.value, path]);
  return <><ResourceStatus resource={resource} />{resource.value && <DiffView diffs={diffs} />}</>;
}

/** Copies on click and shows a tick for a moment, or says so when the browser refuses. */
/**
 * The pencil by a user message, and the box it opens in place of the bubble. Sending copies the
 * conversation up to just before this message and asks again from there; the page then reloads
 * the current conversation. Nothing changes until the user sends.
 */
function EditMessage({ text, imageIds, revision, onSend }: { text: string; imageIds: string[]; revision: number; onSend: (edit: { text: string; images: string[]; revision: number; requestId: string }) => Promise<void> }) {
  const [open, setOpen] = useState(false);
  const parsed = splitReferences(text);
  const [references, setReferences] = useState(parsed.references);
  const [draft, setDraft] = useState(parsed.body);
  const [kept, setKept] = useState(imageIds);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const area = useRef<HTMLTextAreaElement | null>(null);
  const start = () => {
    setDraft(parsed.body);
    setReferences(parsed.references);
    setKept(imageIds);
    setError('');
    setOpen(true);
  };
  // Finish initial selection before the editor can accept typing or a replacement paste.
  useLayoutEffect(() => {
    const el = area.current;
    if (!open || !el) return;
    el.focus();
    el.setSelectionRange(el.value.length, el.value.length);
    el.style.height = `${el.scrollHeight}px`;
  }, [open]);
  const send = async () => {
    if (busy || (!draft.trim() && !references.length)) return;
    setBusy(true);
    setError('');
    try {
      const noted = splitNotes(draft);
      await onSend({ text: withNotes(noted.notes, withReferences(references, noted.body)), images: kept, revision, requestId: editRequestId() });
      setOpen(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  if (!open) return (
    <button type="button" className="quiet-btn message-edit-btn" aria-label={t('view.editMessage')} title={t('view.editMessage')} onClick={start}>
      <IconEdit size={14} />
    </button>
  );
  return (
    <div className="message-edit">
      <ReferenceChips references={references} onRemove={id => setReferences(current => current.filter(r => r.id !== id))} />
      <textarea
        ref={area}
        value={draft}
        aria-label={t('view.editMessage')}
        onChange={(e) => {
          setDraft(e.target.value);
          e.target.style.height = 'auto';
          e.target.style.height = `${e.target.scrollHeight}px`;
        }}
        onKeyDown={(e) => {
          if (e.key === 'Escape') { e.preventDefault(); setOpen(false); }
          if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && !e.nativeEvent.isComposing) { e.preventDefault(); void send(); }
        }}
      />
      {kept.length > 0 && (
        <div className="message-edit-images">
          {kept.map((id) => (
            <button key={id} type="button" className="message-edit-image" title={t('view.removeImage')} aria-label={t('view.removeImage')} onClick={() => setKept((list) => list.filter((it) => it !== id))}>
              <IconClose size={12} />
            </button>
          ))}
        </div>
      )}
      <div className="message-edit-hint">{t('view.editHint')}</div>
      {error && <div className="message-edit-error" role="alert">{error}</div>}
      <div className="message-edit-actions">
        <button type="button" className="ghost" onClick={() => setOpen(false)} disabled={busy}>{t('common.cancel')}</button>
        <button type="button" className="primary" onClick={() => void send()} disabled={busy || (!draft.trim() && !references.length)}>
          {busy ? t('view.editing') : t('view.editSend')}
        </button>
      </div>
    </div>
  );
}

let editRequestSeq = 0;
/** One id per send, so a retry of the same edit cannot create a second conversation. */
function editRequestId(): string {
  return `edit-${Date.now().toString(36)}-${(++editRequestSeq).toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
}

/** The history the page last read; an edit sent against a stale one is refused by the daemon. */
function CopyButton({ text, label, size = 15 }: { text: string; label: string; size?: number }) {  const [state, setState] = useState<'idle' | 'done' | 'failed'>('idle');
  useEffect(() => {
    if (state === 'idle') return;
    const timer = setTimeout(() => setState('idle'), 1600);
    return () => clearTimeout(timer);
  }, [state]);
  return (
    <button
      type="button"
      className="quiet-btn"
      aria-label={label}
      title={state === 'failed' ? t('view.copyFailed') : state === 'done' ? t('common.copied') : label}
      onClick={async () => setState((await copyText(text)) ? 'done' : 'failed')}
    >
      {state === 'done' ? <IconCheck size={size} /> : <IconCopy size={size} />}
    </button>
  );
}

function plainText(node: ReactNode): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(plainText).join('');
  if (isValidElement<{ children?: ReactNode }>(node)) return plainText(node.props.children);
  return '';
}

/**
 * A fenced code block: a small header with the language and a copy button, then the code.
 * When the code is a whole SVG document it is shown as the picture it draws, with the source one
 * click away, as Claude and Open WebUI do. In an <img>, so that nothing in it runs or is fetched.
 */
function CodeBlock({ children }: { children?: ReactNode }) {
  const code = Children.toArray(children).find((c) => isValidElement(c));
  const className = isValidElement<{ className?: string }>(code) ? (code.props.className ?? '') : '';
  const language = /language-([\w+#.-]+)/.exec(className)?.[1] ?? '';
  const text = plainText(children).replace(/\n$/, '');
  const label = languageName(language);
  // Colour comes in once the highlighter has loaded; until then, and for a language it does not
  // know or a block too long to colour quickly, the code stays plain.
  const [colored, setColored] = useState<string | null>(null);
  useEffect(() => {
    setColored(null);
    if (!label || text.length > MAX_HIGHLIGHTED_BLOCK) return;
    let alive = true;
    void loadHighlighter().then((m) => alive && setColored(m.highlight(text, highlightLanguage(language)))).catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [text, language, label]);
  const picture = useMemo(() => svgPicture(text), [text]);
  // A source the browser cannot draw (not well formed) stays code.
  const [failed, setFailed] = useState<string | null>(null);
  const [showCode, setShowCode] = useState(false);
  // A mermaid block draws itself, once the library is in; until then and forever if it cannot
  // parse, the code stands in.
  const [diagram, setDiagram] = useState<string | null>(null);
  const [enlarged, setEnlarged] = useState(false);
  // Clone only on opening. Keep the full-size drawing in sync with theme changes.
  const largeDiagram = useMemo(() => enlarged && diagram ? enlargeMermaidDiagram(diagram) : null, [enlarged, diagram]);
  const closeDiagram = useCallback(() => setEnlarged(false), []);
  useEffect(() => {
    if (language !== 'mermaid') return;
    let cancelled = false;
    void renderMermaidDiagram(text)
      .then((svg) => !cancelled && setDiagram(svg))
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [language, text]);
  // The look can flip while the answer stays on screen: redraw with it.
  useEffect(() => {
    if (language !== 'mermaid' || diagram === null) return;
    const root = document.documentElement;
    const observer = new MutationObserver(() => {
      void renderMermaidDiagram(text)
        .then((svg) => setDiagram(svg))
        .catch(() => undefined);
    });
    observer.observe(root, { attributes: true, attributeFilter: ['data-theme', 'data-palette'] });
    return () => observer.disconnect();
  }, [language, text, diagram]);
  const pictures = useContext(Pictures);
  const drawn = (picture !== null && picture !== failed) || diagram !== null;
  return (
    <div className={`code-block${label || drawn ? '' : ' bare'}`}>
      <div className="code-head">
        {label && <span className="code-lang">{label}</span>}
        <span className="code-actions">
          {drawn && (
            <span className="code-views" role="group" aria-label={t('view.display')}>
              <button type="button" aria-pressed={!showCode} onClick={() => setShowCode(false)}>
                {t('files.preview')}
              </button>
              <button type="button" aria-pressed={showCode} onClick={() => setShowCode(true)}>
                {t('view.code')}
              </button>
            </span>
          )}
          <CopyButton text={text} label={t('view.copyCode')} size={16} />
        </span>
      </div>
      {drawn && !showCode ? (
        diagram !== null ? (
          <>
            <div className="code-diagram" role="button" tabIndex={0} aria-label={t('view.enlarge')} title={t('view.enlarge')}
              onClick={(event) => {
                // Drag selection and links inside a diagram keep their original meaning.
                if (window.getSelection()?.isCollapsed === false || (event.target as Element).closest('a')) return;
                event.currentTarget.focus({ preventScroll: true });
                setEnlarged(true);
              }}
              onKeyDown={(event) => {
                if (event.target !== event.currentTarget || (event.key !== 'Enter' && event.key !== ' ')) return;
                event.preventDefault();
                setEnlarged(true);
              }}
              dangerouslySetInnerHTML={{ __html: diagram }} />
            {largeDiagram && <Lightbox svg={largeDiagram} onClose={closeDiagram} />}
          </>
        ) : (
          <button type="button" className="code-picture" aria-label={t('view.enlarge')} onClick={() => picture && pictures?.show(picture, 'drawing.svg')}>
            <img src={picture ?? undefined} alt={t('view.svg')} onError={() => picture && setFailed(picture)} />
          </button>
        )
      ) : colored !== null ? (
        <pre><code className={className} dangerouslySetInnerHTML={{ __html: colored }} /></pre>
      ) : (
        <pre>{children}</pre>
      )}
    </div>
  );
}

// The highlighter is shared with the file viewer, and fetched the first time either needs it.
let highlighter: Promise<typeof import('../highlight')> | null = null;
const loadHighlighter = () => (highlighter ??= import('../highlight'));
/** Past this, a block in an answer is left plain, so a long paste never holds the thread up. */
const MAX_HIGHLIGHTED_BLOCK = 20_000;

/**
 * An image in Markdown. One from the web is shown as it is. A local path cannot be loaded by the
 * browser (it is a file on the agent's host), so it is left out here and shown after its passage.
 */
function MarkdownImage({ src, alt }: { src?: string; alt?: string }) {
  const pictures = useContext(Pictures);
  const quotes = useContext(PictureQuotes);
  const [canOverlay, setCanOverlay] = useState(false);
  if (!src || !/^(https?:|data:image\/)/i.test(src)) return null;
  const quotable: NoteImage | undefined = /^https?:\/\//i.test(src) ? { kind: 'url', url: src } : undefined;
  const quotedNumber = quotable ? quotes?.quotedImageNumbers?.get(noteImageKey(quotable)) : undefined;
  // Where quoting is not wired, the picture stays exactly the plain inline image it was.
  if (!pictures || !quotable || !quotes?.quoteImage) return <img src={src} alt={alt ?? ''} loading="lazy" />;
  return (
    <span className={`img-frame${quotedNumber !== undefined ? ' is-quoted' : ''}`}>
      <button
        type="button"
        className="img-open md-image-open"
        aria-label={t('view.enlarge')}
        onClick={() => pictures.show(src, alt || undefined, quotable)}
      >
        <img
          src={src}
          alt={alt ?? ''}
          loading="lazy"
          onLoad={(e) => setCanOverlay(e.currentTarget.clientWidth >= 64 && e.currentTarget.clientHeight >= 56)}
        />
      </button>
      {quotable && quotes?.quoteImage && (canOverlay || quotedNumber !== undefined) && (
        <ImageQuoteOverlay
          quotedNumber={quotedNumber}
          downloadUrl={src}
          downloadName={alt || undefined}
          onQuote={() => quotes.quoteImage!(quotable)}
        />
      )}
    </span>
  );
}

/**
 * How something inside an answer puts a picture up at full size. `openFile` fetches one on the
 * agent's host, and rejects when the daemon has no such picture; `show` takes one already at hand.
 * Reaches the links and code blocks through context: the components Markdown is given stay the
 * same objects, so a message is not parsed again for it.
 */
const Pictures = createContext<{
  openFile: (path: string) => Promise<void>;
  show: (url: string, name?: string, quoteImage?: NoteImage) => void;
  /** Opens any other file in the file viewer; rejects when the thread cannot show it. */
  openText?: (path: string) => Promise<void>;
  /** Opens an HTML page directly in the isolated-origin sandbox preview panel. */
  openPreview?: (path: string) => void;
} | null>(null);

/**
 * How a link in an answer opens another thread: the person's own navigation, the same as picking
 * it in the list. Reaches `MarkdownLink` through context for the same reason `Pictures` does.
 * Where nothing was wired (a peek, a panel), a thread link shows as its plain text.
 */
const ThreadJump = createContext<{ open: (threadId: string) => void } | null>(null);

/**
 * A link in an answer. One to the web opens in a tab of its own, so the hub stays where it is.
 * One to a file is on the agent's host, where the browser cannot follow: a picture opens at full
 * size, anything else in the file viewer. A file the thread cannot show gives its path to the
 * clipboard instead, for a terminal or an editor.
 */
function MarkdownLink({ href, title, children }: { href?: string; title?: string; children?: ReactNode }) {
  const pictures = useContext(Pictures);
  const jump = useContext(ThreadJump);
  const entityJump = useContext(EntityJump);
  const [note, setNote] = useState<string | null>(null);
  useEffect(() => {
    if (!note) return;
    const timer = setTimeout(() => setNote(null), 3200);
    return () => clearTimeout(timer);
  }, [note]);

  const target = linkTarget(href ?? '');
  if (target.kind === 'web') {
    return (
      <a href={target.url} title={title} target="_blank" rel="noopener noreferrer">
        {children}
      </a>
    );
  }
  if (target.kind === 'anchor') return <a href={href}>{children}</a>;
  if (target.kind === 'thread') {
    if (!jump) return <>{children}</>;
    const open = () => jump.open(target.id);
    return (
      <a
        className="thread-link entity-link"
        data-entity-kind="thread"
        data-entity-id={target.id}
        role="button"
        tabIndex={0}
        title={title ?? t('view.openThread')}
        onClick={event => { event.preventDefault(); event.currentTarget.focus({ preventScroll: true }); open(); }}
        onKeyDown={(e: KeyboardEvent) => {
          if (e.key !== 'Enter' && e.key !== ' ') return;
          e.preventDefault();
          open();
        }}
      >
        {children}
      </a>
    );
  }
  if (target.kind === 'task' || target.kind === 'todo' || target.kind === 'goal') {
    if (!entityJump) return <>{children}</>;
    const open = () => entityJump.open(target);
    return (
      <a
        className="entity-link"
        data-entity-kind={target.kind}
        data-entity-id={target.id}
        role="button"
        tabIndex={0}
        title={title ?? entityLinkLabel(target.kind)}
        onClick={event => { event.preventDefault(); event.currentTarget.focus({ preventScroll: true }); open(); }}
        onKeyDown={(e: KeyboardEvent) => {
          if (e.key !== 'Enter' && e.key !== ' ') return;
          e.preventDefault();
          open();
        }}
      >
        {children}
      </a>
    );
  }
  if (target.kind === 'none') return <>{children}</>;

  const { path } = target;
  const ref = fileRef(path);
  const picture = pictures !== null && IMAGE_FILE.test(ref.path);
  const htmlPreview = pictures?.openPreview !== undefined && !ref.line && HTML_FILE.test(ref.path);
  const copy = async () => setNote((await copyText(path)) ? t('view.pathCopied') : t('view.copyFailedSelect'));
  const failed = async (error: unknown) => {
    const copied = await copyText(path);
    if (error instanceof ApiError && error.status === 404) setNote(copied ? t('view.missingCopied') : t('view.missing'));
    else setNote(copied ? t('view.noPreviewCopied') : t('view.noPreview'));
  };
  const act = () => {
    // The path is copied in the click itself where it can be: a browser may refuse once a fetch has come between.
    if (picture) pictures.openFile(ref.path).catch(failed);
    else if (htmlPreview) pictures.openPreview!(ref.path);
    else if (pictures?.openText) pictures.openText(path).catch(failed);
    else void copy();
  };
  return (
    <a
      className="file-link"
      role="button"
      tabIndex={0}
      title={title ?? (picture ? t('view.viewImage', path) : htmlPreview ? t('view.previewPage') : pictures?.openText ? t('view.openFile', path) : t('view.copyPath', path))}
      onClick={act}
      onKeyDown={(e: KeyboardEvent) => {
        if (e.key !== 'Enter' && e.key !== ' ') return;
        e.preventDefault();
        act();
      }}
    >
      {children}
      {note && (
        <span className="file-link-note" role="status">
          {note}
        </span>
      )}
    </a>
  );
}

/** How a finished answer's own pictures are fetched and opened, for the strips placed in its text. */
const FileImages = createContext<{ roots: string[]; load: (path: string) => Promise<Blob>; onOpenGallery: (images: LightboxImage[], index: number) => void } | null>(null);

/** A `div` in an answer is a strip of its pictures, put after the passage that names them. */
function MarkdownDiv({ node: _node, ...props }: ComponentProps<'div'> & { node?: unknown }) {
  const images = useContext(FileImages);
  const paths = stripPaths(props as { className?: string; 'data-paths'?: unknown });
  if (!paths) return <div {...props} />;
  if (!images) return null;
  return <ImageStrip paths={paths} roots={images.roots} load={images.load} onOpenGallery={images.onOpenGallery} variant="answer" />;
}

/**
 * Inline code that folds at its own separators: a long path in a plan's file table wraps after a
 * `/` or before its extension, instead of the token being snapped in half wherever the column
 * happens to run out. Wide columns never wrap, so nothing changes where it fits.
 */
function BreakableCode({ children, ...props }: ComponentProps<'code'>) {
  const text = typeof children === 'string' ? children : null;
  if (text === null || !/[/.]/.test(text)) return <code {...props}>{children}</code>;
  // 'src/pages/Products.tsx' → ['src/', 'pages/', 'Products', '.tsx'], joined with break chances.
  const parts = text.split(/(?<=\/)|(?=\.)/);
  return (
    <code {...props}>
      {parts.map((part, i) => <Fragment key={i}>{i > 0 && <wbr />}{part}</Fragment>)}
    </code>
  );
}

/** Wraps Markdown tables in a rounded hairline frame that scrolls cleanly on narrow screens. */
function MarkdownTable({ node: _node, ...props }: ComponentProps<'table'> & { node?: unknown }) {
  return (
    <div className="md-table-wrap">
      <table {...props} />
    </div>
  );
}

const MARKDOWN_COMPONENTS = { pre: CodeBlock, img: MarkdownImage, a: MarkdownLink, div: MarkdownDiv, code: BreakableCode, table: MarkdownTable };
const MARKDOWN_PLUGINS = [remarkGfm, remarkLatexMath, trimAutolinkJunk, preserveNonHtmlTags];
const QUOTE_REMARK_PLUGINS = [remarkGfm, preserveNonHtmlTags];

/**
 * A message as a block quote for another app's editor. Plain Markdown, none of this page's own
 * blocks (copy buttons, highlighting, previews), drawn synchronously so the copy keeps the click.
 */
function quoteHtml(text: string, pointer?: string): string {
  const box = document.createElement('div');
  const root = createRoot(box);
  flushSync(() => root.render(<Markdown remarkPlugins={QUOTE_REMARK_PLUGINS} rehypePlugins={MARKDOWN_SANITIZE_PLUGINS}>{text.trim()}</Markdown>));
  const html = box.innerHTML;
  root.unmount();
  const heading = document.createElement('p');
  pointer?.split('\n').forEach((line, index) => {
    if (index) heading.append(document.createElement('br'));
    heading.append(document.createTextNode(line));
  });
  return `${pointer ? heading.outerHTML : ''}<blockquote style="margin:0;padding-left:12px;border-left:3px solid #d0d7de">${html}</blockquote>`;
}
/**
 * Markdown drops addresses it does not know, `file://` among them, leaving a link that reloads
 * the page. Every address is kept instead: links and images are drawn by the components above,
 * which decide what each may do.
 */
const keepUrl = (url: string) => url;

interface AssistantProps {
  messageKey?: string;
  text: string;
  done: boolean;
  roots: string[];
  loadFile: (path: string) => Promise<Blob>;
  onOpenGallery: (images: LightboxImage[], index: number) => void;
  /** Names of the other threads this message may cite; `null` where none can be linked. */
  threadLinks?: ThreadLinkIndex | null;
  /** Active context entities eligible for unique-match auto-linking. */
  entityIndex?: EntityLinkIndex | null;
  /** Where the paths it names are asked about; `null` where none can be linked. */
  paths?: PathSource | null;
}

/** Where the paths a message names are asked about: a machine and a conversation, and the way to ask. */
interface PathSource { scope: string; ask: AskPaths }

/**
 * Parsing Markdown is the costly part of rendering a thread, and every streamed event re-renders
 * the list. Memoising on the props means only the message being written is parsed again.
 */
const AssistantMessage = memo(function AssistantMessage({ text, done, roots, loadFile, onOpenGallery, messageKey, threadLinks, entityIndex, paths }: AssistantProps) {
  // Looked for once the message is complete: a path that is still being typed would not be found, and it is
  // an answer's own completed words that let the daemon show the files it names beyond the thread's folders.
  const asked = useMemo(() => (done ? uniquePaths(findPathRefs(text)) : []), [done, text]);
  const { linkable, key } = usePathLinks(paths?.scope, asked, paths?.ask, done);
  const plugins = useMemo(() => {
    const mentions = threadLinks ? threadMentions(threadLinks) : null;
    const places = done ? imagePlaces(text, roots) : [];
    // A path that is a picture is shown, not linked. The paths left become links, each whole: a thread id
    // inside the path of a stored attachment names a folder there, not a conversation. Mentions of other
    // conversations come last, and leave a link's label alone.
    const list = places.length ? [...MARKDOWN_PLUGINS, placeImages(places)] : MARKDOWN_PLUGINS;
    const linked = key ? [...list, pathLinks(linkable)] : list;
    const withThreads = mentions ? [...linked, mentions] : linked;
    return [...withThreads, entityLinks(entityIndex ?? null)];
  }, [done, text, roots, threadLinks, entityIndex, linkable, key]);
  const images = useMemo(() => ({ roots, load: loadFile, onOpenGallery }), [roots, loadFile, onOpenGallery]);
  return (
    <div className="row assistant" data-message-key={messageKey}>
      <TurnResultMessage text={done ? text : ''}>
        <div className="markdown">
          <FileImages.Provider value={images}>
            <Markdown remarkPlugins={plugins} rehypePlugins={MARKDOWN_REHYPE_PLUGINS} components={MARKDOWN_COMPONENTS} urlTransform={keepUrl}>
              {text}
            </Markdown>
          </FileImages.Provider>
        </div>
      </TurnResultMessage>
    </div>
  );
});

/** A person's own words as typed, with the addresses in them, and the paths that are there, as links. */
function UserMessageText({ text, paths }: { text: string; paths: PathSource | null | undefined }) {
  return <ChatMessagePreview text={text}><MessageText text={text} paths={paths} /></ChatMessagePreview>;
}

const MessageText = memo(function MessageText({ text, paths }: { text: string; paths: PathSource | null | undefined }) {
  const refs = useMemo(() => findMessageRefs(text), [text]);
  const { linkable } = usePathLinks(paths?.scope, useMemo(() => uniquePaths(refs), [refs]), paths?.ask);
  const parts = useMemo(() => splitAtRefs(text, refs, ref => ref.url !== undefined || linkable(ref.path)), [text, refs, linkable]);
  return <>{parts.map((part, index) => typeof part === 'string' ? part : <MarkdownLink key={index} href={part.url ?? `file://${part.path}`}>{part.text}</MarkdownLink>)}</>;
});

/** Text an agent wrote, read as Markdown, for places outside a thread's own timeline. */
export function Prose({ text, className = '' }: { text: string; className?: string }) {
  return (
    <div className={`markdown ${className}`.trim()}>
      <Markdown remarkPlugins={MARKDOWN_PLUGINS} rehypePlugins={MARKDOWN_REHYPE_PLUGINS} components={MARKDOWN_COMPONENTS} urlTransform={keepUrl}>
        {text}
      </Markdown>
    </div>
  );
}

function childReportLeadStatus(items: readonly ChildTaskReportEntry[]): ChildTaskReportStatus {
  if (items.some((entry) => entry.status === 'failed')) return 'failed';
  if (items.some((entry) => entry.status === 'needs_user')) return 'needs_user';
  if (items.some((entry) => entry.status === 'completed')) return 'completed';
  return 'idle';
}

/**
 * A background child-task report in Main Conversation history: never styled as a right-aligned
 * user bubble. Uniformly renders a quiet, left-aligned single-line collapsible system event strip
 * (collapsed by default; expanding reveals full task titles, statuses, and child-thread links).
 */
const ChildTaskReportNote = memo(function ChildTaskReportNote({
  turnId,
  report,
  onOpenChildThread,
}: {
  turnId: string;
  report: ChildTaskReport;
  onOpenChildThread?: (threadId: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const { items, count } = report;
  const single = items.length === 1 ? items[0]! : null;
  const expandable = items.length > 0;
  const leadStatus = childReportLeadStatus(items);
  const tagText = items.length > 1 || count > 1
    ? t('view.childTaskReportMulti', Math.max(count, items.length))
    : t('view.childTaskReportTag');
  const titleSummary = single
    ? single.title
    : items.length > 0
      ? `${items.slice(0, 2).map((entry) => entry.title).join(t('view.childTaskReportSep'))}${items.length > 2 ? ` ${t('view.childTaskReportMore', items.length - 2)}` : ''}`
      : '';
  const singleStatusWord = single ? childTaskReportStatusLabel(single.status) : null;
  const ariaLabel = childTaskReportSummary(report);

  if (!expandable) {
    return (
      <div className="row child-report-note" data-turn={turnId} role="note" aria-label={ariaLabel}>
        <span className={`child-report-dot ${leadStatus}`} aria-hidden="true" />
        <span className="child-report-tag">{tagText}</span>
      </div>
    );
  }

  return (
    <div className={`row child-report-note expandable${open ? ' open' : ''}`} data-turn={turnId} role="note" aria-label={ariaLabel}>
      <button
        type="button"
        className="child-report-line"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <span className={`child-report-dot ${leadStatus}`} aria-hidden="true" />
        <span className="child-report-tag">{tagText}</span>
        {titleSummary && <span className="child-report-sep" aria-hidden="true">·</span>}
        {titleSummary && <span className="child-report-title" title={titleSummary}>{titleSummary}</span>}
        {singleStatusWord && <span className={`child-report-status ${leadStatus}`}>{singleStatusWord}</span>}
        <span className="child-report-toggle" aria-hidden="true">
          <IconChevron size={12} open={open} />
        </span>
      </button>
      {open && (
        <ul className="child-report-list">
          {items.map((entry) => (
            <li key={entry.taskId} className="child-report-item">
              <span className={`child-report-dot ${entry.status}`} aria-hidden="true" />
              <span className="child-report-item-title" title={entry.title}>{entry.title}</span>
              <span className={`child-report-status ${entry.status}`}>{childTaskReportStatusLabel(entry.status)}</span>
              {entry.threadId && onOpenChildThread && (
                <button
                  type="button"
                  className="child-report-open"
                  onClick={() => onOpenChildThread(entry.threadId!)}
                >
                  {t('view.childTaskReportOpen')}
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
});

/**
 * What another agent of the team sent into this thread. It is not the user's words, so it is not
 * a bubble: one quiet line — who, how it stands, the first of what they said — that folds out in
 * place to the message itself as Markdown, with a way into the member's own thread.
 */
const DeliveredNote = memo(function DeliveredNote({ turnId, note, text, memberThreadId, onOpenMemberThread }: {
  turnId: string; note: CoordinationNote; text: string;
  memberThreadId?: (name: string) => string | null; onOpenMemberThread?: (threadId: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const state: DeliveredState = note.failed ? 'failed' : progressState(text);
  // The protocol's closing line said what the dot and the word say; the message itself goes without.
  const body = useMemo(() => withoutProgress(text), [text]);
  const member = note.from && memberThreadId ? memberThreadId(note.from) : null;
  const word = state === 'failed' ? t('team.failed')
    : state === 'progress' ? t('view.deliveredProgress')
    : state === 'review' ? t('view.deliveredReview')
    : state === 'need' ? t('view.deliveredNeed')
    : note.kind === 'task' ? t('view.deliveredTask')
    : null;
  return (
    <div className={`row delivered${open ? ' open' : ''}`} data-turn={turnId}>
      <button type="button" className="delivered-line" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        <span className={`delivered-dot${state ? ` ${state}` : ''}`} />
        <span className="delivered-from">{note.from || t('team.member')}</span>
        {word && <span className={`delivered-status${state ? ` ${state}` : ''}`}>{word}</span>}
        <span className="delivered-sum">{firstSentence(body) || t('team.noText')}</span>
        <span className={`delivered-toggle${open ? ' open' : ''}`}><IconChevron size={13} open /></span>
      </button>
      {open && (
        <div className="delivered-body">
          <Prose text={body || t('team.noText')} />
          {member && onOpenMemberThread && (
            <div className="delivered-foot">
              <button type="button" className="text-btn" onClick={() => onOpenMemberThread(member)}>
                <IconExternal size={13} />{t('view.openMember')}
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
});

/**
 * A plan in the thread as a document, not a card: a quiet plan label, the plan's own text flowing
 * on the page beside a rule that dissolves with it, cut with a fade where it runs long and opened
 * to the whole of it in place. While it is still being written it follows along, pinned to the
 * newest lines with the top fading instead — the way Codex's Proposed Plan reads in the flow.
 */
function ProposalCard({ text, streaming = false }: { text: string; streaming?: boolean }) {
  const [open, setOpen] = useState(false);
  const [overflow, setOverflow] = useState(false);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    if (streaming) el.scrollTop = el.scrollHeight;
    setOverflow(el.scrollHeight - el.clientHeight > 8);
  }, [text, streaming]);
  return (
    <div className="row">
      <section className={`proposal${streaming ? ' streaming' : ''}${overflow ? ' overflow' : ''}${open ? ' full' : ''}`}>
        <div className="proposal-head">
          <span className="proposal-label">{streaming ? t('plan.cardStreaming') : t('plan.cardTitle')}</span>
          <span className="proposal-tools">
            <PlanDownloadButton text={text} />
            <PlanCopyButton text={text} />
          </span>
        </div>
        <div className="proposal-scroll" ref={scrollRef}>
          <Prose text={text || t('plan.empty')} />
        </div>
        {overflow && !streaming && (
          <button type="button" className="proposal-more" aria-expanded={open} onClick={() => setOpen(v => !v)}>
            <IconChevron size={13} open={open} />
            {open ? t('plan.collapse') : t('plan.showAll')}
          </button>
        )}
      </section>
    </div>
  );
}

/** What a resolved question, plan decision or approval says, and which mark leads it. */
type Trace = { icon: 'check' | 'hand'; text: string } | null;

/** An answered question: what was asked, in short, and what was picked. */
function questionTrace(item: Extract<Item, { kind: 'input' }>): Trace {
  const answer = item.answer;
  if (!answer) return null;
  if ('cancelled' in answer) {
    const asked = item.questions[0]?.question ?? item.title ?? '';
    return { icon: 'hand', text: 'ended' in answer ? t('trace.ended', asked) : t('trace.skipped', asked) };
  }
  const parts = normalizeUserQuestions(item.questions).map((q) => {
    const picks = (answer.answers[q.id] ?? []).map(value => q.options.find(o => o.value === value)?.label ?? value);
    const said = [...picks, ...(q.customFieldId ? answer.answers[q.customFieldId] ?? [] : [])].join(' · ');
    return `${q.header || q.question}：${said}`;
  });
  return { icon: 'check', text: t('trace.answered', parts) };
}

/** A plan approval the agent asked for: carried out, sent back with changes, or left behind. */
function planTrace(item: Extract<Item, { kind: 'input' }>): Trace {
  const answer = item.answer;
  if (!answer) return null;
  if ('cancelled' in answer) return { icon: 'hand', text: t('trace.planSkipped') };
  // Full access answered the gate itself; the trace says so rather than claiming the person did.
  if (item.auto) return { icon: 'check', text: t('trace.planAuto') };
  const q = item.questions[0];
  const said = q ? (answer.answers[q.id] ?? [])[0] ?? '' : '';
  if (q && said === q.options[0]?.value) return { icon: 'check', text: t('trace.planConfirmed') };
  return { icon: 'hand', text: t('trace.planReturned', said) };
}

/** Keep the history of an approval aligned with the recorded outcome. */
function approvalTrace(item: Extract<Item, { kind: 'approval' }>, roots: string[]): Trace {
  const decision = item.decision;
  if (!decision) return null;
  const title = shortenPaths(item.title, roots);
  if ('cancelled' in decision) return { icon: 'hand', text: t('trace.approvalCancelled', title) };
  const allowed = item.options.find((o) => o.optionId === decision.optionId)?.kind.startsWith('allow');
  return { icon: allowed ? 'check' : 'hand', text: allowed ? t('trace.allowed', title) : t('trace.rejected', title) };
}

/** What an answered question or approval leaves behind: one quiet line, there but not in the way. */
function TraceLine({ mark }: { mark: Trace }) {
  if (!mark) return null;
  return (
    <div className="trace-line">
      {mark.icon === 'check' ? <IconCheck size={13} /> : <IconHand size={13} />}
      <span className="trace-line-text">{mark.text}</span>
    </div>
  );
}

/**
 * The agent's own task list for an earlier turn, folded to one quiet line: how far along it got.
 * The whole list opens below it, in the same muted register as the work it steered. The newest
 * turn's plan is in the top bar instead (see `PlanButton`).
 */
function PlanCard({ item }: { item: Extract<Item, { kind: 'plan' }> }) {
  const [open, setOpen] = useState(false);
  const { total, completed, current } = planProgress(item);
  return (
    <div className="row plan">
      <button type="button" className="plan-toggle" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        <PlanRing done={total ? completed / total : 0} />
        <span className="plan-count">{t('view.planProgress', completed, total)}</span>
        {current && <span className="plan-current">· {current.content}</span>}
        <IconChevron size={14} open={open} />
      </button>
      {open && <PlanList item={item} />}
    </div>
  );
}

function SentImage({ image, load, onOpen, onQuoteImage, quotedNumber }: { image: ImageRef; load: (id: string) => Promise<Blob>; onOpen: (url: string) => void; onQuoteImage?: (image: NoteImage) => void; quotedNumber?: number }) {
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [canOverlay, setCanOverlay] = useState(false);

  useEffect(() => {
    let alive = true;
    let made: string | null = null;
    load(image.id)
      .then((blob) => {
        if (!alive) return;
        made = URL.createObjectURL(blob);
        setUrl(made);
      })
      .catch(() => alive && setFailed(true));
    return () => {
      alive = false;
      if (made) URL.revokeObjectURL(made);
    };
  }, [image.id, load]);

  if (failed) return <div className="sent-image missing">{t('view.imageFailed')}</div>;
  if (!url) return <div className="sent-image loading" aria-label={t('view.imageLoading')} />;
  const button = (
    <button type="button" className="sent-image img-open" onClick={() => onOpen(url)} aria-label={t('view.enlarge')}>
      <img src={url} alt={t('view.sentImage')} onLoad={(e) => setCanOverlay(e.currentTarget.clientWidth >= 64 && e.currentTarget.clientHeight >= 56)} />
    </button>
  );
  if (!onQuoteImage) return button;
  return (
    <span className={`img-frame${quotedNumber !== undefined ? ' is-quoted' : ''}`}>
      {button}
      {(canOverlay || quotedNumber !== undefined) && (
        <ImageQuoteOverlay quotedNumber={quotedNumber} downloadUrl={url} onQuote={() => onQuoteImage({ kind: 'attachment', id: image.id })} />
      )}
    </span>
  );
}

function TurnWaiting({ item }: { item: Extract<Item, { kind: 'waiting' }> }) {
  const [now, setNow] = useState(() => new Date().toISOString());
  useEffect(() => {
    const tick = () => setNow(new Date().toISOString());
    tick();
    const timer = window.setInterval(tick, 1000);
    document.addEventListener('visibilitychange', tick);
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', tick); };
  }, [item.startedAt]);
  return <div className="row turn-waiting" role="status">
    <span className="work-toggle"><span className="work-label">{t(item.phase === 'preparing' ? 'view.preparing' : 'view.waitingResponse')} · {durationLabel(item.startedAt, now)}</span></span>
  </div>;
}

/** Active tools and incomplete history are turn-wide: approval cards split one turn into several work blocks. */
class TurnWorkActivity {
  private readonly blocks = new Map<string, Set<string>>();
  private readonly listeners = new Set<() => void>();

  constructor(items: readonly Item[]) {
    for (const item of items) {
      if (item.kind !== 'work' || item.done) continue;
      const local = liveWorkFromEvents(item);
      const entries = local?.entries ?? item.entries;
      const active = entries.some(entry => entry.kind === 'step' && stepActive(entry.step));
      if (active || item.deferred) this.set(item.turnId, item.key, true);
    }
  }
  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };

  isBusy(turnId: string) {
    return (this.blocks.get(turnId)?.size ?? 0) > 0;
  }

  set(turnId: string, blockKey: string, busy: boolean) {
    const before = this.isBusy(turnId);
    let ids = this.blocks.get(turnId);
    if (busy) {
      ids ??= new Set<string>();
      ids.add(blockKey);
      this.blocks.set(turnId, ids);
    } else if (ids) {
      ids.delete(blockKey);
      if (!ids.size) this.blocks.delete(turnId);
    }
    if (before !== this.isBusy(turnId)) for (const listener of this.listeners) listener();
  }
}

/** Only this small label ticks; the Markdown and tool output do not rerender every second. */
function WorkLabel({ item, busy, activity }: { item: Extract<Item, { kind: 'work' }>; busy: boolean; activity: TurnWorkActivity }) {
  const turnBusy = useSyncExternalStore(activity.subscribe, () => activity.isBusy(item.turnId), () => activity.isBusy(item.turnId));
  const [now, setNow] = useState(() => new Date(Date.now()).toISOString());
  useEffect(() => {
    if (item.done || !item.timed) return;
    const tick = () => setNow(new Date(Date.now()).toISOString());
    tick();
    const timer = setInterval(tick, 1000);
    const hasDoc = typeof document !== 'undefined' && typeof document.addEventListener === 'function';
    if (hasDoc) document.addEventListener('visibilitychange', tick);
    return () => {
      clearInterval(timer);
      if (hasDoc) document.removeEventListener('visibilitychange', tick);
    };
  }, [item.done, item.timed, item.startedAt]);
  const waiting = !item.done ? workWaitDuration(item, now, busy || turnBusy) : '';
  if (waiting) return <span className="work-label">{t('view.waitingUpdate')} · {waiting}</span>;
  const hasDuration = item.timed && (!item.done || (item.endedAt && Date.parse(item.endedAt) > Date.parse(item.startedAt)));
  const time = hasDuration ? durationLabel(item.startedAt, item.done ? item.endedAt : now) : '';
  const label = !item.done ? time ? `${t('view.working')} · ${time}` : t('view.working') : item.stopped ? stoppedLabel(time) : time ? t('view.workedFor', time) : t('view.processed');
  return <span className="work-label">{label}</span>;
}

function WorkGroup({
  item,
  activity,
  roots,
  loadFile,
  onOpenGallery,
  thoughtLive = !item.done,
}: {
  item: Extract<Item, { kind: 'work' }>;
  activity: TurnWorkActivity;
  roots: string[];
  loadFile: (path: string) => Promise<Blob>;
  onOpenGallery: (images: LightboxImage[], index: number) => void;
  thoughtLive?: boolean;
}) {
  // Open while the turn runs so progress is visible. Stopped turns stay open:
  // their interrupted thoughts are the user's history, not a completed work summary.
  const [open, setOpen] = useState(item.stopped || (!item.done && !item.deferred));
  // Collapse once a normal turn finishes; stopped turns keep their interrupted record visible.
  useEffect(() => {
    if (item.stopped) setOpen(true);
    else if (item.done) setOpen(false);
  }, [item.done, item.stopped]);
  // A turn still running when the thread is opened starts folded, its steps not yet fetched, so the
  // page draws first. Then it opens: what is going on now is what the thread was opened to see.
  useEffect(() => {
    if (item.done || !item.deferred) return;
    const frame = requestAnimationFrame(() => setOpen(true));
    return () => cancelAnimationFrame(frame);
    // Once, on arrival: folding it again by hand is left alone.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const resource = useHistoryResource<HistoryWork>('work', item.deferred, open);
  // While the turn runs, continuation pages follow on their own — what is going on now is what
  // the thread was opened to see. Finished turns keep the manual button: old work loads on demand.
  const running = !item.done;
  useEffect(() => {
    if (!running || !open) return;
    if (resource.value?.nextCursor == null || resource.loading || resource.error) return;
    const frame = requestAnimationFrame(() => void resource.more());
    return () => cancelAnimationFrame(frame);
    // more() is re-created each render; the resource state is what paces the calls.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [running, open, resource.value?.nextCursor, resource.loading, resource.error]);
  const local = useMemo(() => liveWorkFromEvents(item), [item]);
  const loaded = useMemo(() => resource.value ? buildTimeline(hydrateWork(resource.value.events, item.liveEvents ?? [], resource.value.version)).items.find((i): i is Extract<Item, { kind: 'work' }> => i.kind === 'work') : undefined, [resource.value, item.liveEvents]);
  const count = item.count ?? item.steps.length;
  const entries = loaded ? mergeWorkEntries(loaded.entries, item.entries) : (local?.entries ?? item.entries);
  const sections = workSections(entries);
  const foldImages = useMemo(
    () =>
      extractWorkImagePaths(entries, {
        roots,
        extraFiles: item.files,
        precomputed: item.images,
      }),
    [entries, roots, item.files, item.images],
  );
  const activeSteps = running ? entries.flatMap((e) => (e.kind === 'step' && stepActive(e.step) ? [e.step] : [])) : [];
  const incomplete = !!item.deferred && (!loaded || resource.value?.nextCursor != null);
  const busy = activeSteps.length > 0 || incomplete;
  useEffect(() => {
    activity.set(item.turnId, item.key, running && busy);
    return () => { activity.set(item.turnId, item.key, false); };
  }, [activity, item.turnId, item.key, running, busy]);
  const activeTitle = activeSteps.length ? (stepCommand(activeSteps[0]) || activeSteps[0].title || t('step.running')) : '';
  return (
    <div className="row work">
      <button className="work-toggle" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        <WorkLabel item={item} busy={busy} activity={activity} />
        {count > 0 && <span className="muted">· {t('view.steps', count)}</span>}
        {!open && activeSteps.length > 0 && <span className="work-active" title={activeTitle}>· {t('view.runningSteps', activeSteps.length, activeTitle)}</span>}
        <IconChevron size={14} open={open} />
      </button>
      {foldImages.length > 0 && (
        <ImageStrip paths={foldImages} roots={roots} load={loadFile} onOpenGallery={onOpenGallery} variant="fold" />
      )}
      {open && (
        <div className="work-body">
          <ResourceStatus resource={resource} />
          {sections.map((section, i) =>
            section.kind === 'note' ? (
              <WorkNote key={section.key} text={section.text} />
            ) : section.kind === 'compaction' ? (
              <div className="context-compaction" key={section.key} role="status">
                <IconCompact size={18} />
                <span>{compactionLabel(section)}</span>
              </div>
            ) : (
              // Only the trailing thought stretch (with no answer emitted after it yet) is live; any still-running tool stays visible across sections.
              <StepRun key={section.key} run={section} live={thoughtLive && i === sections.length - 1} running={running} roots={roots} fold={!item.stopped} openThoughts={!!item.stopped} />
            ),
          )}
          {!running && <ResourceMore resource={resource} />}
        </div>
      )}
    </div>
  );
}

/** Something the agent said between two things it did. Memoised like an answer: Markdown is costly to parse. */
const WorkNote = memo(function WorkNote({ text }: { text: string }) {
  return (
    <div className="work-note markdown">
      <Markdown remarkPlugins={MARKDOWN_PLUGINS} rehypePlugins={MARKDOWN_REHYPE_PLUGINS} components={MARKDOWN_COMPONENTS} urlTransform={keepUrl}>
        {text}
      </Markdown>
    </div>
  );
});

/**
 * One stretch of the agent's thinking, kept small: while it is being thought, a fixed window of
 * a few lines that follows along inside itself; afterwards a single "Thought · Xs" line. Either
 * opens up to the whole text. A model can think for minutes before it acts, and that must not
 * fill the screen — nor may the window's height change as the stream writes, or the page under
 * it jumps with every sentence; the plan is followed the same way (ProposalCard).
 */
const ThinkingBlock = memo(function ThinkingBlock({ thought, live, defaultOpen = false }: { thought: Thought; live: boolean; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  const resource = useHistoryResource<HistoryDetail>('detail', thought.detail, open);
  const text = resource.value?.text !== undefined ? resource.value.text + (thought.updates ?? []).filter(e => e.seq > resource.value!.version).map(e => e.text).join('') : thought.text;
  const paragraphs = useMemo(() => splitThinking(text), [text]);
  if (paragraphs.length === 0 && !thought.detail) return null;

  const secs = durationLabel(thought.startedAt, thought.endedAt);

  return (
    <div className="thinking">
      <button className="thinking-toggle" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        <span>{live ? t('view.thinking') : t('view.thought', secs)}</span>
        <IconChevron size={13} open={open} />
      </button>
      {open ? (
        <div className="thinking-body">
          <ResourceStatus resource={resource} />
          {paragraphs.map((p, i) => (
            <p key={i} className="thinking-para">
              {p}
            </p>
          ))}
          <ResourceMore resource={resource} />
        </div>
      ) : (
        live && <ThinkingWindow paragraphs={paragraphs} />
      )}
    </div>
  );
});

/** The thought in progress: a window of fixed height whose newest lines are followed inside it, so
 *  the page around the block never moves while the stream writes. Where the window cuts into what
 *  has scrolled by, the top fades, like the plan does while it is written. */
function ThinkingWindow({ paragraphs }: { paragraphs: string[] }) {
  const [overflow, setOverflow] = useState(false);
  const windowRef = useRef<HTMLDivElement | null>(null);
  useLayoutEffect(() => {
    const el = windowRef.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
    setOverflow(el.scrollHeight - el.clientHeight > 8);
  }, [paragraphs]);
  return (
    <div className="thinking-body">
      <div className={`thinking-live${overflow ? ' overflow' : ''}`} ref={windowRef}>
        {paragraphs.map((p, i) => (
          <p key={i} className="thinking-para">
            {p}
          </p>
        ))}
      </div>
    </div>
  );
}

/**
 * A stretch of thinking and tool calls between two things the agent said. Several calls fold into
 * one line that counts them by kind ("explored 2 files, searched 1 time"), the way Codex does, and open to
 * the calls themselves. In a run that is still going on, what is in flight stays on screen as
 * itself; only what is over is folded.
 */
function StepRun({ run, live, running = live, roots, fold, openThoughts = false }: { run: Extract<WorkSection, { kind: 'run' }>; live: boolean; running?: boolean; roots: string[]; fold: boolean; openThoughts?: boolean }) {
  const last = run.entries.length - 1;
  const inFlight = (i: number) => {
    const entry = run.entries[i];
    return entry.kind === 'step' ? running && stepActive(entry.step) : live && i === last;
  };
  const row = (i: number) => {
    const entry = run.entries[i];
    return entry.kind === 'thought' ? (
      <ThinkingBlock key={entry.thought.key} thought={entry.thought} live={live && i === last} defaultOpen={openThoughts} />
    ) : (
      <StepRow key={entry.step.id} step={entry.step} roots={roots} />
    );
  };
  const indexes = run.entries.map((_, i) => i);
  const over = indexes.filter((i) => !inFlight(i));
  const overSteps = over.map((i) => run.entries[i]).flatMap((e) => (e.kind === 'step' ? [e.step] : []));
  // A stopped turn already has the outer Codex-style disclosure. Opening it should reveal the
  // work directly instead of making interrupted thoughts and calls look as though they vanished.
  if (!fold || overSteps.length < RUN_FOLD_MIN) return <>{indexes.map(row)}</>;

  return (
    <>
      <WorkRun steps={overSteps}>{() => over.map(row)}</WorkRun>
      {indexes.filter(inFlight).map(row)}
    </>
  );
}

function StepRow({ step: original, roots }: { step: Step; roots: string[] }) {
  const [open, setOpen] = useState(false);
  const client = useContext(HistoryContext);
  const resource = useHistoryResource<HistoryDetail>('detail', original.detail, open);
  const [full, setFull] = useState<{ state: 'idle' | 'loading' | 'loaded'; text?: string; error?: string }>({ state: 'idle' });
  const loadFullOutput = () => {
    if (!original.detail || full.state === 'loading') return;
    setFull({ state: 'loading' });
    void client?.api.historyToolOutput(client.threadId, original.detail).then(
      ({ output }) => setFull({ state: 'loaded', text: output }),
      (err: unknown) => setFull({ state: 'idle', error: err instanceof Error ? err.message : String(err) }),
    );
  };
  const step = useMemo(() => {
    if (!original.detail || !resource.value) return original;
    const newer = (original.liveVersion ?? 0) > resource.value.version;
    return { ...original, input: original.input ?? resource.value.input,
      output: newer ? original.output || resource.value.output : resource.value.output,
      diffs: newer && original.diffs.length ? original.diffs : diffsOf(resource.value.content) };
  }, [original, resource.value]);
  // The hub caps what it stores of a long tool output; the whole text is read on demand from the
  // agent's own session, or the page says so when that session cannot be read.
  const truncated = !full.text && resource.value?.outputTruncated === true;
  const shown = full.text ?? step.output;
  // An edit is best shown as its diff; the raw arguments would repeat the same text as JSON.
  const showInput = step.input !== undefined && step.diffs.length === 0 && JSON.stringify(step.input) !== '{}';
  // A command reads as the line that was typed, not as the JSON it was sent in.
  const command = stepCommand(step);
  const result = step.status === 'completed' ? t('view.succeeded') : step.status === 'failed' ? t('team.failed') : step.status === 'unknown' ? t('view.resultUnknown') : null;
  const hasContent = showInput || step.diffs.length > 0 || Boolean(step.output);
  const hasDetail = Boolean(original.detail) || hasContent || result !== null;
  return (
    <div className={`step ${step.status}`}>
      <button className="step-head" onClick={() => hasDetail && setOpen((v) => !v)} disabled={!hasDetail} aria-expanded={open}>
        <ActivityIcon kind={step.kind} />
        <span className="step-title">{nameAttachments(shortenPaths(stepTitle(step), roots)) || step.kind}</span>
        <span className="step-status">{stepStatusLabel(step)}</span>
      </button>
      {open && (
        <div className="step-detail">
          <div className="step-detail-content">
            <ResourceStatus resource={resource} />
            {showInput && (command ? <pre className="step-command">{command}</pre> : <pre>{JSON.stringify(step.input, null, 2)}</pre>)}
            {step.diffs.length > 0 && <DiffView diffs={step.diffs} />}
            {truncated && resource.value?.fullAvailable && full.state !== 'loading' && <button className="text-btn history-more" onClick={loadFullOutput}>{t('view.toolFullOutput')}</button>}
            {truncated && full.state === 'loading' && <div className="history-status" role="status">{t('common.loading')}</div>}
            {truncated && !resource.value?.fullAvailable && <div className="history-status" role="status">{t('view.toolFullOutputUnavailable')}</div>}
            {full.error && <div className="history-status" role="status"><span>{full.error}</span><button className="text-btn" onClick={loadFullOutput}>{t('common.retry')}</button></div>}
            {shown && <pre>{shown}</pre>}
            {!full.text && <ResourceMore resource={resource} />}
            {!hasContent && (!original.detail || resource.value) && !resource.loading && !resource.error && <div className="step-detail-empty">{t('view.noDetail')}</div>}
          </div>
          {result && <div className="step-result">{result}</div>}
        </div>
      )}
    </div>
  );
}

export function Stats({ added, removed }: { added: number; removed: number }) {
  return (
    <span className="diff-stats">
      <span className="diff-added">+{added}</span>
      <span className="diff-removed">−{removed}</span>
    </span>
  );
}

/** One or more edited regions of a file, as numbered lines with added and removed lines tinted. */
export function DiffView({ diffs }: { diffs: FileDiff[] }) {
  const regions = useMemo(() => diffs.map((d) => numberLines(diffLines(d.oldText, d.newText))), [diffs]);
  let budget = MAX_DIFF_LINES;
  return (
    <div className="diff">
      {regions.map((lines, i) => {
        const shown = lines.slice(0, Math.max(0, budget));
        budget -= shown.length;
        const hidden = lines.length - shown.length;
        return (
          <div key={i} className="diff-region">
            {shown.map((line, n) => (
              <div key={n} className={`diff-line ${line.type}`}>
                <span className="diff-no">{line.oldNo ?? ''}</span>
                <span className="diff-no">{line.newNo ?? ''}</span>
                <span className="diff-sign">{line.type === 'add' ? '+' : line.type === 'del' ? '−' : ''}</span>
                <span className="diff-text">{line.text || ' '}</span>
              </div>
            ))}
            {hidden > 0 && <div className="diff-more">{t('view.moreLines', hidden)}</div>}
          </div>
        );
      })}
    </div>
  );
}

/** Files an answer can render: pages and drawings. */
const PREVIEW_FILE = /\.(html?|svg)$/i;

/** A collapsed change summary; files and their diffs are mounted only when opened. */
function ChangesCard({ item, roots, onPreview }: { item: Extract<Item, { kind: 'changes' }>; roots: string[]; onPreview?: (path: string) => void }) {
  const [expanded, setExpanded] = useState(false);
  const [openPath, setOpenPath] = useState<string | null>(null);
  return (
    <div className="row">
      <div className="changes">
        <button type="button" className="changes-head" aria-expanded={expanded} onClick={() => setExpanded(value => !value)}>
          <span className="changes-chevron"><IconChevron size={13} open={expanded} /></span>
          <span>{t('markdown.changed', item.files.length)}</span>
          <Stats added={item.added} removed={item.removed} />
        </button>
        {expanded && item.files.map((file: FileChange) => {
          const open = openPath === file.path;
          return (
            <div key={file.path} className="changes-file">
              <button className="changes-row" onClick={() => setOpenPath(open ? null : file.path)} aria-expanded={open}>
                <span className="changes-chevron">
                  <IconChevron size={13} open={open} />
                </span>
                <IconFile size={15} />
                <span className="changes-path" title={file.path}>
                  {relativePath(file.path, roots)}
                </span>
                <Stats added={file.added} removed={file.removed} />
              </button>
              {onPreview && PREVIEW_FILE.test(file.path) && (
                <button className="changes-preview" title={t('view.previewPage')} onClick={() => onPreview(file.path)}>
                  {t('files.preview')}
                </button>
              )}
              {open && (file.details?.length ? file.details.map(ref => <DeferredFileDiff key={ref.id} detail={ref} path={file.path} />) : <DiffView diffs={file.diffs} />)}
            </div>
          );
        })}
      </div>
    </div>
  );
}

/** The button text for an approval option. The agent's own wording is kept where it carries the scope. */
export function optionLabel(option: ApprovalOption): string {
  switch (option.kind) {
    case 'allow_once':
      return t('view.allowOnce');
    case 'allow_always':
      return t('view.allowAlways');
    case 'reject_once':
      return t('view.reject');
    case 'reject_always':
      return t('view.rejectAlways');
    default:
      return option.name;
  }
}

/** A turn the user stopped, said the way Codex says it. */
function stoppedLabel(time: string): string {
  return time ? t('view.stoppedAfter', time) : t('team.stopped');
}
