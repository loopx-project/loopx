/**
 * Lossless fragmentation for interface-budgeted project-agent handoffs.
 *
 * Single TypeScript policy owner for deterministic fragmentation, fenced code
 * block balancing, continuation wrapping, SHA-256 hash-chain envelopes, and
 * strict reassembly/tamper validation.
 */

import { projectAgentPacket } from "./project_agent_packet.ts";
import { createHash } from "node:crypto";

import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { requireJsonObject } from "../runtime_decode.ts";

export const SHARD_FORMAT_VERSION = "1";
export const ENVELOPE_PREFIX = "<!--loopx-handoff ";
export const ENVELOPE_RE =
  /^<!--loopx-handoff v=(?<v>[0-9]+) id=(?<id>[0-9a-f]{16}) i=(?<i>[0-9]+) n=(?<n>[0-9]+) c=(?<c>[0-9a-f]{16}) p=(?<p>-|[0-9a-f]{16}) d=(?<d>[0-9a-f]{64})-->$/;
export const SHARD_TITLE_PREFIXES: readonly string[] = [
  "【交接分片 ",
  "【给项目 Agent · 交接分片 ",
];

export const LINE_CONTINUATION_MARKER = "@@loopx-handoff:cont@@";
export const FENCE_OPEN_MARKER = "# loopx-handoff:fence-open";
export const FENCE_RESUME_MARKER = "# loopx-handoff:fence-resume";

export const ENVELOPE_CHAR_RESERVE = 200;
export const MANIFEST_SCHEMA_VERSION = "project_agent_handoff_shard_v1";

export const DEFAULT_MAX_LINES = 16;
export const DEFAULT_MAX_CHARS = 1800;

const SURROGATE_RE = /[\uD800-\uDFFF]/;

export class HandoffShardPolicyError extends Error {
  readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.name = "HandoffShardPolicyError";
    this.code = code;
  }
}

export interface HandoffShard {
  readonly set_id: string;
  readonly index: number;
  readonly total: number;
  readonly payload: string;
  readonly chunk_hash: string;
  readonly prev_hash: string | null;
  readonly digest_hex: string;
}

export interface HandoffShardManifestEntry {
  readonly index: number;
  readonly line_count: number;
  readonly char_count: number;
}

export interface HandoffShardManifest {
  readonly schema_version: string;
  readonly set_id: string;
  readonly total: number;
  readonly original_line_count: number;
  readonly original_char_count: number;
  readonly shards: readonly HandoffShardManifestEntry[];
}

interface FenceUnit {
  readonly kind: "fence";
  readonly opener: string;
  readonly content: readonly string[];
}

interface LineUnit {
  readonly kind: "line";
  readonly text: string;
}

type HandoffUnit = FenceUnit | LineUnit;

export function codePointLength(text: string): number {
  if (!SURROGATE_RE.test(text)) {
    return text.length;
  }
  let count = 0;
  for (const _char of text) {
    count += 1;
  }
  return count;
}

export function sha256Hex(text: string): string {
  return createHash("sha256").update(text, "utf8").digest("hex");
}

function startsWithShardTitlePrefix(line: string): boolean {
  const trimmed = line.trimStart();
  return SHARD_TITLE_PREFIXES.some((prefix) => trimmed.startsWith(prefix));
}

function formatIndexList(indices: readonly number[]): string {
  return `[${indices.join(", ")}]`;
}

function budgetLimits(
  maxLines: number | null | undefined,
  maxChars: number | null | undefined,
): readonly [number, number] {
  const lineLimit = maxLines === null || maxLines === undefined
    ? DEFAULT_MAX_LINES
    : Math.trunc(maxLines);
  const charLimit = maxChars === null || maxChars === undefined
    ? DEFAULT_MAX_CHARS
    : Math.trunc(maxChars);
  if (
    !Number.isSafeInteger(lineLimit)
    || !Number.isSafeInteger(charLimit)
    || lineLimit < 2
    || charLimit <= ENVELOPE_CHAR_RESERVE + 32
  ) {
    throw new HandoffShardPolicyError(
      "budget",
      `handoff shard budget too small: max_lines=${lineLimit}, max_chars=${charLimit}`,
    );
  }
  return [lineLimit, charLimit];
}

