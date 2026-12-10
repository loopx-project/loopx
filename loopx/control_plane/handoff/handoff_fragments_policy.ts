import { createHash } from "node:crypto";
import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { requireJsonObject } from "../runtime_decode.ts";

export const SHARD_FORMAT_VERSION = "1";
export const ENVELOPE_PREFIX = "<!--loopx-handoff ";
export const SHARD_TITLE_PREFIXES: readonly string[] = [
  "【交接分片 ",
  "【给项目 Agent · 交接分片 ",
];
export const LINE_CONTINUATION_MARKER = "@@loopx-handoff:cont@@";
export const FENCE_OPEN_MARKER = "# loopx-handoff:fence-open";
export const FENCE_RESUME_MARKER = "# loopx-handoff:fence-resume";
export const ENVELOPE_CHAR_RESERVE = 200;
export const MANIFEST_SCHEMA_VERSION = "project_agent_handoff_shard_v1";

interface ParsedHandoffShard {
  readonly set_id: string;
  readonly index: number;
  readonly total: number;
  readonly payload: string;
  readonly chunk_hash: string;
  readonly prev_hash: string | null;
  readonly digest_hex: string;
}

interface FenceUnit {
  readonly kind: "fence";
  readonly opener: string;
  readonly content: string[];
}

interface LineUnit {
  readonly kind: "line";
  readonly text: string;
}

type HandoffUnit = FenceUnit | LineUnit;

function shardError(code: string, message: string): EffectRuntimeRequestError {
  return new EffectRuntimeRequestError(message, code);
}

function sha256Hex(text: string): string {
  return createHash("sha256").update(text, "utf8").digest("hex");
}

function cpLen(text: string): number {
  let count = 0;
  for (let i = 0; i < text.length; i++) {
    const code = text.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdbff && i + 1 < text.length) {
      const next = text.charCodeAt(i + 1);
      if (next >= 0xdc00 && next <= 0xdfff) i++;
    }
    count++;
  }
  return count;
}

function isDigits(value: string): boolean {
  if (!value) return false;
  for (let i = 0; i < value.length; i++) {
    const c = value.charCodeAt(i);
    if (c < 48 || c > 57) return false;
  }
  return true;
}

function isLowerHex(value: string, expectedLen: number): boolean {
  if (value.length !== expectedLen) return false;
  for (let i = 0; i < expectedLen; i++) {
    const c = value.charCodeAt(i);
    const digit = c >= 48 && c <= 57;
    const lower = c >= 97 && c <= 102;
    if (!digit && !lower) return false;
  }
  return true;
}

interface EnvelopeFields {
  readonly v: string;
  readonly id: string;
  readonly i: string;
  readonly n: string;
  readonly c: string;
  readonly p: string;
  readonly d: string;
}

function parseEnvelopeLine(line: string): EnvelopeFields | null {
  if (!line.startsWith(ENVELOPE_PREFIX) || !line.endsWith("-->")) return null;
  const body = line.slice(ENVELOPE_PREFIX.length, -3);
  const parts = body.split(" ");
  if (parts.length !== 7) return null;
  const [pv, pid, pi, pn, pc, pp, pd] = parts;
  if (
    !pv.startsWith("v=") ||
    !pid.startsWith("id=") ||
    !pi.startsWith("i=") ||
    !pn.startsWith("n=") ||
    !pc.startsWith("c=") ||
    !pp.startsWith("p=") ||
    !pd.startsWith("d=")
  ) {
    return null;
  }
  const v = pv.slice(2);
  const id = pid.slice(3);
  const i = pi.slice(2);
  const n = pn.slice(2);
  const c = pc.slice(2);
  const p = pp.slice(2);
  const d = pd.slice(2);
  if (
    !isDigits(v) ||
    !isLowerHex(id, 16) ||
    !isDigits(i) ||
    !isDigits(n) ||
    !isLowerHex(c, 16) ||
    !(p === "-" || isLowerHex(p, 16)) ||
    !isLowerHex(d, 64)
  ) {
    return null;
  }
  return { v, id, i, n, c, p, d };
}

