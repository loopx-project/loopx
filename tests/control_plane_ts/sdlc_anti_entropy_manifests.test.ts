import assert from "node:assert/strict";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import {
  ARCHITECTURE_BOUNDARIES_MANIFEST_KEY,
  ARCHITECTURE_BOUNDARIES_SCHEMA_VERSION,
  RETIREMENT_REGISTRY_MANIFEST_KEY,
  RETIREMENT_REGISTRY_SCHEMA_VERSION,
  collectRetiredTargets,
  detectRetiredTargetResurrection,
  loadArchitectureBoundaryDeclaration,
  loadRetirementRegistryDeclaration,
  matchesRepoPathPattern,
  parseArchitectureBoundaryDeclaration,
  parseRetirementRegistryDeclaration,
  type RetirementRegistryDeclaration,
} from "../../loopx/control_plane/capabilities/sdlc_anti_entropy_manifests.ts";

const boundaries = (overrides: Record<string, unknown> = {}) => ({
  schema_version: ARCHITECTURE_BOUNDARIES_SCHEMA_VERSION,
  project: "loopx",
  domains: [
    {
      id: "lark-runtime",
      canonical_owner_paths: ["packages/loopx-lark/", "loopx/extensions/lark/"],
      parallel_overlap_patterns: [
        "apps/workbench/packages/daemon/src/lark/**",
        "apps/workbench/packages/daemon/src/feishu-*.ts",
      ],
    },
  ],
  never_cut_paths: ["loopx/control_plane/quota/"],
  ...overrides,
});

const registry = (entries: unknown[]): unknown => ({
  schema_version: RETIREMENT_REGISTRY_SCHEMA_VERSION,
  entries,
});

test("architecture boundary parser accepts parallel_overlap_patterns and forbidden_parallel_patterns", () => {
  const parsed = parseArchitectureBoundaryDeclaration(boundaries());
  assert.equal(parsed.schema_version, ARCHITECTURE_BOUNDARIES_SCHEMA_VERSION);
  assert.equal(parsed.project, "loopx");
  assert.deepEqual(parsed.domains[0]?.canonical_owner_paths, [
    "packages/loopx-lark/",
    "loopx/extensions/lark/",
  ]);
  assert.deepEqual(parsed.domains[0]?.parallel_overlap_patterns, [
    "apps/workbench/packages/daemon/src/lark/**",
    "apps/workbench/packages/daemon/src/feishu-*.ts",
  ]);
  assert.deepEqual(parsed.never_cut_paths, ["loopx/control_plane/quota/"]);

  const alias = parseArchitectureBoundaryDeclaration({
    schema_version: ARCHITECTURE_BOUNDARIES_SCHEMA_VERSION,
    domains: [
      {
        id: "lark-runtime",
        canonical_owner_paths: ["packages/loopx-lark/"],
        forbidden_parallel_patterns: ["apps/workbench/packages/daemon/src/lark/**"],
      },
    ],
    never_cut_paths: [],
  });
  assert.deepEqual(alias.domains[0]?.parallel_overlap_patterns, [
    "apps/workbench/packages/daemon/src/lark/**",
  ]);
});

test("architecture boundary parser fails closed on malformed schema", () => {
  const cases: Array<[unknown, RegExp]> = [
    [null, /must be an object/],
    [{ ...boundaries(), schema_version: "unsupported" }, /schema_version is unsupported/],
    [{ ...boundaries(), extra: true }, /request|architecture boundaries\.extra/],
    [{ ...boundaries(), domains: [] }, /domains must be a non-empty array/],
    [
      boundaries({
        domains: [
          {
            id: "a",
            canonical_owner_paths: [],
            parallel_overlap_patterns: [],
          },
        ],
      }),
      /canonical_owner_paths must not be empty/,
    ],
    [
      boundaries({
        domains: [
          {
            id: "a",
            canonical_owner_paths: ["/local/absolute"],
            parallel_overlap_patterns: [],
          },
        ],
      }),
      /must be repository-relative/,
    ],
    [
      boundaries({
        domains: [
          {
            id: "a",
            canonical_owner_paths: ["a/../../b"],
            parallel_overlap_patterns: [],
          },
        ],
      }),
      /must not traverse parent directories/,
    ],
    [
      boundaries({
        domains: [
          {
            id: "a",
            canonical_owner_paths: ["a/"],
            parallel_overlap_patterns: [],
            forbidden_parallel_patterns: [],
          },
        ],
      }),
      /only one of parallel_overlap_patterns or forbidden_parallel_patterns/,
    ],
    [
      boundaries({
        domains: [
          { id: "a", canonical_owner_paths: ["a/"] },
        ],
      }),
      /requires parallel_overlap_patterns or forbidden_parallel_patterns/,
    ],
    [
      boundaries({
        domains: [
          { id: "a", canonical_owner_paths: ["a/"], parallel_overlap_patterns: [] },
          { id: "a", canonical_owner_paths: ["b/"], parallel_overlap_patterns: [] },
        ],
      }),
      /domains ids must be unique/,
    ],
    [{ ...boundaries(), never_cut_paths: "not-an-array" }, /never_cut_paths must be an array/],
  ];
  for (const [value, pattern] of cases) {
    assert.throws(() => parseArchitectureBoundaryDeclaration(value), pattern);
  }
});

