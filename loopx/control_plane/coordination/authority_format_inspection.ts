/** Content-based administrative recognition.
 *  */
import {lstat, open, type FileHandle} from "node:fs/promises";
import {join} from "node:path";
import {createHash} from "node:crypto";
import type {JsonObject} from "../effect_program.ts";
import {isAuthorityJsonObject, requireAuthorityStoreId} from "./authority_store_codec.ts";
import {FILE_AUTHORITY_LEGACY_SCHEMA} from "./file_authority_migration.ts";
import {FILE_AUTHORITY_JOURNAL_SCHEMA} from "./file_authority_journal.ts";
import {sqliteAuthorityRuntime} from "./sqlite_runtime.ts";
import {SQLITE_AUTHORITY_STORE_SCHEMA, sqliteAuthorityPath} from "./sqlite_authority_store.ts";
import {SQLITE_AUTHORITY_STORE_V1_SCHEMA} from "./sqlite_authority_migration.ts";
import {
  SqliteHardeningError,
  applyReadOnlySqlitePragmas,
  assertRegularSqliteSidecars,
  posixNoFollowReadFlags,
  validateSqliteFilePath,
  verifyOpenedSqliteTarget,
  type VerifiedFileId,
} from "./sqlite_file_hardening.ts";
import {decodeLocalAuthoritySelection} from "./local_authority_provider.ts";
import {verifyAuthorityArchive} from "./authority_archive.ts";

type StoreInspection = {
  artifact_kind: "authority_store"; status: "recognized"; provider: "file" | "sqlite";
  format: string; goal_id: string; store_identity: string; upgrade_required: boolean;
  verification: "metadata_only"; migration_route: "physical_upgrade" | "logical_archive";
};
export type AuthorityFormatInspection = StoreInspection | (JsonObject & {
  artifact_kind: "logical_archive" | "format_backup" | "provider_selector" | "remote_store_envelope" | "unknown";
  status: "recognized" | "unsupported";
});

function store(provider: "file" | "sqlite", format: string, goal: unknown, identity: unknown,
  old: boolean): StoreInspection {
  const storeIdentity = requireAuthorityStoreId(identity, "store identity");
  if (!new RegExp(`^${provider}:[0-9a-f]{32}$`).test(storeIdentity)) throw new Error("Invalid store identity");
  return {artifact_kind: "authority_store", status: "recognized", provider, format,
    goal_id: requireAuthorityStoreId(goal, "goal id"), store_identity: storeIdentity,
    upgrade_required: old, verification: "metadata_only",
    migration_route: old ? "physical_upgrade" : "logical_archive"};
}

async function withRegularFile<T>(
  filePath: string,
  label: string,
  consume: (handle: FileHandle) => Promise<T>,
  expectedId?: VerifiedFileId,
): Promise<T> {
  const preStat = await lstat(filePath, {bigint: true});
  if (preStat.isSymbolicLink()) {
    throw new SqliteHardeningError(`${label} must not be a symbolic link`, "symlink", "ELOOP");
  }
  if (!preStat.isFile()) {
    throw new SqliteHardeningError(`${label} must be a regular file`, "symlink", "ENOTREGULAR");
  }
  const flags = process.platform !== "win32" ? posixNoFollowReadFlags() : "r";
  const handle = await open(filePath, flags);
  try {
    const st = await handle.stat({bigint: true});
    if (!st.isFile()) {
      throw new SqliteHardeningError(`${label} must be a regular file`, "symlink", "ENOTREGULAR");
    }
    const checkId = expectedId ?? {dev: preStat.dev, ino: preStat.ino};
    if (process.platform !== "win32" && (st.dev !== checkId.dev || st.ino !== checkId.ino)) {
      throw new SqliteHardeningError(
        `${label} changed during inspection (ETARGETCHANGED)`,
        "detached",
        "ETARGETCHANGED",
      );
    }
    return await consume(handle);
  } finally {
    await handle.close();
  }
}

function readRegularText(path: string, label: string, expectedId?: VerifiedFileId): Promise<string> {
  return withRegularFile(path, label, handle => handle.readFile("utf8"), expectedId);
}

export function backupSourceSha256(path: string): Promise<string> {
  return withRegularFile(path, "Backup source", async handle => {
    const hash = createHash("sha256");
    for await (const chunk of handle.createReadStream({autoClose: false})) hash.update(chunk);
    return hash.digest("hex");
  });
}

