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

async function fingerprint(tree: Basis, leaf: Leaf, candidate: string, baseline: string | null, copy?: string) {
  const arm = (root: string, name: string) => versions(leaf, root, copy && path.join(copy, name));
  return canonicalAuthoritySha256({
    revision: tree.revision, tree: tree.digest, leaf: [leaf.kind, leaf.id],
    candidate: await arm(candidate, "candidate"),
    baseline: baseline ? await arm(baseline, "baseline") : null,
  });
}

export async function requireLeafFiles(leaf: Leaf, root: string): Promise<void> {
  if (leaf.validation_files) await versions(leaf, root);
}

export async function verifySnapshot(
  tree: Basis, leaf: Leaf, candidate: string, baseline: string | null, expected?: string,
): Promise<void> {
  if (!leaf.snapshot_inputs?.length) {
    if (expected !== undefined) throw new AcceptanceTreeValidationError("Unexpected snapshot digest");
    await requireLeafFiles(leaf, candidate);
    if (baseline) await requireLeafFiles(leaf, baseline);
  } else if (expected !== await fingerprint(tree, leaf, candidate, baseline)) {
    throw new AcceptanceTreeValidationError(`Leaf '${leaf.id}' snapshot differs from the declared baseline or captured inputs`);
  }
}

export async function withLeafSnapshot<T extends object>(
  tree: Basis, leaf: Leaf, candidate: string, baseline: string | null,
  run: (root: string, paired: string | null) => Promise<T | null>,
): Promise<(T & {snapshot_sha256?: string}) | null> {
  if (!leaf.snapshot_inputs?.length) return run(candidate, baseline);
  const dir = await mkdtemp(path.join(tmpdir(), "loopx-leaf-"));
  try {
    const digest = await fingerprint(tree, leaf, candidate, baseline, dir);
    const root = path.join(dir, "candidate");
    const paired = baseline ? path.join(dir, "baseline") : null;
    const result = await run(root, paired);
    await verifySnapshot(tree, leaf, root, paired, digest);
    return result && {...result, snapshot_sha256: digest};
  } finally {
    await rm(dir, {recursive: true, force: true});
  }
}
