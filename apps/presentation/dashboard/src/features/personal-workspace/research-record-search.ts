import type {ExploreHistoryEvent, ExploreHistoryNode} from "../../../../../../loopx/control_plane/presentation/explore_history.ts";
import {
  searchResearchRecords,
  validResearchDate,
  validResearchDateRange,
  type ResearchDateRange,
  type ResearchRecordDisplay,
} from "../../../../../../loopx/control_plane/presentation/explore_record_query.ts";

export {searchResearchRecords, validResearchDate, validResearchDateRange};
export type {ResearchDateRange, ResearchRecordDisplay};

/** Local reading selection, fenced to the same Goal and physical source. It
 * carries no records, status judgment, source connection or execution grant. */
export type ResearchRecordsLocation = {
  open: boolean; query: string; status: string; expanded: string[]; focused?: string; limit: number;
  from?: string; to?: string;
};
export const defaultResearchRecordsLocation: ResearchRecordsLocation = {open: false, query: "", status: "", expanded: [], limit: 50};

export function readResearchRecordsLocation(search: URLSearchParams, scope: string): ResearchRecordsLocation {
  try {
    const entries = search.getAll("research_records");
    if (entries.length !== 1) return {...defaultResearchRecordsLocation};
    const value = JSON.parse(entries[0]!);
    if (!value || value.scope !== scope || typeof value.open !== "boolean" || typeof value.query !== "string"
        || typeof value.status !== "string" || !Array.isArray(value.expanded)
        || !value.expanded.every((id: unknown) => typeof id === "string" && id)
        || !Number.isSafeInteger(value.limit) || value.limit < 50) return {...defaultResearchRecordsLocation};
    if ((value.from !== undefined && !validResearchDate(value.from)) || (value.to !== undefined && !validResearchDate(value.to))) return {...defaultResearchRecordsLocation};
    return {...(value.from ? {from: value.from} : {}), ...(value.to ? {to: value.to} : {}),
      open: value.open, query: value.query, status: value.status, expanded: [...new Set<string>(value.expanded)],
      ...(typeof value.focused === "string" && value.focused ? {focused: value.focused} : {}), limit: value.limit};
  } catch {return {...defaultResearchRecordsLocation};}
}

export function writeResearchRecordsLocation(search: URLSearchParams, scope: string, value: ResearchRecordsLocation) {
  const next = new URLSearchParams(search);
  next.set("research_records", JSON.stringify({scope, ...value}));
  return next;
}

/** A node and its sole linked finding may describe the same research entry.
 * Multiple finding identities or conflicting runs leave the records separate.
 * Keep original records, including revisions, in their recorded order. */
export function researchRecordGroups(matches: readonly ExploreHistoryEvent[], nodes: readonly ExploreHistoryNode[]) {
  const linked = new Map<string, ExploreHistoryNode>();
  for (const node of nodes) {
    const members = [...node.revisions, ...node.findings];
    const findingIds = new Set(members.filter(event => event.event_kind === "finding").map(event => event.result_id));
    const runs = new Set(members.map(event => event.run_id).filter(Boolean));
    if (findingIds.size !== 1 || runs.size > 1) continue;
    for (const event of members) linked.set(event.event_id, node);
  }
  const groups = new Map<string, {id: string; node?: ExploreHistoryNode; events: ExploreHistoryEvent[]}>();
  for (const event of matches) {
    const node = linked.get(event.event_id);
    const id = node ? `node:${node.id}` : `event:${event.event_id}`;
    const group = groups.get(id);
    if (group) group.events.push(event);
    else groups.set(id, {id, node, events: [event]});
  }
  return [...groups.values()];
}
