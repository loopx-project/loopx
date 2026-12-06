#!/usr/bin/env bash
set -euo pipefail

REPO_URL="${LOOPX_WORKBENCH_REPO:-${LOOCHAT_REPO:-https://github.com/loopx-project/loopx.git}}"
REF="${LOOPX_WORKBENCH_REF:-${LOOCHAT_REF:-main}}"
INSTALL_DIR="${LOOPX_WORKBENCH_HOME:-${LOOCHAT_HOME:-${XDG_DATA_HOME:-$HOME/.local/share}/loopx-workbench}}"
APP_DIR="$INSTALL_DIR/apps/workbench"
ENV_FILE="${XDG_CONFIG_HOME:-$HOME/.config}/loopx-workbench/.env"
DATA_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/loopx-workbench/data"
NAME=loopx-workbench

usage() {
  cat <<'USAGE'
Install or update LoopX Workbench from the LoopX repository.

Usage: bash install.sh [--dry-run] [--no-service] [--uninstall]
       ... | bash -s -- [options]

  --dry-run     Print the steps without writing files or starting services.
  --no-service  Build the application and print the foreground start command.
  --uninstall   Remove the service and checkout, keeping configuration and data.
  -h, --help    Show this help.

LOOPX_WORKBENCH_REPO, LOOPX_WORKBENCH_REF (default: main), and LOOPX_WORKBENCH_HOME override
the source, revision and checkout directory. Install LoopX Core separately.
USAGE
}

DRY=0 SERVICE=1 UNINSTALL=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY=1 ;;
    --no-service) SERVICE=0 ;;
    --uninstall) UNINSTALL=1 ;;
    -h | --help) usage; exit 0 ;;
    *) echo "Unknown option: $arg (see --help)" >&2; exit 2 ;;
  esac
done

say() { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
die() { printf 'Error: %s\n' "$*" >&2; exit 1; }
# Runs a command, or only shows it on a dry run.
run() { if [ "$DRY" = 1 ]; then printf '  $ %s\n' "$*"; else "$@"; fi; }

has_systemd() { command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; }
# The directory the installed service runs, empty when there is none.
service_dir() { systemctl --user show -p WorkingDirectory --value "$NAME" 2>/dev/null || true; }
service_installed() { has_systemd && systemctl --user cat "$NAME" >/dev/null 2>&1; }
same_dir() { [ -n "$1" ] && [ -d "$1" ] && [ -d "$2" ] && [ "$(cd "$1" && pwd -P)" = "$(cd "$2" && pwd -P)" ]; }

if [ "$UNINSTALL" = 1 ]; then
  step "Uninstalling LoopX Workbench"
  # Also recognize installations made before Workbench moved into the monorepo.
  REMOVE_APP="$APP_DIR"
  [ -d "$REMOVE_APP" ] || REMOVE_APP="$INSTALL_DIR"
  if service_installed && same_dir "$(service_dir)" "$REMOVE_APP"; then
    run "$REMOVE_APP/scripts/install-service.sh" --remove
  elif service_installed; then
    say "The $NAME service runs $(service_dir), not $APP_DIR; left as it is."
  fi
  if [ -d "$INSTALL_DIR" ]; then run rm -rf "$INSTALL_DIR"; fi
  say "Kept your settings and threads: $ENV_FILE and $DATA_DIR. Delete them yourself to remove everything."
  exit 0
fi

step "Checking what LoopX Workbench needs"
command -v git >/dev/null 2>&1 || die "git is not installed."
command -v node >/dev/null 2>&1 || die "Node.js 24.21.0 or newer is needed and none is installed. See https://nodejs.org/en/download (or use nvm), then run this again."
node -e '
  const [major, minor] = process.versions.node.split(".").map(Number);
  process.exit(((major === 24 && minor >= 21) || major > 24) ? 0 : 1);
' || die "Node.js 24.21.0 or newer is needed; this is $(node -v). Update it (https://nodejs.org/en/download or nvm), then run this again."
command -v npm >/dev/null 2>&1 || die "npm is not installed (it comes with Node.js)."
say "git, Node.js $(node -v) and npm are here."

case "$REF" in -*) die "LOOPX_WORKBENCH_REF must be a branch, tag or commit, not an option." ;; esac
UPDATE=0
step "Getting $REF from $REPO_URL into $INSTALL_DIR"
if [ -d "$INSTALL_DIR/.git" ]; then
  UPDATE=1
  [ "$(git -C "$INSTALL_DIR" remote get-url origin)" = "$REPO_URL" ] \
    || die "$INSTALL_DIR has a different origin. Use its LOOPX_WORKBENCH_REPO, or choose a new LOOPX_WORKBENCH_HOME; settings and data can be reused."
  # Someone's own edits or commits there are theirs: stop instead of overwriting them.
  [ -z "$(git -C "$INSTALL_DIR" status --porcelain --untracked-files=no)" ] \
    || die "$INSTALL_DIR has local changes. Save them elsewhere or discard them, then run this again."
  INSTALLED_REV_FILE="$INSTALL_DIR/.git/loopx-workbench-installed-revision"
  [ -f "$INSTALLED_REV_FILE" ] || INSTALLED_REV_FILE="$INSTALL_DIR/.git/loochat-installed-revision"
  [ ! -f "$INSTALLED_REV_FILE" ] || \
    [ "$(git -C "$INSTALL_DIR" rev-parse HEAD)" = "$(cat "$INSTALLED_REV_FILE")" ] \
    || die "$INSTALL_DIR has local commits. Keep them in another checkout before updating."
