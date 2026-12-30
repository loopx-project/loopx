import { execFile } from "node:child_process";
import { copyFileSync, existsSync, mkdtempSync, realpathSync, rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, isAbsolute, join, relative, resolve } from "node:path";
import type { JsonObject } from "../effect_program.ts";
import {
  optionalNonEmptyString,
  requireJsonObject,
  requireNonEmptyString,
} from "../runtime_decode.ts";

const EMPTY_TREE_SHA = "4b825dc642cb6eb9a060e54bf8d69288fbee4904";
const MAX_WORKTREES = 32;
const MAX_KNOWN_WORKTREES = 2048;
const MAX_FILES_PER_SNAPSHOT = 100;
const MAX_SECONDARY_FILES = 25;
const DEFAULT_BASE_CANDIDATES = ["origin/main", "main", "origin/master", "master"] as const;

type GitFileStatus = "A" | "M" | "D" | "R" | "C" | "T" | "U" | "?";

const GIT_FILE_STATUSES = new Set<string>(["A", "M", "D", "R", "C", "T", "U", "?"]);

function normalizeGitStatus(raw: string | undefined): GitFileStatus {
  return raw && GIT_FILE_STATUSES.has(raw) ? (raw as GitFileStatus) : "?";
}

interface WorktreeState {
  path: string;
  rel_path: string;
  branch: string | null;
  head: string | null;
  tree: string;
}

interface PorcelainWorktree {
  identity: string | null;
  path: string;
  branch: string | null;
  head: string | null;
}

interface GitResult {
  code: number;
  stdout: string;
}

function gitEnv(extra?: Record<string, string>): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {
    ...process.env,
    LC_ALL: "C",
    GIT_OPTIONAL_LOCKS: "0",
    GIT_TERMINAL_PROMPT: "0",
    GIT_ASKPASS: "/bin/false",
    SSH_ASKPASS: "/bin/false",
    GCM_INTERACTIVE: "never",
    ...extra,
  };
  delete env.GIT_DIR;
  delete env.GIT_WORK_TREE;
  delete env.GIT_COMMON_DIR;
  if (!extra?.GIT_INDEX_FILE) delete env.GIT_INDEX_FILE;
  return env;
}

function runGit(
  cwd: string,
  args: readonly string[],
  timeoutMs: number,
  extraEnv?: Record<string, string>,
): Promise<GitResult | null> {
  return new Promise((resolvePromise) => {
    execFile(
      "git",
      [
        "--literal-pathspecs",
        "--no-pager",
        "-C",
        cwd,
        "-c",
        "core.quotepath=false",
        "-c",
        "core.hooksPath=/dev/null",
        ...args,
      ],
      {
        env: gitEnv(extraEnv),
        timeout: Math.max(200, Math.floor(timeoutMs)),
        maxBuffer: 8 * 1024 * 1024,
        encoding: "utf8",
      },
      (error, stdout) => {
        if (!error) {
          resolvePromise({ code: 0, stdout });
          return;
        }
        const err = error as NodeJS.ErrnoException & { code?: number | string; killed?: boolean };
        if (err.killed || typeof err.code !== "number") {
          resolvePromise(null);
          return;
        }
        resolvePromise({ code: err.code, stdout });
      },
    );
  });
}

function safeRealpath(target: string): string {
  try {
    return realpathSync(target);
  } catch {
    return resolve(target);
  }
}

function relWorktreeLabel(wtPath: string, mainRoot: string): string {
  const rel = relative(mainRoot, wtPath);
  if (rel === "" || rel === ".") return "";
  if (rel.startsWith("..") || isAbsolute(rel)) return basename(wtPath);
  return rel.split("\\").join("/");
}

async function writeWorktreeSnapshot(wtPath: string, timeoutMs: number): Promise<string | null> {
  const gitDirProc = await runGit(wtPath, ["rev-parse", "--git-dir"], timeoutMs);
  if (!gitDirProc || gitDirProc.code !== 0) return null;
  const rawGitDir = gitDirProc.stdout.trim();
  const gitDir = isAbsolute(rawGitDir) ? safeRealpath(rawGitDir) : safeRealpath(join(wtPath, rawGitDir));
  const realIndex = join(gitDir, "index");

  const tempDir = mkdtempSync(join(tmpdir(), "loopx-git-snap-"));
  try {
    const tempIndex = join(tempDir, "index");
    if (existsSync(realIndex)) {
      copyFileSync(realIndex, tempIndex);
    }
    const extraEnv = { GIT_INDEX_FILE: tempIndex };
    const addProc = await runGit(wtPath, ["add", "-A", "--", "."], timeoutMs, extraEnv);
    if (!addProc || addProc.code !== 0) return null;
    const treeProc = await runGit(wtPath, ["write-tree"], timeoutMs, extraEnv);
    if (!treeProc || treeProc.code !== 0) return null;
    const tree = treeProc.stdout.trim();
    return tree.length >= 40 ? tree : null;
  } catch {
    return null;
  } finally {
    rmSync(tempDir, { recursive: true, force: true });
  }
}

