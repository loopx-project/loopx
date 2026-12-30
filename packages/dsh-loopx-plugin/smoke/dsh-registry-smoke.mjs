#!/usr/bin/env node

// Real DSH package-name installation against an isolated registry carrier.
// The carrier serves the actual packed bytes; it does not publish to npm.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { createHash } from 'node:crypto'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { createServer } from 'node:http'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const packageRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const manifest = JSON.parse(await readFile(join(packageRoot, 'package.json'), 'utf8'))
const args = process.argv.slice(2)
assert(args.length === 2 && args[0] === '--tarball', 'usage: dsh-registry-smoke.mjs --tarball PATH')
const tarball = resolve(args[1])
const bytes = await readFile(tarball)
const require = createRequire(import.meta.url)
// Invoke the published JS CLI directly, including on Windows where .bin/dsh
// is a command-shell shim. No shell or Bash is needed for registry recovery.
const dshScript = process.env.DSH_CLI_JS
  || join(dirname(require.resolve('@deepseek-ai/dsh/package.json')), 'lib', 'bin.js')
const temp = await mkdtemp(join(tmpdir(), 'dsh-loopx-registry-'))
const env = { ...process.env, DSH_HOME: join(temp, 'home'), DSH_AGENTS_HOME: join(temp, 'agents') }
const installedManifest = join(env.DSH_HOME, 'profiles', 'web', 'node_modules', manifest.name, 'package.json')
let registry
const requested = new Set()
const searches = []
const distTags = { latest: manifest.version }
const searchObjects = [
  { package: { name: 'unrelated', keywords: ['dsh-plugin'], links: { repository: 'https://github.com/example/unrelated' } } },
  { package: { name: 'loopx-cli', keywords: ['cli'], links: { repository: manifest.repository.url } } },
  { package: { name: manifest.name, keywords: manifest.keywords, links: { repository: manifest.repository.url } } },
]
const metadata = {
  ...manifest,
  dist: { integrity: `sha512-${createHash('sha512').update(bytes).digest('base64')}` },
}
let repositorySearchObjects = searchObjects
let maintainerSearchObjects = []
let delayedRepoSearchAttemptsRemaining = 0
const previousRegistrySnapshots = []
const server = createServer((request, response) => {
  const url = new URL(request.url, registry)
  requested.add(url.pathname)
  if (url.pathname === `/${manifest.name}`) {
    response.setHeader('Content-Type', 'application/json')
    response.end(JSON.stringify(previousRegistrySnapshots.shift() ?? {
      name: manifest.name, maintainers: [{ name: 'fixture-maintainer' }],
      'dist-tags': distTags, versions: { [manifest.version]: metadata },
    }))
  } else if (url.pathname === '/artifact.tgz') {
    response.end(bytes)
  } else if (url.pathname === '/-/v1/search') {
    response.setHeader('Content-Type', 'application/json')
    const query = url.searchParams.get('text') ?? ''
    let objects
    searches.push(query)
    if (query.startsWith('maintainer:')) {
      objects = maintainerSearchObjects
    } else if (delayedRepoSearchAttemptsRemaining > 0) {
      delayedRepoSearchAttemptsRemaining -= 1
      objects = [searchObjects[1]]
    } else {
      objects = repositorySearchObjects
    }
    response.end(JSON.stringify({ objects }))
  } else {
    // DSH still resolves its own real host dependencies through the registry.
    // Their metadata is not simulated by this package-distribution test.
    response.writeHead(302, { Location: `https://registry.npmjs.org${request.url}` })
    response.end()
  }
})

function run(file, argv) {
  return new Promise((resolveRun, reject) => {
    const child = spawn(file, argv, { cwd: temp, env, stdio: ['ignore', 'pipe', 'pipe'] })
    let output = ''
    child.stdout.on('data', chunk => { output += chunk })
    child.stderr.on('data', chunk => { output += chunk })
    const timer = setTimeout(() => child.kill('SIGKILL'), 180_000)
    child.on('error', error => { clearTimeout(timer); reject(error) })
    child.on('close', code => {
      clearTimeout(timer)
      if (code === 0) resolveRun(output)
      else reject(new Error(`${file} failed (${code})\n${output}`))
    })
  })
}

function verifyDiscovery() {
  return run(process.execPath, [join(packageRoot, 'scripts', 'verify-distribution.mjs'),
    '--tarball', tarball, '--registry', registry, '--search-timeout-ms', '0'])
}

function runDsh(argv) {
  return run(process.execPath, [dshScript, ...argv])
}

