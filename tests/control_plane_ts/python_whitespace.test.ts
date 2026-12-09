import assert from "node:assert/strict";
import test from "node:test";
import {compactPythonTextLength, compactPythonWhitespace, hasPythonNonWhitespaceText, isPythonWhitespaceCode, stripPythonWhitespace} from "../../loopx/control_plane/coordination/python_whitespace.ts";
import {compactPythonWhitespace as agentWhitespace} from "../../loopx/control_plane/coordination/todo_agents.ts";
import {projectTodoHandoffContext} from "../../loopx/control_plane/todos/handoff_projection.ts";
import {compactTodoReadText, ids, pythonJson} from "../../loopx/control_plane/todos/read_codec.ts";

test("browser and authority text compaction retain Python's whitespace contract", () => {
  // The documented Python whitespace set, including the control separators
  // absent from ECMAScript's \s. BOM and zero-width space remain user content.
  const whitespace = "\t\n\v\f\r \u001c\u001d\u001e\u001f\u0085\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000";
  for (const char of whitespace) {
    assert.equal(compactPythonWhitespace(`${char}a${char}${char}b${char}`), "a b");
    assert.equal(stripPythonWhitespace(`${char}a${char}b${char}`), `a${char}b`);
    assert.equal(hasPythonNonWhitespaceText(char), false);
  }
  for (const char of ["\ufeff", "\u200b"]) {
    assert.equal(compactPythonWhitespace(` ${char} `), char);
    assert.equal(hasPythonNonWhitespaceText(char), true);
  }
  assert.equal(agentWhitespace, compactPythonWhitespace, "Existing authority callers retain the same pure owner");
});

test("input limits count normalized code points without editing the raw draft", () => {
  for (const limit of [400, 1000, 8000]) {
    for (const count of [limit - 1, limit, limit + 1]) {
      const raw = `\u0085${"🌱".repeat(count)}\u001c`;
      assert.equal(compactPythonTextLength(raw), count);
      assert.equal(raw.startsWith("\u0085"), true);
      assert.equal(raw.endsWith("\u001c"), true);
    }
  }
  assert.equal(compactPythonTextLength(`a${"\u0085".repeat(500)}b`), 3);
  assert.equal(compactPythonTextLength(`a${"\ufeff".repeat(500)}b`), 502);
  assert.equal(compactPythonTextLength("e\u0301"), 2, "The owner counts code points, not graphemes");
  assert.equal(compactPythonTextLength("👨‍👩‍👧‍👦"), 7);
});

test("boundary fast paths preserve non-whitespace controls, surrogates, and credential exclusion", () => {
  for (const cp of [0x21, 0x7f, 0x84, 0xfeff, 0x200b]) {
    const edge = String.fromCharCode(cp);
    const wrapped = `${edge}hello world${edge}`;
    assert.equal(stripPythonWhitespace(wrapped), wrapped);
    assert.equal(compactPythonWhitespace(wrapped), wrapped);
  }
  assert.equal(stripPythonWhitespace(""), "");
  assert.equal(compactPythonWhitespace(""), "");
  assert.equal(compactPythonWhitespace("alpha  beta"), "alpha beta");
  assert.equal(compactPythonWhitespace("🌱  alpha\u0085beta 🌱"), "🌱 alpha beta 🌱");

  assert.equal(compactTodoReadText("a\u00a0b   c", 64), "a b c");
  assert.equal(compactTodoReadText("🌱🌱🌱🌱", 3), "🌱🌱…");
  assert.equal(pythonJson({ok: true, msg: "plain ascii"}), '{"msg":"plain ascii","ok":true}');
  assert.equal(pythonJson({msg: "中"}), '{"msg":"\\u4e2d"}');

  const projected = projectTodoHandoffContext([
    {
      source: "todo",
      metadata: {todo_id: "todo_abc123", claimed_by: "antigravity"},
      handoff: {
        truthy: true,
        fields: {
          note: "Bearer secret-token-123",
          reason: "AP\u0130_KEY=secret-val",
          summary: "Plain clean handoff summary with\u0131",
          suggested_next_action: "Advance   S1  hotpath",
        },
      },
      texts: {},
    },
    {
      source: "todo",
      metadata: {todo_id: "todo_def456", claimed_by: "antigravity"},
      handoff: {
        truthy: true,
        fields: {
          note: "Bearer secret-token-123",
          reason: "AP\u0130_KEY=secret-val",
        },
      },
      texts: {},
    },
  ]);
  const note = projected[0]?.note as Record<string, unknown>;
  assert.equal(note.summary, "Plain clean handoff summary with\u0131");
  assert.equal(note.suggested_next_action, "Advance S1 hotpath");
  assert.equal(projected[1]?.continuation_hint, null);
  const redactedNote = projected[1]?.note as Record<string, unknown>;
  assert.equal(redactedNote.summary, undefined);
});

test("exhaustive BMP whitespace classification, Unicode credential prefilter, and ids() fast paths match reference semantics", () => {
  const expectedWhitespace = new Set([
    0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x1c, 0x1d, 0x1e, 0x1f, 0x20,
    0x85, 0xa0, 0x1680,
    0x2000, 0x2001, 0x2002, 0x2003, 0x2004, 0x2005, 0x2006, 0x2007, 0x2008, 0x2009, 0x200a,
    0x2028, 0x2029, 0x202f, 0x205f, 0x3000,
  ]);
  for (let cp = 0; cp <= 0xffff; cp += 1) {
    assert.equal(isPythonWhitespaceCode(cp), expectedWhitespace.has(cp), `mismatch at U+${cp.toString(16)}`);
  }

  // Chinese CJK text without extra whitespace preserves exact string identity and length.
  const cjk = "普通中文待办事项记录：推进控制面热路径优化。";
  assert.equal(stripPythonWhitespace(cjk), cjk);
  assert.equal(compactPythonWhitespace(cjk), cjk);
  assert.equal(compactPythonTextLength(cjk), cjk.length);
  assert.equal(compactTodoReadText(cjk, 8), "普通中文待办事…");

  // Unicode case-folding characters (Kelvin sign U+212A -> k, long s U+017F -> s) must still be caught.
  const unicodeCreds = projectTodoHandoffContext([
    {
      source: "todo",
      metadata: {todo_id: "todo_uni001", claimed_by: "antigravity"},
      handoff: {
        truthy: true,
        fields: {
          note: "a\u212a=secret-val",
          reason: "\u017fecret=val-2",
          summary: "https://example.com/pr/10661 2026-12-08T18:30:00Z",
        },
      },
      texts: {},
    },
  ]);
  assert.equal(unicodeCreds[0]?.continuation_hint, null);
  assert.equal((unicodeCreds[0]?.note as Record<string, unknown>).summary, "https://example.com/pr/10661 2026-12-08T18:30:00Z");

  assert.deepEqual(ids(null), []);
  assert.deepEqual(ids(""), []);
  assert.deepEqual(ids([]), []);
  assert.deepEqual(ids(["no match", {nested: "ref todo_abc123 and todo_def456"}, "todo_abc123"]), ["todo_abc123", "todo_def456"]);
});
