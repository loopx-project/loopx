import { readFileSync, readdirSync } from 'node:fs'
import { createRequire } from 'node:module'
import { dirname, join, relative } from 'node:path'

// DSH plugin exec runs in the target profile. Resolve its package, even
// when the source checkout has a different copy in its dependency tree.
const profileRequire = createRequire(join(process.cwd(), 'package.json'))
const installedManifest = profileRequire.resolve('dsh-loopx-plugin/package.json')
const installed = dirname(installedManifest)
const manifest = JSON.parse(readFileSync(installedManifest, 'utf8'))
const [version, expected] = process.argv.slice(2)
if (manifest.name !== 'dsh-loopx-plugin' || manifest.version !== version) {
  throw new Error(`installed plugin version does not match ${version}`)
}

function verifyDirectory(source, target) {
  for (const entry of readdirSync(source, { withFileTypes: true })) {
    const from = join(source, entry.name)
    const to = join(target, entry.name)
    if (entry.isDirectory()) verifyDirectory(from, to)
    else if (!readFileSync(from).equals(readFileSync(to))) {
      throw new Error(`installed package content differs: ${relative(installed, to)}`)
    }
  }
}

verifyDirectory(expected, installed)
