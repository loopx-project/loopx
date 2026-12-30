import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { chmodSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, symlinkSync, writeFileSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { delimiter, dirname, join } from "node:path";
import test from "node:test";

import {
  createEffectRuntimeHandlers,
  dispatchEffectRuntimeMethod,
} from "../../loopx/control_plane/effect_runtime_handlers.ts";

const handlers = createEffectRuntimeHandlers({
  fingerprint: "test-fingerprint",
  requestShutdown: () => undefined,
});

function git(cwd: string, ...args: string[]): string {
  return execFileSync("git", ["-C", cwd, ...args], {
    encoding: "utf8",
    stdio: ["pipe", "pipe", "pipe"],
  }).trim();
}

function initRepo(dir: string): string {
  const repo = join(dir, "repo");
  mkdirSync(repo, { recursive: true });
  git(repo, "init", "-b", "main");
  git(repo, "config", "user.name", "Test User");
  git(repo, "config", "user.email", "test@example.com");
  writeFileSync(join(repo, "app.txt"), "line1\nline2\n");
  git(repo, "add", ".");
  git(repo, "commit", "-m", "initial");
  return repo;
}

test("non-git directory and clean no-op turn return null", async () => {
  const tmp = mkdtempSync(join(tmpdir(), "loopx-git-snap-ts-"));
  const prevCeiling = process.env.GIT_CEILING_DIRECTORIES;
  try {
    const parent = dirname(tmp);
    const ceilings = Array.from(new Set([parent, realpathSync(parent)])).join(delimiter);
    process.env.GIT_CEILING_DIRECTORIES = ceilings;

    const nonGit = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_baseline", {
      work_dir: tmp,
    }) as Record<string, unknown>;
    assert.equal(nonGit.baseline, null);

    if (prevCeiling === undefined) delete process.env.GIT_CEILING_DIRECTORIES;
    else process.env.GIT_CEILING_DIRECTORIES = prevCeiling;

    const repo = initRepo(tmp);
    const base = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_baseline", {
      work_dir: repo,
    }) as Record<string, any>;
    assert.ok(base.baseline);
    assert.equal(base.baseline.scan_complete, true);
    assert.ok(typeof base.baseline.turn_root === "string" && base.baseline.turn_root.length > 0);

    const noop = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_changes", {
      baseline: base.baseline,
    }) as Record<string, unknown>;
    assert.equal(noop.git_changes, null);
  } finally {
    if (prevCeiling === undefined) delete process.env.GIT_CEILING_DIRECTORIES;
    else process.env.GIT_CEILING_DIRECTORIES = prevCeiling;
    rmSync(tmp, { recursive: true, force: true });
  }
});

test("uncommitted and untracked edits are captured without mutating real .git/index", async () => {
  const tmp = mkdtempSync(join(tmpdir(), "loopx-git-snap-ts-"));
  try {
    const repo = initRepo(tmp);
    const indexPath = join(repo, ".git", "index");
    const indexBefore = readFileSync(indexPath);

    const base = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_baseline", {
      work_dir: repo,
    }) as Record<string, unknown>;
    writeFileSync(join(repo, "app.txt"), "line1\nline2-edited\nline3\n");
    writeFileSync(join(repo, "new_file.txt"), "hello\nworld\n");

    const res = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_changes", {
      baseline: base.baseline,
    }) as Record<string, any>;
    const changes = res.git_changes;
    assert.ok(changes);
    assert.equal(changes.branch, "main");
    assert.equal(changes.worktree_rel, "");
    assert.equal(changes.total_files, 2);
    assert.equal(changes.added, 4);
    assert.equal(changes.removed, 1);
    assert.deepEqual(readFileSync(indexPath), indexBefore);
    assert.ok(!JSON.stringify(changes).includes(tmp));

    const diff = git(repo, "diff", changes.before_ref, changes.after_ref, "--", "app.txt");
    assert.match(diff, /\+line2-edited/);
    assert.match(diff, /-line2/);
  } finally {
    rmSync(tmp, { recursive: true, force: true });
  }
});

