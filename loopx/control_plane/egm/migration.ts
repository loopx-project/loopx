/** Writer-fenced migration from a Goal-local authority store to the EGM shared store. */

import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";

import type { JsonObject } from "../effect_program.ts";
import { canonicalAuthorityObject, canonicalAuthoritySha256 } from "../coordination/authority_store_codec.ts";
import { BARE_SHA256_PATTERN } from "../content_digest.ts";
import { durableWriteJson } from "../effect_runtime_io.ts";
import {
  egmMigrationMarkerPath,
  openLocalAuthorityStoreHandle,
  type LocalAuthorityProviderKind,
} from "../coordination/local_authority_provider.ts";
import { withCanonicalWriter } from "../coordination/local_authority_write.ts";
import { EgmSqliteBundleStore } from "./sqlite_store.ts";

export const EGM_MIGRATION_MARKER_SCHEMA = "loopx_egm_goal_migration_v0";

export interface EgmMigrationMarker {
  readonly schema_version: typeof EGM_MIGRATION_MARKER_SCHEMA;
  readonly state: "prepared" | "completed";
  readonly goal_id: string;
  readonly operation_id: string;
  readonly source_provider: LocalAuthorityProviderKind;
  readonly source_store_identity: string;
  readonly source_revision: string;
  readonly source_projection_sha256: string;
  readonly source_projection: JsonObject;
  readonly target_store_identity: string;
  readonly target_goal_revision: string | null;
  readonly prepared_at: string;
  readonly completed_at: string | null;
}

export interface EgmMigrationResult {
  readonly status: "migrated" | "already_migrated" | "failed" | "ambiguous";
  readonly goal_id: string;
  readonly operation_id: string;
  readonly marker_path: string;
  readonly target_goal_revision: string | null;
  readonly reason_code?: string;
  readonly reason?: string;
}

function fail(code: string, message: string): never {
  const error = new Error(message) as Error & {code: string};
  error.code = code;
  throw error;
}

function validateProjection(goalId: string, projection: JsonObject): JsonObject {
  if (projection.goal_id !== goalId) fail("invalid_projection", "source projection Goal identity mismatch");
  if (projection.egm_reservations !== undefined && (!Array.isArray(projection.egm_reservations) || projection.egm_reservations.length !== 0)) {
    fail("invalid_projection", "source projection already contains EGM reservation state");
  }
  if (!Array.isArray(projection.todos) || !Array.isArray(projection.leases)) {
    fail("invalid_projection", "source projection must contain Todo and lease arrays");
  }
  return canonicalAuthorityObject(projection, "source Goal projection");
}

export function planEgmGoalMigration(input: {
  readonly goal_id: string;
  readonly source_projection: JsonObject;
}): {readonly projection: JsonObject; readonly projection_sha256: string} {
  const projection = validateProjection(input.goal_id, input.source_projection);
  return {projection, projection_sha256: canonicalAuthoritySha256(projection)};
}

async function readMarker(path: string): Promise<EgmMigrationMarker | null> {
  let raw: string;
  try { raw = await readFile(path, "utf8"); }
  catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return null;
    throw error;
  }
  const value = canonicalAuthorityObject(JSON.parse(raw) as unknown, "EGM migration marker");
  if (value.schema_version !== EGM_MIGRATION_MARKER_SCHEMA || !["prepared", "completed"].includes(String(value.state)) ||
      typeof value.goal_id !== "string" || typeof value.operation_id !== "string" || value.source_projection === undefined ||
      !["file", "sqlite", "postgresql"].includes(String(value.source_provider)) || typeof value.source_store_identity !== "string" ||
      typeof value.source_revision !== "string" || typeof value.source_projection_sha256 !== "string" ||
      typeof value.target_store_identity !== "string" || typeof value.prepared_at !== "string" || !Number.isFinite(Date.parse(String(value.prepared_at))) ||
      (value.state === "completed" && (typeof value.completed_at !== "string" || !Number.isFinite(Date.parse(String(value.completed_at))) ||
        typeof value.target_goal_revision !== "string" || !BARE_SHA256_PATTERN.test(value.target_goal_revision)))) {
    fail("invalid_marker", "EGM migration marker is invalid");
  }
  const marker = value as unknown as EgmMigrationMarker;
  const plan = planEgmGoalMigration({goal_id: marker.goal_id, source_projection: marker.source_projection});
  if (plan.projection_sha256 !== marker.source_projection_sha256) fail("invalid_marker", "EGM migration source projection hash mismatch");
  return {...marker, source_projection: plan.projection};
}