try {
  await new Promise(resolveListen => server.listen(0, '127.0.0.1', resolveListen))
  registry = `http://127.0.0.1:${server.address().port}/`
  metadata.dist.tarball = `${registry}artifact.tgz`
  // Keep the approved bytes and latest tag fixed. Only search results change.
  const plugin = searchObjects[2].package
  const repo = 'https://github.com/loopx-project/loopx'
  for (const row of [
    { ...plugin, keywords: [] },
    { ...plugin, links: { repository: repo + '-legacy' } },
    { ...plugin, links: { repository: 'https://example.invalid/github.com/loopx-project/loopx' } },
  ]) {
    repositorySearchObjects = [{ package: row }]
    await assert.rejects(verifyDiscovery(), /repository search does not yet select this plugin/u)
  }
  repositorySearchObjects = [
    { package: { ...plugin, name: 'sibling', links: { repository: repo + '-legacy' } } },
    { package: { ...plugin, name: 'malformed', keywords: 'dsh-plugin' } },
    { package: { ...plugin, repository: { url: repo.toUpperCase() + '.git/' }, links: {} } },
  ]
  searches.length = 0
  await verifyDiscovery()
  assert.deepEqual(searches, ['repository:loopx-project/loopx'])
  repositorySearchObjects = searchObjects
  requested.clear()
  // Install the unversioned name, exactly as repository discovery does.
  // DSH 0.3 preflight reads the single-token `--registry=<url>` form when it
  // checks registry specs before invoking pnpm.
  await runDsh(['plugin', '--profile', 'web', 'add', manifest.name,
    `--registry=${registry}`, '--cache-dir', join(temp, 'cache'), '--ignore-scripts', '--prefer-offline'])
  const installed = JSON.parse(await readFile(installedManifest, 'utf8'))
  assert.equal(installed.name, manifest.name)
  assert.equal(installed.version, manifest.version)
  const dump = await runDsh(['--profile', 'web', '--dump-config'])
  for (const [id, entry] of [
    ['loopx-goalbar', manifest.name], ['loopx-init-command', `${manifest.name}/init-command`],
    ['loopx-driver', `${manifest.name}/driver`], ['loopx-shadow-observer', `${manifest.name}/observer`],
  ]) {
    assert(dump.includes(`id: ${id}`) && dump.includes(`name: ${entry}`), `missing installed ${id}`)
  }
  assert(!dump.includes('loopx-repository'), 'marketplace installation selected the monorepo root')
  assert(requested.has(`/${manifest.name}`), 'DSH did not resolve the isolated registry metadata')
  // Content-addressed package caches are valid. Prove the loaded bundles match
  // this build instead of requiring a redundant network tarball download.
  for (const entry of Object.values(manifest.exports)) {
    if (typeof entry.default !== 'string' || !entry.default.endsWith('.js')) continue
    assert((await readFile(join(dirname(installedManifest), entry.default)))
      .equals(await readFile(join(packageRoot, entry.default))), `installed ${entry.default} differs from the build`)
  }
  // Live npmjs tokenizes repository: broadly so zero-score prereleases can fall
  // past rank 250; verify the maintainer: fallback finds the package too.
  repositorySearchObjects = [searchObjects[0]]
  maintainerSearchObjects = [searchObjects[2]]
  await verifyDiscovery()
  // Retry until the plugin itself appears even when non-plugin packages under
  // the same repository are already indexed on early search polls.
  delayedRepoSearchAttemptsRemaining = 1
  maintainerSearchObjects = []
  repositorySearchObjects = searchObjects
  await run(process.execPath, [join(packageRoot, 'scripts', 'verify-distribution.mjs'),
    '--tarball', tarball, '--registry', registry, '--search-timeout-ms', '2000', '--search-poll-ms', '50'])
  // A successful publish can become visible before its latest tag propagates.
  previousRegistrySnapshots.push(
    { 'dist-tags': { latest: '0.0.0' }, versions: {} },
    { 'dist-tags': { latest: '0.0.0' }, versions: { [manifest.version]: metadata } },
  )
  await run(process.execPath, [join(packageRoot, 'scripts', 'verify-distribution.mjs'),
    '--tarball', tarball, '--registry', registry, '--registry-propagation-timeout-ms', '12000'])
  assert.equal(previousRegistrySnapshots.length, 0)
  // Existing publication metadata cannot hide a wrong tag or discovery target.
  distTags.latest = '0.0.0'
  await assert.rejects(run(process.execPath, [join(packageRoot, 'scripts', 'verify-distribution.mjs'),
    '--tarball', tarball, '--registry', registry, '--search-timeout-ms', '0']), /latest must name the qualified release/u)
  distTags.latest = manifest.version
  searchObjects.unshift({ package: { name: 'other-plugin', keywords: ['dsh-plugin'], links: { repository: manifest.repository.url } } })
  await assert.rejects(verifyDiscovery(), /repository search does not yet select this plugin/u)
  searchObjects.shift()
  const qualifiedIntegrity = metadata.dist.integrity
  metadata.dist.integrity = 'sha512-unqualified'
  await assert.rejects(run(process.execPath, [join(packageRoot, 'scripts', 'verify-distribution.mjs'),
    '--tarball', tarball, '--registry', registry, '--search-timeout-ms', '0']), /registry integrity differs/u)
  metadata.dist.integrity = qualifiedIntegrity
  // pnpm verifies the original tarball URL against this registry on removal.
  await runDsh(['plugin', '--profile', 'web', 'remove', manifest.name, `--config.registry=${registry}`])
  const removed = await runDsh(['--profile', 'web', '--dump-config'])
  assert(!removed.includes('name: dsh-loopx-plugin'), 'removal retained a plugin row')
  process.stdout.write('dsh-loopx registry smoke passed (real package-name install, exact bundles, all rows, negative tag/discovery/integrity, removal)\n')
} finally {
  server.closeAllConnections()
  await new Promise(resolveClose => server.close(resolveClose))
  await rm(temp, { recursive: true, force: true })
}