test("committed edits and mid-turn newly spawned worktree are captured without leaking host paths", async () => {
  const tmp = mkdtempSync(join(tmpdir(), "loopx-git-snap-ts-"));
  try {
    const repo = initRepo(tmp);
    const base = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_baseline", {
      work_dir: repo,
    }) as Record<string, unknown>;

    const wt = join(repo, ".local", "worktrees", "slice-1");
    mkdirSync(join(repo, ".local", "worktrees"), { recursive: true });
    git(repo, "worktree", "add", "-b", "codex/slice-1", wt, "main");
    writeFileSync(join(wt, "feature.ts"), "export function run() {\n  return 42;\n}\n");
    git(wt, "add", "feature.ts");
    git(wt, "commit", "-m", "add feature");

    const res = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_changes", {
      baseline: base.baseline,
    }) as Record<string, any>;
    const changes = res.git_changes;
    assert.ok(changes);
    assert.equal(changes.worktree_rel, ".local/worktrees/slice-1");
    assert.equal(changes.branch, "codex/slice-1");
    assert.equal(changes.total_files, 1);
    assert.equal(changes.added, 3);
    assert.equal(changes.removed, 0);
    assert.deepEqual(changes.files, [{ path: "feature.ts", status: "A", added: 3, removed: 0 }]);
    assert.ok(!JSON.stringify(changes).includes(tmp));

    const diff = git(wt, "diff", changes.before_ref, changes.after_ref, "--", "feature.ts");
    assert.match(diff, /\+  return 42;/);
  } finally {
    rmSync(tmp, { recursive: true, force: true });
  }
});

test("linked worktree baseline excludes nested sibling gitlinks and preserves main-relative worktree_rel", async () => {
  const tmp = mkdtempSync(join(tmpdir(), "loopx-git-snap-ts-"));
  try {
    const repo = initRepo(tmp);
    const wt = join(repo, ".worktrees", "slice-auth");
    git(repo, "worktree", "add", "-b", "codex/slice-auth", wt, "main");

    // Capture baseline from inside the un-gitignored linked worktree.
    const base = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_baseline", {
      work_dir: wt,
    }) as Record<string, unknown>;

    writeFileSync(join(wt, "guard.ts"), "export const ALLOW = true;\n");
    git(wt, "add", "guard.ts");
    git(wt, "commit", "-m", "add guard");

    const res = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_changes", {
      baseline: base.baseline,
    }) as Record<string, any>;
    const changes = res.git_changes;
    assert.ok(changes);
    assert.equal(changes.worktree_rel, ".worktrees/slice-auth");
    assert.equal(changes.branch, "codex/slice-auth");
    assert.equal(changes.total_files, 1);
    assert.deepEqual(changes.files, [{ path: "guard.ts", status: "A", added: 1, removed: 0 }]);
    assert.equal("other_worktrees" in changes, false);
  } finally {
    rmSync(tmp, { recursive: true, force: true });
  }
});

test("35 live worktrees prioritize turn checkout so only this turn edit is reported", async () => {
  const tmp = mkdtempSync(join(tmpdir(), "loopx-git-snap-ts-"));
  try {
    const repo = initRepo(tmp);
    const wtRoot = join(tmp, "wts");
    mkdirSync(wtRoot, { recursive: true });
    let lastWt = repo;
    for (let i = 0; i < 34; i += 1) {
      const wt = join(wtRoot, `wt-${String(i).padStart(2, "0")}`);
      git(repo, "worktree", "add", "-b", `codex/wt-${i}`, wt, "main");
      lastWt = wt;
    }

    // Add a pre-existing commit on the last worktree before the turn starts.
    writeFileSync(join(lastWt, "earlier.txt"), "earlier\ncommit\nlines\n");
    git(lastWt, "add", "earlier.txt");
    git(lastWt, "commit", "-m", "earlier commit before turn");

    const base = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_baseline", {
      work_dir: lastWt,
    }) as Record<string, any>;
    assert.ok(base.baseline);
    assert.equal(base.baseline.scan_complete, false);
    assert.equal(base.baseline.turn_root, realpathSync(lastWt));
    assert.ok(realpathSync(lastWt) in base.baseline.worktrees);

    // Now make a single-line edit during the turn.
    writeFileSync(join(lastWt, "turn_edit.txt"), "this turn only\n");

    const res = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_changes", {
      baseline: base.baseline,
    }) as Record<string, any>;
    const changes = res.git_changes;
    assert.ok(changes, "turn checkout must not be dropped by MAX_WORKTREES");
    assert.equal(changes.branch, "codex/wt-33");
    assert.equal(changes.worktree_rel, "wt-33");
    assert.equal(changes.total_files, 1);
    assert.deepEqual(changes.files, [{ path: "turn_edit.txt", status: "A", added: 1, removed: 0 }]);
  } finally {
    rmSync(tmp, { recursive: true, force: true });
  }
});