export function formatEnvelopeLine(params: {
  readonly set_id: string;
  readonly index: number;
  readonly total: number;
  readonly chunk_hash: string;
  readonly prev_hash: string | null;
  readonly digest_hex: string;
}): string {
  const prevField = params.prev_hash ?? "-";
  return (
    `${ENVELOPE_PREFIX}v=${SHARD_FORMAT_VERSION} id=${params.set_id} `
    + `i=${params.index} n=${params.total} c=${params.chunk_hash} `
    + `p=${prevField} d=${params.digest_hex}-->`
  );
}

function assertNoTransportMarkers(lines: readonly string[]): void {
  for (const line of lines) {
    if (
      line.startsWith(ENVELOPE_PREFIX)
      || line.startsWith(LINE_CONTINUATION_MARKER)
      || startsWithShardTitlePrefix(line)
    ) {
      throw new HandoffShardPolicyError(
        "reserved_marker",
        "handoff content contains a reserved loopx-handoff transport marker",
      );
    }
    if (line === FENCE_OPEN_MARKER || line === FENCE_RESUME_MARKER) {
      throw new HandoffShardPolicyError(
        "reserved_marker",
        "handoff content contains a reserved loopx-handoff fence marker",
      );
    }
  }
}

function parseUnits(lines: readonly string[]): HandoffUnit[] {
  const units: HandoffUnit[] = [];
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];
    if (line.startsWith("```")) {
      let closerIndex = -1;
      for (let candidate = index + 1; candidate < lines.length; candidate += 1) {
        if (lines[candidate] === "```") {
          closerIndex = candidate;
          break;
        }
      }
      if (closerIndex === -1) {
        throw new HandoffShardPolicyError(
          "structure",
          "cannot fragment handoff with an unterminated fenced code block",
        );
      }
      units.push({
        kind: "fence",
        opener: line,
        content: lines.slice(index + 1, closerIndex),
      });
      index = closerIndex + 1;
    } else {
      units.push({ kind: "line", text: line });
      index += 1;
    }
  }
  return units;
}

class ShardPacker {
  readonly payloadMaxLines: number;
  readonly payloadMaxChars: number;
  readonly shards: string[][];
  current: string[];
  currentChars: number;
  fenceActive: boolean;
  fenceOpener: string;
  fenceOpenerLen: number;

  constructor(maxLines: number, maxChars: number) {
    this.payloadMaxLines = maxLines - 1;
    this.payloadMaxChars = maxChars - ENVELOPE_CHAR_RESERVE;
    this.shards = [];
    this.current = [];
    this.currentChars = 0;
    this.fenceActive = false;
    this.fenceOpener = "";
    this.fenceOpenerLen = 0;
  }

  private reservedLines(): number {
    return this.fenceActive ? 2 : 0;
  }

  private reservedChars(): number {
    if (!this.fenceActive) {
      return 0;
    }
    return FENCE_OPEN_MARKER.length + 1 + 3;
  }

  private fits(physicalLineLen: number): boolean {
    if (this.current.length + 1 + this.reservedLines() > this.payloadMaxLines) {
      return false;
    }
    const added = physicalLineLen + (this.current.length > 0 ? 1 : 0);
    return this.currentChars + added + this.reservedChars() <= this.payloadMaxChars;
  }

  private pushLine(line: string, lineLen: number): void {
    this.currentChars += (this.current.length > 0 ? 1 : 0) + lineLen;
    this.current.push(line);
  }

  private flush(): void {
    if (this.current.length === 0) {
      return;
    }
    if (this.fenceActive) {
      this.pushLine(FENCE_OPEN_MARKER, FENCE_OPEN_MARKER.length);
      this.pushLine("```", 3);
    }
    this.shards.push(this.current);
    this.current = [];
    this.currentChars = 0;
  }

  private beginResume(): void {
    this.pushLine(this.fenceOpener, this.fenceOpenerLen);
    this.pushLine(FENCE_RESUME_MARKER, FENCE_RESUME_MARKER.length);
  }

  place(physicalLine: string, inFence: boolean, physicalLineLen: number): void {
    if (this.fits(physicalLineLen)) {
      this.pushLine(physicalLine, physicalLineLen);
      return;
    }
    this.flush();
    if (inFence && this.fenceActive) {
      this.beginResume();
    }
    if (!this.fits(physicalLineLen)) {
      throw new HandoffShardPolicyError(
        "structure",
        "handoff line cannot fit into a single shard payload budget",
      );
    }
    this.pushLine(physicalLine, physicalLineLen);
  }

