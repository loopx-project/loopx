import { useEffect, useId, useMemo, useState } from 'react';
import { t } from '../i18n';
import {
  buildFallbackWorkMap,
  fetchGoalDeliveryMap,
  type DeliveryWorkMapData,
  type GoalTasks as GoalTasksData,
  type TaskRole,
  type WorkMapEdge,
  type WorkMapNode,
} from '../loopx/tasks';

type MapFocus = 'active' | 'all';

const NODE_W = 216;
const NODE_H = 74;
const COL_GAP = 58;
const ROW_GAP = 16;
const PAD_X = 16;
const PAD_Y = 36;

function stateBadge(node: WorkMapNode): string {
  if (node.kind === 'gate' && node.state !== 'done') return t('loopx.tasks.needsYou');
  if (node.state === 'waiting') return t('loopx.tasks.state.deferred');
  if (node.state === 'blocked') return t('loopx.tasks.state.blocked');
  if (node.state === 'done') return t('loopx.tasks.state.done');
  return t('loopx.tasks.state.open');
}

function visibleGraph(map: DeliveryWorkMapData, focus: MapFocus): { nodes: WorkMapNode[]; edges: WorkMapEdge[] } {
  if (focus === 'all') return { nodes: map.nodes, edges: map.edges };
  const active = new Set(map.nodes.filter(n => n.state !== 'done').map(n => n.nodeId));
  if (active.size === 0) return { nodes: map.nodes, edges: map.edges };
  const keep = new Set(active);
  for (const edge of map.edges) {
    if (active.has(edge.fromNodeId) || active.has(edge.toNodeId)) {
      keep.add(edge.fromNodeId);
      keep.add(edge.toNodeId);
    }
  }
  return {
    nodes: map.nodes.filter(n => keep.has(n.nodeId)),
    edges: map.edges.filter(e => keep.has(e.fromNodeId) && keep.has(e.toNodeId)),
  };
}

function computeLayout(nodes: WorkMapNode[], edges: WorkMapEdge[]) {
  const depths = [...new Set(nodes.map(n => n.depth))].sort((a, b) => a - b);
  const columns = depths.map(depth =>
    nodes
      .filter(n => n.depth === depth)
      .sort((a, b) => {
        const rank = (n: WorkMapNode) => (n.kind === 'gate' && n.state !== 'done' ? 0 : n.state === 'blocked' ? 1 : n.state === 'done' ? 3 : 2);
        return rank(a) - rank(b) || a.title.localeCompare(b.title);
      }),
  );
  const positions = new Map<string, { x: number; y: number }>();
  columns.forEach((col, colIdx) => {
    col.forEach((node, rowIdx) => {
      positions.set(node.nodeId, {
        x: PAD_X + colIdx * (NODE_W + COL_GAP),
        y: PAD_Y + rowIdx * (NODE_H + ROW_GAP),
      });
    });
  });
  const maxRows = Math.max(1, ...columns.map(col => col.length));
  const width = Math.max(NODE_W + PAD_X * 2, PAD_X * 2 + Math.max(1, columns.length) * NODE_W + Math.max(0, columns.length - 1) * COL_GAP);
  const height = PAD_Y + maxRows * NODE_H + Math.max(0, maxRows - 1) * ROW_GAP + 18;
  const related = new Map<string, Set<string>>();
  for (const edge of edges) {
    related.set(edge.fromNodeId, new Set([...(related.get(edge.fromNodeId) ?? []), edge.edgeId]));
    related.set(edge.toNodeId, new Set([...(related.get(edge.toNodeId) ?? []), edge.edgeId]));
  }
  return { depths, columns, positions, width, height, related };
}

/**
 * Minimal grayscale topology + single accent color DeliveryWorkMap.
 * Solid edges show typed prerequisite/lifecycle links; dashed edges show soft lineage links.
 */
