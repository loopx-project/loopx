import assert from "node:assert/strict";
import {test} from "node:test";
import {conversationMarkdown, conversationSnapshot} from "./conversation-export.ts";

test("snapshot preserves original text/order and distinguishes incomplete and in-flight evidence", () => {
  const items = Object.freeze([
    Object.freeze({id: "same", sourceSessionId: "old", sourceMessageId: "one", role: "user", text: "保留\n````\n# literal", attachments: [{dataUrl: "private-attachment"}], activity: ["private-tool"]}),
    Object.freeze({id: "same", sourceSessionId: "new", role: "assistant", text: "Partial reply", pending: true, preparing: true, queued: true}),
  ]);
  for (const incomplete of [true, false]) {
    const result = conversationSnapshot(items, incomplete, "2026-12-02T07:00:00Z");
    assert.equal(result.history_incomplete, incomplete);
    assert.deepEqual(result.messages.map(message => message.text), items.map(message => message.text));
    assert.deepEqual(result.messages.map(message => message.session_id), ["old", "new"]);
    assert.equal(result.messages[0].pending, false);
    assert.equal(result.messages[1].pending, true);
    assert.equal(result.messages[1].queued, true);
    assert.equal(result.messages[1].created_at, null);
    const json = JSON.stringify(result), md = conversationMarkdown(result);
    for (const text of [json, md]) {
      assert.doesNotMatch(text, /private-attachment|private-tool/);
      assert.match(text, /Partial reply/);
    }
    assert.match(md, /`````text\n保留\n````\n# literal\n`````/);
    assert.match(md, new RegExp(`History incomplete: ${incomplete}`));
  }
});

test("a new conversation snapshot contains only the new caller's messages", () => {
  conversationSnapshot([{id: "old", role: "user", text: "old private question"}], false, "earlier");
  assert.doesNotMatch(JSON.stringify(conversationSnapshot([{id: "new", role: "user", text: "new question"}], true, "now")), /old private question/);
});

test("cancelled queued input remains distinct from ordinary sent text in both formats", () => {
  const snapshot = conversationSnapshot([
    {id: "cancelled", role: "user", text: "Do not execute", queueInputCancelled: true},
    {id: "sent", role: "user", text: "Ordinary input"},
  ], false, "now");
  assert.deepEqual(snapshot.messages.map(({pending, preparing, queued, queue_input_cancelled}) =>
    ({pending, preparing, queued, queue_input_cancelled})), [
    {pending: false, preparing: false, queued: false, queue_input_cancelled: true},
    {pending: false, preparing: false, queued: false, queue_input_cancelled: false},
  ]);
  const markdown = conversationMarkdown(snapshot);
  assert.match(markdown, /"queue_input_cancelled":true/);
  assert.match(markdown, /"queue_input_cancelled":false/);
});
