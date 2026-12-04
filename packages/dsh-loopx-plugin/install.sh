#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
PACKAGE_JSON="$SCRIPT_DIR/package.json"
PACKAGE_NAME="dsh-loopx-plugin"
PROFILE_NAME="web"

usage() {
  cat <<'EOF'
Usage: ./install.sh [--help]
       ./install.sh --archive FILE --sha256 DIGEST

Build and install the DSH LoopX host plugin into the DSH web profile. This
installs the automatic LoopX initializer, `/loopx-init` repair command, the
same-session Driver, and the loopback-only GoalBar Host/Client faces. LoopX
itself is not a prerequisite; starting DSH installs or verifies the LoopX CLI
and its DSH skills before the plugin row becomes ready.

To install or roll back to a verified compatible build, pass its retained
archive and independently recorded SHA-256. The current plugin stays installed
while the installer checks and stages the replacement.

Environment:
  DSH_BIN=/path/to/dsh  Override the package-local DSH CLI.
EOF
}

archive_source=""
case "${1:-}" in
  -h|--help)
    [[ "$#" -eq 1 ]] || { echo 'install: --help does not accept arguments' >&2; exit 2; }
    usage
    exit 0
    ;;
  --archive)
    [[ "$#" -eq 4 && "$3" == --sha256 && "$4" =~ ^[0-9a-f]{64}$ && -f "$2" ]] || {
      echo 'install: expected --archive FILE --sha256 lowercase-SHA256' >&2
      exit 2
    }
    archive_source="$2"
    expected_digest="$4"
    ;;
  '') [[ "$#" -eq 0 ]] || { usage >&2; exit 2; } ;;
  *)
    echo "install: unsupported argument: $1" >&2
    usage >&2
    exit 2
    ;;
esac

need() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "install: required command not found on PATH: $1" >&2
    exit 2
  }
}

need node
need pnpm
need tar

node -e '
  if (!/^\d+\.\d+\.\d+$/.test(process.versions.node)) process.exit(1)
  const [major, minor, patch] = process.versions.node.split(".").map(Number)
  if (!((major === 22 && (minor > 22 || (minor === 22 && patch >= 3))) || major >= 24)) process.exit(1)
' || {
  echo "install: Node.js 22.22.3+ (excluding Node.js 23 and prereleases) is required" >&2
  exit 2
}
pnpm_version="$(pnpm --version)"
pnpm_major="${pnpm_version%%.*}"
[[ "$pnpm_major" =~ ^[0-9]+$ ]] && ((pnpm_major >= 9)) || {
  echo "install: pnpm 9 or newer is required" >&2
  exit 2
}

archive_digest() {
  node -e 'const fs = require("node:fs"); const crypto = require("node:crypto"); process.stdout.write(crypto.createHash("sha256").update(fs.readFileSync(process.argv[1])).digest("hex"))' "$1"
}

restore_dir=""
pack_dir=""
cleanup() {
  if [[ -n "$restore_dir" ]]; then rm -rf -- "$restore_dir"; fi
  if [[ -n "$pack_dir" ]]; then rm -rf -- "$pack_dir"; fi
}
trap cleanup EXIT

target_manifest="$PACKAGE_JSON"
if [[ -n "$archive_source" ]]; then
  restore_dir="$(mktemp -d)"
  cat < "$archive_source" > "$restore_dir/verified.tgz"
  [[ "$(archive_digest "$restore_dir/verified.tgz")" == "$expected_digest" ]] || {
    echo 'install: retained archive SHA-256 mismatch' >&2
    exit 2
  }
  target_manifest="$restore_dir/package.json"
  tar -xzOf - package/package.json < "$restore_dir/verified.tgz" > "$target_manifest"
fi

