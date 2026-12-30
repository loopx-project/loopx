#!/usr/bin/env node

// Read back the registry artifact and the repository search used by DSH Hub.
// This verifies a publication; it never publishes or changes a dist-tag.
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { dirname, join, resolve } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import { fileURLToPath } from 'node:url'

const packageRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const manifest = JSON.parse(await readFile(join(packageRoot, 'package.json'), 'utf8'))
const args = process.argv.slice(2)
let tarball
let registry = 'https://registry.npmjs.org/'
let registryPropagationTimeoutMs = 0
let searchTimeoutMs = 45_000
let searchPollMs = 3_000
for (let index = 0; index < args.length; index += 2) {
  const [flag, value] = args.slice(index, index + 2)
  assert(
    value && ['--tarball', '--registry', '--registry-propagation-timeout-ms', '--search-timeout-ms', '--search-poll-ms'].includes(flag),
    'usage: verify-distribution.mjs --tarball PATH [--registry URL] [--registry-propagation-timeout-ms MS] [--search-timeout-ms MS] [--search-poll-ms MS]',
  )
  if (flag === '--tarball') tarball = resolve(value)
  else if (flag === '--registry') registry = `${value.replace(/\/+$/u, '')}/`
  else {
    const parsed = Number(value)
    assert(Number.isFinite(parsed) && parsed >= 0, `${flag} must be a non-negative number`)
    if (flag === '--registry-propagation-timeout-ms') registryPropagationTimeoutMs = parsed
    else if (flag === '--search-timeout-ms') searchTimeoutMs = parsed
    else searchPollMs = parsed
  }
}
assert(tarball, '--tarball is required: compare the exact package approved for publication')

async function json(path, { allowMissing = false } = {}) {
  const response = await fetch(new URL(path, registry), { signal: AbortSignal.timeout(15_000) })
  if (allowMissing && response.status === 404) return null
  assert(response.ok, `registry readback failed: HTTP ${response.status}`)
  return response.json()
}

function repoSlug(value) {
  if (typeof value !== 'string') return null
  const url = URL.parse(value.replace(/^git\+/iu, ''))
  if (url?.host !== 'github.com') return null
  return url.pathname.slice(1).replace(/\/$/u, '').replace(/\.git$/iu, '').toLowerCase()
}

// npm can accept a publish before the public package metadata and latest tag
// reflect it. Only the publishing workflow opts into waiting for that state.
const packagePath = encodeURIComponent(manifest.name)
const allowMissing = registryPropagationTimeoutMs > 0
const registryDeadline = Date.now() + registryPropagationTimeoutMs
let published = await json(packagePath, { allowMissing })
while (!published?.versions?.[manifest.version] || published['dist-tags']?.latest !== manifest.version) {
  const remainingMs = registryDeadline - Date.now()
  if (remainingMs <= 0) break
  await delay(Math.min(3_000, remainingMs))
  published = await json(packagePath, { allowMissing })
}
const version = published?.versions?.[manifest.version]
assert(version, `registry has no ${manifest.name}@${manifest.version}`)
assert.equal(published['dist-tags']?.latest, manifest.version,
  'DSH Hub installs the unversioned package: latest must name the qualified release')
for (const field of ['name', 'version', 'main', 'exports', 'dsh', 'peerDependencies', 'repository', 'keywords']) {
  assert.deepEqual(version[field], manifest[field], `published ${field} differs from the source candidate`)
}
assert(version.keywords.includes('dsh-plugin'), 'DSH Hub needs the dsh-plugin discovery keyword')
const artifact = await readFile(tarball)
const integrity = `sha512-${createHash('sha512').update(artifact).digest('base64')}`
assert.equal(version.dist?.integrity, integrity, 'registry integrity differs from the approved tarball')
const remote = await fetch(version.dist.tarball, { signal: AbortSignal.timeout(30_000) })
assert(remote.ok, `registry tarball download failed: HTTP ${remote.status}`)
assert.equal(`sha512-${createHash('sha512').update(Buffer.from(await remote.arrayBuffer())).digest('base64')}`,
  integrity, 'downloaded registry artifact differs from the approved tarball')

const repo = repoSlug(manifest.repository.url)
assert(repo, 'expected a GitHub repository for DSH discovery')
const maintainers = [...new Set(
  [...(published.maintainers ?? []), ...(version.maintainers ?? [])]
    .map(entry => (typeof entry === 'string' ? entry : entry?.name ?? entry?.username))
    .filter(name => typeof name === 'string' && name.length > 0),
)].slice(0, 5)
const searchQueries = [`repository:${repo}`, ...maintainers.map(name => `maintainer:${name}`)]

async function discoverPluginName() {
  const seen = new Set()
  for (const query of searchQueries) {
    const search = await json(`-/v1/search?text=${encodeURIComponent(query)}&size=250`)
    for (const item of search.objects ?? []) {
      const pkg = item?.package
      if (typeof pkg?.name !== 'string' || seen.has(pkg.name)) continue
      seen.add(pkg.name)
      if (repoSlug(pkg.repository?.url ?? pkg.links?.repository) !== repo) continue
      // Preserve search order: an earlier plugin in this repository wins.
      if (Array.isArray(pkg.keywords) && pkg.keywords.some(
        keyword => typeof keyword === 'string' && keyword.toLowerCase() === 'dsh-plugin',
      )) return pkg.name
    }
  }
}

// Match the market's repository-and-keyword discovery contract while retrying
// brief npm OpenSearch indexing delays (including while other repository
// packages are indexed first) and falling back to maintainer queries because
// npm's public search API does not restrict repository: qualifiers.
const deadline = Date.now() + searchTimeoutMs
let selected = await discoverPluginName()
while (selected !== manifest.name && Date.now() < deadline) {
  const delayMs = Math.min(searchPollMs, Math.max(0, deadline - Date.now()))
  if (delayMs > 0) await delay(delayMs)
  selected = await discoverPluginName()
}
assert.equal(selected, manifest.name,
  'DSH Hub repository search does not yet select this plugin; publication is not marketplace-ready')
process.stdout.write(`verified ${manifest.name}@${manifest.version}: latest, artifact integrity, repository discovery\n`)
