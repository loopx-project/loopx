import { readFileSync, readdirSync, realpathSync, statSync } from 'node:fs'
import { createRequire } from 'node:module'
import { dirname, isAbsolute, join, relative, resolve, sep } from 'node:path'

const packageName = 'dsh-loopx-plugin'
const [version, expected, mode, profileDump] = process.argv.slice(2)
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

// Rollback archives can omit an export declaration as well as its file.
const sourceManifest = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'))
const sourceRequire = createRequire(import.meta.url)
const semver = sourceRequire('semver')
const hasObserver = semver.gte(version, '0.1.1-beta.5')
const requiredEntries = new Set(Object.keys(sourceManifest.exports))
if (!hasObserver) requiredEntries.delete('./observer')
// These independently loaded tools first shipped in beta.7. Older compatible
// releases still need to resolve every export they actually advertise.
if (semver.lt(version, '0.1.1-beta.7')) {
  requiredEntries.delete('./native-operation')
  requiredEntries.delete('./native-operation-context')
}
const entries = new Set([...requiredEntries, ...Object.keys(manifest.exports)])
const files = [...entries].map(entry =>
  owner.resolve(entry === '.' ? packageName : packageName + entry.slice(1)))
const ts = staged ? sourceRequire('typescript') : undefined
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

if (mode === '--profile-dump') {
  const dump = readFileSync(profileDump, 'utf8')
  const rows = [
    ['loopx-goalbar', packageName],
    ['loopx-init-command', packageName + '/init-command'],
    ['loopx-driver', packageName + '/driver'],
  ]
  if (hasObserver) rows.push(['loopx-shadow-observer', packageName + '/observer'])
  const names = dump.split(/\r?\n/u)
    .map(line => line.match(/^\s*name:\s+(\S+)\s*$/u)?.[1])
    .filter(name => name === packageName || name?.startsWith(packageName + '/'))
  if (JSON.stringify(names) !== JSON.stringify(rows.map(([, name]) => name))) {
    throw new Error(`unexpected package rows: ${names.join(',')}`)
  }
  let previous = -1
  for (const [id] of rows) {
    const position = dump.indexOf(`id: ${id}`)
    if (position <= previous) throw new Error(`missing or unordered row ${id}`)
    previous = position
  }
}

if (!staged) verifyDirectory(expected, root)
