/** Read status changes the opening only. Inbox receipts and work stay authoritative. */
import {REQUEST_CONTROL_SCHEMA} from "./request_control_contract.ts";
import {BARE_SHA256_PATTERN} from "../content_digest.ts";
import {canonicalAuthoritySha256} from "../coordination/authority_store_codec.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {type JsonObject, jsonObject, requireJsonObject} from "../runtime_decode.ts";

function messageVersion(section: string, row: JsonObject): string | null {
  if (typeof row.request_id !== "string" || !BARE_SHA256_PATTERN.test(row.request_id) || row.warnings != null) return null;
  if (section === "items") {
    const follow = jsonObject(row.receiver_followthrough);
    const control = jsonObject(row.request_control_view);
    if ((row.schema_version !== "loopx_manager_context_entry_v1" && row.schema_version !== "loopx_manager_context_entry_v2")
        || (row.inbox_state !== "pending" && row.inbox_state !== "awaiting_conclusion") || !jsonObject(row.brief)
        || !follow || follow.step === "recover_evidence" || row.return_replies != null
        || control?.active_reservation != null) return null;
    if (row.request_control_view != null) {
      // The scoped read can record its own observation after the row was
      // projected. Do not make the next Turn read that receipt as a revision.
      if (!control || control.schema_version !== REQUEST_CONTROL_SCHEMA
          || control.request_id !== row.request_id || control.revision !== row.request_revision
          || control.revision_digest !== row.request_revision_digest
          || control.assessment_readback === "unavailable"
          || !Number.isSafeInteger(control.control_version) || Number(control.control_version) < 0
          || !(control.read_readback === "recorded" && typeof control.read_at === "string"
            || control.read_readback === "not_recorded" && control.read_at === null)) return null;
      const {read_at, read_readback, control_version, ...content} = control;
      return canonicalAuthoritySha256([section, {...row, request_control_view: content}]);
    }
  } else if (section === "open_request_summaries") {
    if (row.step === "recover_evidence" || row.step === "reconcile_reservation"
        || (row.direction !== "outgoing" && row.direction !== "incoming")
        || (row.receipt_state !== "pending" && row.receipt_state !== "awaiting_conclusion" && row.receipt_state !== "settled"))
      return null;
  } else {
    // The capability rotates on each work Turn. A new result, even under
    // the same key, is always new. Retain the capability only in the source.
    // Native Quota also renders the same ephemeral fields into its CLI command.
    const {read_token, acknowledge_command, ...content} = row;
    if (acknowledge_command !== undefined && typeof acknowledge_command !== "string") return null;
    if (typeof row.text !== "string" || !row.text.trim()
        || row.result_key != null && (typeof row.result_key !== "string" || !row.result_key)
        || read_token !== undefined && (typeof read_token !== "string" || !BARE_SHA256_PATTERN.test(read_token))) return null;
    // A private work answer spells out the initial key omitted by previews.
    if (content.result_key === "conclusion") delete content.result_key;
    return canonicalAuthoritySha256([section, content]);
  }
  return canonicalAuthoritySha256([section, row]);
}

/** Called after all scoped cursors have been followed, before sharing page instructions.
 * Derive both views from the current rows. Page numbers never identify a message. */
