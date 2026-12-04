import { readFileSync, readdirSync, realpathSync, statSync } from 'node:fs'
import { createRequire } from 'node:module'
import { dirname, isAbsolute, join, relative, resolve, sep } from 'node:path'

const packageName = 'dsh-loopx-plugin'
const [version, expected, mode] = process.argv.slice(2)
const staged = mode === '--staged'
// Resolve from the staged package itself or from the selected DSH profile.
const owner = createRequire(join(staged ? resolve(expected) : process.cwd(), 'package.json'))
const manifestPath = owner.resolve(packageName + '/package.json')
const root = realpathSync(dirname(manifestPath))
const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'))
if (manifest.name !== packageName || manifest.version !== version) {
  throw new Error(`installed plugin version does not match ${version}`)
}
if (staged && root !== realpathSync(expected)) {
  throw new Error('staged package manifest resolved outside the archive')
}

const entries = ['', '/init-command', '/driver', '/observer', '/client', '/cordis.patch.yml']
const files = entries.map(suffix => owner.resolve(packageName + suffix))
const ts = staged ? createRequire(import.meta.url)('typescript') : undefined
const checked = new Set()
for (const file of files) {
  const path = realpathSync(file)
  const local = relative(root, path)
  if (isAbsolute(local) || local === '..' || local.startsWith('..' + sep) || !statSync(path).isFile()) {
    throw new Error(`expected a runtime file inside ${packageName}: ${file}`)
  }
  if (staged && path.endsWith('.js') && !checked.has(path)) {
    checked.add(path)
    // Inspect relative imports in the build without executing archive code.
    const imports = ts.preProcessFile(readFileSync(path, 'utf8'), true, true).importedFiles
    for (const { fileName } of imports) {
      if (fileName.startsWith('./') || fileName.startsWith('../')) {
        files.push(resolve(dirname(path), fileName))
      }
    }
  }
}

function verifyDirectory(source, target) {
  for (const entry of readdirSync(source, { withFileTypes: true })) {
    const from = join(source, entry.name)
    const to = join(target, entry.name)
    if (entry.isDirectory()) verifyDirectory(from, to)
    else if (!readFileSync(from).equals(readFileSync(to))) {
      throw new Error(`installed package content differs: ${relative(root, to)}`)
    }
  }
}

if (!staged) verifyDirectory(expected, root)
