import { useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent, type RefObject } from 'react';
import type { TurnPreview } from '../timeline';
import { t } from '../i18n';
import { useMinWidth } from '../hooks';

interface Props {
  threadId?: string;
  /** The scroll container holding the thread. A ref, because it mounts with the app. */
  scrollerRef: RefObject<HTMLDivElement | null>;
  /** Preview text per turn id, from the timeline. */
  previews: Map<string, TurnPreview>;
  turnIds: string[];
  onJump: (turnId: string) => void;
}

/** Fewer turns than this and the ruler is not worth its space. */
const MIN_TURNS = 3;

/** Narrow screens lack a gutter. Use the same full index without fetching turn bodies. */
export function MobileTurnPicker({ turnIds, onJump }: Pick<Props, 'turnIds' | 'onJump'>) {
  const wide = useMinWidth(901);
  if (wide || turnIds.length < MIN_TURNS) return null;
  return (
    <select className="turn-picker" aria-label={t('ruler.choose')} value=""
      onChange={event => onJump(event.currentTarget.value)}>
      <option value="" disabled>{t('ruler.count', turnIds.length)}</option>
      {turnIds.map((id, index) => <option key={id} value={id}>{t('ruler.jump', index + 1)}</option>)}
    </select>
  );
}

/** Ticks sit at one even pitch, and the ruler never grows past MAX_VISIBLE of them, like Codex:
 *  a long thread shows a window of its turns, which follows the reading and can be scrolled. */
const PITCH = 10;
const MAX_VISIBLE = 48;
/** Dash length by distance from the hovered tick (fisheye); beyond the list, the base length. */
const FISHEYE = [26, 20, 15, 11];
const BASE_W = 8;
const ACTIVE_W = 14;
/** How far a press may move and still be a click. */
const DRAG_SLOP = 4;
/** After the person scrolls or drags the ruler, it stops following the reading for a while. */
const HANDS_OFF_MS = 2500;

/** Deduplicate and drop empty or non-string turn ids so tick keys and positions stay unique. */
export function normalizeTurnIds(turnIds: readonly unknown[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const id of turnIds) {
    if (typeof id !== 'string' || !id || seen.has(id)) continue;
    seen.add(id);
    out.push(id);
  }
  return out;
}

/**
 * The ruler along the thread's left edge: one tick per turn, the current turn longer. Hovering
 * enlarges the neighbours and shows what that turn was about; clicking jumps there. A long thread
 * shows a window of its turns: the wheel scrolls it, and dragging along it scrubs through the
 * turns, previewing each, past either end too, and jumps where it is let go. The ticks read the
 * lightweight full turn index, including turns whose bodies have not loaded yet.
 * Desktop only; CSS hides it on narrow screens.
 */