async function worktreeTreeSha(wtPath: string, head: string | null, timeoutMs: number): Promise<string | null> {
  const status = await runGit(wtPath, ["status", "--porcelain", "-z"], timeoutMs);
  if (!status || status.code !== 0) return null;
  if (!status.stdout.trim()) {
    if (head) {
      const headTree = await runGit(wtPath, ["rev-parse", `${head}^{tree}`], timeoutMs);
      if (headTree && headTree.code === 0 && headTree.stdout.trim().length >= 40) {
        return headTree.stdout.trim();
      }
    }
    return EMPTY_TREE_SHA;
  }
  return writeWorktreeSnapshot(wtPath, timeoutMs);
}

async function listEligibleWorktrees(
  repoRoot: string,
  timeoutMs: number,
): Promise<{ mainRoot: string; entries: PorcelainWorktree[]; listed: boolean }> {
  const proc = await runGit(repoRoot, ["worktree", "list", "--porcelain"], timeoutMs);
  if (!proc || proc.code !== 0) return { mainRoot: repoRoot, entries: [], listed: false };

  const rawEntries: Array<Record<string, string>> = [];
  let current: Record<string, string> = {};
  for (const line of proc.stdout.split(/\r?\n/)) {
    if (!line.trim()) {
      if (current.worktree) rawEntries.push(current);
      current = {};
      continue;
    }
    const space = line.indexOf(" ");
    if (space >= 0) {
      current[line.slice(0, space)] = line.slice(space + 1).trim();
    } else {
      current[line.trim()] = "1";
    }
  }
  if (current.worktree) rawEntries.push(current);

  const entries: PorcelainWorktree[] = [];
  for (const item of rawEntries) {
    if (item.bare === "1" || item.prunable || !item.worktree) {
      continue;
    }
    // A same-filesystem Git move renames this directory. Its path, branch and HEAD
    // can all change independently. Replace the existence probe without spawning Git.
    let directory;
    try {
      directory = statSync(item.worktree, { bigint: true });
    } catch {
      continue;
    }
    const identity = directory.ino === 0n ? null : [directory.dev, directory.ino, directory.birthtimeNs].join(":");
    const rawBranch = item.branch ?? "";
    const branch = rawBranch.startsWith("refs/heads/")
      ? rawBranch.slice("refs/heads/".length)
      : (rawBranch || null);
    const head = item.HEAD && item.HEAD.length >= 40 ? item.HEAD : null;
    entries.push({ path: safeRealpath(item.worktree), branch, head, identity });
  }

  const mainRoot = entries[0]?.path ?? repoRoot;
  return { mainRoot, entries, listed: true };
}

async function snapshotWorktrees(
  mainRoot: string,
  entries: readonly PorcelainWorktree[],
  timeoutMs: number,
  options: {
    priorityRoot?: string;
    priorityPaths?: ReadonlySet<string>;
    preferredPaths?: ReadonlySet<string>;
  } = {},
): Promise<{ states: Record<string, WorktreeState>; scanComplete: boolean }> {
  const deadline = Date.now() + Math.max(timeoutMs, 200);
  const normalizedPriority = options.priorityRoot ? safeRealpath(options.priorityRoot) : undefined;
  const rankOf = (entry: PorcelainWorktree): number => {
    if (normalizedPriority && entry.path === normalizedPriority) return 0;
    if (options.priorityPaths?.has(entry.path)) return 1;
    if (options.preferredPaths?.has(entry.path)) return 2;
    return 3;
  };
  const ordered = entries
    .map((entry, index) => ({ entry, rank: rankOf(entry), index }))
    .sort((a, b) => a.rank - b.rank || a.index - b.index)
    .map((row) => row.entry);

  let scanComplete = ordered.length <= MAX_WORKTREES;
  const states: Record<string, WorktreeState> = {};
  for (const item of ordered.slice(0, MAX_WORKTREES)) {
    const remaining = deadline - Date.now();
    if (remaining <= 50) {
      scanComplete = false;
      break;
    }
    const tree = await worktreeTreeSha(item.path, item.head, Math.min(timeoutMs, remaining));
    if (!tree) {
      scanComplete = false;
      continue;
    }
    states[item.path] = {
      path: item.path,
      rel_path: relWorktreeLabel(item.path, mainRoot),
      branch: item.branch,
      head: item.head,
      tree,
    };
  }
  return { states, scanComplete };
}

