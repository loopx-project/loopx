// This isolated worker exits at a specified durable boundary. Its parent owns both test stores.
import {readFileSync} from "node:fs";
import {appendFile} from "node:fs/promises";
import assert from "node:assert/strict";
import {transactManagerReturnDelivery} from "../../loopx/control_plane/collaboration/return_delivery.ts";

const {command, attempt, receiver, stop} = JSON.parse(readFileSync(0, "utf8"));
function exitAt(boundary: string): void {
  if (stop === boundary) process.exit(83);
}
exitAt("before-prepare");
const plan = await transactManagerReturnDelivery({...command, phase: "prepare"});
assert.equal(plan.action, "send");
const dispatched = await transactManagerReturnDelivery({...command, ...plan, phase: "dispatch"});
exitAt("after-dispatch");
await appendFile(receiver, attempt.message_ref + "\n");
exitAt("after-effect");
const saved = await transactManagerReturnDelivery({...command, ...dispatched, phase: "attempt", attempt});
exitAt("after-locator");
await transactManagerReturnDelivery({...command, ...saved, phase: "settle",
  outcome: {kind: "sent", external_write_performed: true, reply_verified: true, idempotency_key: attempt.provider_receipt}});
exitAt("after-settle");
throw new Error("unknown crash boundary");
