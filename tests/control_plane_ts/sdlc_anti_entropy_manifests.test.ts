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
  normalizeRepoPath,
  parseArchitectureBoundaryDeclaration,
  parseRetirementRegistryDeclaration,
  parseUnifiedDiffHunkLines,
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

const detectRetiredSymbolInFile = (
  filePath: string,
  file: { added_lines?: readonly string[]; patch_lines?: readonly string[] },
) =>
  detectRetiredTargetResurrection({
    registry: parseRetirementRegistryDeclaration(
      registry([
        {
          id: "retired-symbols",
          status: "retired",
          target_paths: [filePath],
          target_symbols: ["legacy_render_card"],
        },
      ]),
    ),
    files: [{ path: filePath, status: "modified", ...file }],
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

  // Leading `./`, duplicate slashes and backslashes canonicalize consistently
  // on both sides of matching.
  assert.equal(
    normalizeRepoPath(" \t././apps//workbench\\src\\\\lark//event-bus.ts\t "),
    "apps/workbench/src/lark/event-bus.ts",
  );
  assert.equal(
    matchesRepoPathPattern(
      ".\\apps//workbench/packages/daemon/src/lark//event-bus.ts",
      "./apps//workbench/packages/daemon/src/lark/**",
    ),
    true,
  );
  const parsedBoundaries = parseArchitectureBoundaryDeclaration({
    ...boundaries({
      domains: [
        {
          id: "lark-runtime",
          canonical_owner_paths: ["./packages//loopx-lark/"],
          parallel_overlap_patterns: ["./apps//workbench//packages/daemon/src/lark/**"],
        },
      ],
      never_cut_paths: ["./loopx//control_plane/quota/"],
    }),
  });
  assert.deepEqual(parsedBoundaries.domains[0]?.canonical_owner_paths, [
    "packages/loopx-lark/",
  ]);
  assert.deepEqual(parsedBoundaries.domains[0]?.parallel_overlap_patterns, [
    "apps/workbench/packages/daemon/src/lark/**",
  ]);
  assert.deepEqual(parsedBoundaries.never_cut_paths, [
    "loopx/control_plane/quota/",
  ]);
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

test("stateful unified diff hunk parser skips file headers and treats hunk prefixes literally", () => {
  const parsed = parseUnifiedDiffHunkLines([
    "diff --git a/foo.py b/foo.py",
    "index 1111111..2222222 100644",
    "--- a/foo.py",
    "+++ b/foo.py",
    "@@ -1,3 +1,4 @@",
    "---legacy_render_card();",
    "+++legacy_render_card();",
    "\\ No newline at end of file",
    " context = 1",
    "diff --git a/bar.py b/bar.py",
    "--- a/bar.py",
    "+++ b/bar.py",
    "@@ -1 +1 @@",
    "-removed",
    "+added",
  ]);
  assert.deepEqual(parsed.deleted, [
    { line_index: 6, text: "--legacy_render_card();" },
    { line_index: 14, text: "removed" },
  ]);
  assert.deepEqual(parsed.added, [
    { line_index: 7, text: "++legacy_render_card();" },
    { line_index: 15, text: "added" },
  ]);

  const declaration = parseRetirementRegistryDeclaration(
    registry([
      {
        id: "retired-symbol",
        status: "retired",
        target_paths: ["loopx/extensions/lark/patched.py"],
        target_symbols: ["legacy_render_card"],
      },
    ]),
  );
  const detected = detectRetiredTargetResurrection({
    registry: declaration,
    files: [
      {
        path: "./loopx//extensions/lark/patched.py",
        status: "modified",
        patch_lines: [
          "diff --git a/loopx/extensions/lark/patched.py b/loopx/extensions/lark/patched.py",
          "--- a/loopx/extensions/lark/patched.py",
          "+++ b/loopx/extensions/lark/patched.py",
          "@@ -1 +1 @@",
          "---legacy_render_card();",
          "+++legacy_render_card();",
        ],
      },
    ],
  });
  assert.equal(detected.path_resurrections.length, 1);
  assert.equal(detected.path_resurrections[0]?.path, "loopx/extensions/lark/patched.py");
  assert.deepEqual(
    detected.symbol_resurrections.map((entry) => ({
      path: entry.path,
      line_index: entry.line_index,
      line: entry.line,
    })),
    [
      {
        path: "loopx/extensions/lark/patched.py",
        line_index: 6,
        line: "++legacy_render_card();",
      },
    ],
  );
});

test("retired symbol resurrection ignores language-appropriate comments and literals but flags code", () => {
  const ignoredPython = detectRetiredSymbolInFile(
    "loopx/extensions/lark/module.py",
    {
      added_lines: [
        "# legacy_render_card() comment",
        "value = 'legacy_render_card'",
        'value = "legacy_render_card"',
        'doc = """',
        "legacy_render_card() still inside triple quoted text",
        '"""',
        'doc = """prefix \\""" legacy_render_card() still string"""',
        'print(f"{{legacy_render_card()}}")',
        "other = legacy_render_card_helper",
      ],
    },
  );
  assert.deepEqual(ignoredPython.symbol_resurrections, []);

  const ignoredJs = detectRetiredSymbolInFile(
    "loopx/extensions/lark/module.ts",
    {
      added_lines: [
        "#!/usr/bin/env node legacy_render_card()",
        "// legacy_render_card() comment",
        "/* legacy_render_card() block comment */",
        "const value = 'legacy_render_card';",
        'const other = "legacy_render_card";',
        "const tpl = `legacy_render_card()`;",
        "const regex = /legacy_render_card/;",
        "const hash = value;",
      ],
    },
  );
  assert.deepEqual(ignoredJs.symbol_resurrections, []);

  const flaggedJs = detectRetiredSymbolInFile(
    "loopx/extensions/lark/module.ts",
    {
      added_lines: [
        "/* begin block",
        "legacy_render_card() inside block comment",
        'end block */ prefix = value + "string" + legacy_render_card(other)',
      ],
    },
  );
  assert.deepEqual(
    flaggedJs.symbol_resurrections.map((entry) => entry.line),
    ['end block */ prefix = value + "string" + legacy_render_card(other)'],
  );

  const flaggedPython = detectRetiredSymbolInFile(
    "loopx/extensions/lark/module.py",
    {
      added_lines: [
        'doc = """',
        "legacy_render_card() inside docstring",
        '"""',
        'doc = """prefix """ + legacy_render_card()',
        "# 中文 legacy_render_card() comment",
      ],
    },
  );
  assert.deepEqual(
    flaggedPython.symbol_resurrections.map((entry) => entry.line),
    ['doc = """prefix """ + legacy_render_card()'],
  );
});

test("language-aware lexer handles regex literals, template code and f-string expressions", () => {
  const cases: Array<[string, 0 | 1, readonly string[]]> = [
    ["const q = /\"/; legacy_render_card();", 0, ["const q = /\"/; legacy_render_card();"]],
    ["const q = /#'/; legacy_render_card();", 0, ["const q = /#'/; legacy_render_card();"]],
    ["const q = /[//]/; legacy_render_card();", 0, ["const q = /[//]/; legacy_render_card();"]],
    ["const ratio = a / b / c; legacy_render_card();", 0, ["const ratio = a / b / c; legacy_render_card();"]],
    ["if (ready) /\\\"/.test(value); legacy_render_card();", 0, ["if (ready) /\\\"/.test(value); legacy_render_card();"]],
    ['export default /"/; legacy_render_card();', 0, ['export default /"/; legacy_render_card();']],
    ["const ratio = {a: 1} / 2; legacy_render_card();", 0, ["const ratio = {a: 1} / 2; legacy_render_card();"]],
    ["const ratio = {a: 1} / 2 / 3; legacy_render_card();", 0, ["const ratio = {a: 1} / 2 / 3; legacy_render_card();"]],
    ["const ratio = {a: 1} / legacy_render_card() / 3;", 0, ["const ratio = {a: 1} / legacy_render_card() / 3;"]],
    ["const ratio = function() { return 2; } / 2; legacy_render_card();", 0, ["const ratio = function() { return 2; } / 2; legacy_render_card();"]],
    ["const C = class {} / 2; legacy_render_card();", 0, ["const C = class {} / 2; legacy_render_card();"]],
    ["const C = class { m() { return 2; } } / 2; legacy_render_card();", 0, ["const C = class { m() { return 2; } } / 2; legacy_render_card();"]],
    ["const x = `${legacy_render_card()}`;", 0, ["const x = `${legacy_render_card()}`;"]],
    ["const x = `${`${legacy_render_card()}`}`;", 0, ["const x = `${`${legacy_render_card()}`}`;"]],
    ["const x = `legacy_render_card()`;", 0, []],
    ['print(f"{legacy_render_card()}")', 1, ['print(f"{legacy_render_card()}")']],
    ["print(F'{legacy_render_card()}')", 1, ["print(F'{legacy_render_card()}')"]],
    ['print(rf"{legacy_render_card()}")', 1, ['print(rf"{legacy_render_card()}")']],
    ["print(fr'{legacy_render_card()}')", 1, ["print(fr'{legacy_render_card()}')"]],
    ['x = f"""{legacy_render_card()}"""', 1, ['x = f"""{legacy_render_card()}"""']],
    ['x = f"{f\'{legacy_render_card()}\'}"', 1, ['x = f"{f\'{legacy_render_card()}\'}"']],
    ['print(f"{{legacy_render_card()}}")', 1, []],
    ['print(f"{{legacy_render_card()}} {legacy_render_card()}")', 1, ['print(f"{{legacy_render_card()}} {legacy_render_card()}")']],
    ['print(f"{value:{legacy_render_card()}}")', 1, ['print(f"{value:{legacy_render_card()}}")']],
    ['doc = """prefix \\""" legacy_render_card() still string"""', 1, []],
    ['doc = """prefix """ + legacy_render_card()', 1, ['doc = """prefix """ + legacy_render_card()']],
  ];
  for (const [sourceLine, fileKind, expectedLines] of cases) {
    const path = fileKind === 0
      ? "loopx/extensions/lark/module.ts"
      : "loopx/extensions/lark/module.py";
    const detected = detectRetiredSymbolInFile(path, { added_lines: [sourceLine] });
    assert.deepEqual(
      detected.symbol_resurrections.map((entry) => entry.line),
      expectedLines,
      sourceLine,
    );
  }
});

test("JS declaration bodies close as blocks while member-access names remain plain", () => {
  const declarations = [
    "function f() {}",
    "function* g() {}",
    "async function f() {}",
    "export function f() {}",
    "export async function f() {}",
    "export default function f() {}",
    "export default async function f() {}",
    "async function* g() {}",
    "export function* g() {}",
    "export default function* g() {}",
    "class A {}",
    "export class A {}",
    "export default class A {}",
    "abstract class A {}",
    "export abstract class A {}",
    "interface Foo { a: number }",
    "enum E { A }",
    "const enum E { A }",
    "namespace N {}",
    "declare class A {}",
    "declare namespace N {}",
    "class A { m() { return 1; } }",
    "lbl: { x(); }",
    "type T = number;",
    "declare function f(): void;",
  ];
  for (const declaration of declarations) {
    const afterRegex = detectRetiredSymbolInFile(
      "loopx/extensions/lark/module.ts",
      {
        added_lines: [
          declaration,
          '/"/.test(x); legacy_render_card();',
        ],
      },
    );
    assert.deepEqual(
      afterRegex.symbol_resurrections.map((entry) => entry.line),
      ['/"/.test(x); legacy_render_card();'],
      declaration,
    );
    const ignoredRegex = detectRetiredSymbolInFile(
      "loopx/extensions/lark/module.ts",
      {
        added_lines: [
          declaration,
          "/legacy_render_card/.test(x);",
        ],
      },
    );
    assert.deepEqual(ignoredRegex.symbol_resurrections, [], declaration);
  }

  const memberAccessLines = [
    "const x = cfg.default / legacy_render_card() / 2;",
    "const x = cfg.export / legacy_render_card() / 2;",
    "const x = cfg.in / legacy_render_card() / 2;",
    "const x = cfg?.default / legacy_render_card() / 2;",
    "const x = this.#default / legacy_render_card() / 2;",
    "const x = cfg.function / legacy_render_card() / 2;",
    "const x = cfg.class / legacy_render_card() / 2;",
    "const x = cfg.namespace / legacy_render_card() / 2;",
  ];
  for (const line of memberAccessLines) {
    const detected = detectRetiredSymbolInFile(
      "loopx/extensions/lark/module.ts",
      { added_lines: [line] },
    );
    assert.deepEqual(
      detected.symbol_resurrections.map((entry) => entry.line),
      [line],
      line,
    );
  }
});

test("JS generic return type literals do not consume the function body", () => {
  const cases: Array<[readonly string[], readonly string[]]> = [
    [
      [
        "function f(): Promise<{ x: number }> {}",
        "/legacy_render_card/.test(x);",
      ],
      [],
    ],
    [
      [
        "function f(): Promise<{ x: number }> {}",
        '/"/.test(x); legacy_render_card();',
      ],
      ['/"/.test(x); legacy_render_card();'],
    ],
    [
      [
        "function f(): { x: number } {}",
        "/legacy_render_card/.test(x);",
      ],
      [],
    ],
    [
      [
        "function f(): () => { x: number } {}",
        '/"/.test(x); legacy_render_card();',
      ],
      ['/"/.test(x); legacy_render_card();'],
    ],
  ];
  for (const [lines, expectedLines] of cases) {
    const detected = detectRetiredSymbolInFile(
      "loopx/extensions/lark/module.ts",
      { added_lines: lines },
    );
    assert.deepEqual(
      detected.symbol_resurrections.map((entry) => entry.line),
      expectedLines,
      lines.join("\n"),
    );
  }
});

test("JS object and class methods named function or class keep method bodies executable", () => {
  const cases: Array<[string, readonly string[]]> = [
    [
      "object method named function",
      [
        "const o = { function() {",
        "  function inner() {}",
        '  /"/.test(x); legacy_render_card();',
        "} };",
      ],
    ],
    [
      "class method named function",
      [
        "class A { function() {",
        "  function inner() {}",
        '  /"/.test(x); legacy_render_card();',
        "} }",
      ],
    ],
    [
      "class method named class",
      [
        "class A { class() {",
        "  function inner() {}",
        '  /"/.test(x); legacy_render_card();',
        "} }",
      ],
    ],
  ];
  for (const [label, lines] of cases) {
    const detected = detectRetiredSymbolInFile(
      "loopx/extensions/lark/module.ts",
      { added_lines: lines },
    );
    assert.deepEqual(
      detected.symbol_resurrections.map((entry) => entry.line),
      ['/"/.test(x); legacy_render_card();'],
      label,
    );
    const regexLiteralLines = lines.map((line) =>
      line.replace(
        '/"/.test(x); legacy_render_card();',
        "/legacy_render_card/.test(x);",
      )
    );
    const ignoredRegex = detectRetiredSymbolInFile(
      "loopx/extensions/lark/module.ts",
      { added_lines: regexLiteralLines },
    );
    assert.deepEqual(ignoredRegex.symbol_resurrections, [], label);
  }
});

test("JS return-type literal semicolons and keyword members preserve the pending function body", () => {
  const cases: Array<[readonly string[], readonly string[]]> = [
    [
      [
        "function f(): { a: number; b: string } {}",
        "/legacy_render_card/.test(x);",
      ],
      [],
    ],
    [
      [
        "function f(): Promise<{ a: number; b: string }> {}",
        "/legacy_render_card/.test(x);",
      ],
      [],
    ],
    [
      [
        "function f(): {",
        "  a: number;",
        "  b: string;",
        "} {}",
        "/legacy_render_card/.test(x);",
      ],
      [],
    ],
    [
      [
        "function f(): { m(): void; n(): string } {}",
        "/legacy_render_card/.test(x);",
      ],
      [],
    ],
    [
      [
        "function f(): { function(): void } {}",
        "/legacy_render_card/.test(x);",
      ],
      [],
    ],
    [
      [
        "function f(): { function: () => void } {}",
        "/legacy_render_card/.test(x);",
      ],
      [],
    ],
    [
      [
        "function f(): { function?: () => void } {}",
        "/legacy_render_card/.test(x);",
      ],
      [],
    ],
    [
      [
        "function f(): Promise<{ function(): void }> {}",
        "/legacy_render_card/.test(x);",
      ],
      [],
    ],
    [
      [
        "function f(): { a: number; b: string } {",
        "  function inner() {}",
        "  /legacy_render_card/.test(x);",
        "  legacy_render_card();",
        "}",
      ],
      ["legacy_render_card();"],
    ],
  ];
  for (const [lines, expectedLines] of cases) {
    const detected = detectRetiredSymbolInFile(
      "loopx/extensions/lark/module.ts",
      { added_lines: lines },
    );
    assert.deepEqual(
      detected.symbol_resurrections.map((entry) => entry.line),
      expectedLines,
      lines.join("\n"),
    );
  }
});

test("JS async and multiplication before function expressions stay value expressions", () => {
  const expressionLines = [
    "const o = { x: async function() { return 1; } / legacy_render_card() / 2 };",
    "class A { x = async function() { return 1; } / legacy_render_card() / 2 }",
    "const o = { x: 2 * function() { return 1; } / legacy_render_card() / 3 };",
  ];
  for (const line of expressionLines) {
    const detected = detectRetiredSymbolInFile(
      "loopx/extensions/lark/module.ts",
      { added_lines: [line] },
    );
    assert.equal(detected.symbol_resurrections.length, 1, line);
    assert.deepEqual(
      detected.symbol_resurrections.map((entry) => entry.line_index),
      [1],
      line,
    );
    assert.equal(detected.symbol_resurrections[0]?.line, line, line);
  }

  const methodCases: Array<[string, readonly string[]]> = [
    [
      "object async method named function",
      [
        "const o = { async function() {",
        "  function inner() {}",
        '  /"/.test(x); legacy_render_card();',
        "} };",
      ],
    ],
    [
      "class async method named function",
      [
        "class A { async function() {",
        "  function inner() {}",
        '  /"/.test(x); legacy_render_card();',
        "} }",
      ],
    ],
    [
      "class static method named class",
      [
        "class A { static class() {",
        "  function inner() {}",
        '  /"/.test(x); legacy_render_card();',
        "} }",
      ],
    ],
  ];
  for (const [label, lines] of methodCases) {
    const detected = detectRetiredSymbolInFile(
      "loopx/extensions/lark/module.ts",
      { added_lines: lines },
    );
    assert.deepEqual(
      detected.symbol_resurrections.map((entry) => entry.line),
      ['/"/.test(x); legacy_render_card();'],
      label,
    );
  }
});

test("unified diff lexical streaming keeps head-side context and added lines in order", () => {
  const fnPatch = [
    "@@ -1,3 +1,4 @@",
    "-/* old opening",
    "+/* new opening",
    " context in comment",
    " */",
    "+legacy_render_card() after comment close",
  ];
  assert.deepEqual(
    parseUnifiedDiffHunkLines(fnPatch).head_lines.map((entry) => ({
      origin: entry.origin,
      text: entry.text,
      file_index: entry.file_index,
      hunk_index: entry.hunk_index,
    })),
    [
      { origin: "added", text: "/* new opening", file_index: 0, hunk_index: 0 },
      { origin: "context", text: "context in comment", file_index: 0, hunk_index: 0 },
      { origin: "context", text: "*/", file_index: 0, hunk_index: 0 },
      { origin: "added", text: "legacy_render_card() after comment close", file_index: 0, hunk_index: 0 },
    ],
  );
  const fnJs = detectRetiredSymbolInFile("loopx/extensions/lark/module.ts", {
    patch_lines: fnPatch,
  });
  assert.deepEqual(
    fnJs.symbol_resurrections.map((entry) => entry.line),
    ["legacy_render_card() after comment close"],
  );

  const fpJs = detectRetiredSymbolInFile("loopx/extensions/lark/module.ts", {
    patch_lines: [
      "@@ -1,2 +1,3 @@",
      " /* comment",
      "+legacy_render_card() inside comment",
      " */",
    ],
  });
  assert.deepEqual(fpJs.symbol_resurrections, []);

  const fpPython = detectRetiredSymbolInFile("loopx/extensions/lark/module.py", {
    patch_lines: [
      "@@ -1,2 +1,3 @@",
      ' """docstring',
      "+legacy_render_card() inside docstring",
      ' """',
    ],
  });
  assert.deepEqual(fpPython.symbol_resurrections, []);

  const fnPython = detectRetiredSymbolInFile("loopx/extensions/lark/module.py", {
    patch_lines: [
      "@@ -1,3 +1,4 @@",
      '-"""old opening',
      '+"""new opening',
      " docstring context",
      ' """',
      "+legacy_render_card() after docstring",
    ],
  });
  assert.deepEqual(
    fnPython.symbol_resurrections.map((entry) => entry.line),
    ["legacy_render_card() after docstring"],
  );
});

test("multi-hunk lexical scanning resets state across omitted unchanged lines", () => {
  const twoHunkPatch = [
    "@@ -1,2 +1,2 @@",
    "-x",
    "+/* comment opened in hunk1",
    " context1",
    "@@ -20,1 +20,2 @@",
    "+legacy_render_card()",
    " context2",
  ];
  assert.deepEqual(
    parseUnifiedDiffHunkLines(twoHunkPatch).head_lines.map((entry) => ({
      text: entry.text,
      origin: entry.origin,
      file_index: entry.file_index,
      hunk_index: entry.hunk_index,
    })),
    [
      {
        text: "/* comment opened in hunk1",
        origin: "added",
        file_index: 0,
        hunk_index: 0,
      },
      {
        text: "context1",
        origin: "context",
        file_index: 0,
        hunk_index: 0,
      },
      {
        text: "legacy_render_card()",
        origin: "added",
        file_index: 0,
        hunk_index: 1,
      },
      {
        text: "context2",
        origin: "context",
        file_index: 0,
        hunk_index: 1,
      },
    ],
  );
  const detected = detectRetiredSymbolInFile(
    "loopx/extensions/lark/module.ts",
    { patch_lines: twoHunkPatch },
  );
  assert.deepEqual(
    detected.symbol_resurrections.map((entry) => entry.line),
    ["legacy_render_card()"],
  );
});

test("unified diff parser handles bare patches and counted multi-file boundaries", () => {
  const barePatch = [
    "--- a/src/module.ts",
    "+++ b/src/module.ts",
    "-old",
    "+legacy_render_card()",
  ];
  const bare = parseUnifiedDiffHunkLines(barePatch);
  assert.deepEqual(bare.deleted, [{ line_index: 3, text: "old" }]);
  assert.deepEqual(bare.added, [{ line_index: 4, text: "legacy_render_card()" }]);
  assert.deepEqual(bare.head_lines, [
    {
      line_index: 4,
      text: "legacy_render_card()",
      origin: "added",
      file_index: 0,
      hunk_index: 0,
    },
  ]);
  const detectedBare = detectRetiredSymbolInFile(
    "loopx/extensions/lark/module.ts",
    { patch_lines: barePatch },
  );
  assert.deepEqual(
    detectedBare.symbol_resurrections.map((entry) => ({
      line: entry.line,
      line_index: entry.line_index,
    })),
    [{ line: "legacy_render_card()", line_index: 4 }],
  );

  const bareSymbols = parseUnifiedDiffHunkLines([
    '---PermissionError("removed")',
    "+++return True",
  ]);
  assert.deepEqual(bareSymbols.deleted, [
    { line_index: 1, text: '--PermissionError("removed")' },
  ]);
  assert.deepEqual(bareSymbols.added, [
    { line_index: 2, text: "++return True" },
  ]);

  const multiFilePatch = [
    "--- a/src/a.ts",
    "+++ b/src/a.ts",
    "@@ -1,1 +1,1 @@",
    "-old",
    "+new",
    "--- a/src/b.ts",
    "+++ b/src/b.ts",
    "@@ -1,1 +1,1 @@",
    "-oldb",
    "+legacy_render_card()",
  ];
  const multiFile = parseUnifiedDiffHunkLines(multiFilePatch);
  assert.deepEqual(multiFile.deleted, [
    { line_index: 4, text: "old" },
    { line_index: 9, text: "oldb" },
  ]);
  assert.deepEqual(multiFile.added, [
    { line_index: 5, text: "new" },
    { line_index: 10, text: "legacy_render_card()" },
  ]);
  assert.deepEqual(multiFile.head_lines, [
    { line_index: 5, text: "new", origin: "added", file_index: 0, hunk_index: 0 },
    { line_index: 10, text: "legacy_render_card()", origin: "added", file_index: 1, hunk_index: 1 },
  ]);
  const detectedMulti = detectRetiredSymbolInFile(
    "loopx/extensions/lark/module.ts",
    { patch_lines: multiFilePatch },
  );
  assert.deepEqual(
    detectedMulti.symbol_resurrections.map((entry) => ({
      line: entry.line,
      line_index: entry.line_index,
    })),
    [{ line: "legacy_render_card()", line_index: 10 }],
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

    // JSON `null` is present but invalid; it must fail closed, never degrade
    // into the absent-file not_measured path.
    const nullBoundariesPath = join(root, "null-boundaries.json");
    await writeFile(nullBoundariesPath, " null \n", "utf8");
    await assert.rejects(
      () => loadArchitectureBoundaryDeclaration(nullBoundariesPath),
      /must be an object/,
    );
    const nullRegistryPath = join(root, "null-registry.json");
    await writeFile(nullRegistryPath, "null", "utf8");
    await assert.rejects(
      () => loadRetirementRegistryDeclaration(nullRegistryPath),
      /must be an object/,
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
