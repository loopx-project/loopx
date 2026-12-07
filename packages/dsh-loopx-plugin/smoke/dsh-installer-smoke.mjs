#!/usr/bin/env node

import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { chmod, copyFile, mkdir, mkdtemp, readdir, readFile, realpath, rm, stat, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join, relative, resolve, sep } from 'node:path'
import { fileURLToPath } from 'node:url'

const packageRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const manifest = JSON.parse(await readFile(join(packageRoot, 'package.json'), 'utf8'))
const dshBin = (process.env.DSH_BIN || join(packageRoot, 'node_modules', '.bin', 'dsh'))
  .split(sep).join('/')
const verifier = join(packageRoot, 'scripts', 'verify-installed.mjs')
const args = process.argv.slice(2)
assert(args.length === 0 || (args.length === 2 && args[0] === '--previous-tarball'),
  'usage: dsh-installer-smoke.mjs [--previous-tarball PATH]')
const previousTarball = args.length === 2 ? resolve(args[1]) : undefined
const temp = await mkdtemp(join(tmpdir(), 'dsh-loopx-installer-'))
const home = join(temp, sep === '/' ? 'dsh-home\nsecond\rpart' : 'dsh-home')
const env = { ...process.env, DSH_HOME: home, DSH_AGENTS_HOME: join(temp, 'agents'), DSH_BIN: dshBin }
const profile = join(home, 'profiles', 'web')
const installedManifest = join(profile, 'node_modules', manifest.name, 'package.json')

function run(file, argv, environment = env) {
  return spawnSync(file, argv, {
    cwd: temp, env: environment, encoding: 'utf8', shell: false,
    timeout: 600_000, maxBuffer: 8 * 1024 * 1024,
  })
}

function expectSuccess(result) {
  assert.ifError(result.error)
  assert.equal(result.status, 0, `${result.stdout}\n${result.stderr}`)
}

function runDsh(argv) {
  // Use the same selected executable as install.sh. Bash handles Windows .bin
  // shims while "$@" preserves argument boundaries, including paths with spaces.
  return run('bash', ['-c', 'exec "$@"', 'dsh-installer-smoke', dshBin, ...argv])
}