  private prepareWidth(continuation: boolean): number {
    const prefixLen = continuation ? LINE_CONTINUATION_MARKER.length : 0;
    const roomNow = (): number => {
      const used = this.currentChars + (this.current.length > 0 ? 1 : 0);
      return this.payloadMaxChars - used - this.reservedChars() - prefixLen;
    };
    const slotNow = (): boolean =>
      this.current.length + 1 + this.reservedLines() <= this.payloadMaxLines;

    if (!slotNow() || roomNow() <= 0) {
      this.flush();
      if (this.fenceActive) {
        this.beginResume();
      }
    }
    const width = roomNow();
    if (width <= 0) {
      throw new HandoffShardPolicyError(
        "structure",
        "handoff line cannot fit into a single shard payload budget",
      );
    }
    return width;
  }

  emitLine(line: string): void {
    if (line === "") {
      this.place("", this.fenceActive, 0);
      return;
    }
    if (!SURROGATE_RE.test(line)) {
      let offset = 0;
      let continuation = false;
      while (offset < line.length) {
        const width = this.prepareWidth(continuation);
        const remaining = line.length - offset;
        let cut = Math.min(width, remaining);
        if (cut < remaining) {
          const window = line.slice(offset, offset + cut);
          const breakAt = Math.max(window.lastIndexOf(" "), window.lastIndexOf("\t"));
          if (breakAt >= Math.floor(cut / 2)) {
            cut = breakAt + 1;
          }
        }
        const chunk = line.slice(offset, offset + cut);
        offset += cut;
        const physical = continuation ? LINE_CONTINUATION_MARKER + chunk : chunk;
        const physicalLen = (continuation ? LINE_CONTINUATION_MARKER.length : 0) + cut;
        this.place(physical, this.fenceActive, physicalLen);
        continuation = true;
      }
      return;
    }

    const chars = Array.from(line);
    let offset = 0;
    let continuation = false;
    while (offset < chars.length) {
      const width = this.prepareWidth(continuation);
      const remaining = chars.length - offset;
      let cut = Math.min(width, remaining);
      if (cut < remaining) {
        let breakAt = -1;
        for (let idx = offset + cut - 1; idx >= offset; idx -= 1) {
          const ch = chars[idx];
          if (ch === " " || ch === "\t") {
            breakAt = idx - offset;
            break;
          }
        }
        if (breakAt >= Math.floor(cut / 2)) {
          cut = breakAt + 1;
        }
      }
      const chunk = chars.slice(offset, offset + cut).join("");
      offset += cut;
      const physical = continuation ? LINE_CONTINUATION_MARKER + chunk : chunk;
      const physicalLen = (continuation ? LINE_CONTINUATION_MARKER.length : 0) + cut;
      this.place(physical, this.fenceActive, physicalLen);
      continuation = true;
    }
  }

  emitFence(fence: FenceUnit): void {
    const openerLen = codePointLength(fence.opener);
    const usedChars = this.currentChars + (this.current.length > 0 ? 1 : 0);
    const framingChars = FENCE_OPEN_MARKER.length + 1 + 3;
    const needsLines = this.current.length + 1 + 2 <= this.payloadMaxLines;
    const needsChars = usedChars + openerLen + framingChars <= this.payloadMaxChars;
    if (this.current.length > 0 && !(needsLines && needsChars)) {
      this.flush();
    }
    this.pushLine(fence.opener, openerLen);
    this.fenceActive = true;
    this.fenceOpener = fence.opener;
    this.fenceOpenerLen = openerLen;
    for (const contentLine of fence.content) {
      this.emitLine(contentLine);
    }
    this.place("```", true, 3);
    this.fenceActive = false;
  }

  finish(): string[] {
    if (this.fenceActive) {
      throw new HandoffShardPolicyError(
        "structure",
        "unterminated fence while finishing shards",
      );
    }
    this.flush();
    return this.shards.map((lines) => lines.join("\n"));
  }
}

