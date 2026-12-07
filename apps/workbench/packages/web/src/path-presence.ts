// Which paths a conversation names are there on its machine (POST /api/threads/:id/paths; the way Persona asks
// /machines/{mid}/stat): only those are linked. Asked in batches a moment after messages show, per conversation, and
// remembered: a path that is there for 30 minutes; one that is missing, or there but closed to this conversation
// (no answer has named it yet), for 2 minutes, or sooner when the conversation asks about anything new, a finished
// answer's own words being that question (the agent may have written it since); no answer for 1. Until the answer
// comes, and when none can come, a path is plain text.
import { useEffect, useMemo, useRef, useSyncExternalStore } from 'react';

export type PathKind = 'image' | 'file' | 'directory' | 'missing' | 'denied';
export type PathStat = { kind: PathKind };
/** Asks the daemon about paths, as `Api.threadPaths` does. */
export type AskPaths = (paths: string[]) => Promise<Array<{ path: string; kind: PathKind }>>;

const LIFETIME: Record<PathKind | 'none', number> = { image: 30 * 60e3, file: 30 * 60e3, directory: 30 * 60e3, denied: 2 * 60e3, missing: 2 * 60e3, none: 60e3 };
const BATCH = 50; // the daemon answers at most this many at a time
const WAIT = 60; // ms: messages that show together are asked about together
const CAP = 5000; // answers kept; past it, expired ones are dropped, then the oldest

type Entry = { stat?: PathStat; at: number };
type Scope = string; // the machine and the conversation, as its caller names them

const known = new Map<string, Entry>();
const waiting = new Map<Scope, { paths: Set<string>; ask: AskPaths }>();
const asking = new Set<string>();
const listeners = new Set<() => void>();
let version = 0;
let timer: ReturnType<typeof setTimeout> | undefined;

const key = (scope: Scope, path: string) => `${scope}\n${path}`;
const fresh = (entry: Entry | undefined, now: number) => !!entry && now - entry.at < LIFETIME[entry.stat?.kind ?? 'none'];

/** A path that was missing, or one that is there but closed to this conversation: an answer naming it opens it, and the agent may write the first. */
const mayOpen = (entry: Entry | undefined) => entry?.stat?.kind === 'missing' || entry?.stat?.kind === 'denied';

/**
 * Asks about the paths not known (or known too long ago), with whatever else is asked in the same moment. One known
 * to be missing or closed is asked again only along with something new, so an answer of missing once more is not
 * asked for at once; `force` is that new question, for a finished answer's own words.
 */
export function askPaths(scope: Scope, paths: string[], ask: AskPaths, force = false): void {
  const now = Date.now();
  const along: string[] = [];
  let batch: { paths: Set<string>; ask: AskPaths } | undefined;
  for (const path of paths) {
    const k = key(scope, path);
    const entry = known.get(k);
    if (asking.has(k)) continue;
    const opens = mayOpen(entry) && fresh(entry, now); // it may open later, so its answer is worth asking for again
    if (opens && !force) { along.push(path); continue; }
    if (!opens && fresh(entry, now)) continue;
    batch = waiting.get(scope) ?? { paths: new Set<string>(), ask };
    batch.paths.add(path);
    waiting.set(scope, batch);
  }
  if (!batch) return;
  // A new question takes the conversation's other missing and closed ones along too.
  const prefix = `${scope}\n`;
  for (const [k, entry] of known) {
    if (mayOpen(entry) && !asking.has(k) && k.startsWith(prefix)) batch.paths.add(k.slice(prefix.length));
  }
  for (const path of along) batch.paths.add(path);
  if (waiting.size && !timer) timer = setTimeout(flush, WAIT);
}

function flush(): void {
  timer = undefined;
  const batches = [...waiting];
  waiting.clear();
  for (const [scope, { paths, ask }] of batches) {
    const all = [...paths];
    for (let i = 0; i < all.length; i += BATCH) void askIn(scope, all.slice(i, i + BATCH), ask);
  }
}

async function askIn(scope: Scope, paths: string[], ask: AskPaths): Promise<void> {
  const keys = paths.map(path => key(scope, path));
  keys.forEach(k => asking.add(k));
  let got: Map<string, PathStat> | undefined;
  try {
    const answer = await ask(paths);
    got = new Map(answer.map(({ path, kind }) => [path, { kind }]));
  } catch {
    // no answer: plain text for now, asked again in a minute
  }
  const at = Date.now();
  paths.forEach((path, i) => {
    asking.delete(keys[i]!);
    known.delete(keys[i]!); // re-inserted last: Map order is then oldest answer first
    known.set(keys[i]!, { stat: got ? got.get(path) ?? { kind: 'missing' } : undefined, at });
  });
  if (known.size > CAP) {
    for (const [k, entry] of known) if (!fresh(entry, at)) known.delete(k);
    for (const k of known.keys()) {
      if (known.size <= CAP) break;
      known.delete(k);
    }
  }
  version++;
  listeners.forEach(listener => listener());
}

/** What is known of a path in a conversation; undefined while unknown. */
export function pathStat(scope: Scope, path: string): PathStat | undefined {
  return known.get(key(scope, path))?.stat;
}

/** A path to link: there as a picture, a file or a folder. One the conversation may not read stays plain text. */
const isLinkable = (stat: PathStat | undefined) => stat?.kind === 'image' || stat?.kind === 'file' || stat?.kind === 'directory';

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

/**
 * The paths of `paths` that are there, asking about them; re-renders when answers come. `linkable` keeps its
 * identity until the set of linkable paths changes, so what is drawn from it is not parsed again for an answer
 * about another path. Without a scope or a way to ask, nothing is linkable.
 */
export function usePathLinks(scope: Scope | undefined, paths: string[], ask: AskPaths | undefined, finished = false): { linkable: (path: string) => boolean; key: string } {
  const v = useSyncExternalStore(subscribe, () => version, () => version);
  const joined = paths.join('\n');
  // A finished answer's own words are what let the daemon show a file beyond the conversation's folders, and the
  // agent may have written a file it only promised before: asked again for them, once for each answer.
  const askedFor = useRef<string | null>(null);
  useEffect(() => {
    if (!(scope && ask && joined)) return;
    const force = finished && askedFor.current !== joined;
    if (force) askedFor.current = joined;
    askPaths(scope, joined.split('\n'), ask, force);
  }, [scope, ask, joined, v, finished]);
  const key = useMemo(() => {
    const yes = scope ? paths.filter(path => isLinkable(pathStat(scope, path))) : [];
    return yes.join('\n');
    // `v`: an answer came
  }, [scope, joined, v]); // eslint-disable-line react-hooks/exhaustive-deps
  return useMemo(() => {
    const yes = new Set(key ? key.split('\n') : []);
    return { linkable: (path: string) => yes.has(path), key };
  }, [key]);
}

/** Forgets everything (tests). */
export function resetPathPresence(): void {
  known.clear();
  waiting.clear();
  asking.clear();
  if (timer) clearTimeout(timer);
  timer = undefined;
  version++;
}
