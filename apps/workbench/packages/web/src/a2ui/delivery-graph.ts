/**
 * Deterministic, zero-LLM compiler that turns DeliveryChecks + optional GoalDetail/ExecutionTasks
 * into a conserved summary, bounded SVG causal progress DAG (max 8 nodes), mobile vertical spine,
 * and categorized structured lanes.
 */
import {
  extractSafeDeliveryLinks,
  isSafeHttpsUrl,
  stripDeliveryUrls,
  type DeliveryCheck,
  type DeliveryCheckLink,
  type ExecutionTask,
} from '../../../daemon/src/adapters/loopx/goal-progress';
import type { GoalSurfaceDataModel } from './goal-surface';
import type { LoopxGoalDetail, LoopxTodoItem } from '../loopx/goal-detail';
import { goalDisplayTitle } from '../loopx/goal-summary';

export type DeliveryTone = 'completed' | 'attention' | 'failed' | 'active' | 'deferred' | 'neutral';

export interface DeliveryRelationRef {
  id: string;
  key: string;
  title: string;
  group: DeliveryCheck['group'];
}

export interface DeliveryGraphItem {
  id: string;
  key: string;
  source: DeliveryCheck['source'];
  group: DeliveryCheck['group'];
  role?: 'user' | 'agent';
  priority?: string;
  isUserGate: boolean;
  title: string;
  links: DeliveryCheckLink[];
  dependsOn: string[];
  blocks: string[];
  blocksDownstream: DeliveryRelationRef[];
  waitingOn: DeliveryRelationRef[];
  todo?: LoopxTodoItem;
  task?: ExecutionTask;
}

export interface DeliveryCounts {
  completed: number;
  attention: number;
  inProgress: number;
  deferred: number;
  total: number;
}

export interface DeliveryRatio {
  done: number;
  total: number;
  deferred: number;
  truncated: boolean;
}

export type DeliveryGraphNodeKind =
  | 'completed_summary'
  | 'item'
  | 'blocking_cluster'
  | 'pr_cluster'
  | 'active_cluster'
  | 'deferred'
  | 'deferred_cluster'
  | 'outcome';

export interface DeliveryGraphNode {
  id: string;
  col: number;
  x: number;
  y: number;
  w: number;
  h: number;
  kind: DeliveryGraphNodeKind;
  tone: DeliveryTone;
  itemIds: string[];
  count: number;
  /** Short item title for single-item nodes; cluster/outcome nodes localize via kind/count. */
  title?: string;
  /** Number of downstream items directly blocked by this node. */
  blocksCount?: number;
  /** Optional short metadata chip text (e.g. PR labels `#12145 · #12146`). */
  meta?: string;
  /** Optional target section id to expand/scroll to on click. */
  targetLane: 'blocking' | 'pr' | 'deferred' | 'other' | 'completed' | 'outcome';
}

export interface DeliveryGraphEdge {
  id: string;
  from: string;
  to: string;
  kind: 'flow' | 'causal_block' | 'deferred_wait';
  dashed: boolean;
}

export interface DeliveryGraphModel {
  items: DeliveryGraphItem[];
  counts: DeliveryCounts;
  ratio: DeliveryRatio;
  blockingItems: DeliveryGraphItem[];
  prReviewItems: DeliveryGraphItem[];
  deferredItems: DeliveryGraphItem[];
  otherOpenItems: DeliveryGraphItem[];
  completedItems: DeliveryGraphItem[];
  graph: {
    width: number;
    height: number;
    nodes: DeliveryGraphNode[];
    edges: DeliveryGraphEdge[];
  };
  spine: Array<{
    node: DeliveryGraphNode;
    children: DeliveryGraphNode[];
  }>;
}

const PRIORITY_PREFIX = /^\s*\[(P[0-4])\]\s*/i;
const MAX_GRAPH_NODES = 8;
const SVG_WIDTH = 760;
const NODE_HEIGHT = 54;
const NODE_GAP_Y = 14;
const PAD_X = 16;
const PAD_Y = 18;

