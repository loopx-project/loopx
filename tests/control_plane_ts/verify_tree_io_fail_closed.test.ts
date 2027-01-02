import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import {
  chmodSync,
  existsSync,
  linkSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { evaluateVerifyTreeDrift } from "../../loopx/control_plane/verify_tree/drift_guard.ts";
import {
  freezeOutOfTreeSealedHoldout,
  verifyOutOfTreeSealedHoldout,
} from "../../loopx/control_plane/verify_tree/leaf_runner.ts";
import { LOOPX_VERIFY_TREE_PACK } from "../../loopx/control_plane/verify_tree/pack_loopx.ts";
import type { DomainVerifyTreePack } from "../../loopx/control_plane/verify_tree/types.ts";
import {
  createExclusiveRegularTextSync,
  openRegularFileReadSync,
  pathPresentSync,
  readRegularTextSync,
  VerifyTreeUnsafeFileError,
} from "../../loopx/control_plane/verify_tree/verify_tree_regular_file_io.ts";

function makeFifo(fifoPath: string): boolean {
  if (process.platform === "win32") return false;
  try {
    execFileSync("mkfifo", [fifoPath]);
    return true;
  } catch {
    return false;
  }
}

function unlockTree(dir: string): void {
  try {
    chmodSync(dir, 0o755);
  } catch {
    return;
  }
  try {
    for (const name of execFileSync("ls", ["-A", dir], { encoding: "utf8" }).split("\n").filter(Boolean)) {
      const p = path.join(dir, name);
      const st = lstatSync(p);
      if (st.isDirectory() && !st.isSymbolicLink()) {
        unlockTree(p);
      } else if (!st.isSymbolicLink()) {
        try {
          chmodSync(p, 0o644);
        } catch {
          // ignore
        }
      }
    }
  } catch {
    // ignore
  }
}

test(
  "verify_tree_regular_file_io rejects symlinks, dangling symlinks, hard links, FIFOs, and oversized files",
  { skip: process.platform === "win32" },
  (t) => {
    const root = mkdtempSync(path.join(tmpdir(), "loopx-vt-io-"));
    t.after(() => rmSync(root, { recursive: true, force: true }));

    const outside = path.join(root, "outside.txt");
    writeFileSync(outside, "sentinel\n");

    const link = path.join(root, "link.txt");
    symlinkSync(outside, link);
    assert.throws(() => openRegularFileReadSync(link), VerifyTreeUnsafeFileError);
    assert.throws(() => readRegularTextSync(link, { maxBytes: 1024 }), VerifyTreeUnsafeFileError);
    assert.throws(() => createExclusiveRegularTextSync(link, "clobber"), VerifyTreeUnsafeFileError);

    const danglingTarget = path.join(root, "dangling-target.txt");
    const dangling = path.join(root, "dangling.txt");
    symlinkSync(danglingTarget, dangling);
    assert.equal(pathPresentSync(dangling), true);
    assert.throws(() => createExclusiveRegularTextSync(dangling, "created"), VerifyTreeUnsafeFileError);
    assert.equal(existsSync(danglingTarget), false);

    const hard = path.join(root, "hard.txt");
    linkSync(outside, hard);
    assert.throws(
      () => readRegularTextSync(hard, { maxBytes: 1024, requireSingleLink: true }),
      VerifyTreeUnsafeFileError,
    );

    const big = path.join(root, "big.txt");
    writeFileSync(big, "x".repeat(256));
    assert.throws(() => readRegularTextSync(big, { maxBytes: 64 }), VerifyTreeUnsafeFileError);
    assert.equal(readRegularTextSync(big, { maxBytes: 512 }), "x".repeat(256));

    const fifo = path.join(root, "pipe");
    if (makeFifo(fifo)) {
      assert.throws(() => openRegularFileReadSync(fifo), VerifyTreeUnsafeFileError);
    }
  },
);

test(
  "leaf_runner freezeOutOfTreeSealedHoldout and verifyOutOfTreeSealedHoldout reject dangling symlinks, FIFOs, and hard-linked sealed entries",
  { skip: process.platform === "win32" },
  (t) => {
    const root = mkdtempSync(path.join(tmpdir(), "loopx-vt-leaf-io-"));
    t.after(() => {
      unlockTree(root);
      rmSync(root, { recursive: true, force: true });
    });

    const src = path.join(root, "src");
    const dest = path.join(root, "dest");
    const solver = path.join(root, "solver");
    mkdirSync(src, { recursive: true });
    mkdirSync(dest, { recursive: true });
    mkdirSync(solver, { recursive: true });
    writeFileSync(path.join(src, "eval.py"), "assert 1 == 1\n");

    // 1. Dangling symlink at sealedRoot must fail closed as already existing (not bypassed by existsSync).
    const outsideTarget = path.join(root, "outside-seal-target");
    symlinkSync(outsideTarget, path.join(dest, "seal-dangling"));
    assert.throws(
      () =>
        freezeOutOfTreeSealedHoldout({
          sealId: "seal-dangling",
          sourceRoot: src,
          relativePaths: ["eval.py"],
          sealDestinationRoot: dest,
          solverWritableRoot: solver,
        }),
      /already exists and is immutable/,
    );
    assert.equal(existsSync(outsideTarget), false);

    // 2. FIFO source file must fail closed immediately without blocking.
    const fifoSrc = path.join(src, "pipe.py");
    if (makeFifo(fifoSrc)) {
      assert.throws(
        () =>
          freezeOutOfTreeSealedHoldout({
            sealId: "seal-fifo",
            sourceRoot: src,
            relativePaths: ["pipe.py"],
            sealDestinationRoot: dest,
            solverWritableRoot: solver,
          }),
        VerifyTreeUnsafeFileError,
      );
    }

    // 3. Normal seal succeeds and passes verifyOutOfTreeSealedHoldout.
    const manifest = freezeOutOfTreeSealedHoldout({
      sealId: "seal-ok",
      sourceRoot: src,
      relativePaths: ["eval.py"],
      sealDestinationRoot: dest,
      solverWritableRoot: solver,
    });
    assert.equal(verifyOutOfTreeSealedHoldout(manifest, solver).ok, true);

    // 4. Hard-linking a sealed holdout file creates a second link (nlink > 1) and must fail verification.
    const hardAlias = path.join(root, "hard-alias-eval.py");
    linkSync(path.join(manifest.sealed_root, "eval.py"), hardAlias);
    const afterHardLink = verifyOutOfTreeSealedHoldout(manifest, solver);
    assert.equal(afterHardLink.ok, false);
    assert.ok(afterHardLink.violations.some((v) => v.includes("hard-linked")));
    rmSync(hardAlias);

    // 5. Dangling symlink as manifest.sealed_root must be flagged as a symbolic link (not silently missing).
    const danglingRoot = path.join(root, "dangling-sealed-root");
    symlinkSync(path.join(root, "absent-dir"), danglingRoot);
    const danglingResult = verifyOutOfTreeSealedHoldout(
      { ...manifest, sealed_root: danglingRoot },
      solver,
    );
    assert.equal(danglingResult.ok, false);
    assert.ok(danglingResult.violations.some((v) => v.includes("symbolic link")));
  },
);

test(
  "drift_guard rejects symlinked and FIFO external pack manifests, suites, and artifacts without hanging",
  { skip: process.platform === "win32" },
  (t) => {
    const root = mkdtempSync(path.join(tmpdir(), "loopx-vt-drift-io-"));
    t.after(() => rmSync(root, { recursive: true, force: true }));

    const repoRoot = fileURLToPath(new URL("../../", import.meta.url));
    const packRepo = path.join(root, "pack-repo");
    const packDir = path.join(packRepo, "packs/loopx-core-deep");
    mkdirSync(path.join(packDir, "suites"), { recursive: true });

    const realManifest = path.join(packDir, "real-manifest.json");
    const manifestObj = {
      schema_version: "domain_verify_tree_pack_manifest_v2",
      pack_id: "loopx-core-deep",
      tier: "L2_private_deep",
      suite_discovery: { dir: "suites", pattern: "test_*.py" },
    };
    writeFileSync(realManifest, JSON.stringify(manifestObj));
    writeFileSync(path.join(packDir, "suites/test_ok.py"), "# ok\n");

    // In-pack symlink to real-manifest.json must fail closed with EXTERNAL_PACK_MOUNT_ERROR.
    symlinkSync(realManifest, path.join(packDir, "manifest.json"));
    execFileSync("git", ["init"], { cwd: packRepo, stdio: "ignore" });
    execFileSync("git", ["config", "user.email", "ci@example.com"], { cwd: packRepo, stdio: "ignore" });
    execFileSync("git", ["config", "user.name", "CI"], { cwd: packRepo, stdio: "ignore" });
    execFileSync("git", ["add", "."], { cwd: packRepo, stdio: "ignore" });
    execFileSync("git", ["commit", "-m", "fixture"], { cwd: packRepo, stdio: "ignore" });

    const pack: DomainVerifyTreePack = {
      ...LOOPX_VERIFY_TREE_PACK,
      externalPackBindings: [
        {
          pack_id: "loopx-core-deep",
          repository: "loopx-project/loopx-verify-trees",
          tier: "L2_private_deep",
          mount_env_var: "LOOPX_PRIVATE_VERIFY_TREES_DIR",
          manifest_path: "packs/loopx-core-deep/manifest.json",
        },
      ],
    };

    const symManifestReport = evaluateVerifyTreeDrift({
      repoRoot,
      pack,
      env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: packRepo },
    });
    assert.equal(symManifestReport.ok, false);
    assert.ok(symManifestReport.findings.some((f) => f.code === "EXTERNAL_PACK_MOUNT_ERROR"));

    // Replace manifest.json with a real file and add an in-pack symlinked suite file -> EXTERNAL_PACK_MOUNT_ERROR.
    rmSync(path.join(packDir, "manifest.json"));
    writeFileSync(path.join(packDir, "manifest.json"), JSON.stringify(manifestObj));
    symlinkSync(path.join(packDir, "suites/test_ok.py"), path.join(packDir, "suites/test_link.py"));
    const symSuiteReport = evaluateVerifyTreeDrift({
      repoRoot,
      pack,
      env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: packRepo },
    });
    assert.equal(symSuiteReport.ok, false);
    assert.ok(
      symSuiteReport.findings.some(
        (f) => f.code === "EXTERNAL_PACK_MOUNT_ERROR" && f.subject.includes("test_link.py"),
      ),
    );
    rmSync(path.join(packDir, "suites/test_link.py"));

    // FIFO suite file -> EXTERNAL_PACK_MOUNT_ERROR without hanging.
    const fifoSuite = path.join(packDir, "suites/test_pipe.py");
    if (makeFifo(fifoSuite)) {
      const fifoReport = evaluateVerifyTreeDrift({
        repoRoot,
        pack,
        env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: packRepo },
      });
      assert.equal(fifoReport.ok, false);
      assert.ok(
        fifoReport.findings.some(
          (f) => f.code === "EXTERNAL_PACK_MOUNT_ERROR" && f.subject.includes("test_pipe.py"),
        ),
      );
      rmSync(fifoSuite);
    }

    // Symlinked artifact declared in manifest.artifacts -> EXTERNAL_PACK_MOUNT_ERROR.
    const realArtifact = path.join(packDir, "real-artifact.json");
    writeFileSync(realArtifact, '{"ok":true}\n');
    symlinkSync(realArtifact, path.join(packDir, "link-artifact.json"));
    const artifactManifest = {
      ...manifestObj,
      artifacts: [{ path: "link-artifact.json", sha256: "a".repeat(64) }],
    };
    writeFileSync(path.join(packDir, "manifest.json"), JSON.stringify(artifactManifest));
    const symArtifactReport = evaluateVerifyTreeDrift({
      repoRoot,
      pack,
      env: { LOOPX_PRIVATE_VERIFY_TREES_DIR: packRepo },
    });
    assert.equal(symArtifactReport.ok, false);
    assert.ok(
      symArtifactReport.findings.some(
        (f) => f.code === "EXTERNAL_PACK_MOUNT_ERROR" && f.subject.includes("link-artifact.json"),
      ),
    );
  },
);