async function mergeBaseForNewWorktree(
  wtPath: string,
  head: string | null,
  timeoutMs: number,
): Promise<string> {
  if (head) {
    for (const candidate of DEFAULT_BASE_CANDIDATES) {
      const mb = await runGit(wtPath, ["merge-base", candidate, head], timeoutMs);
      if (mb && mb.code === 0 && mb.stdout.trim().length >= 40) {
        return mb.stdout.trim();
      }
    }
    const parent = await runGit(wtPath, ["rev-parse", `${head}^`], timeoutMs);
    if (parent && parent.code === 0 && parent.stdout.trim().length >= 40) {
      return parent.stdout.trim();
    }
  }
  return EMPTY_TREE_SHA;
}

async function diffTreeSummary(
  wtPath: string,
  beforeRef: string,
  afterRef: string,
  timeoutMs: number,
  excludedPaths: Set<string>,
): Promise<{ files: JsonObject[]; added: number; removed: number; totalFiles: number; truncated: boolean }> {
  const [numstat, namestatus] = await Promise.all([
    runGit(wtPath, ["diff", "--numstat", "--no-renames", "-z", beforeRef, afterRef], timeoutMs),
    runGit(wtPath, ["diff", "--name-status", "--no-renames", "-z", beforeRef, afterRef], timeoutMs),
  ]);
  if (!numstat || numstat.code !== 0) {
    return { files: [], added: 0, removed: 0, totalFiles: 0, truncated: false };
  }

  const statuses = new Map<string, GitFileStatus>();
  if (namestatus && namestatus.code === 0) {
    const parts = namestatus.stdout.split("\0");
    for (let i = 0; i + 1 < parts.length; i += 2) {
      const code = parts[i]?.trim();
      const fpath = parts[i + 1];
      if (code && fpath) statuses.set(fpath, normalizeGitStatus(code[0]));
    }
  }

  const files: JsonObject[] = [];
  let totalAdded = 0;
  let totalRemoved = 0;
  for (const row of numstat.stdout.split("\0")) {
    if (!row) continue;
    const firstTab = row.indexOf("\t");
    if (firstTab < 0) continue;
    const secondTab = row.indexOf("\t", firstTab + 1);
    if (secondTab < 0) continue;
    const rawAdd = row.slice(0, firstTab);
    const rawDel = row.slice(firstTab + 1, secondTab);
    const fpath = row.slice(secondTab + 1);
    if (!fpath || excludedPaths.has(fpath)) continue;
    const binary = rawAdd === "-" || rawDel === "-";
    const added = binary ? 0 : Number.parseInt(rawAdd, 10) || 0;
    const removed = binary ? 0 : Number.parseInt(rawDel, 10) || 0;
    totalAdded += added;
    totalRemoved += removed;
    files.push({
      path: fpath,
      status: statuses.get(fpath) ?? "?",
      added,
      removed,
      ...(binary ? { binary: true } : {}),
    });
  }

  const totalFiles = files.length;
  return {
    files: files.slice(0, MAX_FILES_PER_SNAPSHOT),
    added: totalAdded,
    removed: totalRemoved,
    totalFiles,
    truncated: totalFiles > MAX_FILES_PER_SNAPSHOT,
  };
}

function readTimeoutMs(raw: unknown, fallback: number): number {
  return typeof raw === "number" && Number.isFinite(raw) && raw > 0 ? Math.min(raw, 15_000) : fallback;
}