elif [ -e "$INSTALL_DIR" ]; then
  die "$INSTALL_DIR exists and is not a Workbench checkout. Move it away, or set LOOPX_WORKBENCH_HOME to another directory."
else
  run mkdir -p "$(dirname "$INSTALL_DIR")"
  run git clone --filter=blob:none --depth 1 --no-checkout "$REPO_URL" "$INSTALL_DIR"
fi
run git -C "$INSTALL_DIR" sparse-checkout set apps/workbench loopx/control_plane
run git -C "$INSTALL_DIR" fetch --depth 1 origin "$REF"
if [ "$DRY" != 1 ]; then
  git -C "$INSTALL_DIR" cat-file -e FETCH_HEAD:apps/workbench/package.json 2>/dev/null \
    || die "$REF does not contain apps/workbench/package.json. Choose a Workbench ref with LOOPX_WORKBENCH_REF."
fi
run git -C "$INSTALL_DIR" checkout --detach FETCH_HEAD
if [ "$DRY" != 1 ]; then
  REVISION="$(git -C "$INSTALL_DIR" rev-parse HEAD)"
  printf '%s\n' "$REVISION" > "$INSTALL_DIR/.git/loopx-workbench-installed-revision"
fi

step "Installing dependencies and building"
if [ "$DRY" = 1 ]; then
  say "  $ (cd $APP_DIR && npm install --no-save && npm run build)"
else
  cd "$APP_DIR"
  # Keep live modules in place on update and preserve the committed lockfile.
  if ! npm install --no-save --no-audit --no-fund; then
    say ""
    say "npm install failed. The terminal needs a native module (node-pty); without a C++ toolchain it cannot build."
    say "  Debian/Ubuntu: sudo apt install -y build-essential python3"
    say "  Fedora/RHEL:   sudo dnf install -y gcc-c++ make python3"
    say "  macOS:         xcode-select --install"
    die "Install those, then run this again."
  fi
  npm run build
fi

step "Settings in $ENV_FILE"
if [ -f "$ENV_FILE" ]; then
  say "Already there; kept as it is."