function priorityRank(priority?: string): number {
  if (!priority) return 9;
  const match = /^P([0-4])$/i.exec(priority);
  return match ? Number(match[1]) : 9;
}

function uniqueStrings(values: readonly (string | undefined)[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const value of values) {
    if (!value) continue;
    const trimmed = value.trim();
    if (!trimmed || seen.has(trimmed)) continue;
    seen.add(trimmed);
    out.push(trimmed);
  }
  return out;
}

function cleanDisplayTitle(raw: string, fallbackLinks: readonly DeliveryCheckLink[]): string {
  const withoutPriority = raw.replace(PRIORITY_PREFIX, '');
  const withoutUrls = stripDeliveryUrls(withoutPriority);
  const formatted = goalDisplayTitle(withoutUrls);
  if (formatted) return formatted;
  if (fallbackLinks[0]?.label) return fallbackLinks[0].label;
  return goalDisplayTitle(withoutPriority);
}

function mergeLinks(
  rowLinks: DeliveryCheckLink[] | undefined,
  extraSources: readonly unknown[],
): DeliveryCheckLink[] {
  const out: DeliveryCheckLink[] = [];
  const seen = new Set<string>();
  for (const link of rowLinks ?? []) {
    if (out.length >= 4 || !isSafeHttpsUrl(link.href) || seen.has(link.href)) continue;
    seen.add(link.href);
    out.push({ kind: link.kind, label: link.label, href: link.href });
  }
  if (out.length < 4) {
    for (const link of extractSafeDeliveryLinks(extraSources, 4)) {
      if (out.length >= 4 || seen.has(link.href)) continue;
      seen.add(link.href);
      out.push(link);
    }
  }
  return out;
}

function toneForItem(item: DeliveryGraphItem): DeliveryTone {
  if (item.group === 'completed') return 'completed';
  if (item.group === 'failed') return 'failed';
  if (item.group === 'deferred') return 'deferred';
  if (item.group === 'awaitingReview' || item.role === 'user' || item.blocksDownstream.length > 0) return 'attention';
  if (item.group === 'running') return 'active';
  return 'neutral';
}

function shortNodeTitle(text: string, maxChars = 64): string {
  const chars = Array.from(text.trim());
  if (chars.length <= maxChars) return text.trim();
  return `${chars.slice(0, maxChars - 1).join('').trimEnd()}…`;
}

function prSummaryMeta(items: readonly DeliveryGraphItem[]): string | undefined {
  const labels = uniqueStrings(
    items.flatMap(item => item.links.filter(link => link.kind === 'pr').map(link => link.label)),
  );
  if (!labels.length) return undefined;
  return labels.slice(0, 2).join(' · ') + (labels.length > 2 ? ` +${labels.length - 2}` : '');
}

export interface DeliveryGraphInput {
  rows: DeliveryCheck[];
  detail?: LoopxGoalDetail;
  tasks?: GoalSurfaceDataModel['executionTasks'];
}

