import assert from "node:assert/strict";
import test from "node:test";

import {
  canonicalWriteScope,
  normalizeWriteScopes,
  TODO_WRITE_SCOPE_MAX_CHARS,
} from "../../loopx/control_plane/work_items/write_scope_codec.ts";

test("canonicalWriteScope accepts repository-relative paths, repo root, and slash-bearing glob classes", () => {
  assert.equal(canonicalWriteScope("src/main.ts"), "src/main.ts");
  assert.equal(canonicalWriteScope("  ./src//sub/./main.ts  "), "src/sub/main.ts");
  assert.equal(canonicalWriteScope("src/"), "src/");
  assert.equal(canonicalWriteScope("./"), "./");
  assert.equal(canonicalWriteScope("././"), "./");
  assert.equal(canonicalWriteScope("**"), "**");
  assert.equal(canonicalWriteScope("src/[]/./]x"), "src/[]/./]x");
  assert.equal(canonicalWriteScope("src/[!]/./]x"), "src/[!]/./]x");
  assert.equal(canonicalWriteScope("src/[a/..]/file.ts"), "src/[a/..]/file.ts");
  assert.equal(canonicalWriteScope("src/foo:bar.ts"), "src/foo:bar.ts");

  const maxLenScope = "a".repeat(TODO_WRITE_SCOPE_MAX_CHARS);
  assert.equal(canonicalWriteScope(maxLenScope), maxLenScope);
});

test("canonicalWriteScope rejects drive letters, backslashes, control chars, traversal, and dot-only scopes", () => {
  const rejected = [
    "",
    "   ",
    "a".repeat(TODO_WRITE_SCOPE_MAX_CHARS + 1),
    "/etc/passwd",
    "~/secret",
    "C:/Windows/System32",
    "c:/repo/file.ts",
    "D:secret.txt",
    "z:foo/bar",
    "src\\file.ts",
    "..\\..\\etc\\passwd",
    "src\\..\\..\\secret.txt",
    "..",
    "../secret.txt",
    "src/../secret.txt",
    "src/..",
    ".",
    "./.",
    "././.",
    "src/foo bar.ts",
    "src/foo\tbar.ts",
    "src/foo\nbar.ts",
    "src/foo<bar>.ts",
    "src/foo\x00bar.ts",
    "src/foo\x07bar.ts",
    "src/foo\x1bbar.ts",
    "src/foo\x7fbar.ts",
    "\x00",
  ];
  for (const raw of rejected) {
    assert.equal(canonicalWriteScope(raw), null, `expected rejection for ${JSON.stringify(raw)}`);
  }
});

test("normalizeWriteScopes filters rejected entries while preserving valid spellings and order", () => {
  assert.deepEqual(
    normalizeWriteScopes([
      "C:/Windows/System32",
      "D:secret.txt",
      "..\\..\\etc\\passwd",
      ".",
      "./.",
      "src/foo\x00bar.ts",
      "src/foo\x07bar.ts",
      "src/main.ts",
      "./",
      "src/main.ts",
      "src/[]/./]x",
    ]),
    ["src/main.ts", "./", "src/[]/./]x"],
  );
});