export function splitHandoffText(
  text: unknown,
  options?: { readonly max_lines?: number | null; readonly max_chars?: number | null },
): string[] {
  if (typeof text !== "string") {
    throw new HandoffShardPolicyError("input", "handoff text must be a string");
  }
  if (text.endsWith("\n")) {
    throw new HandoffShardPolicyError("input", "handoff text must not end with a newline");
  }
  const [lineLimit, charLimit] = budgetLimits(options?.max_lines, options?.max_chars);
  const lines = text.split("\n");
  if (lines.length <= lineLimit && codePointLength(text) <= charLimit) {
    return [text];
  }

  assertNoTransportMarkers(lines);
  const units = parseUnits(lines);
  let maxOpenerLen = 0;
  for (const unit of units) {
    if (unit.kind === "fence") {
      const openerLen = codePointLength(unit.opener);
      if (openerLen > maxOpenerLen) {
        maxOpenerLen = openerLen;
      }
    }
  }
  if (maxOpenerLen > ENVELOPE_CHAR_RESERVE) {
    throw new HandoffShardPolicyError(
      "structure",
      "fence opener cannot fit shard framing budget",
    );
  }

  const packer = new ShardPacker(lineLimit, charLimit);
  for (const unit of units) {
    if (unit.kind === "fence") {
      packer.emitFence(unit);
    } else {
      packer.emitLine(unit.text);
    }
  }
  const payloads = packer.finish();
  if (payloads.length < 2) {
    throw new HandoffShardPolicyError(
      "structure",
      "overflow handoff produced no continuation shard",
    );
  }

  const digestHex = sha256Hex(text);
  const setId = digestHex.slice(0, 16);
  const total = payloads.length;
  const shards: string[] = [];
  let prevHash: string | null = null;
  for (let index = 0; index < total; index += 1) {
    const payload = payloads[index];
    const chunkHash = sha256Hex(payload).slice(0, 16);
    const envelope = formatEnvelopeLine({
      set_id: setId,
      index,
      total,
      chunk_hash: chunkHash,
      prev_hash: prevHash,
      digest_hex: digestHex,
    });
    const shard = `${envelope}\n${payload}`;
    if (shard.split("\n").length > lineLimit || codePointLength(shard) > charLimit) {
      throw new HandoffShardPolicyError(
        "structure",
        `generated shard ${index}/${total} exceeds the interface budget`,
      );
    }
    if (codePointLength(envelope) >= ENVELOPE_CHAR_RESERVE) {
      throw new HandoffShardPolicyError(
        "structure",
        "shard envelope exceeds reserved header budget",
      );
    }
    shards.push(shard);
    prevHash = chunkHash;
  }

  const restored = reassembleHandoffShards(shards);
  if (restored !== text) {
    throw new HandoffShardPolicyError("structure", "fragment encoder round-trip mismatch");
  }
  return shards;
}

export function parseHandoffShard(text: unknown): HandoffShard {
  if (typeof text !== "string" || text.length === 0) {
    throw new HandoffShardPolicyError("envelope", "handoff shard must be a non-empty string");
  }
  if (text.endsWith("\n")) {
    throw new HandoffShardPolicyError("envelope", "handoff shard must not end with a newline");
  }
  const newlineIndex = text.indexOf("\n");
  if (newlineIndex === -1) {
    throw new HandoffShardPolicyError(
      "envelope",
      "handoff shard needs an envelope line and payload",
    );
  }
  const firstLine = text.slice(0, newlineIndex);
  const payload = text.slice(newlineIndex + 1);
  if (payload.length === 0) {
    throw new HandoffShardPolicyError(
      "envelope",
      "handoff shard needs an envelope line and payload",
    );
  }
  const match = ENVELOPE_RE.exec(firstLine);
  if (match === null || match.groups === undefined) {
    throw new HandoffShardPolicyError("envelope", "malformed handoff shard envelope");
  }
  if (match.groups.v !== SHARD_FORMAT_VERSION) {
    throw new HandoffShardPolicyError(
      "envelope",
      "unsupported handoff shard format version",
    );
  }
  if (sha256Hex(payload).slice(0, 16) !== match.groups.c) {
    throw new HandoffShardPolicyError(
      "integrity",
      `handoff shard ${match.groups.i} payload checksum mismatch`,
    );
  }
  const digestHex = match.groups.d;
  const setId = match.groups.id;
  if (setId !== digestHex.slice(0, 16)) {
    throw new HandoffShardPolicyError(
      "envelope",
      "handoff shard set id does not bind content digest",
    );
  }
  const index = Number.parseInt(match.groups.i, 10);
  const total = Number.parseInt(match.groups.n, 10);
  if (!Number.isSafeInteger(index) || !Number.isSafeInteger(total)) {
    throw new HandoffShardPolicyError("envelope", "malformed handoff shard envelope");
  }
  const prevField = match.groups.p;
  return {
    set_id: setId,
    index,
    total,
    payload,
    chunk_hash: match.groups.c,
    prev_hash: prevField === "-" ? null : prevField,
    digest_hex: digestHex,
  };
}