test("incomplete baseline deadline skips merge-base attribution for unscanned pre-existing worktrees", async () => {
  const tmp = mkdtempSync(join(tmpdir(), "loopx-git-snap-ts-"));
  const prevPath = process.env.PATH;
  try {
    const repo = initRepo(tmp);
    const slowWt = join(tmp, "slow-wt");
    git(repo, "worktree", "add", "-b", "codex/slow-wt", slowWt, "main");
    writeFileSync(join(slowWt, "preexisting.txt"), "old1\nold2\nold3\n");
    git(slowWt, "add", "preexisting.txt");
    git(slowWt, "commit", "-m", "preexisting commit");

    // Wrap git so baseline status on slow-wt stalls past timeout_ms and leaves baseline incomplete.
    const realGit = execFileSync("which", ["git"], { encoding: "utf8" }).trim();
    const binDir = join(tmp, "fake-bin");
    mkdirSync(binDir, { recursive: true });
    const marker = join(tmp, "slow-mode");
    writeFileSync(marker, "1");
    const wrapper = join(binDir, "git");
    writeFileSync(
      wrapper,
      `#!/bin/sh
if [ -f "${marker}" ]; then
  case "$*" in
    *"slow-wt"*"status"*)
      sleep 0.35
      ;;
  esac
fi
exec "${realGit}" "$@"
`,
    );
    chmodSync(wrapper, 0o755);
    process.env.PATH = `${binDir}${delimiter}${prevPath ?? ""}`;

    const base = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_baseline", {
      work_dir: repo,
      timeout_ms: 250,
    }) as Record<string, any>;
    assert.ok(base.baseline);
    assert.equal(base.baseline.scan_complete, false);
    assert.ok(!(realpathSync(slowWt) in base.baseline.worktrees));

    // Lift slow mode before post-turn scan so slowWt IS scanned in afterStates.
    rmSync(marker, { force: true });

    const res = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_changes", {
      baseline: base.baseline,
      timeout_ms: 2000,
    }) as Record<string, any>;
    assert.equal(res.git_changes, null, "unscanned pre-existing worktree commits must not be credited to this turn");
  } finally {
    if (prevPath === undefined) delete process.env.PATH;
    else process.env.PATH = prevPath;
    rmSync(tmp, { recursive: true, force: true });
  }
});

test("LOOPX_DISABLE_GIT_TURN_SNAPSHOT=1 returns null without spawning git", async () => {
  const tmp = mkdtempSync(join(tmpdir(), "loopx-git-snap-ts-"));
  const prevPath = process.env.PATH;
  const prevDisable = process.env.LOOPX_DISABLE_GIT_TURN_SNAPSHOT;
  try {
    const repo = initRepo(tmp);
    const binDir = join(tmp, "no-git-bin");
    mkdirSync(binDir, { recursive: true });
    const marker = join(tmp, "git-was-called");
    const wrapper = join(binDir, "git");
    writeFileSync(wrapper, `#!/bin/sh\necho called > "${marker}"\nexit 1\n`);
    chmodSync(wrapper, 0o755);
    process.env.PATH = binDir;
    process.env.LOOPX_DISABLE_GIT_TURN_SNAPSHOT = "1";

    const base = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_baseline", {
      work_dir: repo,
    }) as Record<string, unknown>;
    assert.equal(base.baseline, null);
    assert.equal(existsSync(marker), false, "git must not be spawned when snapshot is disabled");

    // Direct call to chat.turn.git_changes must also respect the disable switch without spawning git.
    const direct = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_changes", {
      baseline: { repo_root: repo, turn_root: repo, scan_complete: true, worktrees: {} },
    }) as Record<string, unknown>;
    assert.equal(direct.git_changes, null);
    assert.equal(existsSync(marker), false, "git must not be spawned by computeGitTurnChanges when snapshot is disabled");
  } finally {
    if (prevPath === undefined) delete process.env.PATH;
    else process.env.PATH = prevPath;
    if (prevDisable === undefined) delete process.env.LOOPX_DISABLE_GIT_TURN_SNAPSHOT;
    else process.env.LOOPX_DISABLE_GIT_TURN_SNAPSHOT = prevDisable;
    rmSync(tmp, { recursive: true, force: true });
  }
});

