import { createHash } from "node:crypto";
import { join } from "node:path";
import { COORDINATION_STATE_CONTRACT } from "./coordination_state_contract.generated.ts";

const FENCE_STORAGE = COORDINATION_STATE_CONTRACT.legacy_writer_fence_storage;

export const LEGACY_COORDINATION_TODO_LOCK_KEY = FENCE_STORAGE.todo_lock_key;
export const LEGACY_COORDINATION_LEASE_LOCK_KEY = FENCE_STORAGE.lease_lock_key;

function goalDigest(goalId: string): string {
  return createHash("sha256")
    .update(goalId, "utf8")
    .digest("hex")
    .slice(0, FENCE_STORAGE.goal_digest_hex_length);
}

export function legacyCoordinationTodoLockPath(root: string, goalId: string): string {
  return join(
    root,
    FENCE_STORAGE.authority_transition_dir,
    FENCE_STORAGE.file_store_dir,
    `${LEGACY_COORDINATION_TODO_LOCK_KEY}-${goalDigest(goalId)}`,
  );
}

export function legacyCoordinationLeaseLockPath(root: string, goalId: string): string {
  return join(
    root,
    FENCE_STORAGE.authority_transition_dir,
    FENCE_STORAGE.file_store_dir,
    `${LEGACY_COORDINATION_LEASE_LOCK_KEY}-${goalDigest(goalId)}`,
  );
}

export function taskLeaseLockPath(request: { runtime_root: string; goal_id: string }): string {
  return join(request.runtime_root, "goals", request.goal_id, "task-leases", ".task-leases");
}
