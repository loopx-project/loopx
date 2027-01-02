// Compile @loopx/workbench-daemon into dist/ while vendoring any transitively
// imported repository TypeScript sources outside apps/workbench into
// dist/_repo_shared/ (no external node_modules symlinks) and recording their
// repo-relative paths for Workbench release build-input digests.
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { basename, dirname, isAbsolute, relative, resolve, sep } from 'node:path';
import ts from 'typescript';

const daemonRoot = resolve(import.meta.dirname, '..');
const srcRoot = resolve(daemonRoot, 'src');
const distRoot = resolve(daemonRoot, 'dist');
const appRoot = resolve(daemonRoot, '../..');
const repoRoot = resolve(appRoot, '../..');

function isWithin(child, parent) {
  const rel = relative(parent, child);
  return rel === '' || (!rel.startsWith('..' + sep) && rel !== '..' && !isAbsolute(rel));
}

function toJsRelPath(relPath) {
  if (relPath.endsWith('.mts')) return relPath.slice(0, -4) + '.mjs';
  if (relPath.endsWith('.cts')) return relPath.slice(0, -4) + '.cjs';
  if (relPath.endsWith('.tsx')) return relPath.slice(0, -4) + '.js';
  if (relPath.endsWith('.ts')) return relPath.slice(0, -3) + '.js';
  return relPath;
}

const formatHost = {
  getCanonicalFileName: (fileName) => fileName,
  getCurrentDirectory: () => daemonRoot,
  getNewLine: () => '\n',
};

const configPath = resolve(daemonRoot, 'tsconfig.json');
const readResult = ts.readConfigFile(configPath, ts.sys.readFile);
if (readResult.error) {
  console.error(ts.formatDiagnosticsWithColorAndContext([readResult.error], formatHost));
  process.exit(1);
}

const parsed = ts.parseJsonConfigFileContent(
  readResult.config,
  ts.sys,
  daemonRoot,
  { noEmit: true, allowImportingTsExtensions: true, rootDir: repoRoot },
  configPath,
);

const program = ts.createProgram({
  rootNames: parsed.fileNames,
  options: parsed.options,
});

const diagnostics = [...parsed.errors, ...ts.getPreEmitDiagnostics(program)];
if (diagnostics.length > 0) {
  console.error(ts.formatDiagnosticsWithColorAndContext(diagnostics, formatHost));
  process.exit(1);
}

const emitMap = new Map();
const sharedInputs = new Set();

for (const sf of program.getSourceFiles()) {
  if (sf.isDeclarationFile) continue;
  const sfPath = resolve(sf.fileName);
  if (sfPath.split(sep).includes('node_modules')) continue;
  if (isWithin(sfPath, srcRoot)) {
    emitMap.set(sfPath, resolve(distRoot, toJsRelPath(relative(srcRoot, sfPath))));
  } else if (isWithin(sfPath, appRoot)) {
    emitMap.set(sfPath, resolve(distRoot, '_app_shared', toJsRelPath(relative(appRoot, sfPath))));
  } else if (isWithin(sfPath, repoRoot)) {
    sharedInputs.add(relative(repoRoot, sfPath).split(sep).join('/'));
    emitMap.set(sfPath, resolve(distRoot, '_repo_shared', toJsRelPath(relative(repoRoot, sfPath))));
  } else {
    console.error(`Workbench daemon shared source is outside the source repository: ${sfPath}`);
    process.exit(1);
  }
}

function createSpecifierRewriter(sfPath, outJsPath) {
  function resolveRewrittenLiteral(literal) {
    const spec = literal.text;
    const resolved = ts.resolveModuleName(spec, sfPath, parsed.options, ts.sys).resolvedModule;
    if (!resolved?.resolvedFileName) return literal;
    const targetPath = resolve(resolved.resolvedFileName);
    const targetOutJs = emitMap.get(targetPath);
    if (!targetOutJs) return literal;
    const rel = relative(dirname(outJsPath), targetOutJs).split(sep).join('/');
    const nextSpec = rel.startsWith('.') ? rel : './' + rel;
    return nextSpec === spec ? literal : ts.factory.createStringLiteral(nextSpec);
  }

  return (context) => {
    const visit = (node) => {
      if (ts.isImportDeclaration(node) && ts.isStringLiteral(node.moduleSpecifier)) {
        const next = resolveRewrittenLiteral(node.moduleSpecifier);
        if (next !== node.moduleSpecifier) {
          return ts.factory.updateImportDeclaration(
            node,
            node.modifiers,
            node.importClause,
            next,
            node.attributes,
          );
        }
      }
      if (ts.isExportDeclaration(node) && node.moduleSpecifier && ts.isStringLiteral(node.moduleSpecifier)) {
        const next = resolveRewrittenLiteral(node.moduleSpecifier);
        if (next !== node.moduleSpecifier) {
          return ts.factory.updateExportDeclaration(
            node,
            node.modifiers,
            node.isTypeOnly,
            node.exportClause,
            next,
            node.attributes,
          );
        }
      }
      if (
        ts.isCallExpression(node)
        && node.expression.kind === ts.SyntaxKind.ImportKeyword
        && node.arguments.length === 1
        && ts.isStringLiteral(node.arguments[0])
      ) {
        const next = resolveRewrittenLiteral(node.arguments[0]);
        if (next !== node.arguments[0]) {
          return ts.factory.updateCallExpression(node, node.expression, node.typeArguments, [next]);
        }
      }
      return ts.visitEachChild(node, visit, context);
    };
    return (rootNode) => ts.visitNode(rootNode, visit);
  };
}