PACKAGE_VERSION="$(
  node -e '
    const fs = require("node:fs")
    const manifest = JSON.parse(fs.readFileSync(process.argv[1], "utf8"))
    if (manifest.name !== "dsh-loopx-plugin") throw new TypeError("unexpected package name")
    if (typeof manifest.version !== "string" || !manifest.version) throw new TypeError("missing version")
    process.stdout.write(manifest.version)
  ' "$target_manifest"
)"
[[ "$PACKAGE_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?$ ]] || {
  echo "install: invalid package version: $PACKAGE_VERSION" >&2
  exit 2
}

echo "install: preparing $PACKAGE_NAME@$PACKAGE_VERSION"
CI=true pnpm --dir "$SCRIPT_DIR" install --frozen-lockfile --ignore-scripts

if [[ -n "${DSH_BIN:-}" ]]; then
  dsh_bin="$(command -v "$DSH_BIN" 2>/dev/null || true)"
  [[ -n "$dsh_bin" ]] || { echo "install: DSH_BIN is not executable: $DSH_BIN" >&2; exit 2; }
else
  dsh_bin="$SCRIPT_DIR/node_modules/.bin/dsh"
fi
[[ -x "$dsh_bin" ]] || { echo "install: DSH CLI is unavailable: $dsh_bin" >&2; exit 2; }
dsh_version="$("$dsh_bin" --version)"
node - "$PACKAGE_JSON" "$dsh_version" "$target_manifest" <<'NODE' || exit 2
const fs = require('node:fs')
const semver = require('node:module').createRequire(process.argv[2])('semver')
const manifest = JSON.parse(fs.readFileSync(process.argv[4], 'utf8'))
const version = process.argv[3].trim()
const range = manifest.peerDependencies['@deepseek-ai/dsh']
if (!semver.satisfies(version, range)) {
  console.error(`install: DSH ${version} is outside the supported peer range ${range}; no profile change was made`)
  process.exit(1)
}
NODE

# pnpm 10 includes the profile-relative tarball path in an index filename.
# Keeping the archive beside the profile also lets it outlive the checkout.
# Encode the cwd before it enters DSH's line-oriented command output.
profile_probe='const cwd = require("node:fs").realpathSync.native(process.cwd()).split(require("node:path").sep).join("/"); console.log("loopx-profile-root=" + Buffer.from(cwd).toString("base64"))'
if ! encoded_root="$("$dsh_bin" plugin --profile "$PROFILE_NAME" exec node -e "$profile_probe" | sed -n 's/^loopx-profile-root=//p')"; then
  # pnpm 11 loads the profile's pnpmfile before the probe can run.
  echo 'install: unable to query the DSH profile; check the DSH error above and the selected DSH_HOME' >&2
  exit 1
fi
profile_root="$(node -e 'process.stdout.write(Buffer.from(process.argv[1], "base64"))' "$encoded_root")"
[[ -n "$profile_root" && -d "$profile_root" ]] || { echo "install: unable to locate DSH profile" >&2; exit 1; }
# Node package exports cannot resolve a POSIX profile containing a literal backslash.
if [[ "$profile_root" == *'\'* ]]; then
  echo 'install: Node cannot load plugin exports from this profile path; select a DSH_HOME without a literal backslash' >&2
  exit 2
fi
archive_store=".loopx-archives"
output_dir="$profile_root/$archive_store"
mkdir -p "$output_dir"
pack_dir="$(mktemp -d "$output_dir/.pack.XXXXXXXX")"
archive_name="$PACKAGE_NAME-$PACKAGE_VERSION.tgz"
if [[ -n "$archive_source" ]]; then
  cp "$restore_dir/verified.tgz" "$pack_dir/$archive_name"
else
  pnpm --dir "$SCRIPT_DIR" pack --out "$pack_dir/$archive_name"
fi
[[ -s "$pack_dir/$archive_name" ]] || { echo "install: expected tarball was not created" >&2; exit 1; }

# DSH resolves local packages by path. Keep identical rebuilds reusable and
# give changed bytes a new path even when the public package version is fixed.
digest="$(archive_digest "$pack_dir/$archive_name")"
tar -xzf - -C "$pack_dir" < "$pack_dir/$archive_name"
node "$SCRIPT_DIR/scripts/verify-installed.mjs" "$PACKAGE_VERSION" "$pack_dir/package" --staged
mkdir -p "$output_dir/$digest"
tarball="$output_dir/$digest/$archive_name"
mv -f "$pack_dir/$archive_name" "$tarball"

# Match the native path pnpm uses to discover the workspace. On Windows a
# short project path and a long lockfile path produce an oversized store key.
"$dsh_bin" plugin --profile "$PROFILE_NAME" add "file:$archive_store/$digest/$archive_name" --ignore-scripts "--dir=$profile_root"
profile_dump="$("$dsh_bin" --profile "$PROFILE_NAME" --dump-config)" || {
  echo "install: DSH profile $PROFILE_NAME could not be read back" >&2
  exit 1
}

printf '%s' "$profile_dump" | node -e '
  const fs = require("node:fs")
  const dump = fs.readFileSync(0, "utf8")
  const rows = [
    ["loopx-goalbar", "dsh-loopx-plugin"],
    ["loopx-init-command", "dsh-loopx-plugin/init-command"],
    ["loopx-driver", "dsh-loopx-plugin/driver"],
    ["loopx-shadow-observer", "dsh-loopx-plugin/observer"],
  ]
  const packageNames = dump
    .split(/\r?\n/u)
    .map(line => line.match(/^\s*name:\s+(\S+)\s*$/u)?.[1])
    .filter(name => name === "dsh-loopx-plugin" || name?.startsWith("dsh-loopx-plugin/"))
  const expectedNames = rows.map(([, name]) => name)
  if (JSON.stringify(packageNames) !== JSON.stringify(expectedNames)) {
    throw new Error(`unexpected package rows: ${packageNames.join(",")}`)
  }
  let previous = -1
  for (const [id, name] of rows) {
    const position = dump.indexOf(`id: ${id}`)
    if (position <= previous) throw new Error(`missing or unordered row ${id}`)
    if (!dump.includes(`name: ${name}`)) throw new Error(`missing module ${name}`)
    previous = position
  }
' || {
  echo 'install: DSH profile readback did not match the Host/Client plugin contract' >&2
  exit 1
}

"$dsh_bin" plugin --profile "$PROFILE_NAME" exec node "$SCRIPT_DIR/scripts/verify-installed.mjs" "$PACKAGE_VERSION" "$pack_dir/package" || {
  echo 'install: DSH installed package did not match the built archive' >&2
  exit 1
}

echo "install: installed and verified $PACKAGE_NAME@$PACKAGE_VERSION"
echo "install: next, start DSH and use /loopx with your task"
echo "install: artifact retained at $tarball"
