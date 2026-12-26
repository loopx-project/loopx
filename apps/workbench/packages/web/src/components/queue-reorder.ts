import { useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent } from 'react';

/** Move `draggedId` immediately before `beforeId` (or to the end when `beforeId` is null). */
export function reorderQueueIds(
  ids: readonly string[],
  draggedId: string,
  beforeId: string | null,
): string[] | null {
  const from = ids.indexOf(draggedId);
  if (from < 0 || ids.length < 2) return null;
  if (beforeId === draggedId) return null;
  const remaining = ids.filter((id) => id !== draggedId);
  const insertAt = beforeId === null ? remaining.length : remaining.indexOf(beforeId);
  if (insertAt < 0) return null;
  const next = [...remaining.slice(0, insertAt), draggedId, ...remaining.slice(insertAt)];
  return next.every((id, index) => id === ids[index]) ? null : next;
}

/** Move `id` up (-1) or down (+1) by one slot for keyboard reordering. */
export function stepQueueIds(ids: readonly string[], id: string, delta: -1 | 1): string[] | null {
  const index = ids.indexOf(id);
  const target = index + delta;
  if (index < 0 || target < 0 || target >= ids.length) return null;
  const next = [...ids];
  [next[index], next[target]] = [next[target], next[index]];
  return next;
}

/** Apply an optimistic order overlay without inventing or dropping server items. */
export function applyQueueOrder<T>(
  items: readonly T[],
  idOf: (item: T) => string,
  pendingOrder: readonly string[] | null,
): T[] {
  if (!pendingOrder?.length) return [...items];
  const byId = new Map(items.map((item) => [idOf(item), item]));
  const seen = new Set<string>();
  const ordered: T[] = [];
  for (const id of pendingOrder) {
    const item = byId.get(id);
    if (item && !seen.has(id)) {
      seen.add(id);
      ordered.push(item);
    }
  }
  for (const item of items) {
    if (!seen.has(idOf(item))) ordered.push(item);
  }
  return ordered;
}

export interface QueueDropIndicator {
  /** Entry id that should show a top indicator, or null to show a bottom indicator on the last row. */
  beforeId: string | null;
}

export function useQueueDragReorder({
  ids,
  enabled,
  onReorder,
}: {
  ids: readonly string[];
  enabled: boolean;
  onReorder?: (nextIds: string[]) => Promise<boolean | void> | boolean | void;
}) {
  const [draggingId, setDraggingId] = useState<string | null>(null);
  const [dropTarget, setDropTarget] = useState<QueueDropIndicator | null>(null);
  const [pendingOrder, setPendingOrder] = useState<string[] | null>(null);
  const cleanupRef = useRef<(() => void) | null>(null);
  const commitSeqRef = useRef(0);
  const inFlightRef = useRef(false);
  const queuedNextRef = useRef<string[] | null>(null);
  const displayedIds = useMemo(
    () => applyQueueOrder(ids, (id) => id, pendingOrder),
    [ids, pendingOrder],
  );
  const latestRef = useRef({ ids: displayedIds, enabled, onReorder });
  latestRef.current = { ids: displayedIds, enabled, onReorder };

  useEffect(() => () => { cleanupRef.current?.(); }, []);

  const dispatchNext = (nextIds: string[], seq: number) => {
    const { enabled: canMove, onReorder: handler } = latestRef.current;
    if (!canMove || !handler) {
      queuedNextRef.current = null;
      inFlightRef.current = false;
      if (commitSeqRef.current === seq) setPendingOrder(null);
      return;
    }
    inFlightRef.current = true;
    const finish = () => {
      const queued = queuedNextRef.current;
      queuedNextRef.current = null;
      if (queued) {
        dispatchNext(queued, commitSeqRef.current);
        return;
      }
      inFlightRef.current = false;
      if (commitSeqRef.current === seq) setPendingOrder(null);
    };
    void Promise.resolve().then(() => handler(nextIds)).then(finish, finish);
  };

  const commit = (nextIds: string[] | null) => {
    const { enabled: canMove, onReorder: handler } = latestRef.current;
    if (!nextIds || !canMove || !handler) return;
    const seq = ++commitSeqRef.current;
    latestRef.current = { ...latestRef.current, ids: nextIds };
    setPendingOrder(nextIds);
    if (inFlightRef.current) {
      queuedNextRef.current = nextIds;
      return;
    }
    dispatchNext(nextIds, seq);
  };

  const startDrag = (event: ReactPointerEvent<HTMLButtonElement>, id: string) => {
    if (event.button !== 0 || !latestRef.current.enabled || !latestRef.current.onReorder) return;
    const container = event.currentTarget.closest<HTMLElement>('.queue');
    if (!container) return;
    event.preventDefault();
    cleanupRef.current?.();

    const rowsOf = () =>
      Array.from(container.querySelectorAll<HTMLElement>('[data-queue-drag-id]'));

    const targetAt = (clientY: number): QueueDropIndicator | null => {
      const rows = rowsOf();
      let beforeId: string | null = null;
      for (const row of rows) {
        const rect = row.getBoundingClientRect();
        if (clientY < rect.top + rect.height / 2) {
          beforeId = row.dataset.queueDragId ?? null;
          break;
        }
      }
      return reorderQueueIds(latestRef.current.ids, id, beforeId) ? { beforeId } : null;
    };

    let currentTarget: QueueDropIndicator | null = null;
    const onMove = (ev: PointerEvent) => {
      const box = container.getBoundingClientRect();
      if (container.scrollHeight > container.clientHeight) {
        if (ev.clientY < box.top + 28) container.scrollBy(0, -10);
        else if (ev.clientY > box.bottom - 28) container.scrollBy(0, 10);
      }
      currentTarget = targetAt(ev.clientY);
      setDropTarget(currentTarget);
    };

    const finish = (ev: PointerEvent) => {
      cleanup();
      if (ev.type !== 'pointerup' || !currentTarget) return;
      commit(reorderQueueIds(latestRef.current.ids, id, currentTarget.beforeId));
    };

    const cleanup = () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', finish);
      window.removeEventListener('pointercancel', finish);
      cleanupRef.current = null;
      setDraggingId(null);
      setDropTarget(null);
    };

    cleanupRef.current = cleanup;
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', finish);
    window.addEventListener('pointercancel', finish);
    setDraggingId(id);
  };

  const onKeyDown = (event: ReactKeyboardEvent<HTMLButtonElement>, id: string) => {
    if (!latestRef.current.enabled || !latestRef.current.onReorder) return;
    if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return;
    event.preventDefault();
    const nextIds = stepQueueIds(latestRef.current.ids, id, event.key === 'ArrowUp' ? -1 : 1);
    commit(nextIds);
  };

  return {
    draggingId,
    dropTarget,
    pendingOrder,
    startDrag,
    onKeyDown,
  };
}