function decodeFenceGroups(physical: readonly string[]): string[] {
  const logical: string[] = [];
  let pending: string[] | null = null;
  let index = 0;
  while (index < physical.length) {
    const line = physical[index];
    if (line.startsWith("```")) {
      let closerIndex = -1;
      for (let candidate = index + 1; candidate < physical.length; candidate += 1) {
        if (physical[candidate] === "```") {
          closerIndex = candidate;
          break;
        }
      }
      if (closerIndex === -1) {
        throw new HandoffShardPolicyError("structure", "unterminated fence in shard payload");
      }
      const content = physical.slice(index + 1, closerIndex);
      for (let pos = 1; pos < content.length - 1; pos += 1) {
        if (content[pos] === FENCE_OPEN_MARKER || content[pos] === FENCE_RESUME_MARKER) {
          throw new HandoffShardPolicyError(
            "structure",
            "fence transport marker at invalid position",
          );
        }
      }
      const startsResume = content.length > 0 && content[0] === FENCE_RESUME_MARKER;
      const endsOpen = content.length > 0 && content[content.length - 1] === FENCE_OPEN_MARKER;
      let inner = startsResume ? content.slice(1) : content.slice();
      if (endsOpen) {
        inner = inner.slice(0, -1);
      }
      if (startsResume) {
        if (pending === null) {
          throw new HandoffShardPolicyError(
            "structure",
            "fence resume marker without a preceding fence part",
          );
        }
        for (const item of inner) {
          pending.push(item);
        }
      } else {
        if (pending !== null) {
          throw new HandoffShardPolicyError(
            "structure",
            "fence continuation marker was not resumed",
          );
        }
        pending = inner;
      }
      if (!endsOpen) {
        logical.push(line);
        for (const item of pending) {
          logical.push(item);
        }
        logical.push("```");
        pending = null;
      }
      index = closerIndex + 1;
      continue;
    }
    if (line === FENCE_OPEN_MARKER || line === FENCE_RESUME_MARKER) {
      throw new HandoffShardPolicyError(
        "structure",
        "fence transport marker outside fenced block",
      );
    }
    if (pending !== null) {
      throw new HandoffShardPolicyError(
        "structure",
        "non-fence line interleaved with a split fenced block",
      );
    }
    logical.push(line);
    index += 1;
  }
  if (pending !== null) {
    throw new HandoffShardPolicyError(
      "structure",
      "fence open marker without a resume shard",
    );
  }

  const joined: string[] = [];
  for (const line of logical) {
    if (line.startsWith(LINE_CONTINUATION_MARKER)) {
      if (joined.length === 0 || joined[joined.length - 1].startsWith("```")) {
        throw new HandoffShardPolicyError(
          "structure",
          "line continuation marker without a preceding line part",
        );
      }
      joined[joined.length - 1] += line.slice(LINE_CONTINUATION_MARKER.length);
    } else {
      joined.push(line);
    }
  }
  return joined;
}

function decodeShards(shards: readonly HandoffShard[]): string {
  const setId = shards[0].set_id;
  let previousHash: string | null = null;
  for (const shard of shards) {
    if (shard.prev_hash !== previousHash) {
      const expectedLabel = previousHash ?? "-";
      throw new HandoffShardPolicyError(
        "out_of_order",
        `handoff shard ${shard.index} hash chain breaks `
          + `(expected p=${expectedLabel}, got ${shard.prev_hash ?? "-"})`,
      );
    }
    previousHash = shard.chunk_hash;
  }

  const physical = shards.map((shard) => shard.payload).join("\n").split("\n");
  const logical = decodeFenceGroups(physical);
  const restored = logical.join("\n");
  if (sha256Hex(restored) !== shards[0].digest_hex) {
    throw new HandoffShardPolicyError(
      "digest",
      `reassembled handoff fragment set ${setId} failed the full-content digest check`,
    );
  }
  return restored;
}

