import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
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
  try {
    const nonGit = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_baseline", {
      work_dir: tmp,
    }) as Record<string, unknown>;
    assert.equal(nonGit.baseline, null);

    const repo = initRepo(tmp);
    const base = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_baseline", {
      work_dir: repo,
    }) as Record<string, unknown>;
    assert.ok(base.baseline);

    const noop = await dispatchEffectRuntimeMethod(handlers, "chat.turn.git_changes", {
      baseline: base.baseline,
    }) as Record<string, unknown>;
    assert.equal(noop.git_changes, null);
  } finally {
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
