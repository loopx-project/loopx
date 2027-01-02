import { progressText, type GoalSurfaceProgress } from './adapters/loopx/goal-progress.js';
import {
  parseAcceptanceTree, parseMountedVerifyTree,
  type AcceptanceTreeView, type MountedVerifyTreeView, type TreeReader,
} from './adapters/loopx/acceptance-tree.js';

export type GoalSurfaceAcceptanceTree = Readonly<AcceptanceTreeView>;
export type GoalSurfaceMountedVerifyTree = Readonly<MountedVerifyTreeView>;

export const treeLimits = Object.freeze({ gates: 64, metrics: 8, history: 64, packs: 16, suites: 128, items: 64, text: 512 });

const record = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);

// Reject local paths even in display metadata. Pack-relative suite paths remain useful for colliding IDs.
export const safeTreeText = (v: unknown): v is string => typeof v === 'string'
  && !/(?:^|[\s"'([{=:,，：])(?:[/\\]|[a-z]:[/\\])|file:\/\//i.test(v);

const surfaceReader: TreeReader = {
  text: value => safeTreeText(value) && value.trim() ? value.slice(0, treeLimits.text) : null,
  list(value, field) {
    if (!Array.isArray(value)) return [];
    if (field === 'history') return value.slice(-treeLimits.history);
    if (field === 'gates') {
      // Keep failures visible even in a compact card or a truncated tree.
      const failed: unknown[] = [], pending: unknown[] = [], passed: unknown[] = [];
      for (const gate of value) {
        if (!record(gate) || !safeTreeText(gate.id) || !gate.id.trim()) continue;
        const group = gate.verdict === 'failed' ? failed : gate.verdict === 'passed' ? passed : pending;
        if (group.length < treeLimits.gates) group.push(gate);
        if (failed.length === treeLimits.gates) break;
      }
      return [...failed, ...pending, ...passed].slice(0, treeLimits.gates);
    }
    return value.slice(0, treeLimits[field ?? 'items']);
  },
};

function parseGoalScopedTree(goalId: string, candidate: unknown): AcceptanceTreeView | null {
  if (!record(candidate)) return null;
  if (candidate.goal_id != null && candidate.goal_id !== goalId) return null;
  return parseAcceptanceTree(candidate, surfaceReader);
}

export function projectSurfaceTrees(goalId: string, detail: Record<string, unknown>) {
  const observation = record(detail.acceptance) && (!detail.acceptance.goal_id || detail.acceptance.goal_id === goalId)
    ? detail.acceptance : undefined;
  const contract = detail.goal_acceptance_contract;
  const fallback = observation?.goal_acceptance_contract;
  const primaryTree = parseGoalScopedTree(goalId, record(contract) ? contract.acceptance_tree : undefined);
  const fallbackTree = parseGoalScopedTree(goalId, record(fallback) ? fallback.acceptance_tree : undefined);
  const acceptanceTree = primaryTree && fallbackTree
    ? (fallbackTree.revision > primaryTree.revision ? fallbackTree : primaryTree)
    : (primaryTree ?? fallbackTree);
  const mountedVerifyTree = parseMountedVerifyTree(detail.mounted_verify_tree, surfaceReader);
  const guards = surfaceReader.list(observation?.guards ?? detail.guards).filter(record).map(row => ({
    reason: progressText(row.reason, 240), evidenceRequired: progressText(row.evidence_required, 240),
    todoId: progressText(row.todo_id, 120),
  })).filter(row => row.reason || row.evidenceRequired);
  const verifySummary: GoalSurfaceProgress['verifySummary'] = {
    packStatus: mountedVerifyTree ? 'attached' : detail.acceptanceRead ? 'absent' : 'unavailable',
    passedGates: acceptanceTree?.gates.filter(gate => gate.verdict === 'passed').length ?? 0,
    totalGates: acceptanceTree?.gates.length ?? 0,
    guards,
  };
  return {
    verifySummary,
    ...(acceptanceTree ? { acceptanceTree } : {}),
    ...(mountedVerifyTree ? { mountedVerifyTree } : {}),
  };
}

/** Tree widgets only accept their whole native projection, never layout-supplied data or controls. */
export function validTreeComponent(node: Record<string, unknown>): boolean {
  if (node.type !== 'AcceptanceTreeCard' && node.type !== 'VerifyTreeExplorer' && node.type !== 'DeliveryChecks') return true;
  const card = node.type === 'AcceptanceTreeCard';
  const key = card ? 'tree' : node.type === 'DeliveryChecks' ? 'checks' : 'mounted';
  const path = card ? '/acceptanceTree' : key === 'checks' ? '/deliveryChecks' : '/mountedVerifyTree';
  const props = node.props ?? {};
  if (!record(props)) return false;
  for (const fields of [node, props]) {
    for (const [name, value] of Object.entries(fields)) {
      if (fields === node && (name === 'id' || name === 'type' || name === 'props')) continue;
      if (name === 'compact' && card && typeof value === 'boolean') continue;
      if (name !== key || !record(value) || Object.keys(value).length !== 1
        || value.$bind !== path) return false;
    }
  }
  return Object.hasOwn(node, key) || Object.hasOwn(props, key);
}
