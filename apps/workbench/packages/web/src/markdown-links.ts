import type { Root, Content, PhrasingContent } from 'mdast';
import { findInlineFileRef, findPathRefs, splitAtRefs } from './path-refs';

/**
 * Punctuation that closes a URL in prose but never belongs to one: full-width marks (this
 * remark-gfm swallows whole Chinese sentences into literal autolinks) and the ASCII tail.
 */
// Full-width punctuation as escapes, so the source itself stays free of interface text.
const CJK_STOP = '\uff08\uff09\uff3b\uff3d\u3010\u3011\u300a\u300b\u3008\u3009\u300c\u300d\u300e\u300f'
  + '\uff1a\uff0c\u3002\uff1b\uff01\uff1f\u3001\u00b7\u2026\u2014\uff5e\u201c\u201d\u2018\u2019';
const TRAILING_JUNK = new Set([...'()[]{}<>,;:!?']);
const OPENERS: Record<string, string> = { ')': '(', ']': '[', '}': '{' };
const count = (value: string, mark: string) => value.split(mark).length - 1;

/** A closing bracket ends prose only when the address has no opener left for it: `Foo_(bar)` keeps its own. */
function isTrailingJunk(value: string): boolean {
  const last = value[value.length - 1]!;
  if (!TRAILING_JUNK.has(last)) return false;
  const opener = OPENERS[last];
  return !opener || count(value, last) > count(value, opener);
}

type TextNode = Extract<PhrasingContent, { type: 'text' }>;

const asText = (node: PhrasingContent): TextNode | null => (node.type === 'text' ? (node as TextNode) : null);
const firstStop = (value: string) => {
  let at = value.length;
  for (const mark of CJK_STOP) {
    const i = value.indexOf(mark);
    if (i >= 0 && i < at) at = i;
  }
  return at;
};

/** The URL with the prose junk autolinking added cut off, plus the junk itself. */
function splitAddress(value: string): [string, string] {
  let kept = value;
  // Emphasis markers and full-width punctuation are never part of an address here.
  const star = kept.indexOf('*');
  if (star > 0) kept = kept.slice(0, star);
  const stop = firstStop(kept);
  if (stop > 0 && stop < kept.length) kept = kept.slice(0, stop);
  while (kept.length > 1 && isTrailingJunk(kept)) kept = kept.slice(0, -1);
  return [kept, value.slice(kept.length)];
}

/**
 * GFM's literal autolinks swallow what follows a URL: markdown emphasis markers, CJK
 * punctuation, even whole Chinese sentences end up percent-encoded inside the link,
 * leaving broken addresses and visible `**` markers in the text. This trims that junk
 * off and hands it back to the paragraph, so an emphasised address followed by CJK
 * punctuation renders as a bold link plus plain text.
 */
export function trimAutolinkJunk() {
  return (tree: Root, file: { toString(): string }) => {
    walk(tree, String(file));
  };
}

function walk(node: Content | Root, source: string) {
  const children = 'children' in node ? (node.children as Content[]) : undefined;
  if (!children) return;
  const next: Content[] = [];
  for (let i = 0; i < children.length; i++) {
    const child = children[i];
    walk(child, source);
    if (child.type === 'link' && child.children.length === 1) {
      const text = asText(child.children[0]);
      const start = child.position?.start.offset;
      const end = child.position?.end.offset;
      // Only bare GFM URLs may have swallowed prose; explicit links have their own boundaries.
      const raw = start !== undefined && end !== undefined ? source.slice(start, end) : '';
      if (text && /^(?:https?:\/\/|www\.)/i.test(raw) && raw === text.value) {
        const [kept, junk] = splitAddress(text.value);
        if (kept !== text.value) {
          child.url = /^www\./i.test(kept) ? `http://${kept}` : kept;
          text.value = kept;
          // `**address**（…）` lost its closing markers to the autolink: pair them up again
          // as real emphasis instead of leaving literal `**` in the text.
          const before = next.length ? asText(next[next.length - 1] as PhrasingContent) : null;
          const after = junk.startsWith('**') && before && before.value.endsWith('**');
          if (after) {
            before.value = before.value.slice(0, -2);
            next[next.length - 1] = before;
            next.push({ type: 'strong', children: [child] } as Content);
            next.push({ type: 'text', value: junk.slice(2) });
            continue;
          }
          next.push(child);
          if (junk) next.push({ type: 'text', value: junk });
          continue;
        }
      }
    }
    next.push(child);
  }
  (node as { children: Content[] }).children = next;
}

/**
 * What a message needs to know to turn its mentions of other threads into jump links: the threads
 * the person can navigate to, by id and by exact title. Titles repeat (the autotitle scratch
 * threads for one), so a title alone is never enough — the parenthesised id prefix must agree with
 * the same thread.
 */