export function planInboxAttention(params: JsonObject) {
  if (!Array.isArray(params.pages) || !params.pages.length || !Array.isArray(params.confirmed)
      || !params.confirmed.every(d => typeof d === "string" && BARE_SHA256_PATTERN.test(d))) {
    throw new EffectRuntimeRequestError("invalid Inbox read checkpoint");
  }
  const confirmed = new Set(params.confirmed);
  const versions = new Map<string, string>();
  const peerOffers = new Map<string, string>();
  const history: Array<{pointer: string} & JsonObject> = [];
  let pending = 0, awaiting = 0, returns = 0, repeated = false;
  const pages = params.pages.map((value, pageIndex): JsonObject => {
    const page = requireJsonObject(value, "Inbox page");
    const peers = page.peer_returns === undefined ? undefined : requireJsonObject(page.peer_returns, "peer returns");
    if (page.ok !== true || [page, peers, jsonObject(page.unfinished_delegations)].some(
      section => section && (section.unavailable_count || section.scan_complete === false))) {
      throw new EffectRuntimeRequestError("incomplete Inbox read");
    }
    const unread = (values: unknown, section: string) => {
      if (!Array.isArray(values)) throw new EffectRuntimeRequestError("invalid Inbox section");
      return values.filter((item, index) => {
        const row = requireJsonObject(item, "Inbox row");
        const version = messageVersion(section, row);
        if (!version) return true;
        const peer = section === "peer_returns";
        const key = JSON.stringify([section, row.request_id, peer ? row.result_key ?? "conclusion" : null]);
        const offer = JSON.stringify([row.read_token, row.acknowledge_command]);
        if (versions.has(key)) {
          if (versions.get(key) !== version || peer && peerOffers.get(key) !== offer)
            throw new EffectRuntimeRequestError("conflicting Inbox versions");
          // Another stream's cursor repeated the same opening. Keep the first
          // source pointer and count each visible version once.
          repeated = true;
          return false;
        }
        versions.set(key, version);
        if (peer) peerOffers.set(key, offer);
        if (!confirmed.has(version)) return true;
        if (peer) returns++;
        else if (section === "items" || row.direction === "incoming") {
          if ((row.inbox_state ?? row.receipt_state) === "pending") pending++;
          else awaiting++;
        }
        const purpose = jsonObject(row.brief)?.purpose ?? row.purpose;
        history.push({pointer: `/pages/${pageIndex}/${peer ? "peer_returns/items" : section}/${index}`,
          request_id: row.request_id, ...(peer ? {result_key: row.result_key ?? "conclusion"} : {}),
          ...(typeof purpose === "string" ? {purpose} : {}),
          ...(row.inbox_state ? {inbox_state: row.inbox_state} : {})});
        return false;
      });
    };
    return {...page, items: unread(page.items, "items"),
      ...(page.open_request_summaries !== undefined
        ? {open_request_summaries: unread(page.open_request_summaries, "open_request_summaries")} : {}),
      ...(peers ? {peer_returns: {...peers, items: unread(peers.items, "peer_returns")}} : {})};
  });
  const current = [...versions.values()].sort();
  const unreadCount = current.filter(version => !confirmed.has(version)).length;
  return {current, history, unread_count: unreadCount,
    earlier: {rows: history.length, pending, awaiting_conclusion: awaiting, peer_returns: returns},
    pages: history.length ? pages.filter((page, index) => !index || hasContent(page)).map(withAgendaPointer)
      : repeated ? pages : []};
}

// Drop only empty continuation envelopes. Never discard another stream or a
// future field alongside a previously read batch.
function hasContent(page: JsonObject): boolean {
  const peers = jsonObject(page.peer_returns);
  return (page.items as unknown[]).length > 0
    || Array.isArray(page.open_request_summaries) && page.open_request_summaries.length > 0
    || Boolean(peers && (Array.isArray(peers.items) && peers.items.length
      || Object.keys(peers).some(key => !["items", "next_cursor", "has_more"].includes(key))))
    || Object.keys(page).some(key => !["ok", "items", "peer_returns", "open_request_summaries",
      "next_cursor", "has_more", "instruction", "followthrough", "unavailable_count"].includes(key));
}

function withAgendaPointer(page: JsonObject, index: number): JsonObject {
  const agenda = jsonObject(page.unfinished_delegations);
  // Keep the existing attention lists and counts. Their larger directory is
  // always addressable in the same immutable source.
  if (index || !agenda || !Array.isArray(agenda.items) || !agenda.incoming_attention || !agenda.return_attention)
    return page;
  const {items, ...attention} = agenda;
  const compact = {...attention, items_pointer: "/pages/0/unfinished_delegations/items"};
  const {unfinished_delegations, ...envelope} = page;
  // An empty opening still owes the current agenda. It has no briefs to triage.
  if (!hasContent(envelope)) return {ok: true, items: [], unfinished_delegations: compact};
  return {...page, unfinished_delegations: compact};
}