export function GoalDeliveryWorkMap({
  token,
  goal,
  selectedTodoId,
  onSelectTodo,
}: {
  token: string | undefined;
  goal: GoalTasksData;
  selectedTodoId: string | null;
  onSelectTodo: (todoId: string, role: TaskRole) => void;
}) {
  const markerId = useId().replace(/:/g, '');
  const [focus, setFocus] = useState<MapFocus>('all');
  const [coreMap, setCoreMap] = useState<DeliveryWorkMapData | null>(null);
  const [loading, setLoading] = useState(true);
  const [fallbackNotice, setFallbackNotice] = useState(false);

  useEffect(() => {
    let alive = true;
    const controller = new AbortController();
    setLoading(true);
    setFallbackNotice(false);
    void fetchGoalDeliveryMap(token, goal.goalId, controller.signal).then(
      map => {
        if (!alive) return;
        setCoreMap(map && map.nodes.length > 0 ? map : null);
        setLoading(false);
      },
      () => {
        if (!alive || controller.signal.aborted) return;
        setCoreMap(null);
        setFallbackNotice(true);
        setLoading(false);
      },
    );
    return () => {
      alive = false;
      controller.abort();
    };
  }, [token, goal.goalId, goal.observedAt]);

  const mapData = useMemo(() => coreMap ?? buildFallbackWorkMap(goal), [coreMap, goal]);
  const { nodes, edges } = useMemo(() => visibleGraph(mapData, focus), [mapData, focus]);
  const layout = useMemo(() => computeLayout(nodes, edges), [nodes, edges]);

  const selectedNodeId = useMemo(
    () => (selectedTodoId ? nodes.find(n => n.todoId === selectedTodoId)?.nodeId ?? null : null),
    [nodes, selectedTodoId],
  );

  if (loading && mapData.nodes.length === 0) {
    return <p className="goal-task-empty" role="status">{t('common.loading')}</p>;
  }
  if (mapData.nodes.length === 0) {
    return <p className="goal-task-empty" role="status">{t('loopx.tasks.map.empty')}</p>;
  }

  return (
    <section className="goal-work-map" aria-label={t('loopx.tasks.map.title')}>
      <header className="goal-work-map-bar">
        <div className="goal-work-map-meta">
          <span>{t('loopx.tasks.map.summary', nodes.length, edges.length)}</span>
          {fallbackNotice || mapData.source === 'tasks' ? (
            <small>{t('loopx.tasks.map.derivedHint')}</small>
          ) : null}
        </div>
        <div className="goal-tasks-filters" role="group" aria-label={t('loopx.tasks.map.focusLabel')}>
          <button type="button" aria-pressed={focus === 'all'} onClick={() => setFocus('all')}>{t('loopx.tasks.map.focusAll')}</button>
          <button type="button" aria-pressed={focus === 'active'} onClick={() => setFocus('active')}>{t('loopx.tasks.map.focusActive')}</button>
        </div>
      </header>

      <div className="goal-work-map-canvas-wrap" role="region" aria-label={t('loopx.tasks.map.title')} tabIndex={0}>
        <div className="goal-work-map-canvas" style={{ width: layout.width, height: layout.height }}>
          {layout.depths.map((depth, index) => (
            <span
              key={depth}
              className="goal-work-map-col-label"
              style={{ left: PAD_X + index * (NODE_W + COL_GAP) }}
            >
              {t('loopx.tasks.map.stage', index + 1)}
            </span>
          ))}

          <svg className="goal-work-map-edges" width={layout.width} height={layout.height} aria-hidden="true">
            <defs>
              <marker id={markerId} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 0 0 L 10 5 L 0 10 z" fill="currentColor" />
              </marker>
            </defs>
            {edges.map(edge => {
              const prereq = layout.positions.get(edge.toNodeId);
              const downstream = layout.positions.get(edge.fromNodeId);
              if (!prereq || !downstream) return null;
              const sx = prereq.x + NODE_W;
              const sy = prereq.y + NODE_H / 2;
              const tx = downstream.x;
              const ty = downstream.y + NODE_H / 2;
              const mid = Math.abs(tx - sx) < 12 ? sx + 22 : (sx + tx) / 2;
              const related = selectedNodeId !== null && (edge.fromNodeId === selectedNodeId || edge.toNodeId === selectedNodeId);
              const dashed = edge.enforcement === 'lineage_only';
              return (
                <path
                  key={edge.edgeId}
                  className={`goal-work-map-edge${dashed ? ' is-dashed' : ''}${related ? ' is-accent' : ''}`}
                  d={`M ${sx} ${sy} C ${mid} ${sy}, ${mid} ${ty}, ${tx} ${ty}`}
                  markerEnd={`url(#${markerId})`}
                />
              );
            })}
          </svg>

          {nodes.map(node => {
            const pos = layout.positions.get(node.nodeId);
            if (!pos) return null;
            const isSelected = selectedNodeId === node.nodeId;
            return (
              <button
                key={node.nodeId}
                type="button"
                data-map-node={node.todoId ?? node.nodeId}
                aria-pressed={isSelected}
                disabled={!node.todoId}
                className={`goal-work-map-node is-${node.state}${node.kind === 'gate' ? ' is-gate' : ''}${isSelected ? ' is-selected' : ''}`}
                style={{ left: pos.x, top: pos.y, width: NODE_W, height: NODE_H }}
                onClick={() => { if (node.todoId) onSelectTodo(node.todoId, node.role); }}
              >
                <span className="goal-work-map-node-title">{node.title}</span>
                <small className="goal-work-map-node-meta">
                  <span className="goal-work-map-node-state">{stateBadge(node)}</span>
                  <span>{node.role === 'user' ? t('loopx.tasks.you') : node.owner ?? t('loopx.tasks.unassigned')}</span>
                </small>
              </button>
            );
          })}
        </div>
      </div>

      <footer className="goal-work-map-legend">
        <span>{t('loopx.tasks.map.legendSolid')}</span>
        <span>{t('loopx.tasks.map.legendDashed')}</span>
      </footer>
    </section>
  );
}