function envelopeLine(options: {
  setId: string;
  index: number;
  total: number;
  chunkHash: string;
  prevHash: string | null;
  digestHex: string;
}): string {
  const prevField = options.prevHash ?? "-";
  return (
    `${ENVELOPE_PREFIX}v=${SHARD_FORMAT_VERSION} id=${options.setId} ` +
    `i=${options.index} n=${options.total} c=${options.chunkHash} p=${prevField} d=${options.digestHex}-->`
  );
}

function assertNoTransportMarkers(lines: readonly string[]): void {
  for (const line of lines) {
    const trimmedStart = line.trimStart();
    if (
      line.startsWith(ENVELOPE_PREFIX) ||
      line.startsWith(LINE_CONTINUATION_MARKER) ||
      SHARD_TITLE_PREFIXES.some((prefix) => trimmedStart.startsWith(prefix))
    ) {
      throw shardError(
        "reserved_marker",
        "handoff content contains a reserved loopx-handoff transport marker",
      );
    }
    if (line === FENCE_OPEN_MARKER || line === FENCE_RESUME_MARKER) {
      throw shardError(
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
      const closerIndex = lines.indexOf("```", index + 1);
      if (closerIndex === -1) {
        throw shardError(
          "structure",
          "cannot fragment handoff with an unterminated fenced code block",
        );
      }
      units.push({ kind: "fence", opener: line, content: lines.slice(index + 1, closerIndex) });
      index = closerIndex + 1;
    } else {
      units.push({ kind: "line", text: line });
      index += 1;
    }
  }
  return units;
}

class ShardPacker {
  private readonly payloadMaxLines: number;
  private readonly payloadMaxChars: number;
  private readonly shards: string[][] = [];
  private current: string[] = [];
  private fenceActive = false;
  private fenceOpener = "";

  constructor(maxLines: number, maxChars: number) {
    this.payloadMaxLines = maxLines - 1;
    this.payloadMaxChars = maxChars - ENVELOPE_CHAR_RESERVE;
  }

  private payloadLen(): number {
    if (this.current.length === 0) return 0;
    let total = this.current.length - 1;
    for (const line of this.current) total += cpLen(line);
    return total;
  }

  private reservedLines(): number {
    return this.fenceActive ? 2 : 0;
  }

  private reservedChars(): number {
    return this.fenceActive ? FENCE_OPEN_MARKER.length + 1 + 3 : 0;
  }

  private fits(physicalLine: string): boolean {
    if (this.current.length + 1 + this.reservedLines() > this.payloadMaxLines) return false;
    const added = cpLen(physicalLine) + (this.current.length > 0 ? 1 : 0);
    return this.payloadLen() + added + this.reservedChars() <= this.payloadMaxChars;
  }

  private flush(): void {
    if (this.current.length === 0) return;
    if (this.fenceActive) {
      this.current.push(FENCE_OPEN_MARKER, "```");
    }
    this.shards.push(this.current);
    this.current = [];
  }

  private beginResume(): void {
    this.current.push(this.fenceOpener, FENCE_RESUME_MARKER);
  }

  private place(physicalLine: string, inFence: boolean): void {
    if (this.fits(physicalLine)) {
      this.current.push(physicalLine);
      return;
    }
    this.flush();
    if (inFence && this.fenceActive) {
      this.beginResume();
    }
    if (!this.fits(physicalLine)) {
      throw shardError("structure", "handoff line cannot fit into a single shard payload budget");
    }
    this.current.push(physicalLine);
  }

  private prepareWidth(continuation: boolean): number {
    const prefixLen = continuation ? LINE_CONTINUATION_MARKER.length : 0;
    const roomNow = (): number => {
      const used = this.payloadLen() + (this.current.length > 0 ? 1 : 0);
      return this.payloadMaxChars - used - this.reservedChars() - prefixLen;
    };
    const slotNow = (): boolean =>
      this.current.length + 1 + this.reservedLines() <= this.payloadMaxLines;

    if (!slotNow() || roomNow() <= 0) {
      this.flush();
      if (this.fenceActive) this.beginResume();
    }
    const width = roomNow();
    if (width <= 0) {
      throw shardError("structure", "handoff line cannot fit into a single shard payload budget");
    }
    return width;
  }

  emitLine(line: string): void {
    if (line === "") {
      this.place("", this.fenceActive);
      return;
    }
    let rest = Array.from(line);
    let continuation = false;
    while (rest.length > 0) {
      const width = this.prepareWidth(continuation);
      let cut = Math.min(width, rest.length);
      if (cut < rest.length) {
        let breakAt = -1;
        for (let i = cut - 1; i >= 0; i--) {
          if (rest[i] === " " || rest[i] === "\t") {
            breakAt = i;
            break;
          }
        }
        if (breakAt >= Math.floor(cut / 2)) {
          cut = breakAt + 1;
        }
      }
      const chunk = rest.slice(0, cut).join("");
      rest = rest.slice(cut);
      const physical = continuation ? LINE_CONTINUATION_MARKER + chunk : chunk;
      this.place(physical, this.fenceActive);
      continuation = true;
    }
  }

  emitFence(fence: FenceUnit): void {
    const usedChars = this.payloadLen() + (this.current.length > 0 ? 1 : 0);
    const framingChars = FENCE_OPEN_MARKER.length + 1 + 3;
    const needsLines = this.current.length + 1 + 2 <= this.payloadMaxLines;
    const needsChars = usedChars + cpLen(fence.opener) + framingChars <= this.payloadMaxChars;
    if (this.current.length > 0 && !(needsLines && needsChars)) {
      this.flush();
    }
    this.current.push(fence.opener);
    this.fenceActive = true;
    this.fenceOpener = fence.opener;
    for (const contentLine of fence.content) {
      this.emitLine(contentLine);
    }
    this.place("```", true);
    this.fenceActive = false;
  }

  finish(): string[] {
    if (this.fenceActive) {
      throw shardError("structure", "unterminated fence while finishing shards");
    }
    this.flush();
    return this.shards.map((lines) => lines.join("\n"));
  }
}

export function parseHandoffShardCore(text: unknown): ParsedHandoffShard {
  if (typeof text !== "string" || !text) {
    throw shardError("envelope", "handoff shard must be a non-empty string");
  }
  if (text.endsWith("\n")) {
    throw shardError("envelope", "handoff shard must not end with a newline");
  }
  const nl = text.indexOf("\n");
  if (nl === -1) {
    throw shardError("envelope", "handoff shard needs an envelope line and payload");
  }
  const firstLine = text.slice(0, nl);
  const payload = text.slice(nl + 1);
  if (!payload) {
    throw shardError("envelope", "handoff shard needs an envelope line and payload");
  }
  const fields = parseEnvelopeLine(firstLine);
  if (!fields) {
    throw shardError("envelope", "malformed handoff shard envelope");
  }
  if (fields.v !== SHARD_FORMAT_VERSION) {
    throw shardError("envelope", "unsupported handoff shard format version");
  }
  if (sha256Hex(payload).slice(0, 16) !== fields.c) {
    throw shardError("integrity", `handoff shard ${fields.i} payload checksum mismatch`);
  }
  if (fields.id !== fields.d.slice(0, 16)) {
    throw shardError("envelope", "handoff shard set id does not bind content digest");
  }
  return {
    set_id: fields.id,
    index: Number.parseInt(fields.i, 10),
    total: Number.parseInt(fields.n, 10),
    payload,
    chunk_hash: fields.c,
    prev_hash: fields.p === "-" ? null : fields.p,
    digest_hex: fields.d,
  };
}

function decodeFenceGroups(physical: readonly string[]): string[] {
  const logical: string[] = [];
  let pending: string[] | null = null;
  let index = 0;
  while (index < physical.length) {
    const line = physical[index];
    if (line.startsWith("```")) {
      const closerIndex = physical.indexOf("```", index + 1);
      if (closerIndex === -1) {
        throw shardError("structure", "unterminated fence in shard payload");
      }
      const content = physical.slice(index + 1, closerIndex);
      for (let k = 1; k < content.length - 1; k++) {
        if (content[k] === FENCE_OPEN_MARKER || content[k] === FENCE_RESUME_MARKER) {
          throw shardError("structure", "fence transport marker at invalid position");
        }
      }
      const startsResume = content.length > 0 && content[0] === FENCE_RESUME_MARKER;
      const endsOpen = content.length > 0 && content[content.length - 1] === FENCE_OPEN_MARKER;
      let inner = startsResume ? content.slice(1) : [...content];
      if (endsOpen) inner = inner.slice(0, -1);
      if (startsResume) {
        if (pending === null) {
          throw shardError("structure", "fence resume marker without a preceding fence part");
        }
        pending.push(...inner);
      } else {
        if (pending !== null) {
          throw shardError("structure", "fence continuation marker was not resumed");
        }
        pending = [...inner];
      }
      if (!endsOpen) {
        logical.push(line, ...pending, "```");
        pending = null;
      }
      index = closerIndex + 1;
      continue;
    }
    if (line === FENCE_OPEN_MARKER || line === FENCE_RESUME_MARKER) {
      throw shardError("structure", "fence transport marker outside fenced block");
    }
    if (pending !== null) {
      throw shardError("structure", "non-fence line interleaved with a split fenced block");
    }
    logical.push(line);
    index += 1;
  }
  if (pending !== null) {
    throw shardError("structure", "fence open marker without a resume shard");
  }

  const joined: string[] = [];
  for (const line of logical) {
    if (line.startsWith(LINE_CONTINUATION_MARKER)) {
      if (joined.length === 0 || joined[joined.length - 1].startsWith("```")) {
        throw shardError("structure", "line continuation marker without a preceding line part");
      }
      joined[joined.length - 1] += line.slice(LINE_CONTINUATION_MARKER.length);
    } else {
      joined.push(line);
    }
  }
  return joined;
}

export function reassembleHandoffShardsCore(shardTexts: readonly unknown[]): string {
  const parsed = shardTexts.map((t) => parseHandoffShardCore(t));
  if (parsed.length === 0) {
    throw shardError("missing", "no handoff shards provided");
  }
  const first = parsed[0];
  for (const s of parsed) {
    if (s.set_id !== first.set_id || s.total !== first.total || s.digest_hex !== first.digest_hex) {
      throw shardError("set_mismatch", "handoff input mixes different fragment sets");
    }
  }
  const arrival = parsed.map((s) => s.index);
  const total = first.total;
  if (arrival.some((idx) => idx < 0 || idx >= total)) {
    throw shardError(
      "unexpected_index",
      `handoff import has shard indices outside 0..${total - 1}: [${arrival.join(", ")}]`,
    );
  }
  const seen = new Set(arrival);
  if (seen.size !== arrival.length) {
    throw shardError("duplicate", `duplicate handoff shard index in import: [${arrival.join(", ")}]`);
  }
  if (parsed.length > total) {
    throw shardError(
      "unexpected_index",
      `more handoff shards than declared total ${total}: [${arrival.join(", ")}]`,
    );
  }
  if (parsed.length < total) {
    let firstMissing = 0;
    while (seen.has(firstMissing)) firstMissing++;
    throw shardError(
      "missing",
      `handoff fragment set ${first.set_id} missing shard index ${firstMissing}; received ${parsed.length} of ${total}`,
    );
  }
  for (let i = 1; i < arrival.length; i++) {
    if (arrival[i] < arrival[i - 1]) {
      throw shardError("out_of_order", `handoff shards arrived out of sequence: [${arrival.join(", ")}]`);
    }
  }

  let previousHash: string | null = null;
  for (const shard of parsed) {
    if (shard.prev_hash !== previousHash) {
      const expectedLabel = previousHash ?? "-";
      throw shardError(
        "out_of_order",
        `handoff shard ${shard.index} hash chain breaks (expected p=${expectedLabel}, got ${shard.prev_hash ?? "-"})`,
      );
    }
    previousHash = shard.chunk_hash;
  }

  const physical = parsed.map((s) => s.payload).join("\n").split("\n");
  const restored = decodeFenceGroups(physical).join("\n");
  if (sha256Hex(restored) !== first.digest_hex) {
    throw shardError(
      "digest",
      `reassembled handoff fragment set ${first.set_id} failed the full-content digest check`,
    );
  }
  return restored;
}

export function splitHandoffTextCore(text: unknown, lineLimit: number, charLimit: number): string[] {
  if (typeof text !== "string") {
    throw shardError("input", "handoff text must be a string");
  }
  if (text.endsWith("\n")) {
    throw shardError("input", "handoff text must not end with a newline");
  }
  if (lineLimit < 2 || charLimit <= ENVELOPE_CHAR_RESERVE + 32) {
    throw shardError(
      "budget",
      `handoff shard budget too small: max_lines=${lineLimit}, max_chars=${charLimit}`,
    );
  }
  const lines = text.split("\n");
  if (lines.length <= lineLimit && cpLen(text) <= charLimit) {
    return [text];
  }

  assertNoTransportMarkers(lines);
  const units = parseUnits(lines);
  let maxOpenerLen = 0;
  for (const unit of units) {
    if (unit.kind === "fence") {
      const l = cpLen(unit.opener);
      if (l > maxOpenerLen) maxOpenerLen = l;
    }
  }
  if (maxOpenerLen > ENVELOPE_CHAR_RESERVE) {
    throw shardError("structure", "fence opener cannot fit shard framing budget");
  }

  const packer = new ShardPacker(lineLimit, charLimit);
  for (const unit of units) {
    if (unit.kind === "fence") packer.emitFence(unit);
    else packer.emitLine(unit.text);
  }
  const payloads = packer.finish();
  if (payloads.length < 2) {
    throw shardError("structure", "overflow handoff produced no continuation shard");
  }

  const digestHex = sha256Hex(text);
  const setId = digestHex.slice(0, 16);
  const total = payloads.length;
  const shards: string[] = [];
  let prevHash: string | null = null;
  for (let index = 0; index < total; index++) {
    const payload = payloads[index];
    const chunkHash = sha256Hex(payload).slice(0, 16);
    const env = envelopeLine({ setId, index, total, chunkHash, prevHash, digestHex });
    const shard = `${env}\n${payload}`;
    if (shard.split("\n").length > lineLimit || cpLen(shard) > charLimit) {
      throw shardError("structure", `generated shard ${index}/${total} exceeds the interface budget`);
    }
    if (env.length >= ENVELOPE_CHAR_RESERVE) {
      throw shardError("structure", "shard envelope exceeds reserved header budget");
    }
    shards.push(shard);
    prevHash = chunkHash;
  }

  if (reassembleHandoffShardsCore(shards) !== text) {
    throw shardError("structure", "fragment encoder round-trip mismatch");
  }
  return shards;
}

export function extractHandoffShardsCore(text: string): string[] {
  const lines = text.split("\n");
  const starts: number[] = [];
  for (let i = 0; i < lines.length; i++) {
    if (lines[i].startsWith(ENVELOPE_PREFIX)) starts.push(i);
  }
  if (starts.some((idx) => parseEnvelopeLine(lines[idx]) === null)) {
    throw shardError(
      "envelope",
      "malformed handoff envelope; obtain the unchanged producer output",
    );
  }
  if (starts.length === 0) {
    throw shardError("envelope", "no handoff shard envelope found");
  }
  const extracted: string[] = [];
  for (let pos = 0; pos < starts.length; pos++) {
    const start = starts[pos];
    const limit = pos + 1 < starts.length ? starts[pos + 1] : lines.length;
    let candidate: string | null = null;
    for (let end = limit; end > start; end--) {
      const probe = lines.slice(start, end).join("\n");
      try {
        parseHandoffShardCore(probe);
        candidate = probe;
        break;
      } catch (err) {
        if (err instanceof EffectRuntimeRequestError) continue;
        throw err;
      }
    }
    if (candidate === null) {
      throw shardError("integrity", `could not verify handoff shard starting at line ${start + 1}`);
    }
    extracted.push(candidate);
  }
  return extracted;
}

export function restoreHandoffTextCore(value: unknown): string {
  if (typeof value === "string") {
    const lines = value.split("\n");
    const envelopes = new Set<number>();
    const titles: number[] = [];
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      if (line.startsWith(ENVELOPE_PREFIX)) {
        envelopes.add(i);
      } else if (line.includes(ENVELOPE_PREFIX)) {
        throw shardError("envelope", "handoff shard envelope is not at the start of a line");
      }
      const trimmedStart = line.trimStart();
      if (SHARD_TITLE_PREFIXES.some((prefix) => trimmedStart.startsWith(prefix))) {
        titles.push(i);
      }
    }
    if (
      titles.length > 0 &&
      (titles.length !== envelopes.size || titles.some((idx) => !envelopes.has(idx + 1)))
    ) {
      throw shardError("envelope", "handoff fragment title is missing its verifiable envelope");
    }
    if (envelopes.size > 0) {
      return reassembleHandoffShardsCore(extractHandoffShardsCore(value));
    }
    return value;
  }
  if (!Array.isArray(value)) {
    throw shardError("input", "handoff value must be a string or array of strings");
  }
  if (value.length === 0) {
    throw shardError("missing", "no handoff text or shards provided");
  }
  const firstItem = value[0];
  if (typeof firstItem !== "string") {
    throw shardError("envelope", "handoff shard must be a non-empty string");
  }
  const nl = firstItem.indexOf("\n");
  const firstLine = nl === -1 ? firstItem : firstItem.slice(0, nl);
  if (parseEnvelopeLine(firstLine) !== null) {
    return reassembleHandoffShardsCore(value);
  }
  if (value.length === 1) {
    return firstItem;
  }
  throw shardError("envelope", "multiple handoff parts provided without shard envelopes");
}

