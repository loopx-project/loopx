import assert from "node:assert/strict";
import { listQueueInputRecovery, queueInputKeys, readQueueInputRecovery, retireQueueInputRequest } from "../src/features/personal-workspace/queue-input-recovery";
import { conversationInputKey, recoverBoundConversationInput } from "../src/features/personal-workspace/use-conversation-input-state";

// A source read cannot change the owner of unsent input or of an uncertain send.
// Ordinary multi-executor drafts remain independent; recovery never combines them.
const original = "bound/source-one/session-one";
const peer = "bound/source-two/session-two";
assert.equal(conversationInputKey(original, "original-conversation", true), conversationInputKey(original, "codex", true));
assert.notEqual(conversationInputKey("manager", "codex", false), conversationInputKey("manager", "claude", false));
assert.notEqual(conversationInputKey(original, "codex", true), conversationInputKey(peer, "codex", true));
const image = { name: "draft.png", mimeType: "image/png", dataUrl: "data:image/png;base64,c3ludGhldGlj", id: "draft-image", size: 9 };
const input = (composer: string) => ({ composer, sending: false, steering: false, actionFeedback: null,
  imageAttachments: [], imageAttachmentError: null, loopxMessageReceipt: "" });
const oldKey = `${original}:codex`;
const legacy = { [oldKey]: { ...input("Retain this unsent message"), imageAttachments: [image] }, [peer]: input("Peer stays separate") };
const recovered = recoverBoundConversationInput(legacy, original);
assert.equal(recovered[original], legacy[oldKey], "A unique old draft keeps all in-memory fields");
assert.equal(recovered[peer], legacy[peer]);
assert.equal(recovered[oldKey], undefined);
assert.equal(legacy[oldKey].composer, "Retain this unsent message", "Recovery does not mutate its input");
const conflicting = { ...legacy, [`${original}:original-conversation`]: input("A different draft") };
assert.equal(recoverBoundConversationInput(conflicting, original), conflicting, "Multiple drafts require selection, never overwrite or concatenate");
const current = { ...legacy, [original]: input("") };
assert.equal(recoverBoundConversationInput(current, original), current, "Clearing an existing draft stays cleared");
assert.deepEqual(recoverBoundConversationInput({ [peer]: input("Peer") }, original), { [peer]: input("Peer") });

// Local drafts and uncertain edits may coexist under one queued Turn.
const values = new Map<string, string>();
const storage: Storage = {
  get length() { return values.size; },
  key: i => [...values.keys()][i] ?? null,
  clear: () => values.clear(),
  getItem: key => values.get(key) ?? null,
  setItem: (key, value) => { values.set(key, value); },
  removeItem: key => { values.delete(key); },
};
const session = "original-session", turn = "original-turn";
const keys = queueInputKeys(session, turn);
const request = {action: "edit", operation_id: "original-operation", expected_revision: 0, message: "First correction"} as const;
const draft = {message: request.message, revision: request.expected_revision};
const read = () => readQueueInputRecovery(storage, session, turn);
const apply = () => retireQueueInputRequest(storage, session, turn, request, true);
function retain(editor: {message: string; revision: number} = draft) {
  storage.setItem(keys.request, JSON.stringify(request));
  storage.setItem(keys.draft, JSON.stringify(editor));
}

retain();
assert.deepEqual(listQueueInputRecovery(storage, "other-session"), {entries: [], failed: false});
assert.deepEqual(listQueueInputRecovery(storage, session), {
  entries: [{turnId: turn, request, editor: draft}], failed: false,
});

const peerKeys = queueInputKeys("other-session", turn);
const peerDraft = {...draft, message: "Another session"};
storage.setItem(peerKeys.draft, JSON.stringify(peerDraft));
assert.deepEqual(read(), {request, editor: draft});

// Vary one field at a time. Neither the text nor the revision alone identifies a draft.
for (const editor of [{...draft, message: "Newer correction"}, {...draft, revision: 1}]) {
  retain(editor);
  apply();
  assert.deepEqual(read(), {request: null, editor});
}
for (const later of [
  {...request, operation_id: "later"},
  {...request, message: "Later request"},
  {...request, operation_id: "later", message: "Later request"},
]) {
  retain();
  storage.setItem(keys.request, JSON.stringify(later));
  apply();
  assert.deepEqual(read(), {request: later, editor: draft});
}

retain();
storage.removeItem(keys.draft);
retireQueueInputRequest(storage, session, turn, request, false);
assert.deepEqual(read(), {request: null, editor: draft});

retain();
const remove = storage.removeItem;
storage.removeItem = key => {
  if (key === keys.draft) throw new Error("Storage unavailable");
  remove(key);
};
assert.throws(apply, /Storage unavailable/);
assert.deepEqual(read(), {request, editor: draft});
storage.removeItem = remove;
apply();
assert.deepEqual(listQueueInputRecovery(storage, session), {entries: [], failed: false});

assert.deepEqual(readQueueInputRecovery(storage, "other-session", turn), {request: null, editor: peerDraft});
storage.setItem(keys.draft, "0");
assert.equal(listQueueInputRecovery(storage, session).failed, true);
Object.defineProperty(storage, "length", {get() { throw new Error("Storage blocked"); }});
assert.equal(listQueueInputRecovery(storage, session).failed, true);

console.log("conversation-input: passed (bound drafts and queued edit recovery)");