export async function inspectAuthorityFormat(path: string): Promise<AuthorityFormatInspection> {
  const resolvedPath = validateSqliteFilePath(path, "Authority artifact path");
  const entryStat = await lstat(resolvedPath, {bigint: true});
  if (entryStat.isSymbolicLink()) {
    throw new SqliteHardeningError("Authority artifact path must not be a symbolic link", "symlink", "ELOOP");
  }
  if (entryStat.isDirectory()) {
    const manifest: unknown = JSON.parse(
      await readRegularText(join(resolvedPath, "manifest.json"), "Backup manifest"),
    );
    if (!isAuthorityJsonObject(manifest) || manifest.schema_version !== "loopx_authority_format_upgrade_v0" ||
      (manifest.provider !== "file" && manifest.provider !== "sqlite")) throw new Error("Not a recognized format backup package");
    const goal = requireAuthorityStoreId(manifest.goal_id, "backup goal id");
    const source = manifest.provider === "file" ? join(resolvedPath, "source.json") : sqliteAuthorityPath(resolvedPath, goal);
    const digest = await backupSourceSha256(source);
    if (digest !== manifest.source_sha256) throw new Error("Backup content digest mismatch");
    const detected = await inspectAuthorityFormat(source);
    if (detected.artifact_kind !== "authority_store" || detected.provider !== manifest.provider ||
      detected.goal_id !== goal || detected.store_identity !== manifest.store_identity) throw new Error("Backup lineage mismatch");
    if (manifest.provider === "file" &&
        await readRegularText(join(resolvedPath, "store-identity"), "Backup store identity") !==
          manifest.store_identity) {
      throw new Error("Backup store identity mismatch");
    }
    return {artifact_kind: "format_backup", status: "recognized", format: manifest.schema_version,
      source: detected, verification: "backup_bytes_verified", migration_route: "isolated_restore_then_upgrade"};
  }
  if (!entryStat.isFile()) {
    throw new SqliteHardeningError(
      "Authority artifact path must be a regular file or directory",
      "symlink",
      "ENOTREGULAR",
    );
  }
  const handle = await open(resolvedPath, process.platform !== "win32" ? posixNoFollowReadFlags() : "r");
  const prefix = Buffer.alloc(65536);
  let length: number;
  let fdId: VerifiedFileId;
  try {
    const fdStat = await handle.stat({bigint: true});
    if (!fdStat.isFile()) {
      throw new SqliteHardeningError("Authority artifact path must be a regular file", "symlink", "ENOTREGULAR");
    }
    if (process.platform !== "win32" && (fdStat.dev !== entryStat.dev || fdStat.ino !== entryStat.ino)) {
      throw new SqliteHardeningError(
        "Authority artifact changed during inspection (ETARGETCHANGED)",
        "detached",
        "ETARGETCHANGED",
      );
    }
    fdId = {dev: fdStat.dev, ino: fdStat.ino};
    length = (await handle.read(prefix, 0, prefix.length, 0)).bytesRead;
  } finally { await handle.close(); }
  if (prefix.subarray(0, 16).equals(Buffer.from("SQLite format 3\0"))) {
    assertRegularSqliteSidecars(resolvedPath, "SQLite authority database");
    const db = new (sqliteAuthorityRuntime().driver.DatabaseSync)(resolvedPath, {
      readOnly: true,
      allowExtension: false,
    });
    try {
      verifyOpenedSqliteTarget(db, resolvedPath, fdId, "SQLite authority database");
      applyReadOnlySqlitePragmas(db);
      const rawVersion = Number(db.prepare("PRAGMA user_version").get()?.user_version ?? 0);
      const version = Number.isFinite(rawVersion) ? rawVersion : 0;
      const row = db.prepare("SELECT schema_version,goal_id,store_identity FROM metadata WHERE singleton=1").get();
      if (row?.schema_version === SQLITE_AUTHORITY_STORE_V1_SCHEMA && version === 1) {
        return store("sqlite", String(row.schema_version), row.goal_id, row.store_identity, true);
      }
      if (row?.schema_version === SQLITE_AUTHORITY_STORE_SCHEMA && version === 2) {
        return store("sqlite", String(row.schema_version), row.goal_id, row.store_identity, false);
      }
      return {artifact_kind: "unknown", status: "unsupported", format: String(row?.schema_version ?? "unknown"),
        database_version: version, reason: "SQLite schema metadata and user_version are unsupported or inconsistent"};
    } finally { db.close(); }
  }
  // Recognize an archive from its first complete JSON record, never its suffix.
  // Full digest/seal validation remains streaming in the established archive owner.
  const firstLine = prefix.subarray(0, length).toString("utf8").split("\n", 1)[0]!;
  let first: unknown;
  try { first = JSON.parse(firstLine); } catch { first = null; }
  if (isAuthorityJsonObject(first) && first.kind === "header" && first.schema_version === "loopx_authority_archive_v0") {
    return {artifact_kind: "logical_archive", status: "recognized", ...await verifyAuthorityArchive(resolvedPath),
      verification: "archive_verified", migration_route: "isolated_provider_restore"};
  }
  const text = await readRegularText(resolvedPath, "Authority artifact", fdId);
  let value: unknown;
  try { value = JSON.parse(text); }
  catch { return {artifact_kind: "unknown", status: "unsupported", reason: "Not a supported authority JSON, SQLite store or logical archive"}; }
  if (isAuthorityJsonObject(value)) {
    if (value.schema_version === FILE_AUTHORITY_LEGACY_SCHEMA || value.schema_version === FILE_AUTHORITY_JOURNAL_SCHEMA) {
      return store("file", value.schema_version, value.goal_id, value.store_identity,
        value.schema_version !== FILE_AUTHORITY_JOURNAL_SCHEMA);
    }
    if (value.schema_version === "loopx_local_authority_provider_v0") {
      decodeLocalAuthoritySelection(value, requireAuthorityStoreId(value.goal_id, "goal id"));
      return {artifact_kind: "provider_selector", status: "recognized", format: value.schema_version,
        goal_id: requireAuthorityStoreId(value.goal_id, "goal id"), provider: value.provider ?? null,
        verification: "metadata_only", migration_route: "resolve_selected_provider_before_migration"};
    }
    if (value.schema_version === "loopx_nokv_authority_store_v0") {
      return {artifact_kind: "remote_store_envelope", status: "recognized", provider: "nokv", format: value.schema_version,
        goal_id: requireAuthorityStoreId(value.goal_id, "goal id"), verification: "metadata_only",
        migration_route: "export_through_configured_provider_service"};
    }
  }
  return {artifact_kind: "unknown", status: "unsupported", format: isAuthorityJsonObject(value) ? value.schema_version ?? null : null,
    reason: "No registered migration route for this artifact"};
}
