import { execFile } from 'node:child_process';
import { appendFileSync, cpSync, existsSync, lstatSync, mkdirSync, readFileSync, realpathSync } from 'node:fs';
import { basename, dirname, join, resolve } from 'node:path';
import { gitWorktreeRoot } from './git.js';

/**
 * Git worktrees for forked threads: the copy of a conversation gets a checkout of its own, on a
 * branch of its own, next to the others in `<repository>/.worktrees/`. Everything here is plain
 * `git`: the hub keeps nothing about a worktree that git does not keep itself, apart from which
 * thread stands in it.
 */

/** Where worktrees go, inside the repository's own working directory. */
export const WORKTREES_DIR = '.worktrees';

/** More than this left untracked is not carried along: it is a data set, not work in progress. */
const MAX_UNTRACKED_FILES = 5000;
const MAX_UNTRACKED_BYTES = 500 * 1024 * 1024;

/** Where a directory stands in a git repository. */
export interface Checkout {
  /** The root of the checkout the directory is in: the repository itself or one of its worktrees. */
  top: string;
  /** The repository's own working directory. `.worktrees/` goes here. */
  main: string;
  /** The directory within the checkout, relative to its root. Empty at the root. */
  prefix: string;
  /** The branch checked out there, or null when HEAD is detached. */
  branch: string | null;
}

export interface Worktree {
  /** The root of the new checkout. */
  root: string;
  branch: string;
}

function git(cwd: string, args: string[]): Promise<string> {
  const env: NodeJS.ProcessEnv = { ...process.env, GIT_TERMINAL_PROMPT: '0', GIT_EDITOR: 'true', LC_ALL: 'C' };
  for (const key of ['GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_COMMON_DIR']) delete env[key];
  return new Promise((resolvePromise, reject) => {
    execFile(
      'git',
      args,
      // Never wait for a password or an editor: there is nobody at this terminal.
      { cwd, maxBuffer: 64 * 1024 * 1024, env },
      (err, stdout, stderr) => {
        if (err) reject(new Error((stderr || err.message).trim().split('\n').slice(-1)[0] || `git ${args[0]} failed`, { cause: err }));
        else resolvePromise(stdout);
      },
    );
  });
}

/**
 * Where `cwd` stands in a repository a worktree can be added to, or null: not in a repository,
 * no commit yet, or a layout this does not handle (a bare repository, a submodule).
 */
export async function findCheckout(cwd: string): Promise<Checkout | null> {
  let out: string;
  try {
    out = await git(cwd, ['rev-parse', '--show-toplevel', '--git-common-dir', '--show-prefix']);
    await git(cwd, ['rev-parse', '--verify', '--quiet', 'HEAD^{commit}']);
  } catch {
    return null;
  }
  const [top, common, prefix = ''] = out.split('\n');
  // The common directory is `<repository>/.git` for an ordinary repository and for every worktree of it.
  const commonDir = resolve(cwd, common);
  if (!top || basename(commonDir) !== '.git') return null;
  const branch = await git(cwd, ['symbolic-ref', '--quiet', '--short', 'HEAD']).then(
    (s) => s.trim() || null,
    () => null,
  );
  return { top, main: dirname(commonDir), prefix: prefix.replace(/\/+$/, ''), branch };
}

// A failed checkout probe is ambiguous. Never turn a broken or unsupported
// repository into permission to run the worker in the source directory.
export async function isPlainDirectory(cwd: string): Promise<boolean> {
  if (gitWorktreeRoot(cwd)) return false;
  // Bare repositories have no .git marker.
  return git(cwd, ['rev-parse', '--git-dir']).then(() => false, err => err.cause?.code === 128);
}

/** How many files differ from the last commit: changed, staged or new. Ignored files do not count. */
export async function countChanges(top: string): Promise<number> {
  return statusCount(top, false);
}

async function statusCount(top: string, removing: boolean): Promise<number> {
  const out = await git(top, ['status', '--porcelain=v1', '-z', '--untracked-files=all',
    ...(removing ? ['--ignored=matching', '--ignore-submodules=none'] : [])]);
  // A rename takes two entries, the old name following the new one; it is one change.
  let count = 0;
  const entries = out.split('\0').filter(Boolean);
  for (let i = 0; i < entries.length; i++) {
    count += 1;
    if (entries[i][0] === 'R' || entries[i][0] === 'C') i += 1;
  }
  return count;
}

/** Makes sure git does not report `.worktrees/` as new files, without touching the tracked `.gitignore`. */
async function ignoreWorktreesDir(main: string): Promise<void> {
  const ignored = await git(main, ['check-ignore', '--quiet', `${WORKTREES_DIR}/probe`]).then(
    () => true,
    () => false,
  );
  if (ignored) return;
  const exclude = join(main, '.git', 'info', 'exclude');
  mkdirSync(dirname(exclude), { recursive: true });
  const current = existsSync(exclude) ? readFileSync(exclude, 'utf8') : '';
  appendFileSync(exclude, `${current && !current.endsWith('\n') ? '\n' : ''}/${WORKTREES_DIR}/\n`);
}