test(
  "leaf_executor_cli rejects symlinked and FIFO --input files",
  { skip: process.platform === "win32" },
  (t) => {
    const root = mkdtempSync(path.join(tmpdir(), "loopx-vt-cli-io-"));
    t.after(() => rmSync(root, { recursive: true, force: true }));

    const cli = fileURLToPath(
      new URL("../../loopx/control_plane/verify_tree/leaf_executor_cli.ts", import.meta.url),
    );
    const realInput = path.join(root, "real-input.json");
    writeFileSync(realInput, JSON.stringify({ manifest: {} }));
    const linkInput = path.join(root, "link-input.json");
    symlinkSync(realInput, linkInput);

    const symProc = spawnSync(
      process.execPath,
      ["--experimental-strip-types", cli, "verify-seal", "--input", linkInput],
      { encoding: "utf8", timeout: 10_000 },
    );
    assert.notEqual(symProc.status, 0);

    const fifoInput = path.join(root, "fifo-input.json");
    if (makeFifo(fifoInput)) {
      const fifoProc = spawnSync(
        process.execPath,
        ["--experimental-strip-types", cli, "verify-seal", "--input", fifoInput],
        { encoding: "utf8", timeout: 10_000 },
      );
      assert.notEqual(fifoProc.status, 0);
    }
  },
);