export async function migrateEgmGoal(input: {
  readonly root: string;
  readonly goal_id: string;
  readonly operation_id: string;
  readonly target_store: EgmSqliteBundleStore;
  readonly writer_guard?: <T>(write: () => Promise<T>) => Promise<T>;
}): Promise<EgmMigrationResult> {
  const markerPath = egmMigrationMarkerPath(input.root, input.goal_id);
  const guard = input.writer_guard ?? ((write) => withCanonicalWriter(input.root, input.goal_id, false, write));
  const base = {goal_id: input.goal_id, operation_id: input.operation_id, marker_path: markerPath};
  try {
    return await guard(async () => {
      const prior = await readMarker(markerPath);
      const targetIdentity = input.target_store.identity();
      if (prior?.state === "completed") {
        if (prior.goal_id !== input.goal_id || prior.operation_id !== input.operation_id) {
          return {...base, status: "failed", target_goal_revision: prior.target_goal_revision, reason_code: "operation_id_exists",
            reason: "Goal already migrated with a different operation"};
        }
        if (prior.target_store_identity !== targetIdentity) {
          return {...base, status: "failed", target_goal_revision: prior.target_goal_revision, reason_code: "target_store_mismatch",
            reason: "completed migration names a different target store"};
        }
        if (!input.target_store.hasRetainedEnrollment(input.operation_id, input.goal_id, prior.target_goal_revision!)) {
          return {...base, status: "failed", target_goal_revision: prior.target_goal_revision, reason_code: "target_state_missing",
            reason: "completed migration target does not retain the enrollment receipt"};
        }
        return {...base, status: "already_migrated", target_goal_revision: prior.target_goal_revision};
      }
      let marker: EgmMigrationMarker;
      if (prior !== null) {
        if (prior.goal_id !== input.goal_id || prior.operation_id !== input.operation_id || prior.target_store_identity !== targetIdentity) {
          return {...base, status: "failed", target_goal_revision: null, reason_code: "migration_marker_mismatch",
            reason: "prepared migration marker does not match this Goal, operation, or target store"};
        }
        const plan = planEgmGoalMigration({goal_id: prior.goal_id, source_projection: prior.source_projection});
        if (plan.projection_sha256 !== prior.source_projection_sha256) fail("invalid_marker", "prepared migration source projection hash mismatch");
        marker = {...prior, source_projection: plan.projection};
      } else {
        const source = await openLocalAuthorityStoreHandle(input.root, input.goal_id, {}, {existingOnly: true});
        const loaded = await source.store.loadAuthority();
        if (loaded.status !== "loaded") {
          return {...base, status: "failed", target_goal_revision: null, reason_code: "source_authority_unavailable",
            reason: loaded.status === "missing" ? "source authority is missing" : loaded.reason};
        }
        const identity = await source.store.storeIdentity();
        if (identity.status !== "available") {
          return {...base, status: "failed", target_goal_revision: null, reason_code: "source_identity_unavailable", reason: identity.reason};
        }
        const plan = planEgmGoalMigration({goal_id: input.goal_id, source_projection: loaded.head});
        marker = {
          schema_version: EGM_MIGRATION_MARKER_SCHEMA,
          state: "prepared",
          goal_id: input.goal_id,
          operation_id: input.operation_id,
          source_provider: source.provider,
          source_store_identity: identity.store_identity,
          source_revision: loaded.provider_revision,
          source_projection_sha256: plan.projection_sha256,
          source_projection: plan.projection,
          target_store_identity: targetIdentity,
          target_goal_revision: null,
          prepared_at: new Date().toISOString(),
          completed_at: null,
        };
        await durableWriteJson(markerPath, marker as unknown as JsonObject);
      }
      const enrolled = input.target_store.enrollGoal({
        operation_id: input.operation_id,
        goal_id: input.goal_id,
        projection: marker.source_projection,
      });
      if (enrolled.status !== "applied") {
        return {...base, status: "failed", target_goal_revision: null, reason_code: "target_enrollment_failed", reason: enrolled.reason ?? enrolled.reason_code};
      }
      const completed: EgmMigrationMarker = {...marker, state: "completed", target_goal_revision: enrolled.goal_revision, completed_at: new Date().toISOString()};
      await durableWriteJson(markerPath, completed as unknown as JsonObject);
      return {...base, status: "migrated", target_goal_revision: enrolled.goal_revision};
    });
  } catch (error) {
    return {...base, status: "ambiguous", target_goal_revision: null, reason_code: "migration_outcome_unknown",
      reason: error instanceof Error ? error.message : String(error)};
  }
}

export function migrationRequestDigest(goalId: string, operationId: string, projection: JsonObject): string {
  return createHash("sha256").update(`${goalId}\0${operationId}\0${canonicalAuthoritySha256(projection)}`, "utf8").digest("hex");
}