test("symlinked and trailing-slash turn_root still prioritizes the turn checkout", async () => {
  const tmp = mkdtempSync(join(tmpdir(), "loopx-git-snap-ts-"));
  try {
    const repo = initRepo(tmp);
    const wtRoot = join(tmp, "wts");
    mkdirSync(wtRoot, { recursive: true });
    let lastWt = repo;
    for (let i = 0; i < 34; i += 1) {
      const wt = join(wtRoot, `s-${String(i).padStart(2, "0")}`);
      git(repo, "worktree", "add", "-b", `codex/s-${i}`, wt, "main");
      lastWt = wt;
    }
    const linkPath = join(tmp, "last-wt-link");
    symlinkSync(lastWt, linkPath);

    const base = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_baseline", {
      work_dir: `${linkPath}/`,
    }) as Record<string, any>;
    assert.ok(base.baseline);
    assert.equal(base.baseline.turn_root, realpathSync(lastWt));
    assert.ok(realpathSync(lastWt) in base.baseline.worktrees);

    writeFileSync(join(lastWt, "via-link.txt"), "ok\n");
    const res = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_changes", {
      baseline: { ...base.baseline, turn_root: `${linkPath}/` },
    }) as Record<string, any>;
    assert.ok(res.git_changes);
    assert.equal(res.git_changes.branch, "codex/s-33");
    assert.deepEqual(res.git_changes.files, [{ path: "via-link.txt", status: "A", added: 1, removed: 0 }]);
  } finally {
    rmSync(tmp, { recursive: true, force: true });
  }
});

test("moving a fully scanned checkout keeps its dirty baseline even when the old path is reused", async t => {
  const tmp = mkdtempSync(join(tmpdir(), "loopx-git-snap-ts-"));
  t.after(() => rmSync(tmp, { recursive: true, force: true }));
  const repo = initRepo(tmp);
  const old = join(tmp, "old");
  const moved = join(tmp, "moved");
  git(repo, "worktree", "add", "-b", "codex/existing", old, "main");
  writeFileSync(join(old, "prior.txt"), "already here\n");
  git(old, "add", "prior.txt");
  git(old, "commit", "-m", "before turn");
  writeFileSync(join(old, "dirty.txt"), "untracked before turn\n");
  const { baseline } = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_baseline", {
    work_dir: old,
  }) as Record<string, any>;
  assert.equal(baseline.scan_complete, true);
  const read = async () => (await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_changes", {
    baseline: JSON.parse(JSON.stringify(baseline)),
  }) as Record<string, any>).git_changes;

  const legacy = { ...baseline };
  delete legacy.worktree_paths_by_identity;
  const unchanged = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_changes", { baseline: legacy });
  assert.deepEqual(unchanged, { git_changes: null });

  git(repo, "worktree", "move", old, moved);
  assert.equal(await read(), null);
  writeFileSync(join(moved, "turn.txt"), "current\n");
  const change = await read();
  assert.equal(change.worktree_rel, "moved");
  assert.deepEqual(change.files, [{ path: "turn.txt", status: "A", added: 1, removed: 0 }]);
  assert.ok(!JSON.stringify(change).includes(tmp));
  for (const identity of Object.keys(baseline.worktree_paths_by_identity)) {
    assert.ok(!JSON.stringify(change).includes(identity));
  }

  // A different checkout can have the same HEAD as another live checkout.
  git(repo, "worktree", "add", "-b", "codex/new", old, "main");
  writeFileSync(join(old, "new.txt"), "fresh\n");
  const both = await read();
  const paths = [both, ...both.other_worktrees].map(row => [
    row.worktree_rel,
    row.files.map((file: { path: string }) => file.path),
  ]);
  assert.deepEqual(paths.sort(), [["moved", ["turn.txt"]], ["old", ["new.txt"]]]);
});

