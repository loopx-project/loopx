import type { LeadMode } from './manager';
import { freshReviewTarget, type FlowLink, type FlowNode } from '../../../../../../loopx/control_plane/collaboration/artifact_flow.ts';
export { downstream, flowLinks, isArtifact, relationships, transitions, usable,
  type ArtifactRef, type Delivery, type Dependency, type FlowLink, type FlowNode, type Recheck } from '../../../../../../loopx/control_plane/collaboration/artifact_flow.ts';

export function layout(nodes:FlowNode[], links:FlowLink[]) {
  const left = new Set(nodes);
  const columns: FlowNode[][] = [];
  while (left.size) {
    const layer = [...left].filter(n => !links.some(l => l.to===n && l.dependency.relation==='uses' && left.has(l.from)));
    if (!layer.length) return [...columns,[...left]];
    columns.push(layer.sort((a,b) => Number(links.some(l=>l.to===a && l.dependency.relation==='revises'))
      - Number(links.some(l=>l.to===b && l.dependency.relation==='revises'))));
    for (const n of layer) left.delete(n);
  }
  return columns;
}

export function targets(mode:LeadMode, consumer:FlowNode) {
  return mode.members.filter(m => freshReviewTarget(m, consumer, mode.deliveries));
}