try {
  if (sep === '/') {
    // A truncated profile path would still pass the installer's directory check.
    await mkdir(join(temp, 'dsh-home'))
    const unusualHome = join(temp, 'dsh\\home')
    const otherProfile = join(temp, 'dsh', 'home', 'profiles', 'web')
    await mkdir(otherProfile, { recursive: true })
    const refused = run('bash', [join(packageRoot, 'install.sh')], { ...env, DSH_HOME: unusualHome })
    assert.ifError(refused.error)
    assert.notEqual(refused.status, 0, refused.stdout + refused.stderr)
    assert.match(refused.stderr, /select a DSH_HOME without a literal backslash|must not include encoded/u)
    for (const profile of [join(unusualHome, 'profiles', 'web'), otherProfile]) {
      await assert.rejects(stat(join(profile, '.loopx-archives')), { code: 'ENOENT' })
      await assert.rejects(stat(join(profile, 'node_modules', manifest.name)), { code: 'ENOENT' })
    }
  }
  const installedDriver = join(dirname(installedManifest), 'lib', 'driver.js')
  let previousDriver
  if (previousTarball) {
    const baseline = join(temp, 'previous-build.tgz')
    await copyFile(previousTarball, baseline)
    expectSuccess(runDsh(['plugin', '--profile', 'web', 'add', baseline,
      '--prefer-offline', '--ignore-scripts', '--dir=.']))
    const previous = JSON.parse(await readFile(installedManifest, 'utf8'))
    assert.equal(previous.name, manifest.name)
    if (previous.version === manifest.version) previousDriver = await readFile(installedDriver)
  }

  // Invoke the shipped entry from outside the checkout, rather than mirroring
  // its profile checks. This catches a stale row set or false upgrade success.
  const installed = run('bash', [join(packageRoot, 'install.sh')])
  expectSuccess(installed)
  assert(installed.stdout.includes(`installed and verified ${manifest.name}@${manifest.version}`))
  process.stdout.write(`${installed.stdout.split(/\r?\n/u)
    .find(line => line.includes(`installed and verified ${manifest.name}@${manifest.version}`))}\n`)
  const installedText = await readFile(installedManifest, 'utf8')
  const readback = JSON.parse(installedText)
  assert.equal(readback.name, manifest.name)
  assert.equal(readback.version, manifest.version)

  const profileBefore = runDsh(['--profile', 'web', '--dump-config'])
  expectSuccess(profileBefore)
  assert.deepEqual([...profileBefore.stdout.matchAll(/^\s*name:\s+(dsh-loopx-plugin(?:\/\S+)?)\s*$/gmu)]
    .map(match => match[1]), [manifest.name, `${manifest.name}/init-command`,
    `${manifest.name}/driver`, `${manifest.name}/observer`])
  const archiveRoot = join(profile, '.loopx-archives')
  const [digestDirectory, ...others] = await readdir(archiveRoot)
  assert.equal(others.length, 0)
  assert.match(digestDirectory, /^[0-9a-f]{64}$/u)
  const archive = join(archiveRoot, digestDirectory, `${manifest.name}-${manifest.version}.tgz`)
  assert.equal(createHash('sha256').update(await readFile(archive)).digest('hex'), digestDirectory)
  const profileManifest = JSON.parse(await readFile(join(profile, 'package.json'), 'utf8'))
  // pnpm can persist native separators in a Windows file: dependency.
  const archiveSpec = profileManifest.dependencies[manifest.name].split(sep).join('/')
  assert.equal(archiveSpec, `file:${relative(profile, archive).split(sep).join('/')}`)
  const archiveMarker = 'install: artifact retained at '
  const markerIndex = installed.stdout.lastIndexOf(archiveMarker)
  assert.notEqual(markerIndex, -1)
  const reportedArchive = installed.stdout.slice(markerIndex + archiveMarker.length).trimEnd()
  assert.equal(await realpath(reportedArchive), await realpath(archive))
  if (sep === '/') await assert.rejects(stat(join(temp, 'dsh-home', '.loopx-archives')), { code: 'ENOENT' })
  const extracted = join(temp, 'expected')
  await mkdir(extracted)
  expectSuccess(run('tar', ['-xzf', relative(temp, archive).split(sep).join('/'), '-C', extracted]))
  const expected = join(extracted, 'package')
  expectSuccess(runDsh(['plugin', '--profile', 'web', 'exec', 'node', verifier, manifest.version, expected]))
  const expectedDriver = await readFile(join(expected, 'lib', 'driver.js'))
  if (previousDriver) {
    assert(!previousDriver.equals(expectedDriver), 'same-version upgrade requires changed Driver bytes')
    assert.deepEqual(await readFile(installedDriver), expectedDriver)
  }
  const staleVersion = '0.0.0-installer-smoke'
  const stale = runDsh(['plugin', '--profile', 'web', 'exec', 'node', verifier, staleVersion, expected])
  assert.ifError(stale.error)
  assert.notEqual(stale.status, 0, 'installed-version verifier accepted a stale version')
  assert(`${stale.stdout}\n${stale.stderr}`.includes(`installed plugin version does not match ${staleVersion}`))
  const alternateDriver = Buffer.concat([expectedDriver, Buffer.from('\n// earlier same-version build\n')])
  await writeFile(join(expected, 'lib', 'driver.js'), alternateDriver)
  const different = runDsh(['plugin', '--profile', 'web', 'exec', 'node', verifier, manifest.version, expected])
  assert.ifError(different.error)
  assert.notEqual(different.status, 0)
  assert.match(different.stdout + different.stderr, /installed package content differs: lib[/\\]driver\.js/u)
  assert.equal(await readFile(installedManifest, 'utf8'), installedText)
  const profileAfter = runDsh(['--profile', 'web', '--dump-config'])
  expectSuccess(profileAfter)
  assert.equal(profileAfter.stdout, profileBefore.stdout, 'version verification changed the profile')
  const profileHash = createHash('sha256').update(profileAfter.stdout).digest('hex')
  process.stdout.write(`installed profile unchanged after version checks (sha256 ${profileHash})\n`)

  if (!previousTarball) {
    // Exercise the same-version upgrade on fresh-install CI runs as well.
    const earlier = join(temp, 'earlier-build.tgz')
    expectSuccess(run('tar', ['-czf', relative(temp, earlier), '-C', extracted, 'package']))
    const backupDir = join(temp, ...Array(5).fill('retained-builds-from-an-external-directory'))
    await mkdir(backupDir, { recursive: true })
    const backup = join(backupDir, 'previous build.tgz')
    await copyFile(earlier, backup)
    const rollback = [join(packageRoot, 'install.sh'), '--archive', backup, '--sha256']
    const digest = createHash('sha256').update(await readFile(backup)).digest('hex')
    const profileLock = join(profile, 'pnpm-lock.yaml')
    const beforeLock = await readFile(profileLock)
    const refused = run('bash', [...rollback, '0'.repeat(64)])
    assert.ifError(refused.error)
    assert.equal(refused.status, 2)
    assert.match(refused.stderr, /retained archive SHA-256 mismatch/u)
    assert.deepEqual(await readFile(profileLock), beforeLock)
    assert.deepEqual(await readFile(installedDriver), expectedDriver)

    // A trusted digest can identify an incomplete build. Both an omitted
    // export and an omitted chunk must fail before replacing the live Driver.
    const profileManifestFile = join(profile, 'package.json')
    const beforeManifest = await readFile(profileManifestFile)
    const driverChunk = (await readdir(join(expected, 'lib'))).find(name => /^driver-.*\.js$/u.test(name))
    assert(driverChunk, 'expected a shared Driver chunk in this build')
    const archiveManifest = join(expected, 'package.json')
    const originalManifest = await readFile(archiveManifest, 'utf8')
    const nativeOperation = 'native-operation.js'
    for (const { missing, omitDeclaration } of [
      { missing: 'driver.js' }, { missing: driverChunk },
      { missing: nativeOperation }, { missing: 'native-operation-context.js' },
      { missing: nativeOperation, omitDeclaration: true },
    ]) {
      const file = join(expected, 'lib', missing)
      const bytes = await readFile(file)
      await rm(file)
      if (omitDeclaration) {
        const partial = JSON.parse(originalManifest)
        delete partial.exports['./native-operation']
        await writeFile(archiveManifest, JSON.stringify(partial))
      }
      const incomplete = join(temp, 'incomplete.tgz')
      expectSuccess(run('tar', ['-czf', relative(temp, incomplete), '-C', extracted, 'package']))
      await writeFile(file, bytes)
      if (omitDeclaration) await writeFile(archiveManifest, originalManifest)
      const incompleteDigest = createHash('sha256').update(await readFile(incomplete)).digest('hex')
      const result = run('bash', [join(packageRoot, 'install.sh'), '--archive', incomplete, '--sha256', incompleteDigest])
      assert.ifError(result.error)
      assert.notEqual(result.status, 0)
      assert(result.stderr.includes(omitDeclaration ? './native-operation' : missing), result.stderr)
      assert.deepEqual(await readFile(profileManifestFile), beforeManifest)
      assert.deepEqual(await readFile(profileLock), beforeLock)
      assert.deepEqual(await readFile(installedDriver), expectedDriver)
      await assert.rejects(stat(join(archiveRoot, incompleteDigest)), { code: 'ENOENT' })
      expectSuccess(runDsh(['plugin', '--profile', 'web', 'exec', 'node', '-p',
        'for (const entry of ["driver", "native-operation", "native-operation-context"]) require.resolve("dsh-loopx-plugin/" + entry)']))
    }

    // beta.6 predates both tools. Its valid public surface can still be restored.
    const legacy = JSON.parse(originalManifest)
    legacy.version = '0.1.1-beta.6'
    delete legacy.exports['./native-operation']
    delete legacy.exports['./native-operation-context']
    await writeFile(archiveManifest, JSON.stringify(legacy))
    expectSuccess(run('node', [verifier, legacy.version, expected, '--staged']))
    delete legacy.exports['./observer']
    legacy.version = '0.1.1-beta.5'
    await writeFile(archiveManifest, JSON.stringify(legacy))
    const missingObserver = run('node', [verifier, legacy.version, expected, '--staged'])
    assert.ifError(missingObserver.error)
    assert.notEqual(missingObserver.status, 0)
    assert.match(missingObserver.stderr, /observer/u)
    legacy.version = '0.1.1-beta.4'
    await writeFile(archiveManifest, JSON.stringify(legacy))
    expectSuccess(run('node', [verifier, legacy.version, expected, '--staged']))
    await writeFile(archiveManifest, originalManifest)

    expectSuccess(run('bash', [...rollback, digest]))
    await rm(backup)
    const retained = join(archiveRoot, digest, `${manifest.name}-${manifest.version}.tgz`)
    assert.deepEqual(await readFile(retained), await readFile(earlier))
    assert.deepEqual(await readFile(installedDriver), alternateDriver)
    expectSuccess(run('bash', [join(packageRoot, 'install.sh')]))
    assert.deepEqual(await readFile(installedDriver), expectedDriver)
  }

  // An incompatible version must fail before any DSH profile operation. The
  // shim represents only host version reporting, never a successful runtime.
  const unsupported = join(temp, 'unsupported-dsh')
  const marker = join(temp, 'unexpected-profile-operation')
  await writeFile(unsupported, `#!/bin/sh\nif [ "$1" = '--version' ]; then\n  printf '%s\\n' '0.2.1-alpha.1'\nelse\n  touch "$LOOPX_INSTALLER_SMOKE_MARKER"\n  exit 1\nfi\n`)
  await chmod(unsupported, 0o755)
  const rejected = run('bash', [join(packageRoot, 'install.sh')], {
    ...env, DSH_BIN: unsupported.split(sep).join('/'), LOOPX_INSTALLER_SMOKE_MARKER: marker,
  })
  assert.ifError(rejected.error)
  assert.equal(rejected.status, 2)
  assert(rejected.stderr.includes('outside the supported peer range'))
  assert.equal(await stat(marker).then(() => true, () => false), false)
  assert.equal(await readFile(installedManifest, 'utf8'), installedText)

  expectSuccess(runDsh(['plugin', '--profile', 'web', 'remove', manifest.name]))
  const removed = runDsh(['--profile', 'web', '--dump-config'])
  expectSuccess(removed)
  assert(!removed.stdout.includes('name: dsh-loopx-plugin'))
  process.stdout.write(`dsh-loopx installer smoke passed (${previousTarball ? 'upgrade' : 'fresh install and same-version Driver replacement'}, stale-version rejection, incompatible-host rejection, removal)\n`)
} finally {
  await rm(temp, { recursive: true, force: true })
}