test("repos with >32 worktrees still capture mid-turn created worktrees and HEAD-changed worktrees without false attribution", async () => {
  const tmp = mkdtempSync(join(tmpdir(), "loopx-git-snap-ts-"));
  try {
    const repo = initRepo(tmp);
    const wtRoot = join(tmp, "wts");
    mkdirSync(wtRoot, { recursive: true });
    const preExisting: string[] = [];
    for (let i = 0; i < 36; i += 1) {
      const wt = join(wtRoot, `pre-${String(i).padStart(2, "0")}`);
      git(repo, "worktree", "add", "-b", `codex/pre-${i}`, wt, "main");
      preExisting.push(wt);
    }

    // Put an earlier commit and untouched dirty file on pre-existing worktree #34 (outside MAX_WORKTREES).
    const untouchedWt = preExisting[34]!;
    writeFileSync(join(untouchedWt, "old.txt"), "preexisting\n");
    git(untouchedWt, "add", "old.txt");
    git(untouchedWt, "commit", "-m", "preexisting commit on untouched worktree");
    writeFileSync(join(untouchedWt, "dirty.txt"), "already dirty before turn\n");

    const base = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_baseline", {
      work_dir: repo,
    }) as Record<string, any>;
    assert.ok(base.baseline);
    assert.equal(base.baseline.scan_complete, false);
    assert.equal(base.baseline.known_worktrees_complete, true);
    assert.ok(!(realpathSync(untouchedWt) in base.baseline.worktrees));
    assert.ok(realpathSync(untouchedWt) in base.baseline.known_worktree_heads);

    const relocated = join(wtRoot, "relocated");
    git(repo, "worktree", "move", untouchedWt, relocated);
    const movedOnly = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_changes", {
      baseline: base.baseline,
    }) as Record<string, any>;
    assert.equal(movedOnly.git_changes, null, "a move alone cannot claim old commits or dirt");

    // 1. Mid-turn newly created worktree (#37) is captured even though baseline.scan_complete is false.
    const newWt = join(repo, ".local", "wt-mid-turn");
    mkdirSync(join(repo, ".local"), { recursive: true });
    git(repo, "worktree", "add", "-b", "codex/mid-turn-new", newWt, "main");
    writeFileSync(join(newWt, "created.ts"), "export const ok = true;\n");
    git(newWt, "add", "created.ts");
    git(newWt, "commit", "-m", "mid-turn worktree commit");

    const afterNew = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_changes", {
      baseline: base.baseline,
    }) as Record<string, any>;
    assert.ok(afterNew.git_changes, "mid-turn worktree must be captured when >32 pre-existing worktrees exist");
    assert.equal(afterNew.git_changes.branch, "codex/mid-turn-new");
    assert.equal(afterNew.git_changes.worktree_rel, ".local/wt-mid-turn");
    assert.deepEqual(afterNew.git_changes.files, [{ path: "created.ts", status: "A", added: 1, removed: 0 }]);
    assert.equal("other_worktrees" in afterNew.git_changes, false);

    // 2. A commit inside an unscanned pre-existing worktree (#35) is detected via HEAD delta,
    // while pre-existing untracked files in that HEAD-only fallback worktree are excluded.
    const original = preExisting[35]!;
    const movedWt = join(wtRoot, "relocated-commit");
    writeFileSync(join(original, "prior.txt"), "untracked before turn\n");
    const base2 = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_baseline", {
      work_dir: repo,
    }) as Record<string, any>;
    assert.ok(!(realpathSync(original) in base2.baseline.worktrees));
    git(repo, "worktree", "move", original, movedWt);
    writeFileSync(join(movedWt, "moved.ts"), "export const moved = 1;\n");
    git(movedWt, "add", "moved.ts");
    git(movedWt, "commit", "-m", "commit in pre-existing unscanned worktree");
    const movedHead = git(movedWt, "rev-parse", "HEAD");

    const afterMove = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_changes", {
      baseline: base2.baseline,
    }) as Record<string, any>;
    assert.ok(afterMove.git_changes, "HEAD-changed pre-existing worktree must be captured");
    assert.equal(afterMove.git_changes.branch, "codex/pre-35");
    assert.equal(afterMove.git_changes.after_ref, movedHead, "after_ref matches HEAD comparison endpoint");
    assert.deepEqual(afterMove.git_changes.files, [{ path: "moved.ts", status: "A", added: 1, removed: 0 }]);
    assert.equal("other_worktrees" in afterMove.git_changes, false);

    // 3. Full-baseline turn checkout still captures uncommitted working-tree edits during the turn.
    const base3 = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_baseline", {
      work_dir: movedWt,
    }) as Record<string, any>;
    assert.ok(realpathSync(movedWt) in base3.baseline.worktrees);
    writeFileSync(join(movedWt, "uncommitted_turn.ts"), "export const live = 2;\n");
    const afterFull = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_changes", {
      baseline: base3.baseline,
    }) as Record<string, any>;
    assert.ok(afterFull.git_changes);
    assert.deepEqual(afterFull.git_changes.files, [{ path: "uncommitted_turn.ts", status: "A", added: 1, removed: 0 }]);
  } finally {
    rmSync(tmp, { recursive: true, force: true });
  }
});
