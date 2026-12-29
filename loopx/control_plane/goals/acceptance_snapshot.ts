/** Declared regular files only. A local copy isolates ordinary workspace edits,
 * not arbitrary interpreter behavior or external dependencies. */
import {createHash} from "node:crypto";
import {constants, createReadStream} from "node:fs";
import {chmod, copyFile, mkdir, mkdtemp, rm, stat} from "node:fs/promises";
import {tmpdir} from "node:os";
import path from "node:path";
import {canonicalAuthoritySha256} from "../coordination/authority_store_codec.ts";
import {assertNoSymlinkChain} from "../verify_tree/leaf_runner.ts";
import {leafFiles} from "./acceptance_fields.ts";
import {AcceptanceTreeValidationError, type GateNode, type MetricNode, type AcceptanceTreeState} from "./acceptance_tree.ts";

type Basis = Pick<AcceptanceTreeState, "digest" | "revision">;
type Leaf = GateNode | MetricNode;

async function versions(leaf: Leaf, root: string, copy?: string) {
  const {validation_files = [], snapshot_inputs = []} = leafFiles(leaf);
  const observed = [];
  for (const {path: name, sha256} of [
    ...validation_files, ...snapshot_inputs.map(name => ({path: name, sha256: null})),
  ]) {
    try {
      const source = assertNoSymlinkChain(root, name);
      const info = await stat(source);
      if (!info.isFile()) throw new Error();
      const file = copy ? path.join(copy, name) : source;
      if (copy) {
        await mkdir(path.dirname(file), {recursive: true});
        await copyFile(source, file, constants.COPYFILE_EXCL);
        await chmod(file, info.mode & 0o111 ? 0o500 : 0o400);
      }
      const hash = createHash("sha256");
      for await (const chunk of createReadStream(file)) hash.update(chunk);
      const digest = hash.digest("hex");
      if (sha256 !== null && digest !== sha256) throw new Error();
      observed.push({path: name, sha256: digest});
    } catch {
      throw new AcceptanceTreeValidationError(`Leaf '${leaf.id}' validation files do not match the declared baseline`);
    }
  }
  return observed;
}

async function observe(leaf: Leaf, candidate: string, baseline: string | null, copy?: string) {
  const arm = (root: string, name: string) => versions(leaf, root, copy && path.join(copy, name));
  return {
    candidate: await arm(candidate, "candidate"),
    baseline: baseline ? await arm(baseline, "baseline") : null,
  };
}

type Observed = Awaited<ReturnType<typeof observe>>;

function fingerprint(tree: Basis, leaf: Leaf, files: Observed) {
  return canonicalAuthoritySha256({
    revision: tree.revision, tree: tree.digest, leaf: [leaf.kind, leaf.id], ...files,
  });
}

export async function requireLeafFiles(leaf: Leaf, root: string): Promise<void> {
  if (leaf.validation_files) await versions(leaf, root);
}

// One table per verification attempt. Compare every fresh read, including
// paths pinned by one leaf and used as a candidate input by another.
export function batchVerifier(tree: Basis, candidate: string, inputs?: Map<string, string>) {
  const candidates = new Map<string, string>();
  const baselines = new Map<string, string>();
  function record(seen: Map<string, string>, files: Observed["candidate"]) {
    for (const {path, sha256} of files) {
      if (seen.has(path) && seen.get(path) !== sha256) {
        throw new AcceptanceTreeValidationError("Conflicting file versions in one acceptance run");
      }
      seen.set(path, sha256);
    }
  }
  return async (leaf: Leaf, baseline: string | null, expected?: string) => {
    if (!leaf.snapshot_inputs?.length && expected !== undefined) {
      throw new AcceptanceTreeValidationError("Unexpected snapshot digest");
    }
    if (!leaf.validation_files) return;
    const files = await observe(leaf, candidate, baseline);
    if (leaf.snapshot_inputs?.length && expected !== fingerprint(tree, leaf, files)) {
      throw new AcceptanceTreeValidationError(`Leaf '${leaf.id}' snapshot differs from the declared baseline or captured inputs`);
    }
    record(candidates, files.candidate);
    if (files.baseline) record(baselines, files.baseline);
    // Content identity survives revision changes. The separate receipt fingerprint
    // above still binds this observation to one exact tree revision.
    for (const name of leaf.snapshot_inputs ?? []) {
      inputs?.set(JSON.stringify(["candidate", name]), candidates.get(name)!);
      if (files.baseline) inputs?.set(JSON.stringify(["baseline", name]), baselines.get(name)!);
    }
  };
}

export async function withLeafSnapshot<T extends object>(
  tree: Basis, leaf: Leaf, candidate: string, baseline: string | null,
  run: (root: string, paired: string | null) => Promise<T | null>,
): Promise<(T & {snapshot_sha256?: string}) | null> {
  if (!leaf.snapshot_inputs?.length) return run(candidate, baseline);
  const dir = await mkdtemp(path.join(tmpdir(), "loopx-leaf-"));
  try {
    const digest = fingerprint(tree, leaf, await observe(leaf, candidate, baseline, dir));
    const root = path.join(dir, "candidate");
    const paired = baseline ? path.join(dir, "baseline") : null;
    const result = await run(root, paired);
    await batchVerifier(tree, root)(leaf, paired, digest);
    return result && {...result, snapshot_sha256: digest};
  } finally {
    await rm(dir, {recursive: true, force: true});
  }
}
