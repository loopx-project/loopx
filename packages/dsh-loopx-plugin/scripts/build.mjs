#!/usr/bin/env node

import { spawnSync } from 'node:child_process'
import { cpSync, readdirSync, readFileSync, rmSync } from 'node:fs'
import { createRequire } from 'node:module'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const packageRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const require = createRequire(import.meta.url)
const typescriptRoot = dirname(require.resolve('typescript/package.json'))
const tsdownRoot = dirname(require.resolve('tsdown/package.json'))

function run(modulePath, args) {
  const result = spawnSync(process.execPath, [modulePath, ...args], {
    cwd: packageRoot,
    stdio: 'inherit',
    shell: false,
  })
  if (result.error) throw result.error
  if (result.status !== 0) process.exit(result.status ?? 1)
}

function assertSelfContainedArtifacts(dir) {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const fullPath = join(dir, entry.name)
    if (entry.isDirectory()) {
      assertSelfContainedArtifacts(fullPath)
      continue
    }
    if (!entry.name.endsWith('.js') && !entry.name.endsWith('.d.ts')) continue
    const text = readFileSync(fullPath, 'utf8')
    const codeLines = text
      .split(/\r?\n/u)
      .filter(line => !line.trimStart().startsWith('//#region') && !line.trimStart().startsWith('//#endregion'))
      .join('\n')
    if (
      /from\s+['"]\.\.\/\.\.\//u.test(codeLines)
      || /import\s*\(\s*['"]\.\.\/\.\.\//u.test(codeLines)
      || /require\s*\(\s*['"]\.\.\/\.\.\//u.test(codeLines)
      || codeLines.includes('../../../')
      || codeLines.includes('loopx/control_plane')
    ) {
      throw new Error(`dangling repo-relative reference in built artifact: ${fullPath}`)
    }
  }
}

rmSync(join(packageRoot, 'lib'), { recursive: true, force: true })
rmSync(join(packageRoot, 'build-temp'), { recursive: true, force: true })
try {
  run(join(typescriptRoot, 'bin', 'tsc'), ['-p', 'tsconfig.host.json'])
  cpSync(
    join(packageRoot, 'build-temp', 'types', 'packages', 'dsh-loopx-plugin', 'src'),
    join(packageRoot, 'lib', 'types'),
    { recursive: true },
  )
  run(join(tsdownRoot, 'dist', 'run.mjs'), ['--config', 'tsdown.config.ts'])
  run(join(typescriptRoot, 'bin', 'tsc'), ['-p', 'tsconfig.client.json'])
  run(join(tsdownRoot, 'dist', 'run.mjs'), ['--config', 'tsdown.client.config.ts'])
  assertSelfContainedArtifacts(join(packageRoot, 'lib'))
} finally {
  rmSync(join(packageRoot, 'build-temp'), { recursive: true, force: true })
}