/** Brings what is not committed in `from` over to `to`, a checkout of the same commit. `from` is left as it is. */
async function carryChanges(from: string, to: string): Promise<void> {
  // Changes to tracked files, staged or not: a stash that is never stored anywhere, applied over there.
  // The identity is for that throwaway commit only: a machine without one configured must still
  // work, and one that signs its commits must not be asked for a key.
  const throwaway = ['-c', 'user.name=loopx-workbench', '-c', 'user.email=hub@localhost', '-c', 'commit.gpgsign=false'];
  const stash = (await git(from, [...throwaway, 'stash', 'create'])).trim();
  if (stash) {
    await git(to, ['stash', 'apply', '--index', stash]).catch(() => git(to, ['stash', 'apply', stash]));
  }

  // New files git does not know yet. Ignored ones stay behind: dependencies, build output, secrets.
  const untracked = (await git(from, ['ls-files', '--others', '--exclude-standard', '-z'])).split('\0').filter(Boolean);
  // A nested repository shows up as a directory; it is not this repository's work.
  const files = untracked.filter((f) => !f.endsWith('/'));
  if (files.length > MAX_UNTRACKED_FILES) throw new Error(`${files.length} untracked files are too many to bring along; commit or ignore them first`);
  let bytes = 0;
  for (const file of files) {
    const stat = lstatSync(join(from, file));
    bytes += stat.size;
    if (bytes > MAX_UNTRACKED_BYTES) throw new Error('the untracked files are too large to bring along; commit or ignore them first');
  }
  for (const file of files) {
    mkdirSync(dirname(join(to, file)), { recursive: true });
    cpSync(join(from, file), join(to, file), { verbatimSymlinks: true });
  }
}

function checkTreeLocation(main: string, tree: Worktree): void {
  const name = basename(tree.root);
  const container = join(main, WORKTREES_DIR);
  if (tree.root !== join(container, name) || tree.branch !== `loopx-workbench/${name}`
      || lstatSync(container, { throwIfNoEntry: false })?.isSymbolicLink()
      || lstatSync(tree.root, { throwIfNoEntry: false })?.isSymbolicLink()) {
    throw new Error('worktree location changed');
  }
}

/** Check Git's current registration, including missing directories. A saved path alone is insufficient. */
async function registeredHead(main: string, tree: Worktree): Promise<string> {
  checkTreeLocation(main, tree);
  const root = join(realpathSync(main), WORKTREES_DIR, basename(tree.root));
  const list = await git(main, ['worktree', 'list', '--porcelain', '-z']);
  const record = list.split('\0\0').map(row => row.split('\0')).find(fields => fields[0] === 'worktree ' + root);
  const head = record?.find(field => field.startsWith('HEAD '))?.slice(5);
  if (!head || !record?.includes('branch refs/heads/' + tree.branch)
      || record.some(field => field === 'locked' || field.startsWith('locked '))) {
    throw new Error('worktree registration changed or locked');
  }
  if (existsSync(root)) {
    const current = await findCheckout(root);
    if (!current || !samePath(current.top, root) || !samePath(current.main, main) || current.branch !== tree.branch) {
      throw new Error('worktree checkout changed');
    }
  }
  return head;
}

/**
 * Adds a worktree named `name` on a new branch, at the commit `from` is on, with whatever is not
 * committed there brought along. Roll back failed copies only while the new checkout still matches.
 */
export async function addWorktree(from: Checkout, name: string): Promise<Worktree> {
  const tree: Worktree = { root: join(from.main, WORKTREES_DIR, name), branch: `loopx-workbench/${name}` };
  checkTreeLocation(from.main, tree);
  if (existsSync(tree.root)) throw new Error(`${tree.root} already exists`);
  await ignoreWorktreesDir(from.main);
  await git(from.top, ['worktree', 'add', '--quiet', '-b', tree.branch, tree.root, 'HEAD']);
  try {
    await carryChanges(from.top, tree.root);
  } catch (err) {
    await rollbackWorktree(from, tree);
    throw err;
  }
  return tree;
}

/** What would be lost with a worktree: files not committed there, and commits only its branch has. */
export async function worktreeLeftovers(main: string, tree: Worktree): Promise<{ changes: number; commits: number }> {
  return leftoversAt(main, tree, await registeredHead(main, tree));
}