test("repository pattern matcher handles directory prefixes and glob segments", () => {
  assert.equal(matchesRepoPathPattern("packages/loopx-lark/src/a.ts", "packages/loopx-lark/"), true);
  assert.equal(matchesRepoPathPattern("packages/loopx-lark-extra/a.ts", "packages/loopx-lark/"), false);
  assert.equal(matchesRepoPathPattern("packages/loopx-lark/src/a.ts", "packages/loopx-lark"), true);
  assert.equal(matchesRepoPathPattern("apps/workbench/packages/daemon/src/lark/event-bus.ts", "apps/workbench/packages/daemon/src/lark/**"), true);
  assert.equal(matchesRepoPathPattern("apps/workbench/packages/daemon/src/feishu-chat-cards.ts", "apps/workbench/packages/daemon/src/feishu-*.ts"), true);
  assert.equal(matchesRepoPathPattern("apps/workbench/packages/daemon/src/nested/feishu-x.ts", "apps/workbench/packages/daemon/src/feishu-*.ts"), false);
  assert.equal(matchesRepoPathPattern("tests/a/test_permission_chain.py", "tests/**/*permission*"), true);
  assert.equal(matchesRepoPathPattern("loopx/extensions/lark/inbox_reply.py", "loopx/extensions/lark/"), true);
});

test("retirement registry parser accepts retired and migration entries and fails closed", () => {
  const parsed = parseRetirementRegistryDeclaration(
    registry([
      {
        id: "retire-old",
        status: "retired",
        owner: "lark-runtime",
        target_paths: ["loopx/extensions/lark/old.py"],
        target_symbols: ["old_helper"],
        replacement_owner: "packages/loopx-lark",
      },
      {
        id: "pending",
        status: "active_debt",
        target_paths: [],
        target_symbols: [],
      },
    ]),
  );
  assert.equal(parsed.entries.length, 2);
  assert.equal(parsed.entries[0]?.allow_compat_seam, false);

  const cases: Array<[unknown, RegExp]> = [
    [{ schema_version: "wrong", entries: [] }, /schema_version is unsupported/],
    [registry([{ id: "x", status: "unknown", target_paths: [], target_symbols: [] }]), /status is unsupported/],
    [registry([{ id: "x", status: "retired", target_paths: [], target_symbols: [] }]), /requires a target path or symbol/],
    [
      registry([
        { id: "x", status: "retired", target_paths: ["a/b.py"], target_symbols: [] },
        { id: "x", status: "retired", target_paths: ["c/d.py"], target_symbols: [] },
      ]),
      /entries ids must be unique/,
    ],
    [
      registry([
        { id: "x", status: "retired", target_paths: ["../escape.py"], target_symbols: [] },
      ]),
      /must not traverse parent directories/,
    ],
    [
      registry([
        { id: "x", status: "retired", target_paths: ["a.py"], target_symbols: [""] },
      ]),
      /must be a non-empty string/,
    ],
    [
      registry([
        { id: "x", status: "retired", target_paths: ["a.py"], target_symbols: [], unknown: 1 },
      ]),
      /unknown is unsupported/,
    ],
  ];
  for (const [value, pattern] of cases) {
    assert.throws(() => parseRetirementRegistryDeclaration(value), pattern);
  }
});

test("only retired entries contribute resurrection targets", () => {
  const parsed = parseRetirementRegistryDeclaration(
    registry([
      {
        id: "done",
        status: "retired",
        target_paths: ["loopx/old.py"],
        target_symbols: ["old_symbol"],
      },
      {
        id: "migrating",
        status: "retiring",
        target_paths: ["loopx/migrating.py"],
        target_symbols: ["migrating_symbol"],
      },
      {
        id: "debt",
        status: "active_debt",
        target_paths: ["loopx/debt.py"],
        target_symbols: ["debt_symbol"],
      },
    ]),
  );
  const targets = collectRetiredTargets(parsed);
  assert.deepEqual(targets.paths.map((entry) => entry.path), ["loopx/old.py"]);
  assert.deepEqual(targets.symbols.map((entry) => entry.symbol), ["old_symbol"]);
});