else
  # Keep a fresh standalone installation scoped to its own projects directory.
  workdirs="${LOOPX_WORKBENCH_WORKDIRS:-${LOOCHAT_WORKDIRS:-$DATA_DIR/projects}}"
  if [ -z "${LOOPX_WORKBENCH_WORKDIRS:-${LOOCHAT_WORKDIRS:-}}" ]; then run mkdir -p "$workdirs"; fi
  run node "$APP_DIR/scripts/setup.mjs" --quiet --env "$ENV_FILE" \
    --set "LOOPX_WORKBENCH_DATA_DIR=$DATA_DIR" --set "LOOPX_WORKBENCH_WORKDIRS=$workdirs" \
    --set "LOOPX_WORKBENCH_LOOPX_CORE_URL=${LOOPX_WORKBENCH_LOOPX_CORE_URL:-${LOOCHAT_LOOPX_CORE_URL:-http://127.0.0.1:8767}}"
  [ "$DRY" = 1 ] || say "Created it: a random token, threads in $DATA_DIR, agent workspaces: $workdirs (LOOPX_WORKBENCH_WORKDIRS)."
fi

# Empty while there is no .env yet (a dry run).
env_get() { [ -f "$ENV_FILE" ] || return 0; sed -nE "s/^(LOOPX_WORKBENCH|LOOCHAT)_$1=//p" "$ENV_FILE" | tail -1 | sed -E "s/^['\"]|['\"]$//g"; }
HOST="$(env_get HOST)"; HOST="${HOST:-127.0.0.1}"
PORT="$(env_get PORT)"; PORT="${PORT:-8787}"
case "$HOST" in 0.0.0.0 | ::) URL_HOST=127.0.0.1 ;; *) URL_HOST="$HOST" ;; esac
URL="http://$URL_HOST:$PORT/"

STARTED=0
if [ "$SERVICE" = 1 ] && ! has_systemd; then
  say ""
  say "No systemd user session here, so LoopX Workbench is not set up to run in the background."
  SERVICE=0
fi
if [ "$SERVICE" = 1 ]; then
  if service_installed && ! same_dir "$(service_dir)" "$APP_DIR"; then
    step "Service"
    say "A $NAME service already runs $(service_dir); it was not changed."
  elif [ "$UPDATE" = 1 ] && service_installed; then
    step "Restarting the service once no thread is running"
    run "$APP_DIR/scripts/restart.sh" --no-build
    STARTED=1
  else
    step "Running LoopX Workbench as a service"
    run "$APP_DIR/scripts/install-service.sh" "$ENV_FILE"
    STARTED=1
  fi
fi

[ "$DRY" = 1 ] && { say ""; say "Dry run: nothing was changed."; exit 0; }

say ""
say "Installed Workbench revision: $REVISION (requested ref: $REF)"
say "Workbench directory: $APP_DIR"
if [ "$STARTED" = 1 ]; then
  say "LoopX Workbench is running: $URL"
else
  say "To start LoopX Workbench:"
  printf '  cd %q && LOOPX_WORKBENCH_ENV_FILE=%q npm start -w @loopx/workbench-daemon\n' "$APP_DIR" "$ENV_FILE"
  say "Then open $URL"
fi
say "Token: $(env_get TOKEN)"
say "Open the address, choose Connect hub and paste the token. To reach it from a phone, see"
say "  https://github.com/loopx-project/loopx/tree/main/apps/workbench#远程访问"
say ""
CORE_URL="$(env_get LOOPX_CORE_URL)"; CORE_URL="${CORE_URL:-http://127.0.0.1:8767}"
if node --input-type=module -e '
  try { const r = await fetch(new URL("/healthz", process.argv[1]), { signal: AbortSignal.timeout(3000) }); process.exit(r.ok ? 0 : 1); }
  catch { process.exit(1); }
' "$CORE_URL"; then
  say "LoopX Core is reachable at $CORE_URL."
else
  say "LoopX Core is not reachable at $CORE_URL; Goal features remain unavailable until it is running."
fi
say "Core and its CLI are installed separately; the shared source in this checkout is used to build Workbench."
say "Set LOOPX_WORKBENCH_LOOPX_CORE_URL and, for a source Core, LOOPX_WORKBENCH_LOOPX_CMD / LOOPX_WORKBENCH_LOOPX_CWD in $ENV_FILE."
say "See $APP_DIR/docs/install-agent.md for Core setup and connection checks."