export function reassembleHandoffShards(shardTexts: readonly unknown[]): string {
  const parsed = shardTexts.map((text) => parseHandoffShard(text));
  if (parsed.length === 0) {
    throw new HandoffShardPolicyError("missing", "no handoff shards provided");
  }
  const first = parsed[0];
  for (let pos = 1; pos < parsed.length; pos += 1) {
    const candidate = parsed[pos];
    if (
      candidate.set_id !== first.set_id
      || candidate.total !== first.total
      || candidate.digest_hex !== first.digest_hex
    ) {
      throw new HandoffShardPolicyError(
        "set_mismatch",
        "handoff input mixes different fragment sets",
      );
    }
  }
  const arrival = parsed.map((shard) => shard.index);
  const total = first.total;
  if (arrival.some((idx) => idx < 0 || idx >= total)) {
    throw new HandoffShardPolicyError(
      "unexpected_index",
      `handoff import has shard indices outside 0..${total - 1}: ${formatIndexList(arrival)}`,
    );
  }
  const present = new Set(arrival);
  if (present.size !== arrival.length) {
    throw new HandoffShardPolicyError(
      "duplicate",
      `duplicate handoff shard index in import: ${formatIndexList(arrival)}`,
    );
  }
  if (parsed.length > total) {
    throw new HandoffShardPolicyError(
      "unexpected_index",
      `more handoff shards than declared total ${total}: ${formatIndexList(arrival)}`,
    );
  }
  if (parsed.length < total) {
    // Work scales with received input, never with an untrusted declared total.
    let firstMissing = parsed.length;
    for (let idx = 0; idx <= parsed.length; idx += 1) {
      if (!present.has(idx)) {
        firstMissing = idx;
        break;
      }
    }
    throw new HandoffShardPolicyError(
      "missing",
      `handoff fragment set ${first.set_id} missing shard index ${firstMissing}; `
        + `received ${parsed.length} of ${total}`,
    );
  }
  for (let pos = 1; pos < arrival.length; pos += 1) {
    if (arrival[pos] < arrival[pos - 1]) {
      throw new HandoffShardPolicyError(
        "out_of_order",
        `handoff shards arrived out of sequence: ${formatIndexList(arrival)}`,
      );
    }
  }
  return decodeShards(parsed);
}

export function extractHandoffShards(text: unknown): string[] {
  if (typeof text !== "string") {
    throw new HandoffShardPolicyError("envelope", "no handoff shard envelope found");
  }
  const lines = text.split("\n");
  const starts: number[] = [];
  for (let index = 0; index < lines.length; index += 1) {
    if (lines[index].startsWith(ENVELOPE_PREFIX)) {
      starts.push(index);
    }
  }
  if (starts.some((index) => !ENVELOPE_RE.test(lines[index]))) {
    throw new HandoffShardPolicyError(
      "envelope",
      "malformed handoff envelope; obtain the unchanged producer output",
    );
  }
  if (starts.length === 0) {
    throw new HandoffShardPolicyError("envelope", "no handoff shard envelope found");
  }
  const extracted: string[] = [];
  for (let position = 0; position < starts.length; position += 1) {
    const start = starts[position];
    const limit = position + 1 < starts.length ? starts[position + 1] : lines.length;
    let candidate: string | null = null;
    for (let end = limit; end > start; end -= 1) {
      const probe = lines.slice(start, end).join("\n");
      try {
        parseHandoffShard(probe);
      } catch (error) {
        if (error instanceof HandoffShardPolicyError) {
          continue;
        }
        throw error;
      }
      candidate = probe;
      break;
    }
    if (candidate === null) {
      throw new HandoffShardPolicyError(
        "integrity",
        `could not verify handoff shard starting at line ${start + 1}`,
      );
    }
    extracted.push(candidate);
  }
  return extracted;
}

