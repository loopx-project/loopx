// This isolated worker exits at a specified durable boundary. Its parent owns both test stores.
import {once} from "node:events";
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
if (stop === "pause-before-dispatch") {
  assert.ok(process.send);
  const resume = once(process, "message");
  process.send(plan);
  await resume;
  try {
    await transactManagerReturnDelivery({...command, ...plan, phase: "dispatch"});
  } catch (error) {
    // Leave a distinct exit code for a generation rejection. Clock or infrastructure errors are not evidence.
    if (error instanceof Error && error.message === "return delivery state changed") process.exit(84);
    throw error;
  }
  await appendFile(receiver, "stale effect\n");
  process.exit(0);
}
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
