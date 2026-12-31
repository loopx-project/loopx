import assert from "node:assert/strict";
import test from "node:test";

import {
  canonicalWriteScope,
  normalizeWriteScopes,
  TODO_WRITE_SCOPE_MAX_CHARS,
} from "../../loopx/control_plane/work_items/write_scope_codec.ts";

test("canonicalWriteScope accepts repository-relative paths, repo root, and glob character classes", () => {
  assert.equal(canonicalWriteScope("src/main.ts"), "src/main.ts");
  assert.equal(canonicalWriteScope("  ./src//sub/./main.ts  "), "src/sub/main.ts");
  assert.equal(canonicalWriteScope("src/"), "src/");
  assert.equal(canonicalWriteScope("./"), "./");
  assert.equal(canonicalWriteScope("././"), "./");
  assert.equal(canonicalWriteScope("**"), "**");
  assert.equal(canonicalWriteScope("src/[]/./]x"), "src/[]/./]x");
  assert.equal(canonicalWriteScope("src/[!]/./]x"), "src/[!]/./]x");
  assert.equal(canonicalWriteScope("src/[a/..]/file.ts"), "src/[a/..]/file.ts");
  assert.equal(
    canonicalWriteScope("src/generated/[!\u0000-\u{10ffff}].ts"),
    "src/generated/[!\u0000-\u{10ffff}].ts",
  );
  assert.equal(
    canonicalWriteScope("src/generated/[!\u0000-@B-\u{10ffff}].ts"),
    "src/generated/[!\u0000-@B-\u{10ffff}].ts",
  );
  assert.equal(
    canonicalWriteScope("src/[!\u0000-\u001f\u007f].ts"),
    "src/[!\u0000-\u001f\u007f].ts",
  );
  assert.equal(canonicalWriteScope("src/foo:bar.ts"), "src/foo:bar.ts");

  const maxLenScope = "a".repeat(TODO_WRITE_SCOPE_MAX_CHARS);
  assert.equal(canonicalWriteScope(maxLenScope), maxLenScope);
});

test("canonicalWriteScope is idempotent across accepted repository-relative scopes", () => {
  const accepted = [
    "src/main.ts",
    "  ./src//sub/./main.ts  ",
    "src/",
    "./",
    "././",
    "**",
    "src/[]/./]x",
    "src/[!]/./]x",
    "src/[a/..]/file.ts",
    "src/generated/[!\u0000-\u{10ffff}].ts",
    "src/generated/[!\u0000-@B-\u{10ffff}].ts",
    "src/[!\u0000-\u001f\u007f].ts",
    "src/foo:bar.ts",
    "src/~backup.ts",
  ];
  for (const raw of accepted) {
    const canonical = canonicalWriteScope(raw);
    assert.notEqual(canonical, null, `expected acceptance for ${JSON.stringify(raw)}`);
    assert.equal(
      canonicalWriteScope(canonical!),
      canonical,
      `expected idempotence for ${JSON.stringify(raw)} -> ${JSON.stringify(canonical)}`,
    );
  }
});

test("canonicalWriteScope rejects drive letters, backslashes, literal control chars, traversal, and dot-only scopes", () => {
  const rejected = [
    "",
    "   ",
    "a".repeat(TODO_WRITE_SCOPE_MAX_CHARS + 1),
    "/etc/passwd",
    "~/secret",
    "./~",
    "./~/secret",
    ".//~user/file.ts",
    "././~secret",
    "C:/Windows/System32",
    "c:/repo/file.ts",
    "D:secret.txt",
    "z:foo/bar",
    "./C:/Windows/System32",
    ".//C:/Windows/System32",
    "././c:/repo/file.ts",
    "./D:secret.txt",
    ".//D:secret.txt",
    "./z:foo/bar",
    "./C:",
    "src\\file.ts",
    "..\\..\\etc\\passwd",
    "src\\..\\..\\secret.txt",
    "..",
    "../secret.txt",
    "src/../secret.txt",
    "src/..",
    "src/[!\u0000-\u001f]/../secret.txt",
    ".",
    "./.",
    "././.",
    "src/foo bar.ts",
    "src/foo\tbar.ts",
    "src/foo\nbar.ts",
    "src/[a b].ts",
    "src/[a\tb].ts",
    "src/[a\nb].ts",
    "src/foo<bar>.ts",
    "src/[a<b].ts",
    "src/foo\x00bar.ts",
    "src/foo\x07bar.ts",
    "src/foo\x1bbar.ts",
    "src/foo\x1fbar.ts",
    "src/foo\x7fbar.ts",
    "\x1csrc/main.ts",
    "src/[\x00bar.ts",
    "src/[]\x00.ts",
    "src/[!]\x00.ts",
    "src/[!\u0000-\u001f]/\x00.ts",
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
      "./C:/Windows/System32",
      ".//D:secret.txt",
      "./~",
      "./~/secret",
      "..\\..\\etc\\passwd",
      ".",
      "./.",
      "src/foo\x00bar.ts",
      "src/foo\x07bar.ts",
      "src/[\x00bar.ts",
      "src/main.ts",
      "./",
      "src/main.ts",
      "src/[]/./]x",
      "src/generated/[!\u0000-\u{10ffff}].ts",
    ]),
    ["src/main.ts", "./", "src/[]/./]x", "src/generated/[!\u0000-\u{10ffff}].ts"],
  );
});