export interface ThreadLinkIndex {
  titles: Map<string, { id: string; title: string }[]>;
  ids: Map<string, { id: string; title: string }>;
}

export function threadLinkIndex(threads: Array<{ id: string; title: string }>): ThreadLinkIndex {
  const index: ThreadLinkIndex = { titles: new Map(), ids: new Map() };
  for (const thread of threads) {
    if (!thread.id || !thread.title) continue;
    const known = { id: thread.id.toLowerCase(), title: thread.title };
    index.ids.set(known.id, known);
    const titled = index.titles.get(thread.title);
    if (titled) titled.push(known);
    else index.titles.set(thread.title, [known]);
  }
  return index;
}

/** A title in corner brackets with a short id in parentheses after it, as the assistant writes it. */
const TITLE_REF = /「([^」]{1,200}?)」[（(]([0-9a-fA-F]{6,36})[）)]/g;
/** A whole thread id in prose, as the daemon's own protocol messages quote them. */
const WHOLE_ID = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/g;

function threadLink(index: ThreadLinkIndex, id: string, label: string): PhrasingContent {
  const thread = index.ids.get(id);
  return { type: 'link', url: `thread://${id}`, title: thread?.title, children: [{ type: 'text', value: label }] };
}

/** Splits one text node into text and jump links for every thread mention it carries. */
function linkMentions(value: string, index: ThreadLinkIndex): PhrasingContent[] | null {
  const found: Array<{ at: number; end: number; node: PhrasingContent }> = [];
  for (const match of value.matchAll(TITLE_REF)) {
    // The title must belong to a thread whose id also starts with the quoted prefix; anything
    // else (a document, a PR) keeps its plain text.
    const ref = match[2]!.toLowerCase();
    const candidates = (index.titles.get(match[1]!) ?? []).filter(thread => thread.id.startsWith(ref));
    if (candidates.length === 1) found.push({ at: match.index!, end: match.index! + match[0].length, node: threadLink(index, candidates[0]!.id, match[0]) });
  }
  for (const match of value.matchAll(WHOLE_ID)) {
    const id = match[0].toLowerCase();
    if (index.ids.has(id)) found.push({ at: match.index!, end: match.index! + match[0].length, node: threadLink(index, id, match[0]) });
  }
  if (!found.length) return null;
  found.sort((a, b) => a.at - b.at);
  const out: PhrasingContent[] = [];
  let at = 0;
  for (const item of found) {
    if (item.at < at) continue; // inside an earlier match: that one stands
    if (item.at > at) out.push({ type: 'text', value: value.slice(at, item.at) });
    out.push(item.node);
    at = item.end;
  }
  if (at < value.length) out.push({ type: 'text', value: value.slice(at) });
  return out;
}

/**
 * Turns plain mentions of other threads into jump links: a corner-bracketed title with an id
 * prefix where both name the same thread, and a whole id the daemon is known to have. A link's
 * own label is left alone, so a web address that happens to contain an id is not rewired.
 */
export function threadMentions(index: ThreadLinkIndex) {
  return () => (tree: Root) => {
    descend(tree, index);
  };
}

function descend(node: Content | Root, index: ThreadLinkIndex) {
  const children = 'children' in node ? (node.children as Content[]) : undefined;
  if (!children) return;
  for (const child of children) {
    if (child.type === 'link') continue; // its label already goes somewhere
    descend(child, index);
  }
  const next: Content[] = [];
  let changed = false;
  for (const child of children) {
    if (child.type === 'text') {
      const replaced = linkMentions(child.value, index);
      if (replaced) { next.push(...(replaced as Content[])); changed = true; continue; }
    }
    next.push(child);
  }
  if (changed) (node as { children: Content[] }).children = next;
}

/**
 * Turns the paths an answer writes out into file links, those the daemon says are there (see
 * path-presence.ts): a path in prose, and a code span that is a whole path. A `file:` label before a
 * path goes with it, so the link shows the path alone. A link's own label is left alone, and code
 * blocks stay as they were run.
 */
export function pathLinks(linkable: (path: string) => boolean) {
  return () => (tree: Root) => {
    walkPaths(tree, linkable);
  };
}

function walkPaths(node: Content | Root, linkable: (path: string) => boolean): void {
  const children = 'children' in node ? (node.children as Content[]) : undefined;
  if (!children) return;
  for (const child of children) {
    if (child.type === 'link') continue; // its label already goes somewhere
    walkPaths(child, linkable);
  }
  const next: Content[] = [];
  let changed = false;
  for (const child of children) {
    if (child.type === 'text') {
      const replaced = linkTextPaths(child.value, linkable);
      if (replaced) { next.push(...(replaced as Content[])); changed = true; continue; }
    }
    if (child.type === 'inlineCode') {
      const ref = findPathRefs(child.value)[0] ?? findInlineFileRef(child.value);
      if (ref && ref.start === 0 && ref.end === child.value.length && linkable(ref.path)) {
        next.push({ type: 'link', url: `file://${ref.path}`, children: [child] } as Content);
        changed = true;
        continue;
      }
    }
    next.push(child);
  }
  if (changed) (node as { children: Content[] }).children = next;
}