test("retired path and symbol resurrection inspect head-side files and added lines only", () => {
  const parsed = parseRetirementRegistryDeclaration(
    registry([
      {
        id: "retired-lark",
        status: "retired",
        target_paths: ["loopx/extensions/lark/old_module.py", "loopx/extensions/lark/legacy_*.py"],
        target_symbols: ["old_deprecated_helper"],
      },
    ]),
  );
  const result = detectRetiredTargetResurrection({
    registry: parsed,
    files: [
      { path: "loopx/extensions/lark/old_module.py", status: "added" },
      { path: "loopx/extensions/lark/legacy_card.py", status: "modified" },
      { path: "loopx/extensions/lark/old_module.py", status: "deleted" },
      {
        path: "loopx/extensions/lark/inbox.py",
        status: "modified",
        added_lines: [
          "value = old_deprecated_helper()",
          "old_deprecated_helper = None",
          "legacy_old_deprecated_helper_extra = 1",
        ],
        deleted_lines: ["removed = old_deprecated_helper()"],
      },
      {
        path: "loopx/extensions/lark/patched.py",
        status: "modified",
        patch_lines: [
          "--- a/loopx/extensions/lark/patched.py",
          "+++ b/loopx/extensions/lark/patched.py",
          "@@ -1,2 +1,2 @@",
          "-old = old_deprecated_helper()",
          " context = old_deprecated_helper()",
          "+fresh = 1",
        ],
      },
    ],
  });
  assert.deepEqual(
    result.path_resurrections.map((entry) => ({
      path: entry.path,
      status: entry.file_status,
      entry: entry.entry_id,
    })),
    [
      { path: "loopx/extensions/lark/old_module.py", status: "added", entry: "retired-lark" },
      { path: "loopx/extensions/lark/legacy_card.py", status: "modified", entry: "retired-lark" },
    ],
  );
  assert.equal(result.symbol_resurrections.length, 1);
  assert.deepEqual(
    result.symbol_resurrections.map((entry) => ({ path: entry.path, line: entry.line })),
    [
      {
        path: "loopx/extensions/lark/inbox.py",
        line: "value = old_deprecated_helper()",
      },
    ],
  );
  assert.ok(
    result.symbol_resurrections.every((entry) => entry.symbol === "old_deprecated_helper"),
  );
});

test("manifest loaders degrade to not_measured on absent files and fail closed on invalid content", async () => {
  const root = await mkdtemp(join(tmpdir(), "sdlc-anti-entropy-manifests-"));
  try {
    const absentBoundaries = await loadArchitectureBoundaryDeclaration(
      join(root, "missing-boundaries.json"),
    );
    assert.equal(absentBoundaries.status, "absent");
    assert.equal(absentBoundaries.declaration, null);
    assert.deepEqual(absentBoundaries.not_measured, [ARCHITECTURE_BOUNDARIES_MANIFEST_KEY]);

    const absentRegistry = await loadRetirementRegistryDeclaration(
      join(root, "missing-registry.json"),
    );
    assert.equal(absentRegistry.status, "absent");
    assert.deepEqual(absentRegistry.not_measured, [RETIREMENT_REGISTRY_MANIFEST_KEY]);

    const validBoundariesPath = join(root, "boundaries.json");
    await writeFile(validBoundariesPath, JSON.stringify(boundaries()), "utf8");
    const loadedBoundaries = await loadArchitectureBoundaryDeclaration(validBoundariesPath);
    assert.equal(loadedBoundaries.status, "loaded");
    assert.equal(loadedBoundaries.declaration?.domains[0]?.id, "lark-runtime");
    assert.deepEqual(loadedBoundaries.not_measured, []);

    const validRegistryPath = join(root, "registry.json");
    await writeFile(
      validRegistryPath,
      JSON.stringify(registry([
        { id: "r", status: "retired", target_paths: ["old.py"], target_symbols: [] },
      ])),
      "utf8",
    );
    const loadedRegistry = await loadRetirementRegistryDeclaration(validRegistryPath);
    assert.equal(loadedRegistry.status, "loaded");
    assert.equal(loadedRegistry.declaration?.entries[0]?.id, "r");

    const invalidJsonPath = join(root, "invalid.json");
    await writeFile(invalidJsonPath, "{not-json", "utf8");
    await assert.rejects(
      () => loadArchitectureBoundaryDeclaration(invalidJsonPath),
      /manifest is not valid JSON/,
    );

    const invalidSchemaPath = join(root, "invalid-schema.json");
    await writeFile(
      invalidSchemaPath,
      JSON.stringify({ schema_version: "wrong", entries: [] }),
      "utf8",
    );
    await assert.rejects(
      () => loadRetirementRegistryDeclaration(invalidSchemaPath),
      /schema_version is unsupported/,
    );
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("retired target resurrection handles typed registry declaration input", () => {
  const declaration: RetirementRegistryDeclaration = parseRetirementRegistryDeclaration(
    registry([
      {
        id: "r",
        status: "retired",
        target_paths: ["old.py"],
        target_symbols: ["old_fn"],
      },
    ]),
  );
  const result = detectRetiredTargetResurrection({
    registry: declaration,
    files: [{ path: "old.py", status: "added", added_lines: ["old_fn()"] }],
  });
  assert.equal(result.path_resurrections.length, 1);
  assert.equal(result.symbol_resurrections.length, 1);
});