/** Capture repository + linked worktree tree hashes before a managed turn starts. */
export async function captureGitTurnBaseline(params: JsonObject): Promise<JsonObject> {
  if (process.env.LOOPX_DISABLE_GIT_TURN_SNAPSHOT === "1") {
    return { baseline: null };
  }
  const workDir = optionalNonEmptyString(params.work_dir, "work_dir");
  if (!workDir || !existsSync(workDir)) {
    return { baseline: null };
  }
  const timeoutMs = readTimeoutMs(params.timeout_ms, 1500);
  const top = await runGit(workDir, ["rev-parse", "--show-toplevel"], timeoutMs);
  if (!top || top.code !== 0) {
    return { baseline: null };
  }
  const turnRoot = safeRealpath(top.stdout.trim());
  const { mainRoot, entries, listed } = await listEligibleWorktrees(turnRoot, timeoutMs);
  if (!listed || entries.length === 0) {
    return { baseline: null };
  }
  const knownWorktreesComplete = entries.length <= MAX_KNOWN_WORKTREES;
  const knownWorktreeHeads: Record<string, string | null> = {};
  const pathsByIdentity: Record<string, string> = {};
  const knownEntries = entries.slice(0, MAX_KNOWN_WORKTREES);
  // The full scan prioritizes the turn checkout even when it sorts past the metadata cap.
  if (!knownWorktreesComplete && !knownEntries.some(entry => entry.path === turnRoot)) {
    const turn = entries.find(entry => entry.path === turnRoot);
    if (turn) knownEntries[MAX_KNOWN_WORKTREES - 1] = turn;
  }
  for (const entry of knownEntries) {
    if (entry.identity) pathsByIdentity[entry.identity] = entry.path;
    knownWorktreeHeads[entry.path] = entry.head;
  }
  const { states, scanComplete } = await snapshotWorktrees(mainRoot, entries, timeoutMs, {
    priorityRoot: turnRoot,
  });
  if (Object.keys(states).length === 0) {
    return { baseline: null };
  }
  return {
    baseline: {
      repo_root: mainRoot,
      turn_root: turnRoot,
      scan_complete: scanComplete,
      known_worktrees_complete: knownWorktreesComplete,
      worktree_paths_by_identity: pathsByIdentity,
      known_worktree_heads: knownWorktreeHeads as unknown as JsonObject,
      worktrees: states as unknown as JsonObject,
    },
  };
}