function restoreHandoffStringResult(value: string): {
  readonly unchanged: boolean;
  readonly text: string;
} {
  const lines = value.split("\n");
  const envelopes = new Set<number>();
  const titles: number[] = [];
  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index];
    if (line.startsWith(ENVELOPE_PREFIX)) {
      envelopes.add(index);
    } else if (line.includes(ENVELOPE_PREFIX)) {
      throw new HandoffShardPolicyError(
        "envelope",
        "handoff shard envelope is not at the start of a line",
      );
    }
    if (startsWithShardTitlePrefix(line)) {
      titles.push(index);
    }
  }
  if (
    titles.length > 0
    && (titles.length !== envelopes.size || titles.some((index) => !envelopes.has(index + 1)))
  ) {
    throw new HandoffShardPolicyError(
      "envelope",
      "handoff fragment title is missing its verifiable envelope",
    );
  }
  if (envelopes.size > 0) {
    return {
      unchanged: false,
      text: reassembleHandoffShards(extractHandoffShards(value)),
    };
  }
  return { unchanged: true, text: value };
}

export function restoreHandoffText(value: unknown): string {
  if (typeof value === "string") {
    return restoreHandoffStringResult(value).text;
  }
  if (!Array.isArray(value)) {
    throw new HandoffShardPolicyError("input", "handoff input must be text or shards");
  }
  if (value.length === 0) {
    throw new HandoffShardPolicyError("missing", "no handoff text or shards provided");
  }
  const firstItem = value[0];
  if (typeof firstItem !== "string") {
    throw new HandoffShardPolicyError("envelope", "handoff shard must be a non-empty string");
  }
  const firstNewline = firstItem.indexOf("\n");
  const firstLine = firstNewline === -1 ? firstItem : firstItem.slice(0, firstNewline);
  if (ENVELOPE_RE.test(firstLine)) {
    return reassembleHandoffShards(value);
  }
  if (value.length === 1) {
    return firstItem;
  }
  throw new HandoffShardPolicyError(
    "envelope",
    "multiple handoff parts provided without shard envelopes",
  );
}

export function buildHandoffShardManifest(
  originalText: unknown,
  shardTexts: readonly unknown[],
): HandoffShardManifest {
  if (typeof originalText !== "string") {
    throw new HandoffShardPolicyError("input", "handoff text must be a string");
  }
  const parsed = shardTexts.map((text) => parseHandoffShard(text));
  if (parsed.length < 2) {
    throw new HandoffShardPolicyError("envelope", "manifest requires a fragmented handoff");
  }
  return {
    schema_version: MANIFEST_SCHEMA_VERSION,
    set_id: parsed[0].set_id,
    total: parsed[0].total,
    original_line_count: originalText.split("\n").length,
    original_char_count: codePointLength(originalText),
    shards: parsed.map((shard, pos) => {
      const shardText = shardTexts[pos] as string;
      return {
        index: shard.index,
        line_count: shardText.split("\n").length,
        char_count: codePointLength(shardText),
      };
    }),
  };
}

export function renderHandoffTransport(
  text: unknown,
  shards: readonly unknown[],
): string {
  if (typeof text !== "string") {
    throw new HandoffShardPolicyError("input", "handoff text must be a string");
  }
  if (shards.length === 0) {
    return text;
  }
  return shards
    .map((shard, index) => {
      if (typeof shard !== "string") {
        throw new HandoffShardPolicyError("input", "handoff fragments must be strings");
      }
      return (
        `【交接分片 ${index + 1}/${shards.length}；收齐后用 loopx handoff restore 校验；恢复不授予执行权限】\n${shard}`
      );
    })
    .join("\n\n");
}

function optionalNumber(value: unknown, label: string): number | null {
  if (value === undefined || value === null) {
    return null;
  }
  if (typeof value !== "number" || !Number.isFinite(value)) {
    throw new EffectRuntimeRequestError(`${label} must be a finite number or null`);
  }
  return value;
}