async function leftoversAt(main: string, tree: Worktree, head: string) {
  if (existsSync(tree.root)) {
    // Skip-worktree and assume-unchanged can hide edits even from a clean status.
    const index = await git(tree.root, ['ls-files', '-v', '-z']);
    if (index.split('\0').some(row => row && !row.startsWith('H '))) throw new Error('worktree index hides changes');
  }
  const changes = existsSync(tree.root) ? await statusCount(tree.root, true) : 0;
  const count = (await git(main, ['rev-list', '--count', head, '--not', `--exclude=${tree.branch}`, '--branches', '--remotes'])).trim();
  const commits = count ? Number(count) : NaN;
  if (!Number.isSafeInteger(commits) || commits < 0) throw new Error('unknown worktree commit count');
  return { changes, commits };
}

// Only copied, byte-identical untracked files can be discarded by automatic rollback.
// Keep staged or tracked edits, hidden files, unsupported file types and ambiguous copies.
async function onlySourceCopies(from: Checkout, tree: Worktree, changes: number): Promise<boolean> {
  const files = (await git(tree.root, ['ls-files', '--others', '--exclude-standard', '-z'])).split('\0').filter(Boolean);
  if (files.length !== changes || files.length > MAX_UNTRACKED_FILES) return false;
  const originals = new Set((await git(from.top, ['ls-files', '--others', '--exclude-standard', '-z'])).split('\0'));
  let bytes = 0;
  for (const file of files) {
    if (!originals.has(file) || file.endsWith('/') || file.includes('\uFFFD')) return false;
    const source = lstatSync(join(from.top, file));
    const copy = lstatSync(join(tree.root, file));
    bytes += copy.size;
    if (!source.isFile() || !copy.isFile() || source.mode !== copy.mode || source.size !== copy.size
        || bytes > MAX_UNTRACKED_BYTES) return false;
  }
  // Compare raw file contents without writing objects or applying repository filters.
  for (let i = 0; i < files.length; i += 64) {
    const args = ['hash-object', '--no-filters', '--', ...files.slice(i, i + 64)];
    if (await git(from.top, args) !== await git(tree.root, args)) return false;
  }
  return true;
}

/** Called only before a newly created checkout has a durable thread. Preserve the original failure. */
export async function rollbackWorktree(from: Checkout, tree: Worktree): Promise<void> {
  try {
    const head = await registeredHead(from.main, tree);
    if (!existsSync(tree.root) || (await git(from.top, ['rev-parse', 'HEAD'])).trim() !== head) return;
    const left = await leftoversAt(from.main, tree, head);
    if (left.commits || (left.changes && !await onlySourceCopies(from, tree, left.changes))) return;
    await removeRegistered(from.main, tree, head, left.changes > 0);
  } catch {
    // Git could not establish ownership or finish cleanup. Never retry with broader deletion.
    console.warn('Worktree rollback incomplete. Check the retained checkout and branch.');
  }
}

/** Remove only the registered checkout. Never prune other sessions' missing directories. */
export async function removeWorktree(main: string, tree: Worktree, force = false): Promise<void> {
  const head = await registeredHead(main, tree);
  if (!force) {
    const left = await leftoversAt(main, tree, head);
    if (left.commits || left.changes) throw new Error('worktree changed during removal');
  }
  await removeRegistered(main, tree, head, force);
}

async function removeRegistered(main: string, tree: Worktree, head: string, force: boolean): Promise<void> {
  if (await registeredHead(main, tree) !== head) throw new Error('worktree branch changed during removal');
  await git(main, ['worktree', 'remove', ...(force ? ['--force'] : []), '--', tree.root]);
  const ref = 'refs/heads/' + tree.branch;
  const remaining = await git(main, ['worktree', 'list', '--porcelain', '-z']);
  if (remaining.split('\0').includes('branch ' + ref)) throw new Error('worktree branch is in use');
  // Compare and delete atomically so a later branch update survives.
  await git(main, ['update-ref', '--no-deref', '-d', ref, head]);
}

/** True when two paths are the same directory, however they are spelled. */
export function samePath(a: string, b: string): boolean {
  const real = (p: string) => {
    try {
      return realpathSync(p);
    } catch {
      return resolve(p);
    }
  };
  return real(a) === real(b);
}

/**
 * Makes `dir` a repository with one empty commit, so a worktree can be added to it at once. The
 * commit is made as whoever git is set up for; on a machine with no identity, as the hub.
 */
export async function initRepository(dir: string): Promise<void> {
  await git(dir, ['init', '--quiet']);
  const message = ['commit', '--quiet', '--allow-empty', '-m', 'Initial commit'];
  await git(dir, message).catch(() =>
    git(dir, ['-c', 'user.name=loopx-workbench', '-c', 'user.email=hub@localhost', '-c', 'commit.gpgsign=false', ...message]),
  );
}