/** Compute bounded, public-safe net Git changes across the repository and linked worktrees. */
export async function computeGitTurnChanges(params: JsonObject): Promise<JsonObject> {
  if (process.env.LOOPX_DISABLE_GIT_TURN_SNAPSHOT === "1") {
    return { git_changes: null };
  }
  if (params.baseline === null || params.baseline === undefined) {
    return { git_changes: null };
  }
  const baseline = requireJsonObject(params.baseline, "baseline");
  const repoRoot = requireNonEmptyString(baseline.repo_root, "baseline.repo_root");
  const turnRoot = typeof baseline.turn_root === "string" && baseline.turn_root.trim()
    ? baseline.turn_root.trim()
    : repoRoot;
  const baselineScanComplete = baseline.scan_complete === true;
  const knownWorktreesComplete = baseline.known_worktrees_complete === true;
  const rawKnownHeads = baseline.known_worktree_heads;
  const knownWorktreeHeads: Record<string, unknown> | null =
    rawKnownHeads && typeof rawKnownHeads === "object" && !Array.isArray(rawKnownHeads)
      ? (rawKnownHeads as Record<string, unknown>)
      : null;
  const beforeWorktrees = requireJsonObject(baseline.worktrees, "baseline.worktrees");
  const timeoutMs = readTimeoutMs(params.timeout_ms, 2000);

  const { mainRoot, entries, listed } = await listEligibleWorktrees(repoRoot, timeoutMs);
  if (!listed || entries.length === 0) {
    return { git_changes: null };
  }

  // Resolve once for both scan priority and comparison. A fresh checkout at
  // a vacated path must not inherit the old checkout's tree. Older snapshots
  // and filesystems without directory IDs retain path matching.
  const pathsByIdentity = baseline.worktree_paths_by_identity === undefined
    ? null
    : requireJsonObject(baseline.worktree_paths_by_identity, "baseline.worktree_paths_by_identity");
  const previousPaths = new Map<string, string>();
  const priorityPaths = new Set<string>();
  const preferredPaths = new Set<string>();
  let priorityRoot: string | undefined;
  for (const entry of entries) {
    const previous = pathsByIdentity && entry.identity ? pathsByIdentity[entry.identity] : entry.path;
    if (typeof previous === "string") {
      previousPaths.set(entry.path, previous);
      if (previous === turnRoot) priorityRoot = entry.path;
      if (Object.hasOwn(beforeWorktrees, previous)) preferredPaths.add(entry.path);
    }
    if (knownWorktreeHeads && typeof previous === "string" && Object.hasOwn(knownWorktreeHeads, previous)) {
      const beforeHead = knownWorktreeHeads[previous];
      if (typeof beforeHead === "string" && beforeHead.length >= 40 && entry.head && entry.head !== beforeHead) {
        priorityPaths.add(entry.path);
      }
    } else if ((knownWorktreeHeads ? knownWorktreesComplete : baselineScanComplete) && !preferredPaths.has(entry.path)) {
      priorityPaths.add(entry.path);
    }
  }

  const { states: afterStates } = await snapshotWorktrees(mainRoot, entries, timeoutMs, {
    priorityRoot,
    priorityPaths,
    preferredPaths,
  });
  if (Object.keys(afterStates).length === 0) {
    return { git_changes: null };
  }

  const siblingRels = new Map<string, Set<string>>();
  for (const [key, state] of Object.entries(afterStates)) {
    const nested = new Set<string>();
    for (const other of entries) {
      if (other.path === key) continue;
      const rel = relative(state.path, other.path).split("\\").join("/");
      if (rel && rel !== "." && !rel.startsWith("..") && !isAbsolute(rel)) {
        nested.add(rel);
      }
    }
    siblingRels.set(key, nested);
  }

  interface CandidateSummary {
    schema_version: string;
    worktree_rel: string;
    branch: string | null;
    before_ref: string;
    after_ref: string;
    files: JsonObject[];
    added: number;
    removed: number;
    total_files: number;
    truncated: boolean;
    other_worktrees?: JsonObject[];
  }

  const candidates: CandidateSummary[] = [];
  for (const [key, after] of Object.entries(afterStates)) {
    const previous = previousPaths.get(key);
    const rawBefore = previous ? beforeWorktrees[previous] : undefined;
    let beforeRef: string;
    let afterRef = after.tree;
    if (rawBefore && typeof rawBefore === "object" && !Array.isArray(rawBefore)) {
      const before = rawBefore as JsonObject;
      const beforeTree = typeof before.tree === "string" ? before.tree : "";
      const beforeHead = typeof before.head === "string" ? before.head : null;
      if (beforeTree === after.tree && beforeHead === after.head) {
        continue;
      }
      beforeRef = beforeTree || EMPTY_TREE_SHA;
    } else if (previous && knownWorktreeHeads && Object.hasOwn(knownWorktreeHeads, previous)) {
      // Pre-existing worktree that exceeded MAX_WORKTREES or baseline deadline:
      // we only recorded its prior HEAD commit (no working-tree baseline), so compare
      // beforeHead..after.head to avoid attributing pre-existing untracked/dirty files.
      const beforeHead = typeof knownWorktreeHeads[previous] === "string" ? knownWorktreeHeads[previous] : null;
      if (!beforeHead || beforeHead.length < 40 || !after.head || after.head === beforeHead) {
        continue;
      }
      beforeRef = beforeHead;
      afterRef = after.head;
    } else {
      // Only attribute merge-base diff to an unseen worktree when baseline enumerated every live
      // pre-existing worktree; otherwise an unscanned pre-existing worktree could credit old commits.
      if (!knownWorktreesComplete && !baselineScanComplete) {
        continue;
      }
      beforeRef = await mergeBaseForNewWorktree(after.path, after.head, timeoutMs);
    }

    const summary = await diffTreeSummary(
      after.path,
      beforeRef,
      afterRef,
      timeoutMs,
      siblingRels.get(key) ?? new Set<string>(),
    );
    if (summary.files.length === 0) continue;
    candidates.push({
      schema_version: "git_turn_changes_v0",
      worktree_rel: after.rel_path,
      branch: after.branch,
      before_ref: beforeRef,
      after_ref: afterRef,
      files: summary.files,
      added: summary.added,
      removed: summary.removed,
      total_files: summary.totalFiles,
      truncated: summary.truncated,
    });
  }

  if (candidates.length === 0) {
    return { git_changes: null };
  }

  candidates.sort((a, b) => {
    const aIso = a.worktree_rel ? 1 : 0;
    const bIso = b.worktree_rel ? 1 : 0;
    if (aIso !== bIso) return bIso - aIso;
    return b.total_files - a.total_files;
  });

  const primary = candidates[0]!;
  if (candidates.length > 1) {
    primary.other_worktrees = candidates.slice(1, 4).map((item) => ({
      worktree_rel: item.worktree_rel,
      branch: item.branch,
      before_ref: item.before_ref,
      after_ref: item.after_ref,
      files: item.files.slice(0, MAX_SECONDARY_FILES),
      total_files: item.total_files,
      added: item.added,
      removed: item.removed,
      truncated: item.truncated || item.total_files > MAX_SECONDARY_FILES,
    }));
  }

  return { git_changes: primary as unknown as JsonObject };
}
