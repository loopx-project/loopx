/** Shared version graph for the read-only impact preview and confirmed rechecks. */
import {BARE_SHA256_PATTERN} from "../content_digest.ts";

export interface ArtifactRef {ref:string; sha256:string}
type Relation = 'uses' | 'revises' | 'responds_to';
export type Dependency = ArtifactRef & {operation_id:string; relation:Relation; state:'current' | 'unavailable'};
interface Adoption {consumer_operation_id:string; source_artifacts:ArtifactRef[]; state:'current' | 'unavailable'}
export interface Recheck {source:string; revision:string; consumer:string; binding:string}
export interface Delivery {operation_id: string; agent_id: string; status: string; todo_id?: string | null}
export type FlowNode = Delivery & {
  result?: ReturnType<typeof relationships> & {
    status: string; error: string | null; failedCheck: boolean;
    artifacts: {ref: string; text: string; sha256?: string}[];
    historical?: ArtifactRef[];
  };
};
export interface FlowLink {from:FlowNode; to:FlowNode; dependency:Dependency; adopted:boolean; current:boolean}

export function isArtifact(value: unknown): value is ArtifactRef {
  const item = value as ArtifactRef;
  return !!item && typeof item.ref === 'string' && !!item.ref && typeof item.sha256 === 'string'
    && BARE_SHA256_PATTERN.test(item.sha256);
}

function isDependency(d: Dependency) {
  return isArtifact(d) && typeof d.operation_id === 'string' && !!d.operation_id &&
    ['uses','revises','responds_to'].includes(d.relation) && ['current','unavailable'].includes(d.state);
}

export function relationships(data: Record<string, unknown>) {
  const deps = data.dependencies ?? [], adopted = data.adoptions ?? [];
  const use = data.current_use as {state?:string; reason?:string; blocking_operation_id?:string} | undefined;
  if (!Array.isArray(deps) || !deps.every(isDependency) || !Array.isArray(adopted) ||
      !adopted.every(a => a && typeof a.consumer_operation_id === 'string' && Array.isArray(a.source_artifacts)
        && a.source_artifacts.every(isArtifact) && ['current','unavailable'].includes(a.state)) ||
      ((deps.length || use) && use?.state !== 'current' && use?.state !== 'unavailable')) {
    throw new Error('Invalid dependency readback');
  }
  return {dependencies:deps as Dependency[], adoptions:adopted as Adoption[], use};
}

function exact(a: {ref:string;sha256?:string}, b:ArtifactRef) {
  return a.ref === b.ref && a.sha256 === b.sha256;
}

export function usable(node:FlowNode) {
  const r = node.result;
  return !!r && r.status === 'accepted' && !r.error && r.use?.state !== 'unavailable'
    && r.artifacts.length > 0 && r.artifacts.every(isArtifact) && r.dependencies.every(d=>d.state==='current');
}

// Links are sourced only from declared, versioned inputs. Never infer a link from names or time.
export function flowLinks(nodes:FlowNode[]): FlowLink[] {
  const byId = new Map(nodes.map(n=>[n.operation_id,n]));
  return nodes.flatMap(to => (to.result?.dependencies ?? []).flatMap(dependency => {
    const from = byId.get(dependency.operation_id);
    if (!from) return [];
    const current = usable(from) && dependency.state === 'current'
      && from.result!.artifacts.some(file=>exact(file,dependency));
    const adopted = current && usable(to) && dependency.relation === 'uses' && from.result!.adoptions.some(a =>
      a.state === 'current' && a.consumer_operation_id === to.operation_id && a.source_artifacts.some(f=>exact(f,dependency)));
    return [{from,to,dependency,adopted,current}];
  }));
}

export function downstream(links:FlowLink[], source:FlowNode, file?:ArtifactRef) {
  const affected = new Set<FlowNode>();
  const queue = [source];
  while (queue.length) {
    const n = queue.shift()!;
    for (const link of links) {
      if (link.from !== n || link.dependency.relation !== 'uses' || link.to === source || affected.has(link.to)) continue;
      if (n === source && file && !exact(link.dependency,file)) continue;
      affected.add(link.to);
      queue.push(link.to);
    }
  }
  return affected;
}

/** Keep multi-file deliveries in the impact graph, but never guess which report to revise. */
export function singleReport<T>(files: readonly T[]): T | undefined {
  return files.length === 1 ? files[0] : undefined;
}

export function transitions(nodes:FlowNode[], links:FlowLink[]) {
  return links.filter(l => l.dependency.relation === 'revises' && l.current && usable(l.to)
    && l.to.result!.artifacts.length === 1 && l.to.result!.artifacts[0].sha256 !== l.dependency.sha256)
    .flatMap(change => links.filter(l=>l.from===change.from && l.dependency.relation==='uses'
      && exact(l.dependency,change.dependency) && l.current && usable(l.to) && l.to!==change.to)
    .map(link => {
      const successor = nodes.find(node=>usable(node)
        && links.some(l=>l.current && l.from===change.to && l.to===node && l.dependency.relation==='uses')
        && links.some(l=>l.current && l.from===link.to && l.to===node && l.dependency.relation==='revises'));
      return {change, consumer:link.to, successor, report:singleReport(link.to.result!.artifacts)};
    }));
}

export function freshReviewTarget(
  target: {agent_id?: unknown; todo_id?: unknown},
  consumer: {agent_id?: unknown; todo_id?: unknown},
  deliveries: {todo_id?: unknown}[],
) {
  return typeof target.agent_id === "string" && target.agent_id === consumer.agent_id
    && typeof target.todo_id === "string" && !!target.todo_id && target.todo_id !== consumer.todo_id
    && !deliveries.some(d => d.todo_id === target.todo_id);
}