export function TurnRuler({ threadId, scrollerRef, previews, turnIds, onJump }: Props) {
  const rootRef = useRef<HTMLDivElement | null>(null);
  const trackRef = useRef<HTMLDivElement | null>(null);
  const [activeIdx, setActiveIdx] = useState(-1);
  const [hoverIdx, setHoverIdx] = useState(-1);
  const [height, setHeight] = useState(0);
  const [fits, setFits] = useState(true);
  const [first, setFirst] = useState(0);
  const [dragging, setDragging] = useState(false);
  const handsOff = useRef(0);

  const uniqueTurnIds = useMemo(() => normalizeTurnIds(turnIds), [turnIds]);
  const count = uniqueTurnIds.length;
  const visible = Math.max(0, Math.min(count, MAX_VISIBLE, Math.floor((height || 600) / PITCH)));
  const maxFirst = Math.max(0, count - visible);
  const clampFirst = (n: number) => Math.max(0, Math.min(maxFirst, Number.isFinite(n) ? Math.round(n) : 0));
  const windowFirst = clampFirst(first);
  const active = activeIdx >= 0 && activeIdx < count ? activeIdx : -1;
  const hover = hoverIdx >= windowFirst && hoverIdx < windowFirst + visible ? hoverIdx : -1;
  // The latest window for the listeners, which are not re-bound on every change.
  const view = useRef({ first: windowFirst, visible, maxFirst, count });
  view.current = { first: windowFirst, visible, maxFirst, count };

  useEffect(() => {
    const measure = () => {
      const h = rootRef.current?.clientHeight ?? 0;
      if (h > 0) setHeight(h);
      const host = rootRef.current?.parentElement;
      const scroller = scrollerRef.current;
      if (host && scroller) {
        const thread = scroller.querySelector<HTMLElement>('.thread');
        const contentW = parseFloat(getComputedStyle(host).getPropertyValue('--content-w')) || 840;
        const gutter = thread
          ? thread.getBoundingClientRect().left - host.getBoundingClientRect().left + (parseFloat(getComputedStyle(thread).paddingLeft) || 0)
          : host.clientWidth >= contentW + 88 ? 48 : 0;
        setFits(gutter >= 44);
      }
    };
    const raf = requestAnimationFrame(measure);
    const observer = new ResizeObserver(measure);
    const host = rootRef.current?.parentElement;
    if (rootRef.current) observer.observe(rootRef.current);
    if (host) observer.observe(host);
    if (scrollerRef.current) observer.observe(scrollerRef.current);
    host?.addEventListener('transitionend', measure);
    window.addEventListener('resize', measure);
    return () => { cancelAnimationFrame(raf); observer.disconnect(); host?.removeEventListener('transitionend', measure); window.removeEventListener('resize', measure); };
  }, [scrollerRef, count]);

  useEffect(() => {
    const scroller = scrollerRef.current;
    if (!scroller) return;
    let raf = 0;
    const onScroll = () => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => {
        const scrollerTop = scroller.getBoundingClientRect().top;
        let current = -1;
        let last = -1;
        for (const row of scroller.querySelectorAll<HTMLElement>('[data-turn]')) {
          const owner = row.closest<HTMLElement>('[data-history-thread]')?.dataset.historyThread;
          if (owner && threadId && owner !== threadId) continue;
          const index = uniqueTurnIds.indexOf(row.dataset.turn ?? '');
          if (index < 0) continue;
          const top = row.getBoundingClientRect().top - scrollerTop + scroller.scrollTop;
          if (top <= scroller.scrollTop + 80) current = index;
          last = index;
        }
        // At the bottom the last turn is the one being read, however short it is.
        if (scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 4) current = last;
        setActiveIdx(current);
      });
    };
    scroller.addEventListener('scroll', onScroll, { passive: true });
    onScroll();
    // Content streams in, images load and groups expand without a scroll; recheck now and then.
    const timer = setInterval(onScroll, 800);
    return () => {
      scroller.removeEventListener('scroll', onScroll);
      clearInterval(timer);
      cancelAnimationFrame(raf);
    };
  }, [threadId, scrollerRef, uniqueTurnIds]);

  // Follow the reading: keep the current turn in the window, low in it, so what came before shows.
  useEffect(() => {
    if (dragging || Date.now() < handsOff.current || active < 0) return;
    const { first: f, visible: v } = view.current;
    if (active >= f && active < f + v) return;
    setFirst(clampFirst(active - Math.floor(v * 0.75)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, visible, maxFirst, dragging]);
  useEffect(() => { setFirst(f => clampFirst(f)); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [maxFirst]);

  // The wheel scrolls the window, a tick per notch-ish; the page does not move under the ruler.
  useEffect(() => {
    const track = trackRef.current;
    if (!track) return;
    let rest = 0;
    const onWheel = (e: WheelEvent) => {
      if (view.current.maxFirst === 0) return;
      e.preventDefault();
      handsOff.current = Date.now() + HANDS_OFF_MS;
      rest += e.deltaY / PITCH / 2;
      const steps = Math.trunc(rest);
      if (!steps) return;
      rest -= steps;
      setFirst(f => Math.max(0, Math.min(view.current.maxFirst, f + steps)));
    };
    track.addEventListener('wheel', onWheel, { passive: false });
    return () => track.removeEventListener('wheel', onWheel);
  }, [count >= MIN_TURNS]);

  // Dragging: the tick under the pointer is previewed, past an end the window scrolls on (faster
  // the further out), and letting go jumps there. A press that hardly moves is a plain click.
  const drag = useRef<{ id: number; y: number; moved: boolean; overshoot: number; raf: number } | null>(null);
  const indexAt = (clientY: number) => {
    const top = trackRef.current?.getBoundingClientRect().top ?? 0;
    const { first: f, visible: v } = view.current;
    if (v <= 0) return -1;
    return Math.max(f, Math.min(f + v - 1, f + Math.floor((clientY - top) / PITCH)));
  };
  const edgeScroll = () => {
    const d = drag.current;
    if (!d || !d.overshoot) return;
    setFirst(f => Math.max(0, Math.min(view.current.maxFirst, f + Math.sign(d.overshoot) * Math.min(4, Math.ceil(Math.abs(d.overshoot) / 24)))));
    setHoverIdx(d.overshoot < 0 ? view.current.first : view.current.first + view.current.visible - 1);
    d.raf = window.setTimeout(edgeScroll, 60);
  };
  const onPointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    e.preventDefault();
    e.currentTarget.setPointerCapture(e.pointerId);
    drag.current = { id: e.pointerId, y: e.clientY, moved: false, overshoot: 0, raf: 0 };
    setHoverIdx(indexAt(e.clientY));
  };
  const onPointerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    const d = drag.current;
    if (!d || d.id !== e.pointerId) {
      if (!drag.current) setHoverIdx(indexAt(e.clientY));
      return;
    }
    if (!d.moved && Math.abs(e.clientY - d.y) > DRAG_SLOP) {
      d.moved = true;
      setDragging(true);
    }
    const rect = e.currentTarget.getBoundingClientRect();
    const overshoot = e.clientY < rect.top ? e.clientY - rect.top : e.clientY > rect.bottom ? e.clientY - rect.bottom : 0;
    const was = d.overshoot;
    d.overshoot = overshoot;
    if (overshoot && !was) edgeScroll();
    if (!overshoot) setHoverIdx(indexAt(e.clientY));
  };
  const endDrag = (e: ReactPointerEvent<HTMLDivElement>, cancelled = false) => {
    const d = drag.current;
    if (!d || d.id !== e.pointerId) return;
    window.clearTimeout(d.raf);
    drag.current = null;
    setDragging(false);
    handsOff.current = Date.now() + HANDS_OFF_MS;
    const target = d.overshoot ? hoverRef.current : indexAt(e.clientY);
    if (!cancelled && target >= 0 && uniqueTurnIds[target]) onJump(uniqueTurnIds[target]);
  };
  const hoverRef = useRef(-1);
  hoverRef.current = hoverIdx >= 0 && hoverIdx < count ? hoverIdx : -1;

  const previewOf = useMemo(() => (idx: number): TurnPreview | null => previews.get(uniqueTurnIds[idx] ?? '') ?? null, [previews, uniqueTurnIds]);

  // The window is centred in the rail; the popover follows the hovered tick.
  const start = Math.max(0, (height - PITCH * visible) / 2);
  const offsetOf = (i: number) => (i - windowFirst) * PITCH;
  const widthOf = (i: number) => {
    const d = hover >= 0 ? Math.abs(i - hover) : Infinity;
    if (d < FISHEYE.length) return FISHEYE[d];
    return i === active ? ACTIVE_W : BASE_W;
  };

  // The rail itself must render (empty) so it can be measured before ticks appear.
  if (count < MIN_TURNS) return <div className="turn-ruler" ref={rootRef} style={{ pointerEvents: 'none' }} aria-hidden />;

  const shown = uniqueTurnIds.slice(windowFirst, windowFirst + visible);
  return (
    <div className={`turn-ruler${fits ? '' : ' cramped'}`} ref={rootRef} aria-hidden={!fits || undefined} onMouseLeave={() => { if (!drag.current) setHoverIdx(-1); }}>
      <div
        ref={trackRef}
        className={`ruler-track${windowFirst > 0 ? ' more-above' : ''}${windowFirst + visible < count ? ' more-below' : ''}${dragging ? ' dragging' : ''}`}
        style={{ top: start, height: PITCH * visible }}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={e => endDrag(e)}
        onPointerCancel={e => endDrag(e, true)}
      >
        {shown.map((turnId, k) => {
          const i = windowFirst + k;
          return (
            <button
              key={turnId}
              className={`tick${i === active ? ' active' : ''}${i === hover ? ' hover' : ''}`}
              style={{ top: offsetOf(i), height: PITCH, ['--w' as string]: `${widthOf(i)}px` }}
              aria-label={t('ruler.jump', i + 1)}
              tabIndex={0}
              // The pointer is handled by the track; this is the keyboard's way in.
              onClick={e => { if (e.detail === 0) onJump(turnId); }}
              onFocus={() => { setHoverIdx(i); }}
              onBlur={() => setHoverIdx(-1)}
            />
          );
        })}
      </div>
      {hover >= 0 && (
        <div className="ruler-pop" style={{ top: start + offsetOf(hover) + PITCH / 2 }}>
          {previewOf(hover) ? <>
            <div className="ruler-pop-q">{previewOf(hover)!.question.slice(0, 90) || t('ruler.image')}</div>
            {previewOf(hover)!.answer && <div className="ruler-pop-a">{previewOf(hover)!.answer.slice(0, 110)}</div>}
          </> : <div className="ruler-unloaded">
            <span>{t('ruler.unloaded')}</span>
            <i /><i /><i />
          </div>}
          {count > visible && <div className="ruler-pop-n">{t('ruler.position', hover + 1, count)}</div>}
        </div>
      )}
    </div>
  );
}