export function splitHandoffText(value: unknown): JsonObject {
  const input = requireJsonObject(value, "handoff split request");
  const lineLimit = typeof input.max_lines === "number" ? Math.trunc(input.max_lines) : 0;
  const charLimit = typeof input.max_chars === "number" ? Math.trunc(input.max_chars) : 0;
  return { shards: splitHandoffTextCore(input.text, lineLimit, charLimit) };
}

export function parseHandoffShard(value: unknown): JsonObject {
  const input = requireJsonObject(value, "handoff parse shard request");
  const shard = parseHandoffShardCore(input.text);
  return { shard: { ...shard } };
}

export function reassembleHandoffShards(value: unknown): JsonObject {
  const input = requireJsonObject(value, "handoff reassemble request");
  const shards = Array.isArray(input.shards) ? input.shards : [];
  return { text: reassembleHandoffShardsCore(shards) };
}

export function restoreHandoffText(value: unknown): JsonObject {
  const input = requireJsonObject(value, "handoff restore request");
  return { text: restoreHandoffTextCore(input.value) };
}

export function extractHandoffShards(value: unknown): JsonObject {
  const input = requireJsonObject(value, "handoff extract request");
  if (typeof input.text !== "string") {
    throw shardError("input", "handoff text must be a string");
  }
  return { shards: extractHandoffShardsCore(input.text) };
}

export function buildHandoffShardManifest(value: unknown): JsonObject {
  const input = requireJsonObject(value, "handoff manifest request");
  const originalText = typeof input.original_text === "string" ? input.original_text : "";
  const shardTexts = Array.isArray(input.shard_texts) ? input.shard_texts : [];
  const parsed = shardTexts.map((t) => parseHandoffShardCore(t));
  if (parsed.length < 2) {
    throw shardError("envelope", "manifest requires a fragmented handoff");
  }
  return {
    manifest: {
      schema_version: MANIFEST_SCHEMA_VERSION,
      set_id: parsed[0].set_id,
      total: parsed[0].total,
      original_line_count: originalText.split("\n").length,
      original_char_count: cpLen(originalText),
      shards: parsed.map((shard, idx) => {
        const shardText = shardTexts[idx] as string;
        return {
          index: shard.index,
          line_count: shardText.split("\n").length,
          char_count: cpLen(shardText),
        };
      }),
    },
  };
}