/** Splits one text node into text and file links for every path in it that is there. */
function linkTextPaths(value: string, linkable: (path: string) => boolean): PhrasingContent[] | null {
  const refs = findPathRefs(value);
  if (!refs.length) return null;
  const parts = splitAtRefs(value, refs, ref => linkable(ref.path));
  if (parts.length === 1) return null;
  return parts.map(part => typeof part === 'string'
    ? { type: 'text', value: part }
    : { type: 'link', url: `file://${part.path}`, children: [{ type: 'text', value: part.text }] });
}

export type EntityLinkKind = 'task' | 'todo' | 'goal' | 'thread';

export interface EntityLinkItem {
  kind: EntityLinkKind;
  id: string;
  title: string;
  goalId?: string;
  /** Optional backing thread ID on a task, so identical task/child-thread titles do not self-collide. */
  threadId?: string | null;
}

export interface EntityLinkIndex {
  byKey: Map<string, EntityLinkItem>;
  uniqueById: Map<string, EntityLinkItem>;
  uniqueByTitle: Map<string, EntityLinkItem>;
  sortedTitles: string[];
}

const ENTITY_URI_SCHEME = /\b(?:task|todo|goal|thread):\/\/[^\s<>()\[\]{}'"`\uff08\uff09\uff3b\uff3d\u3010\u3011\u300a\u300b\u300c\u300d\uff1a\uff0c\u3002\uff1b\uff01\uff1f\u3001]+/gi;
const ENTITY_EXPLICIT_ID = /\b(?:task|todo|goal)_[A-Za-z0-9][A-Za-z0-9_-]{3,64}\b/g;
const CJK_CHAR = /[\u3400-\u9fff\u3040-\u30ff]/;
const ASCII_WORD_CHAR = /[A-Za-z0-9_]/;

function isAutoLinkableTitle(title: string): boolean {
  const trimmed = title.trim();
  if (!trimmed || /^\d+$/.test(trimmed)) return false;
  if (CJK_CHAR.test(trimmed)) return trimmed.length >= 3;
  return trimmed.length >= 4;
}

export function entityHref(item: Pick<EntityLinkItem, 'kind' | 'id' | 'goalId'>): string {
  if (item.kind === 'todo' && item.goalId) {
    return `todo://${encodeURIComponent(item.goalId)}/${encodeURIComponent(item.id)}`;
  }
  return `${item.kind}://${encodeURIComponent(item.id)}`;
}

/**
 * Builds an index of currently active entities for unique-match auto-linking.
 * Ambiguous/duplicate titles or IDs are strictly excluded so prose is never mis-linked.
 */
export function buildEntityLinkIndex(items: readonly EntityLinkItem[]): EntityLinkIndex {
  const byKey = new Map<string, EntityLinkItem>();
  const taskOwnedThreadIds = new Map<string, string>();

  for (const raw of items) {
    const id = raw.id?.trim();
    const title = raw.title?.trim() ?? '';
    if (!id) continue;
    const key = `${raw.kind}:${id.toLowerCase()}`;
    if (!byKey.has(key)) {
      byKey.set(key, { ...raw, id, title });
    }
    if (raw.kind === 'task' && raw.threadId && title) {
      taskOwnedThreadIds.set(raw.threadId.toLowerCase(), title);
    }
  }

  const idCounts = new Map<string, EntityLinkItem[]>();
  const titleCounts = new Map<string, EntityLinkItem[]>();

  for (const item of byKey.values()) {
    const idKey = item.id.toLowerCase();
    const idBucket = idCounts.get(idKey) ?? [];
    idBucket.push(item);
    idCounts.set(idKey, idBucket);

    if (!isAutoLinkableTitle(item.title)) continue;
    // If a thread is simply the backing child thread of a task with the exact same title,
    // let the task own title matching instead of causing a false self-collision.
    if (item.kind === 'thread' && taskOwnedThreadIds.get(idKey) === item.title) {
      continue;
    }
    const titleBucket = titleCounts.get(item.title) ?? [];
    titleBucket.push(item);
    titleCounts.set(item.title, titleBucket);
  }

  const uniqueById = new Map<string, EntityLinkItem>();
  for (const [idKey, list] of idCounts.entries()) {
    if (list.length === 1) uniqueById.set(idKey, list[0]!);
  }

  const uniqueByTitle = new Map<string, EntityLinkItem>();
  for (const [title, list] of titleCounts.entries()) {
    if (list.length === 1) uniqueByTitle.set(title, list[0]!);
  }

  const sortedTitles = [...uniqueByTitle.keys()].sort((a, b) => b.length - a.length);
  return { byKey, uniqueById, uniqueByTitle, sortedTitles };
}

function hasValidBoundaries(text: string, start: number, end: number, phrase: string): boolean {
  const first = phrase[0] ?? '';
  const last = phrase[phrase.length - 1] ?? '';
  if (ASCII_WORD_CHAR.test(first) && start > 0 && ASCII_WORD_CHAR.test(text[start - 1]!)) {
    return false;
  }
  if (ASCII_WORD_CHAR.test(last) && end < text.length && ASCII_WORD_CHAR.test(text[end]!)) {
    return false;
  }
  return true;
}

function linkEntityText(value: string, index: EntityLinkIndex | null): PhrasingContent[] | null {
  const found: Array<{ at: number; end: number; priority: number; node: PhrasingContent }> = [];

  // 1. Bare entity URIs like task://task_123, todo://todo_1, goal://goal_1, thread://abc.
  for (const match of value.matchAll(ENTITY_URI_SCHEME)) {
    let raw = match[0];
    while (raw.length > 1 && TRAILING_JUNK.has(raw[raw.length - 1]!)) raw = raw.slice(0, -1);
    const schemeEnd = raw.indexOf('://');
    const rest = schemeEnd >= 0 ? raw.slice(schemeEnd + 3).replace(/\/+$/, '') : '';
    if (!rest) continue;
    const at = match.index!;
    found.push({
      at,
      end: at + raw.length,
      priority: 0,
      node: { type: 'link', url: raw, children: [{ type: 'text', value: raw }] },
    });
  }

  if (index) {
    // 2. Known unique entity IDs (task_xxx, todo_xxx, goal_xxx).
    for (const match of value.matchAll(ENTITY_EXPLICIT_ID)) {
      const rawId = match[0];
      const entity = index.uniqueById.get(rawId.toLowerCase());
      if (!entity) continue;
      const at = match.index!;
      found.push({
        at,
        end: at + rawId.length,
        priority: 1,
        node: {
          type: 'link',
          url: entityHref(entity),
          title: entity.title || entity.id,
          children: [{ type: 'text', value: rawId }],
        },
      });
    }

    // 3. Unique known entity titles (longest-first, strictly skipping ambiguous titles).
    for (const title of index.sortedTitles) {
      const entity = index.uniqueByTitle.get(title);
      if (!entity) continue;
      let cursor = 0;
      while (cursor < value.length) {
        const at = value.indexOf(title, cursor);
        if (at < 0) break;
        const end = at + title.length;
        if (hasValidBoundaries(value, at, end, title)) {
          found.push({
            at,
            end,
            priority: 2,
            node: {
              type: 'link',
              url: entityHref(entity),
              title: entity.title,
              children: [{ type: 'text', value: title }],
            },
          });
        }
        cursor = end;
      }
    }
  }

  if (found.length === 0) return null;

  found.sort((a, b) => a.at - b.at || a.priority - b.priority || (b.end - b.at) - (a.end - a.at));
  const out: PhrasingContent[] = [];
  let cursor = 0;
  for (const item of found) {
    if (item.at < cursor) continue;
    if (item.at > cursor) out.push({ type: 'text', value: value.slice(cursor, item.at) });
    out.push(item.node);
    cursor = item.end;
  }
  if (cursor < value.length) out.push({ type: 'text', value: value.slice(cursor) });
  return out;
}

/**
 * Remark plugin that links bare entity URIs (`task://`, `todo://`, `goal://`, `thread://`) and
 * uniquely matched active entity IDs/titles. Explicitly authored Markdown links, code blocks,
 * and inline code spans are preserved untouched.
 */
export function entityLinks(index: EntityLinkIndex | null) {
  return () => (tree: Root) => {
    walkEntities(tree, index);
  };
}

function walkEntities(node: Content | Root, index: EntityLinkIndex | null): void {
  const children = 'children' in node ? (node.children as Content[]) : undefined;
  if (!children) return;
  for (const child of children) {
    if (child.type === 'link' || child.type === 'code' || child.type === 'inlineCode' || child.type === 'html') {
      continue;
    }
    walkEntities(child, index);
  }
  const next: Content[] = [];
  let changed = false;
  for (const child of children) {
    if (child.type === 'text') {
      const replaced = linkEntityText(child.value, index);
      if (replaced) {
        next.push(...(replaced as Content[]));
        changed = true;
        continue;
      }
    }
    next.push(child);
  }
  if (changed) (node as { children: Content[] }).children = next;
}