export function compileDeliveryGraph({ rows, detail, tasks }: DeliveryGraphInput): DeliveryGraphModel {
  const userTodos = detail?.userTodos.items ?? [];
  const agentTodos = detail?.agentTodos.items ?? [];
  const userTodoIds = new Set(userTodos.map(item => item.id));
  const todoById = new Map<string, LoopxTodoItem>();
  for (const todo of [...userTodos, ...agentTodos]) {
    if (!todoById.has(todo.id)) todoById.set(todo.id, todo);
  }
  const taskById = new Map<string, ExecutionTask>();
  for (const task of tasks?.items ?? []) {
    if (!taskById.has(task.id)) taskById.set(task.id, task);
  }

  // Normalize rows first.
  const items: DeliveryGraphItem[] = rows.map(row => {
    const todo = row.source === 'core' ? todoById.get(row.id) : undefined;
    const task = row.source === 'dispatch' ? taskById.get(row.id) : undefined;
    const role: 'user' | 'agent' | undefined = row.role
      ?? todo?.role
      ?? (row.source === 'core' ? (userTodoIds.has(row.id) ? 'user' : todo ? 'agent' : undefined) : undefined);
    const rawForPriority = todo?.text ?? row.title;
    const priorityMatch = PRIORITY_PREFIX.exec(rawForPriority);
    const priority = row.priority?.toUpperCase()
      ?? todo?.priority?.toUpperCase()
      ?? (priorityMatch ? priorityMatch[1].toUpperCase() : undefined);
    const links = mergeLinks(row.links, [
      row.title,
      todo?.text,
      todo?.note,
      todo?.evidence,
      todo?.reviewMaterials,
      task?.resultSummary,
      task?.errorMessage,
    ]);
    const resumeDep = todo?.resumeWhen?.startsWith('todo_done:')
      ? todo.resumeWhen.slice('todo_done:'.length).trim()
      : undefined;
    const dependsOn = uniqueStrings([
      ...(row.dependsOn ?? []),
      ...(todo?.dependsOn ?? []),
      resumeDep,
    ]).filter(id => id !== row.id);
    const blocks = uniqueStrings([
      ...(row.blocks ?? []),
      ...(todo?.blocks ?? []),
    ]).filter(id => id !== row.id);
    const isUserGate = role === 'user' && (todo?.taskClass === 'user_gate' || row.group !== 'completed');
    return {
      id: row.id,
      key: `${row.source}:${row.id}`,
      source: row.source,
      group: row.group,
      role,
      priority,
      isUserGate,
      title: cleanDisplayTitle(row.title, links),
      links,
      dependsOn,
      blocks,
      blocksDownstream: [],
      waitingOn: [],
      todo,
      task,
    };
  });

  // Build bidirectional causal index (prefer core rows over dispatch rows on duplicate bare IDs).
  const byId = new Map<string, DeliveryGraphItem>();
  const byKey = new Map<string, DeliveryGraphItem>();
  for (const item of items) {
    byKey.set(item.key, item);
    const existing = byId.get(item.id);
    if (!existing || (existing.source !== 'core' && item.source === 'core')) {
      byId.set(item.id, item);
    }
  }
  const addRelation = (upstreamId: string, downstreamId: string) => {
    if (upstreamId === downstreamId) return;
    const upstream = byId.get(upstreamId);
    const downstream = byId.get(downstreamId);
    if (!upstream || !downstream || upstream.key === downstream.key) return;
    if (!upstream.blocksDownstream.some(ref => ref.key === downstream.key)) {
      upstream.blocksDownstream.push({ id: downstream.id, key: downstream.key, title: downstream.title, group: downstream.group });
    }
    if (!downstream.waitingOn.some(ref => ref.key === upstream.key)) {
      downstream.waitingOn.push({ id: upstream.id, key: upstream.key, title: upstream.title, group: upstream.group });
    }
  };
  for (const item of items) {
    for (const targetId of item.blocks) addRelation(item.id, targetId);
    for (const depId of item.dependsOn) addRelation(depId, item.id);
  }

  // Conserved counts strictly over displayed rows.
  let completed = 0;
  let deferred = 0;
  let attention = 0;
  let inProgress = 0;
  for (const item of items) {
    if (item.group === 'completed') completed += 1;
    else if (item.group === 'deferred') deferred += 1;
    else if (item.group === 'failed' || item.group === 'awaitingReview' || (item.group === 'other' && item.role === 'user')) attention += 1;
    else inProgress += 1;
  }
  const counts: DeliveryCounts = {
    completed,
    attention,
    inProgress,
    deferred,
    total: items.length,
  };

  const coreRows = items.filter(item => item.source === 'core');
  const coreDone = coreRows.filter(item => item.group === 'completed').length;
  const coreDeferred = coreRows.filter(item => item.group === 'deferred').length;
  const ratio: DeliveryRatio = {
    done: coreDone + (tasks?.completed ?? 0),
    total: coreRows.length + (tasks?.total ?? 0),
    deferred: coreDeferred,
    truncated: Boolean(tasks && tasks.total > tasks.items.length),
  };

  // Structured lanes (mutually exclusive, conserved sum === items.length).
  const completedItems = items.filter(item => item.group === 'completed');
  const deferredItems = items.filter(item => item.group === 'deferred');
  const blockingItems = items
    .filter(item => item.group !== 'completed' && item.group !== 'deferred'
      && (item.group === 'failed' || item.blocksDownstream.length > 0 || item.role === 'user' || item.todo?.taskClass === 'user_gate'))
    .sort((a, b) => {
      const failDiff = Number(b.group === 'failed') - Number(a.group === 'failed');
      if (failDiff) return failDiff;
      const blockDiff = Number(b.blocksDownstream.length > 0) - Number(a.blocksDownstream.length > 0);
      if (blockDiff) return blockDiff;
      const userDiff = Number(b.role === 'user') - Number(a.role === 'user');
      if (userDiff) return userDiff;
      return priorityRank(a.priority) - priorityRank(b.priority);
    });
  const blockingKeys = new Set(blockingItems.map(item => item.key));
  const prReviewItems = items.filter(item => item.group !== 'completed' && item.group !== 'deferred'
    && !blockingKeys.has(item.key)
    && item.links.some(link => link.kind === 'pr'));
  const prKeys = new Set(prReviewItems.map(item => item.key));
  const otherOpenItems = items.filter(item => item.group !== 'completed' && item.group !== 'deferred'
    && !blockingKeys.has(item.key) && !prKeys.has(item.key));

  // Build bounded causal DAG (STRICTLY <= MAX_GRAPH_NODES = 8).
  const rawNodes: Array<Omit<DeliveryGraphNode, 'x' | 'y' | 'w' | 'h'>> = [];

  if (items.length > 0) {
    // Decide node budgets keeping 1 slot reserved for Outcome.
    let activeCap = MAX_GRAPH_NODES - 1;
    const needCompletedSlot = completedItems.length > 0 ? 1 : 0;
    const needDeferredSlot = deferredItems.length > 0 ? 1 : 0;
    const needPrSlot = prReviewItems.length > 0 ? 1 : 0;
    const needOtherSlot = otherOpenItems.length > 0 ? 1 : 0;

    // Col 0: completed foundation (cluster whenever >2 items or space is tight).
    const roomForIndividualCompleted = activeCap - needDeferredSlot - needPrSlot - needOtherSlot - Math.min(blockingItems.length, 3);
    if (completedItems.length > 0) {
      if (completedItems.length === 1 || (completedItems.length <= 2 && roomForIndividualCompleted >= 1)) {
        for (const item of completedItems) {
          rawNodes.push({
            id: `n-done-${item.key}`,
            col: 0,
            kind: 'item',
            tone: 'completed',
            itemIds: [item.key],
            count: 1,
            title: shortNodeTitle(item.title),
            targetLane: 'completed',
          });
        }
      } else {
        rawNodes.push({
          id: 'n-completed-summary',
          col: 0,
          kind: 'completed_summary',
          tone: 'completed',
          itemIds: completedItems.map(item => item.key),
          count: completedItems.length,
          targetLane: 'completed',
        });
      }
    }

    // Col 1: blocking items, PRs, other open items.
    const usedCol0 = rawNodes.length;
    const maxDeferredNodes = deferredItems.length <= 1 ? deferredItems.length
      : (activeCap - usedCol0 - Math.min(blockingItems.length, 2) - needPrSlot - needOtherSlot >= 2 ? 2 : 1);
    let col1Budget = Math.max(0, activeCap - usedCol0 - maxDeferredNodes);

    if (blockingItems.length > 0 && col1Budget > 0) {
      const reserveAfterBlocking = needPrSlot + needOtherSlot;
      const slotsForBlocking = Math.max(1, col1Budget - reserveAfterBlocking);
      if (blockingItems.length <= slotsForBlocking && blockingItems.length <= 3) {
        for (const item of blockingItems) {
          rawNodes.push({
            id: `n-block-${item.key}`,
            col: 1,
            kind: 'item',
            tone: toneForItem(item),
            itemIds: [item.key],
            count: 1,
            title: shortNodeTitle(item.title),
            ...(item.blocksDownstream.length > 0 ? { blocksCount: item.blocksDownstream.length } : {}),
            meta: item.blocksDownstream.length > 0 ? undefined : item.priority,
            targetLane: 'blocking',
          });
        }
        col1Budget -= blockingItems.length;
      } else {
        const directCount = Math.max(1, Math.min(slotsForBlocking - 1, 2));
        const direct = blockingItems.slice(0, directCount);
        const rest = blockingItems.slice(directCount);
        for (const item of direct) {
          rawNodes.push({
            id: `n-block-${item.key}`,
            col: 1,
            kind: 'item',
            tone: toneForItem(item),
            itemIds: [item.key],
            count: 1,
            title: shortNodeTitle(item.title),
            ...(item.blocksDownstream.length > 0 ? { blocksCount: item.blocksDownstream.length } : {}),
            meta: item.blocksDownstream.length > 0 ? undefined : item.priority,
            targetLane: 'blocking',
          });
        }
        if (rest.length > 0) {
          rawNodes.push({
            id: 'n-blocking-cluster',
            col: 1,
            kind: 'blocking_cluster',
            tone: rest.some(item => item.group === 'failed') ? 'failed' : 'attention',
            itemIds: rest.map(item => item.key),
            count: rest.length,
            targetLane: 'blocking',
          });
        }
        col1Budget -= direct.length + (rest.length > 0 ? 1 : 0);
      }
    }

    if (prReviewItems.length > 0 && col1Budget > 0) {
      if (prReviewItems.length === 1) {
        const item = prReviewItems[0];
        rawNodes.push({
          id: `n-pr-${item.key}`,
          col: 1,
          kind: 'item',
          tone: toneForItem(item),
          itemIds: [item.key],
          count: 1,
          title: shortNodeTitle(item.title),
          meta: prSummaryMeta([item]),
          targetLane: 'pr',
        });
      } else {
        rawNodes.push({
          id: 'n-pr-cluster',
          col: 1,
          kind: 'pr_cluster',
          tone: 'active',
          itemIds: prReviewItems.map(item => item.key),
          count: prReviewItems.length,
          meta: prSummaryMeta(prReviewItems),
          targetLane: 'pr',
        });
      }
      col1Budget -= 1;
    }

    if (otherOpenItems.length > 0 && col1Budget > 0) {
      if (otherOpenItems.length === 1) {
        const item = otherOpenItems[0];
        rawNodes.push({
          id: `n-open-${item.key}`,
          col: 1,
          kind: 'item',
          tone: toneForItem(item),
          itemIds: [item.key],
          count: 1,
          title: shortNodeTitle(item.title),
          meta: item.priority,
          targetLane: 'other',
        });
      } else {
        rawNodes.push({
          id: 'n-active-cluster',
          col: 1,
          kind: 'active_cluster',
          tone: otherOpenItems.some(item => item.group === 'awaitingReview') ? 'attention' : 'active',
          itemIds: otherOpenItems.map(item => item.key),
          count: otherOpenItems.length,
          targetLane: 'other',
        });
      }
      col1Budget -= 1;
    }

    // Col 2: deferred / waiting downstream.
    if (deferredItems.length > 0) {
      const remainingBeforeOutcome = Math.max(1, activeCap - rawNodes.length);
      if (deferredItems.length <= Math.min(2, remainingBeforeOutcome)) {
        for (const item of deferredItems) {
          rawNodes.push({
            id: `n-def-${item.key}`,
            col: 2,
            kind: 'deferred',
            tone: 'deferred',
            itemIds: [item.key],
            count: 1,
            title: shortNodeTitle(item.title),
            targetLane: 'deferred',
          });
        }
      } else {
        const showDirect = remainingBeforeOutcome >= 2 ? 1 : 0;
        const direct = deferredItems.slice(0, showDirect);
        const rest = deferredItems.slice(showDirect);
        for (const item of direct) {
          rawNodes.push({
            id: `n-def-${item.key}`,
            col: 2,
            kind: 'deferred',
            tone: 'deferred',
            itemIds: [item.key],
            count: 1,
            title: shortNodeTitle(item.title),
            targetLane: 'deferred',
          });
        }
        rawNodes.push({
          id: 'n-deferred-cluster',
          col: 2,
          kind: 'deferred_cluster',
          tone: 'deferred',
          itemIds: rest.map(item => item.key),
          count: rest.length,
          targetLane: 'deferred',
        });
      }
    }

    // Final safety cap (preserve <= 8 total nodes including outcome).
    if (rawNodes.length > MAX_GRAPH_NODES - 1) {
      rawNodes.length = MAX_GRAPH_NODES - 1;
    }

    // Col 3: Goal outcome anchor.
    rawNodes.push({
      id: 'n-outcome',
      col: 3,
      kind: 'outcome',
      tone: ratio.total > 0 && ratio.done === ratio.total && ratio.deferred === 0 ? 'completed' : 'neutral',
      itemIds: [],
      count: ratio.total,
      meta: `${ratio.done}/${ratio.total}`,
      targetLane: 'outcome',
    });
  }

  // Re-index non-empty columns contiguously for clean horizontal spacing.
  const presentCols = [...new Set(rawNodes.map(node => node.col))].sort((a, b) => a - b);
  const colIndexMap = new Map<number, number>();
  presentCols.forEach((c, idx) => colIndexMap.set(c, idx));
  const colCount = Math.max(1, presentCols.length);
  const colGapX = colCount >= 4 ? 46 : colCount === 3 ? 56 : 76;
  const availW = SVG_WIDTH - PAD_X * 2 - colGapX * Math.max(0, colCount - 1);
  const nodeW = Math.min(200, Math.max(128, Math.floor(availW / colCount)));
  const totalGraphW = colCount * nodeW + Math.max(0, colCount - 1) * colGapX;
  const startX = Math.floor((SVG_WIDTH - totalGraphW) / 2);

  const groupedByCol = new Map<number, Array<Omit<DeliveryGraphNode, 'x' | 'y' | 'w' | 'h'>>>();
  for (const node of rawNodes) {
    const mapped = colIndexMap.get(node.col) ?? 0;
    const list = groupedByCol.get(mapped) ?? [];
    list.push(node);
    groupedByCol.set(mapped, list);
  }
  const maxRows = Math.max(1, ...[...groupedByCol.values()].map(list => list.length));
  const svgHeight = Math.max(112, PAD_Y * 2 + maxRows * NODE_HEIGHT + Math.max(0, maxRows - 1) * NODE_GAP_Y);

  const nodes: DeliveryGraphNode[] = [];
  for (const [mappedCol, list] of groupedByCol.entries()) {
    const colH = list.length * NODE_HEIGHT + Math.max(0, list.length - 1) * NODE_GAP_Y;
    const startY = Math.round((svgHeight - colH) / 2);
    list.forEach((node, rowIdx) => {
      nodes.push({
        ...node,
        x: startX + mappedCol * (nodeW + colGapX),
        y: startY + rowIdx * (NODE_HEIGHT + NODE_GAP_Y),
        w: nodeW,
        h: NODE_HEIGHT,
      });
    });
  }

  // Build directed causal + flow edges.
  const edges: DeliveryGraphEdge[] = [];
  const edgeKeys = new Set<string>();
  const addEdge = (from: string, to: string, kind: DeliveryGraphEdge['kind'], dashed: boolean) => {
    const key = `${from}->${to}`;
    if (from === to || edgeKeys.has(key)) return;
    edgeKeys.add(key);
    edges.push({ id: `e-${edges.length}`, from, to, kind, dashed });
  };

  // Explicit causal edges from item dependencies.
  for (const upstream of nodes) {
    if (!upstream.itemIds.length) continue;
    for (const downstream of nodes) {
      if (upstream.id === downstream.id || !downstream.itemIds.length || downstream.col < upstream.col) continue;
      if (upstream.col === downstream.col) continue;
      const hasLink = upstream.itemIds.some(upKey => {
        const up = byKey.get(upKey);
        return up?.blocksDownstream.some(ref => downstream.itemIds.includes(ref.key));
      });
      if (hasLink) {
        addEdge(
          upstream.id,
          downstream.id,
          downstream.kind === 'deferred' || downstream.kind === 'deferred_cluster' ? 'deferred_wait' : 'causal_block',
          true,
        );
      }
    }
  }

  const col0Nodes = nodes.filter(node => node.col === 0);
  const col1Nodes = nodes.filter(node => node.col === 1);
  const col2Nodes = nodes.filter(node => node.col === 2);
  const outcomeNode = nodes.find(node => node.col === 3);

  // Flow edges from foundation -> active column (or deferred/outcome when col1 is empty).
  for (const src of col0Nodes) {
    const targets = col1Nodes.length ? col1Nodes : col2Nodes.length ? col2Nodes : outcomeNode ? [outcomeNode] : [];
    for (const dst of targets) {
      if (!edges.some(edge => edge.from === src.id && edge.to === dst.id)) {
        addEdge(src.id, dst.id, 'flow', false);
      }
    }
  }

  // Ensure every active/deferred node leads to outcome if it has no outgoing edge.
  if (outcomeNode) {
    for (const src of [...col1Nodes, ...col2Nodes]) {
      const hasOutgoing = edges.some(edge => edge.from === src.id);
      if (!hasOutgoing) {
        const dashed = src.kind === 'deferred' || src.kind === 'deferred_cluster' || src.tone === 'failed';
        addEdge(src.id, outcomeNode.id, dashed ? 'deferred_wait' : 'flow', dashed);
      }
    }
  }

  // Build compact vertical spine for 390px phone viewport.
  const nestedDeferredIds = new Set<string>();
  const spine: DeliveryGraphModel['spine'] = [];
  for (const node of nodes) {
    if (node.col === 2) continue; // Deferred nodes attach beneath their blockers when possible.
    if (node.col === 3) continue; // Append outcome last.
    const children: DeliveryGraphNode[] = [];
    for (const defNode of col2Nodes) {
      if (nestedDeferredIds.has(defNode.id)) continue;
      if (edges.some(edge => edge.from === node.id && edge.to === defNode.id && edge.kind === 'deferred_wait')) {
        children.push(defNode);
        nestedDeferredIds.add(defNode.id);
      }
    }
    spine.push({ node, children });
  }
  for (const defNode of col2Nodes) {
    if (!nestedDeferredIds.has(defNode.id)) {
      spine.push({ node: defNode, children: [] });
    }
  }
  if (outcomeNode) spine.push({ node: outcomeNode, children: [] });

  return {
    items,
    counts,
    ratio,
    blockingItems,
    prReviewItems,
    deferredItems,
    otherOpenItems,
    completedItems,
    graph: {
      width: SVG_WIDTH,
      height: svgHeight,
      nodes,
      edges,
    },
    spine,
  };
}
