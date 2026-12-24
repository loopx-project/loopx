/**
 * Declarative Scheme A renderer for DeliveryChecks:
 * Segmented HTML progress bar + bounded interactive SVG causal DAG (desktop)
 * / compact vertical causal spine (phone <640px) + structured actionable lanes
 * + collapsed completed pills. Zero LLM calls, pure CSS semantic tokens.
 */
import { useContext, useId, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import { isSafeHttpsUrl, type DeliveryCheck, type DeliveryCheckLink } from '../../../daemon/src/adapters/loopx/goal-progress';
import { compileDeliveryGraph, type DeliveryGraphItem, type DeliveryGraphNode } from '../a2ui/delivery-graph';
import type { GoalSurfaceDataModel } from '../a2ui/goal-surface';
import { t } from '../i18n';
import type { LoopxGoalDetail } from '../loopx/goal-detail';
import { goalDisplayTitle } from '../loopx/goal-summary';
import { DiscussItem, GoalArtifact, GoalItemActions } from './GoalItemActions';
import { IconAlertTriangle, IconCheckCircle, IconChevron, IconClock, IconExternal, IconPause } from './icons';

interface GoalDeliveryGraphProps {
  rows: DeliveryCheck[];
  data: GoalSurfaceDataModel;
  detail?: LoopxGoalDetail;
}

function visualTruncate(text: string, maxUnits: number): string {
  let units = 0;
  let out = '';
  for (const ch of text.trim()) {
    const code = ch.codePointAt(0) ?? 0;
    const w = code > 0x2e7f ? 1.85 : code >= 0x41 && code <= 0x5a ? 1.15 : 0.92;
    if (units + w > maxUnits) return `${out.trimEnd()}…`;
    units += w;
    out += ch;
  }
  return out;
}

function nodeTitleText(node: DeliveryGraphNode): string {
  switch (node.kind) {
    case 'completed_summary': return t('loopx.delivery.graphDoneCluster', node.count);
    case 'blocking_cluster': return t('loopx.delivery.graphMoreActions', node.count);
    case 'pr_cluster': return t('loopx.delivery.graphPrCluster', node.count);
    case 'active_cluster': return t('loopx.delivery.graphActiveCluster', node.count);
    case 'deferred_cluster': return t('loopx.delivery.graphDeferredCluster', node.count);
    case 'outcome': return t('loopx.delivery.graphOutcome');
    default: return node.title ?? '';
  }
}

function nodeMetaText(node: DeliveryGraphNode): string | null {
  if (node.kind === 'outcome') return node.meta ?? `${node.count}`;
  if (node.kind === 'deferred') return t('loopx.delivery.status.deferred');
  if (node.kind === 'pr_cluster' && node.meta) return node.meta;
  if (node.kind === 'item') {
    if (node.tone === 'failed') return t('loopx.delivery.status.failed');
    if (node.tone === 'completed') return t('loopx.delivery.status.completed');
    if (node.blocksCount && node.blocksCount > 0) return t('loopx.delivery.blocksCount', node.blocksCount);
    if (node.meta) return node.meta;
    if (node.tone === 'attention') return t('loopx.delivery.roleUser');
    if (node.tone === 'active') return t('loopx.delivery.status.running');
  }
  return node.meta ?? null;
}

function statusLabelForItem(item: DeliveryGraphItem): string {
  const task = item.task;
  if (task && item.group === 'other') {
    if (task.status === 'idle') return t('status.idle');
    if (
      task.status === 'cancelled'
      || task.status === 'user_intervened'
      || task.status === 'queued_workspace'
      || task.status === 'awaiting_approval'
    ) {
      return t(`mainConv.dock.status.${task.status}`);
    }
  }
  return t(`loopx.delivery.status.${item.group}`);
}

function edgePath(from: DeliveryGraphNode, to: DeliveryGraphNode, y1Offset?: number, y2Offset?: number): string {
  const x1 = from.x + from.w;
  const y1 = y1Offset ?? (from.y + from.h / 2);
  const x2 = to.x - 4;
  const y2 = y2Offset ?? (to.y + to.h / 2);
  const dx = Math.max(20, (x2 - x1) * 0.5);
  return `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
}

function escapeSelectorAttr(value: string): string {
  return typeof CSS !== 'undefined' && typeof CSS.escape === 'function'
    ? CSS.escape(value)
    : value.replace(/["\\]/g, '\\$&');
}

function LinkChips({ links }: { links: DeliveryCheckLink[] }) {
  const safe = links.filter(link => isSafeHttpsUrl(link.href));
  if (!safe.length) return null;
  return <span className="gd-links">
    {safe.map(link => (
      <a
        key={link.href}
        className={`gd-link-chip is-${link.kind}`}
        href={link.href}
        target="_blank"
        rel="noopener noreferrer"
        onClick={event => event.stopPropagation()}
      >
        <span>{link.label}</span>
        <IconExternal size={11} />
      </a>
    ))}
  </span>;
}

function ItemBody({ item, statusText, onOpenFile }: {
  item: DeliveryGraphItem;
  statusText: string;
  onOpenFile?: (path: string) => Promise<void>;
}) {
  const { task, todo } = item;
  return <div className="gs-check-body gd-item-body">
    {task && <>
      <span className="gs-owner">{[task.agent, task.model].filter(Boolean).join(' · ')}</span>
      {task.errorMessage && <p>{task.errorMessage}</p>}
      {task.resultSummary && <p>{task.resultSummary}</p>}
    </>}
    {todo && <>
      {(todo.evidence || todo.note) && <p>{goalDisplayTitle(todo.evidence || todo.note || '')}</p>}
      {todo.reviewMaterials?.map((mat, i) => <GoalArtifact key={i} item={mat} onOpenFile={onOpenFile} />)}
    </>}
    <DiscussItem inline delivery={item.title} status={statusText} />
  </div>;
}

function BlockingCard({ item, highlighted, onOpenFile }: {
  item: DeliveryGraphItem;
  highlighted: boolean;
  onOpenFile?: (path: string) => Promise<void>;
}) {
  const statusText = statusLabelForItem(item);
  const firstDownstream = item.blocksDownstream[0];
  const extraDownstream = item.blocksDownstream.length - 1;
  return <li
    className={`gd-card-row is-${item.group === 'failed' ? 'failed' : 'attention'}${highlighted ? ' is-selected' : ''}`}
    data-group={item.group}
    data-item-id={item.key}
  >
    <details className="gs-check-text gd-item-details">
      <summary className="gd-card-summary">
        <span className="gd-card-main">
          <span className="gd-badges">
            {item.priority && <span className="gd-pill is-priority">{item.priority}</span>}
            <span className={`gd-pill is-${item.group === 'failed' ? 'failed' : 'attention'}`}>
              {item.group === 'failed' ? <IconAlertTriangle size={12} /> : <IconClock size={12} />}
              <span>{item.role === 'user' && item.group !== 'failed' ? t('loopx.delivery.roleUser') : statusText}</span>
            </span>
            {firstDownstream && (
              <span className="gd-pill is-causal">
                {t('loopx.delivery.blocksDownstream', visualTruncate(firstDownstream.title, 18))}
                {extraDownstream > 0 ? ` ${t('loopx.delivery.moreDownstream', extraDownstream)}` : ''}
              </span>
            )}
          </span>
          <span className="gd-card-title-row">
            <span className="gd-card-title">{item.title}</span>
            {item.links.length > 0 && <LinkChips links={item.links} />}
          </span>
        </span>
        <IconChevron open size={15} />
      </summary>
      <ItemBody item={item} statusText={statusText} onOpenFile={onOpenFile} />
    </details>
  </li>;
}

function PrChipRow({ item, highlighted, onOpenFile }: {
  item: DeliveryGraphItem;
  highlighted: boolean;
  onOpenFile?: (path: string) => Promise<void>;
}) {
  const statusText = statusLabelForItem(item);
  const prLinks = item.links.filter(link => link.kind === 'pr' && isSafeHttpsUrl(link.href));
  const otherLinks = item.links.filter(link => link.kind !== 'pr' && isSafeHttpsUrl(link.href));
  return <li
    className={`gd-pr-row${highlighted ? ' is-selected' : ''}`}
    data-group={item.group}
    data-item-id={item.key}
  >
    <details className="gs-check-text gd-item-details">
      <summary className="gd-pr-summary">
        <span className="gd-pr-main">
          <span className="gd-pr-chips">
            {prLinks.map(link => (
              <a
                key={link.href}
                className="gd-link-chip is-pr"
                href={link.href}
                target="_blank"
                rel="noopener noreferrer"
                onClick={event => event.stopPropagation()}
              >
                <span>{link.label}</span>
                <IconExternal size={11} />
              </a>
            ))}
          </span>
          <span className="gd-pr-title">{item.title}</span>
          {otherLinks.length > 0 && <LinkChips links={otherLinks} />}
          <span className={`gd-status-dot is-${item.group}`}>{statusText}</span>
        </span>
        <IconChevron open size={15} />
      </summary>
      <ItemBody item={item} statusText={statusText} onOpenFile={onOpenFile} />
    </details>
  </li>;
}

function DeferredRow({ item, highlighted, onOpenFile }: {
  item: DeliveryGraphItem;
  highlighted: boolean;
  onOpenFile?: (path: string) => Promise<void>;
}) {
  const statusText = t('loopx.delivery.status.deferred');
  const firstUpstream = item.waitingOn[0];
  const extraUpstream = item.waitingOn.length - 1;
  return <li
    className={`gd-deferred-row${highlighted ? ' is-selected' : ''}`}
    data-group="deferred"
    data-item-id={item.key}
  >
    <details className="gs-check-text gd-item-details">
      <summary className="gd-deferred-summary">
        <span className="gd-card-main">
          <span className="gd-badges">
            <span className="gd-pill is-deferred">
              <IconPause size={11} />
              <span>{t('loopx.delivery.deferred')}</span>
            </span>
            {firstUpstream && (
              <span className="gd-pill is-waiting">
                {t('loopx.delivery.waitingOn', visualTruncate(firstUpstream.title, 20))}
                {extraUpstream > 0 ? ` ${t('loopx.delivery.moreDownstream', extraUpstream)}` : ''}
              </span>
            )}
          </span>
          <span className="gd-card-title-row">
            <span className="gd-card-title">{item.title}</span>
            {item.links.length > 0 && <LinkChips links={item.links} />}
          </span>
        </span>
        <IconChevron open size={15} />
      </summary>
      <ItemBody item={item} statusText={statusText} onOpenFile={onOpenFile} />
    </details>
  </li>;
}

function OtherRow({ item, highlighted, onOpenFile }: {
  item: DeliveryGraphItem;
  highlighted: boolean;
  onOpenFile?: (path: string) => Promise<void>;
}) {
  const statusText = statusLabelForItem(item);
  return <li
    className={`gs-check gd-plain-row${highlighted ? ' is-selected' : ''}`}
    data-group={item.group}
    data-item-id={item.key}
  >
    <details className="gs-check-text gd-item-details">
      <summary>
        <span className="gd-plain-summary">
          <span className={`gd-pill is-${item.group}`}>{statusText}</span>
          <span className="gd-plain-title">{item.title}</span>
          {item.links.length > 0 && <LinkChips links={item.links} />}
        </span>
        <IconChevron open size={15} />
      </summary>
      <ItemBody item={item} statusText={statusText} onOpenFile={onOpenFile} />
    </details>
  </li>;
}

function SpineBadgeIcon({ tone }: { tone: DeliveryGraphNode['tone'] }) {
  if (tone === 'completed') return <IconCheckCircle size={14} />;
  if (tone === 'failed') return <IconAlertTriangle size={14} />;
  if (tone === 'deferred') return <IconPause size={13} />;
  return <IconClock size={13} />;
}

export function GoalDeliveryGraph({ rows, data, detail }: GoalDeliveryGraphProps) {
  const actions = useContext(GoalItemActions);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const rawUid = useId();
  const markerPrefix = `gd-${rawUid.replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const flowMarkerId = `${markerPrefix}-arrow-flow`;
  const blockMarkerId = `${markerPrefix}-arrow-block`;
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [completedOpen, setCompletedOpen] = useState(false);

  const model = useMemo(
    () => compileDeliveryGraph({ rows, detail, tasks: data.executionTasks }),
    [rows, detail, data.executionTasks],
  );
  const { counts, ratio, graph, spine } = model;
  const nodeById = useMemo(() => new Map(graph.nodes.map(node => [node.id, node])), [graph.nodes]);
  const activeSelectedNodeId = selectedNodeId && nodeById.has(selectedNodeId) ? selectedNodeId : null;
  const selectedNode = activeSelectedNodeId ? nodeById.get(activeSelectedNodeId) ?? null : null;
  const highlightedIds = useMemo(
    () => new Set(selectedNode?.itemIds ?? []),
    [selectedNode],
  );

  const edgeEndpoints = useMemo(() => {
    const incoming = new Map<string, string[]>();
    const outgoing = new Map<string, string[]>();
    for (const edge of graph.edges) {
      const to = nodeById.get(edge.to);
      const from = nodeById.get(edge.from);
      if (!to || !from) continue;
      const inList = incoming.get(edge.to) ?? [];
      inList.push(edge.id);
      incoming.set(edge.to, inList);
      const outList = outgoing.get(edge.from) ?? [];
      outList.push(edge.id);
      outgoing.set(edge.from, outList);
    }
    const sortByOtherY = (edgeIds: string[], pick: 'from' | 'to') =>
      edgeIds.sort((aId, bId) => {
        const a = graph.edges.find(e => e.id === aId)!;
        const b = graph.edges.find(e => e.id === bId)!;
        const ay = nodeById.get(a[pick])?.y ?? 0;
        const by = nodeById.get(b[pick])?.y ?? 0;
        return ay - by;
      });
    for (const list of incoming.values()) sortByOtherY(list, 'from');
    for (const list of outgoing.values()) sortByOtherY(list, 'to');
    const coords = new Map<string, { y1: number; y2: number }>();
    for (const edge of graph.edges) {
      const from = nodeById.get(edge.from);
      const to = nodeById.get(edge.to);
      if (!from || !to) continue;
      const outList = outgoing.get(edge.from) ?? [edge.id];
      const inList = incoming.get(edge.to) ?? [edge.id];
      const outIdx = outList.indexOf(edge.id);
      const inIdx = inList.indexOf(edge.id);
      const y1 = outList.length <= 1
        ? from.y + from.h / 2
        : from.y + 12 + ((from.h - 24) * outIdx) / (outList.length - 1);
      const y2 = inList.length <= 1
        ? to.y + to.h / 2
        : to.y + 12 + ((to.h - 24) * inIdx) / (inList.length - 1);
      coords.set(edge.id, { y1, y2 });
    }
    return coords;
  }, [graph.edges, nodeById]);

  const onActivateNode = (node: DeliveryGraphNode) => {
    const next = activeSelectedNodeId === node.id ? null : node.id;
    setSelectedNodeId(next);
    if (next === null) return;
    if (node.targetLane === 'completed') setCompletedOpen(true);
    const container = rootRef.current;
    if (!container) return;
    const selector = node.itemIds.length === 1
      ? `[data-item-id="${escapeSelectorAttr(node.itemIds[0])}"]`
      : `[data-lane="${node.targetLane}"]`;
    const target = container.querySelector<HTMLElement>(selector);
    if (target) target.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' });
  };

  const onNodeKeyDown = (event: KeyboardEvent, node: DeliveryGraphNode) => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      onActivateNode(node);
    }
  };

  const coreRows = rows.filter(row => row.source === 'core');
  const coreDone = coreRows.filter(row => row.group === 'completed').length;
  const coreTotal = coreRows.length;
  const localDone = data.executionTasks?.completed ?? 0;
  const localTotal = data.executionTasks?.total ?? 0;
  const ratioText = coreTotal > 0 && localTotal > 0
    ? t('loopx.delivery.coreAndLocalRatio', coreDone, coreTotal, localDone, localTotal)
    : ratio.deferred > 0
      ? t('loopx.delivery.ratioDeferred', ratio.done, ratio.total, ratio.deferred)
      : t('loopx.delivery.ratio', ratio.done, ratio.total);

  const segments = [
    { key: 'completed', count: counts.completed, label: t('loopx.delivery.completedCount', counts.completed) },
    { key: 'inProgress', count: counts.inProgress, label: t('loopx.delivery.activeCount', counts.inProgress) },
    { key: 'attention', count: counts.attention, label: t('loopx.delivery.attentionCount', counts.attention) },
    { key: 'deferred', count: counts.deferred, label: t('loopx.delivery.deferredCount', counts.deferred) },
  ].filter(seg => seg.count > 0);

  return <div className="gd-root" ref={rootRef}>
    <div className="gs-between gd-header">
      <h3 className="gs-title">{t(data.mountedVerifyTree ? 'loopx.delivery.results' : 'loopx.delivery.title')}</h3>
      {ratio.total > 0 && (
        <span
          className={`gd-ratio-pill${ratio.deferred > 0 ? ' has-deferred' : ''}`}
          data-testid="delivery-ratio-pill"
          data-core-ratio={coreTotal > 0 ? `${coreDone}/${coreTotal}` : undefined}
          data-dispatch-ratio={localTotal > 0 ? `${localDone}/${localTotal}` : undefined}
        >
          {ratioText}
        </span>
      )}
    </div>

    {counts.total > 0 && (
      <div className="gd-progress-wrap">
        <div
          className="gd-bar"
          role="img"
          aria-label={t('loopx.delivery.barLabel', counts.completed, counts.attention, counts.inProgress, counts.deferred, counts.total)}
          data-testid="delivery-progress-bar"
        >
          {segments.map(seg => (
            <span
              key={seg.key}
              className={`gd-bar-seg is-${seg.key}`}
              style={{ flexGrow: seg.count }}
              data-seg={seg.key}
              data-count={seg.count}
            />
          ))}
        </div>
        <div className="gd-legend" aria-hidden="true">
          {segments.map(seg => (
            <span key={seg.key} className={`gd-legend-item is-${seg.key}`}>
              <i className="gd-legend-dot" />
              <span>{seg.label}</span>
            </span>
          ))}
        </div>
      </div>
    )}

    {graph.nodes.length > 0 && (
      <div className="gd-graph-shell">
        {/* Desktop SVG Causal Progress Graph (>=640px) */}
        <div className="gd-svg-wrap" data-testid="delivery-causal-svg">
          <svg
            className="gd-svg"
            viewBox={`0 0 ${graph.width} ${graph.height}`}
            role="group"
            aria-label={t('loopx.delivery.graphLabel')}
          >
            <defs>
              <marker id={flowMarkerId} viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 1 1.5 L 7 4 L 1 6.5 z" className="gd-marker-flow" />
              </marker>
              <marker id={blockMarkerId} viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 1 1.5 L 7 4 L 1 6.5 z" className="gd-marker-block" />
              </marker>
            </defs>

            {graph.edges.map(edge => {
              const from = nodeById.get(edge.from);
              const to = nodeById.get(edge.to);
              if (!from || !to) return null;
              const isRelated = activeSelectedNodeId !== null && (edge.from === activeSelectedNodeId || edge.to === activeSelectedNodeId);
              const pts = edgeEndpoints.get(edge.id);
              const markerId = edge.kind === 'causal_block' ? blockMarkerId : flowMarkerId;
              return (
                <path
                  key={edge.id}
                  d={edgePath(from, to, pts?.y1, pts?.y2)}
                  className={`gd-edge is-${edge.kind}${edge.dashed ? ' is-dashed' : ''}${isRelated ? ' is-active' : ''}`}
                  fill="none"
                  markerEnd={`url(#${markerId})`}
                />
              );
            })}

            {graph.nodes.map(node => {
              const rawTitle = nodeTitleText(node);
              const maxUnits = Math.max(10, Math.floor((node.w - 28) / 7.2));
              const displayTitle = visualTruncate(rawTitle, maxUnits);
              const meta = nodeMetaText(node);
              const selected = activeSelectedNodeId === node.id;
              return (
                <g
                  key={node.id}
                  className={`gd-node is-${node.tone}${node.kind === 'deferred' || node.kind === 'deferred_cluster' ? ' is-dashed' : ''}${selected ? ' is-selected' : ''}`}
                  data-node-id={node.id}
                  data-node-kind={node.kind}
                  role="button"
                  tabIndex={0}
                  aria-pressed={selected}
                  aria-label={meta ? `${rawTitle} · ${meta}` : rawTitle}
                  onClick={() => onActivateNode(node)}
                  onKeyDown={event => onNodeKeyDown(event, node)}
                >
                  <title>{meta ? `${rawTitle} — ${meta}` : rawTitle}</title>
                  <rect className="gd-node-box" x={node.x} y={node.y} width={node.w} height={node.h} rx={10} />
                  <rect className="gd-node-rail" x={node.x} y={node.y + 8} width={3} height={node.h - 16} rx={1.5} />
                  <text className="gd-node-title" x={node.x + 12} y={meta ? node.y + 23 : node.y + node.h / 2 + 4}>
                    {displayTitle}
                  </text>
                  {meta && (
                    <text className="gd-node-meta" x={node.x + 12} y={node.y + 40}>
                      {visualTruncate(meta, maxUnits + 2)}
                    </text>
                  )}
                </g>
              );
            })}
          </svg>
          {graph.edges.length > 0 && (
            <div className="gd-edge-legend" aria-hidden="true">
              <span><i className="gd-line-sample is-solid" />{t('loopx.delivery.legendFlow')}</span>
              <span><i className="gd-line-sample is-dashed" />{t('loopx.delivery.legendBlocked')}</span>
            </div>
          )}
        </div>

        {/* Phone Vertical Causal Spine (<640px) */}
        <ol className="gd-spine" data-testid="delivery-causal-spine" aria-label={t('loopx.delivery.graphLabel')}>
          {spine.map(({ node, children }) => {
            const title = nodeTitleText(node);
            const meta = nodeMetaText(node);
            const selected = activeSelectedNodeId === node.id;
            return (
              <li key={node.id} className={`gd-spine-entry is-${node.tone}`}>
                <button
                  type="button"
                  className={`gd-spine-node is-${node.tone}${node.kind === 'deferred' || node.kind === 'deferred_cluster' ? ' is-dashed' : ''}${selected ? ' is-selected' : ''}`}
                  aria-pressed={selected}
                  onClick={() => onActivateNode(node)}
                >
                  <span className="gd-spine-icon" aria-hidden="true"><SpineBadgeIcon tone={node.tone} /></span>
                  <span className="gd-spine-copy">
                    <span className="gd-spine-title">{title}</span>
                    {meta && <span className="gd-spine-meta">{meta}</span>}
                  </span>
                </button>
                {children.length > 0 && (
                  <ul className="gd-spine-children">
                    {children.map(child => {
                      const childTitle = nodeTitleText(child);
                      const childMeta = nodeMetaText(child);
                      return (
                        <li key={child.id}>
                          <button
                            type="button"
                            className={`gd-spine-child is-${child.tone}${activeSelectedNodeId === child.id ? ' is-selected' : ''}`}
                            aria-pressed={activeSelectedNodeId === child.id}
                            onClick={() => onActivateNode(child)}
                          >
                            <IconPause size={11} />
                            <span className="gd-spine-title">{childTitle}</span>
                            {childMeta && <span className="gd-spine-meta">{childMeta}</span>}
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </li>
            );
          })}
        </ol>
      </div>
    )}

    {data.executionTasks && data.executionTasks.total > data.executionTasks.items.length && (
      <p className="gs-meta">{t('loopx.delivery.recent', data.executionTasks.items.length)}</p>
    )}

    {model.blockingItems.length > 0 && (
      <div className="gd-lane" data-lane="blocking">
        <h4 className="gd-lane-head is-attention">{t('loopx.delivery.actionLane')} · {model.blockingItems.length}</h4>
        <ul className="gd-lane-list">
          {model.blockingItems.map(item => (
            <BlockingCard key={item.key} item={item} highlighted={highlightedIds.has(item.key)} onOpenFile={actions?.openFile} />
          ))}
        </ul>
      </div>
    )}

    {model.prReviewItems.length > 0 && (
      <div className="gd-lane" data-lane="pr">
        <h4 className="gd-lane-head is-active">{t('loopx.delivery.prLane')} · {model.prReviewItems.length}</h4>
        <ul className="gd-lane-list gd-pr-list">
          {model.prReviewItems.map(item => (
            <PrChipRow key={item.key} item={item} highlighted={highlightedIds.has(item.key)} onOpenFile={actions?.openFile} />
          ))}
        </ul>
      </div>
    )}

    {model.deferredItems.length > 0 && (
      <div className="gd-lane" data-lane="deferred">
        <h4 className="gd-lane-head is-deferred">{t('loopx.delivery.deferredLane')} · {model.deferredItems.length}</h4>
        <ul className="gd-lane-list">
          {model.deferredItems.map(item => (
            <DeferredRow key={item.key} item={item} highlighted={highlightedIds.has(item.key)} onOpenFile={actions?.openFile} />
          ))}
        </ul>
      </div>
    )}

    {model.otherOpenItems.length > 0 && (
      <div className="gd-lane" data-lane="other">
        <h4 className="gd-lane-head">{t('loopx.delivery.otherLane')} · {model.otherOpenItems.length}</h4>
        <ul className="gs-checks gd-plain-list">
          {model.otherOpenItems.map(item => (
            <OtherRow key={item.key} item={item} highlighted={highlightedIds.has(item.key)} onOpenFile={actions?.openFile} />
          ))}
        </ul>
      </div>
    )}

    {model.completedItems.length > 0 && (
      <details
        className="gd-completed-details"
        data-lane="completed"
        data-group="completed"
        data-testid="delivery-completed-pills"
        open={completedOpen}
        onToggle={event => setCompletedOpen((event.currentTarget as HTMLDetailsElement).open)}
      >
        <summary className="gd-completed-summary">
          <span className="gd-completed-mark" aria-hidden="true"><IconCheckCircle size={14} /></span>
          <span>{t('loopx.tasks.state.done')} · {model.completedItems.length}</span>
          <IconChevron open size={15} />
        </summary>
        <ul className="gd-completed-pills">
          {model.completedItems.map(item => {
            const highlighted = highlightedIds.has(item.key);
            return (
              <li
                key={item.key}
                className={`gd-completed-pill-item${highlighted ? ' is-selected' : ''}`}
                data-item-id={item.key}
              >
                <details className="gd-completed-pill-details">
                  <summary className="gd-completed-pill">
                    <IconCheckCircle size={12} />
                    <span className="gd-completed-pill-text">{item.title}</span>
                  </summary>
                  <ItemBody item={item} statusText={t('loopx.delivery.status.completed')} onOpenFile={actions?.openFile} />
                </details>
              </li>
            );
          })}
        </ul>
      </details>
    )}
  </div>;
}