const transpileOptions = {
  target: ts.ScriptTarget.ES2022,
  module: ts.ModuleKind.ES2022,
  esModuleInterop: true,
  sourceMap: parsed.options.sourceMap !== false,
};

for (const [sfPath, outJsPath] of emitMap) {
  const sourceText = readFileSync(sfPath, 'utf8');
  const result = ts.transpileModule(sourceText, {
    fileName: sfPath,
    compilerOptions: transpileOptions,
    transformers: { after: [createSpecifierRewriter(sfPath, outJsPath)] },
  });
  mkdirSync(dirname(outJsPath), { recursive: true });
  let jsText = result.outputText;
  if (result.sourceMapText) {
    const mapName = `${basename(outJsPath)}.map`;
    jsText = jsText.replace(/\/\/# sourceMappingURL=.*$/m, `//# sourceMappingURL=${mapName}`);
    const mapObj = JSON.parse(result.sourceMapText);
    mapObj.file = basename(outJsPath);
    mapObj.sources = [relative(dirname(outJsPath), sfPath).split(sep).join('/')];
    writeFileSync(`${outJsPath}.map`, JSON.stringify(mapObj));
  }
  writeFileSync(outJsPath, jsText);
}

function isDirectoryTrackedByGit(dir) {
  const probes = ['src/runtime-info.ts', 'runtime-info.ts', 'package.json'];
  for (const rel of probes) {
    if (!existsSync(resolve(dir, rel))) continue;
    try {
      execFileSync('git', ['-C', dir, 'ls-files', '--error-unmatch', '--', rel], {
        encoding: 'utf8',
        timeout: 1500,
        stdio: ['ignore', 'pipe', 'ignore'],
      });
      return true;
    } catch {
      return false;
    }
  }
  try {
    const tracked = execFileSync('git', ['-C', dir, 'ls-files', '--', '.'], {
      encoding: 'utf8',
      timeout: 1500,
      stdio: ['ignore', 'pipe', 'ignore'],
    });
    return tracked.trim().length > 0;
  } catch {
    return false;
  }
}

function captureBuildGitRevision(dir) {
  const hexRe = /^[0-9a-f]{7,40}$/i;
  const runGit = (args) => {
    try {
      const out = execFileSync('git', ['-C', dir, ...args], {
        encoding: 'utf8',
        timeout: 1500,
        stdio: ['ignore', 'pipe', 'ignore'],
      }).trim();
      return out || null;
    } catch {
      return null;
    }
  };
  const rawSha = isDirectoryTrackedByGit(dir) ? runGit(['rev-parse', 'HEAD']) : null;
  const gitSha = rawSha && hexRe.test(rawSha) ? rawSha.toLowerCase() : null;
  if (!gitSha) {
    return {
      schemaVersion: 'loopx_workbench_build_info_v1',
      gitSha: null,
      gitShortSha: null,
      gitBranch: null,
      gitDirty: null,
    };
  }
  const branchRaw = runGit(['rev-parse', '--abbrev-ref', 'HEAD']);
  const gitBranch = branchRaw && branchRaw !== 'HEAD' ? branchRaw : null;
  let gitDirty = null;
  try {
    const statusOut = execFileSync('git', ['-C', dir, 'status', '--porcelain', '--untracked-files=no'], {
      encoding: 'utf8',
      timeout: 1500,
      stdio: ['ignore', 'pipe', 'ignore'],
    });
    gitDirty = statusOut.trim().length > 0;
  } catch {
    gitDirty = null;
  }
  return {
    schemaVersion: 'loopx_workbench_build_info_v1',
    gitSha,
    gitShortSha: gitSha.slice(0, 10),
    gitBranch,
    gitDirty,
  };
}

mkdirSync(distRoot, { recursive: true });
writeFileSync(
  resolve(distRoot, 'build-info.json'),
  JSON.stringify(captureBuildGitRevision(daemonRoot)) + '\n',
);

if (process.env.LOOPX_WORKBENCH_RELEASE_BUILD === '1') {
  const modulesDir = resolve(appRoot, 'node_modules');
  if (existsSync(modulesDir)) {
    writeFileSync(
      resolve(modulesDir, '.loopx-daemon-inputs.json'),
      JSON.stringify([...sharedInputs].sort()),
    );
  }
}