export function evaluateHandoffFragments(params: JsonObject): JsonObject {
  const request = requireJsonObject(params, "handoff.fragments.evaluate params");
  const operation = request.operation;
  if (typeof operation !== "string" || operation.length === 0) {
    throw new EffectRuntimeRequestError("handoff.fragments.evaluate operation is required");
  }
  try {
    switch (operation) {
      case "project_agent_packet": {
        const result = projectAgentPacket(request);
        const text = result.handoff.project_agent_handoff;
        const budget = requireJsonObject(request.budget, "handoff budget");
        const shards = splitHandoffText(text, {
          max_lines: optionalNumber(budget.max_lines, "max_lines"),
          max_chars: optionalNumber(budget.max_chars, "max_chars"),
        });
        if (shards.length > 1) {
          Object.assign(result.handoff, {
            project_agent_handoff_fragments: shards,
            handoff_fragment_manifest: buildHandoffShardManifest(text, shards),
          });
        }
        return { ok: true, ...result };
      }
      case "split_handoff_text": {
        const shards = splitHandoffText(request.text, {
          max_lines: optionalNumber(request.max_lines, "max_lines"),
          max_chars: optionalNumber(request.max_chars, "max_chars"),
        });
        if (shards.length === 1 && shards[0] === request.text) {
          return { ok: true, unchanged: true };
        }
        return { ok: true, unchanged: false, shards };
      }
      case "parse_handoff_shard": {
        const shard = parseHandoffShard(request.text);
        return {
          ok: true,
          shard: {
            set_id: shard.set_id,
            index: shard.index,
            total: shard.total,
            payload: shard.payload,
            chunk_hash: shard.chunk_hash,
            prev_hash: shard.prev_hash,
            digest_hex: shard.digest_hex,
          },
        };
      }
      case "reassemble_handoff_shards": {
        if (!Array.isArray(request.shard_texts)) {
          throw new EffectRuntimeRequestError("shard_texts must be an array");
        }
        return { ok: true, text: reassembleHandoffShards(request.shard_texts) };
      }
      case "restore_handoff_text": {
        if (typeof request.value === "string") {
          const restored = restoreHandoffStringResult(request.value);
          if (restored.unchanged) {
            return { ok: true, unchanged: true };
          }
          return { ok: true, unchanged: false, text: restored.text };
        }
        if (Array.isArray(request.value)) {
          return { ok: true, unchanged: false, text: restoreHandoffText(request.value) };
        }
        throw new EffectRuntimeRequestError("value must be a string or array of strings");
      }
      case "extract_handoff_shards": {
        return { ok: true, shards: extractHandoffShards(request.text) };
      }
      case "build_handoff_shard_manifest": {
        if (!Array.isArray(request.shard_texts)) {
          throw new EffectRuntimeRequestError("shard_texts must be an array");
        }
        const manifest = buildHandoffShardManifest(
          request.original_text,
          request.shard_texts,
        );
        return {
          ok: true,
          manifest: {
            schema_version: manifest.schema_version,
            set_id: manifest.set_id,
            total: manifest.total,
            original_line_count: manifest.original_line_count,
            original_char_count: manifest.original_char_count,
            shards: manifest.shards.map((entry) => ({
              index: entry.index,
              line_count: entry.line_count,
              char_count: entry.char_count,
            })),
          },
        };
      }
      case "render_handoff_transport": {
        if (!Array.isArray(request.shards)) {
          throw new EffectRuntimeRequestError("shards must be an array");
        }
        if (request.shards.length === 0) {
          if (typeof request.text !== "string") {
            throw new HandoffShardPolicyError("input", "handoff text must be a string");
          }
          return { ok: true, unchanged: true };
        }
        return {
          ok: true,
          unchanged: false,
          text: renderHandoffTransport(request.text, request.shards),
        };
      }
      case "envelope_line": {
        const setId = request.set_id;
        const index = request.index;
        const total = request.total;
        const chunkHash = request.chunk_hash;
        const prevHash = request.prev_hash;
        const digestHex = request.digest_hex;
        if (
          typeof setId !== "string"
          || typeof index !== "number"
          || !Number.isSafeInteger(index)
          || typeof total !== "number"
          || !Number.isSafeInteger(total)
          || typeof chunkHash !== "string"
          || (prevHash !== null && prevHash !== undefined && typeof prevHash !== "string")
          || typeof digestHex !== "string"
        ) {
          throw new EffectRuntimeRequestError("invalid envelope_line arguments");
        }
        return {
          ok: true,
          line: formatEnvelopeLine({
            set_id: setId,
            index,
            total,
            chunk_hash: chunkHash,
            prev_hash: prevHash ?? null,
            digest_hex: digestHex,
          }),
        };
      }
      default:
        throw new EffectRuntimeRequestError(
          `unsupported handoff.fragments.evaluate operation: ${operation}`,
        );
    }
  } catch (error) {
    if (error instanceof HandoffShardPolicyError) {
      return {
        ok: false,
        error_code: error.code,
        error_message: error.message,
      };
    }
    throw error;
  }
}
