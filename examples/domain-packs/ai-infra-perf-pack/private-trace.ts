/** A disposable, synthetic host fixture. No caller-supplied database connection. */
import { spawnSync } from "node:child_process";
import { createHash, randomBytes } from "node:crypto";
import { appendFileSync, existsSync, mkdtempSync, rmSync, unlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { BARE_SHA256_PATTERN } from "../../../loopx/control_plane/content_digest.ts";
import type { DomainPackOperatorResult } from "../../../loopx/control_plane/verify_tree/domain_pack_validation.ts";

function check(ok: unknown): asserts ok {
  if (!ok) throw new Error("Private trace verification failed.");
}

export async function withPrivateTrace<T>(
  revision: string,
  trace: string,
  dispatch: (lookup: (digest: string) => string) => Promise<DomainPackOperatorResult<T>>,
): Promise<DomainPackOperatorResult<T>> {
  const home = mkdtempSync(join(tmpdir(), "lx-"));
  const data = join(home, "db");
  const owner = randomBytes(24).toString("hex");
  const reader = randomBytes(24).toString("hex");
  const reference = "ref:" + randomBytes(16).toString("hex");
  const marker = randomBytes(16).toString("hex");
  // Never inherit libpq service settings, host addresses or startup scripts.
  const env = { HOME: home, PATH: process.env.PATH, LC_ALL: "C" };
  function run(program: string, args: string[], input = "", password = "") {
    return spawnSync(program, args, {
      env: { ...env, PGPASSWORD: password }, encoding: "utf8", input, timeout: 30000,
    });
  }
  function control(action: string) {
    check(run("pg_ctl", ["-D", data, "-l", join(home, "server.log"), "-w", "-t", "15", action]).status === 0);
  }
  function sql(statement: string, asReader = false, expectDenied = false) {
    const result = run("psql", [
      "-X", "-w", "-qAt", "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=verbose", "-h", data,
      "-U", asReader ? "trace_reader" : "fixture", "-d", "postgres",
    ], statement, asReader ? reader : owner);
    if (expectDenied) {
      check(result.status === 3 && /\b42501:/.test(result.stderr));
      return "";
    }
    check(result.status === 0);
    return result.stdout.trim();
  }

  try {
    const file = join(home, "bootstrap");
    writeFileSync(file, owner + "\n", { mode: 0o600, flag: "wx" });
    const init = run("initdb", [
      "-D", data, "-U", "fixture", "--encoding=UTF8", "--no-locale",
      "--auth-local=scram-sha-256", "--auth-host=reject", "--pwfile=" + file,
    ]);
    unlinkSync(file);
    if (init.status !== 0) throw new Error("Use initdb, pg_ctl and psql from one PostgreSQL installation as a non-root user.");
    appendFileSync(join(data, "postgresql.conf"), "\nlisten_addresses = ''\nunix_socket_directories = '.'\n");
    control("start");
    check(sql("SELECT current_setting('listen_addresses') = '' AND inet_server_addr() IS NULL;") === "t");
    check(/^(?:[0-9a-f]{40}|[0-9a-f]{64})$/.test(revision));
    const bytes = Buffer.from(trace).toString("hex");
    sql(`
      BEGIN;
      CREATE ROLE trace_reader LOGIN PASSWORD '${reader}';
      CREATE SCHEMA sample_prefix;
      CREATE TABLE sample_prefix.cases (ref text PRIMARY KEY, revision text, trace bytea, marker text);
      INSERT INTO sample_prefix.cases VALUES ('${reference}', '${revision}', decode('${bytes}', 'hex'), '${marker}');
      CREATE VIEW sample_prefix.summaries AS
        SELECT ref, revision, encode(sha256(trace), 'hex') AS digest FROM sample_prefix.cases;
      GRANT USAGE ON SCHEMA sample_prefix TO trace_reader;
      GRANT SELECT ON sample_prefix.summaries TO trace_reader;
      COMMIT;
    `);
    function lookup(digest: string, version = revision) {
      check(typeof digest === "string" && BARE_SHA256_PATTERN.test(digest));
      check(/^[0-9a-f]+$/.test(version) && version.length === revision.length);
      return sql(`SELECT ref FROM sample_prefix.summaries WHERE revision = '${version}' AND digest = '${digest}';`, true);
    }
    const expected = createHash("sha256").update(trace).digest("hex");
    check(lookup(expected) === reference);
    check(lookup("0".repeat(64)) === "");
    const other = (revision[0] === "0" ? "1" : "0") + revision.slice(1);
    check(lookup(expected, other) === "");
    const result = await dispatch((digest) => lookup(digest));
    if (!result.ok) return result;
    check(result.output === reference && result.commit === revision);
    control("restart");
    // The reference alone must not grant access to the underlying row.
    const read = `SELECT encode(trace, 'hex') || ':' || marker FROM sample_prefix.cases
      WHERE ref = '${result.output}' AND revision = '${revision}';`;
    sql(read, true, true);
    check(sql(read) === bytes + ":" + marker);
    const receipt = JSON.stringify(result);
    check(!receipt.includes(marker) && !receipt.includes(bytes) && !receipt.includes(trace));
    return result;
  } finally {
    // Keep the cluster intact if shutdown fails.
    if (existsSync(join(data, "postmaster.pid"))) control("stop");
    rmSync(home, { recursive: true, force: true });
  }
}
