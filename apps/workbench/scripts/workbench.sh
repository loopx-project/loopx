#!/bin/bash
# Starts the Workbench daemon (which also serves the built web UI) in isolation from any other Workbench.
# Everything it writes lives under WORKBENCH_STATE_DIR; its port, token and unix socket are its own.
# Usage: scripts/workbench.sh [start|stop|status]
set -e
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_ROOT="$(cd "$HERE/../.." && pwd)"
# Non-login shells (systemd-run, cron, service launchers) often start with /usr/bin:/bin only.
# Append standard user and system CLI directories so node, codex, claude and lark-cli are reachable.
add_runtime_path(){
  local dir
  for dir in "$@"; do
    [ -n "$dir" ] && [ -d "$dir" ] || continue
    case ":$PATH:" in
      *":$dir:"*) ;;
      *) PATH="${PATH:+$PATH:}$dir" ;;
    esac
  done
  export PATH
}
resolve_nvm_node_bin(){
  if [ -n "${NVM_BIN:-}" ] && [ -d "${NVM_BIN}" ]; then
    printf '%s\n' "${NVM_BIN}"
    return 0
  fi
  local nvm_root="${NVM_DIR:-$HOME/.nvm}" candidate="" version_name=""
  local major=0 minor=0 patch=0 best="" best_major=-1 best_minor=-1 best_patch=-1
  for candidate in "$nvm_root"/versions/node/*/bin; do
    [ -d "$candidate" ] || continue
    version_name="$(basename "$(dirname "$candidate")")"
    [[ "$version_name" =~ ^v?([0-9]+)\.([0-9]+)\.([0-9]+) ]] || continue
    major="${BASH_REMATCH[1]}"; minor="${BASH_REMATCH[2]}"; patch="${BASH_REMATCH[3]}"
    if (( major > best_major || (major == best_major && minor > best_minor) || (major == best_major && minor == best_minor && patch > best_patch) )); then
      best="$candidate"; best_major="$major"; best_minor="$minor"; best_patch="$patch"
    fi
  done
  [ -n "$best" ] && printf '%s\n' "$best"
}
resolve_agent_binary(){
  local binary_name="$1" discovered=""
  if command -v "$binary_name" >/dev/null 2>&1; then
    printf '%s\n' "$binary_name"
    return 0
  fi
  for discovered in \
    "$HOME/.npm-global/bin/$binary_name" \
    "$HOME/.local/bin/$binary_name" \
    "${NVM_DIR:-$HOME/.nvm}"/versions/node/*/bin/"$binary_name" \
    "/opt/homebrew/bin/$binary_name" \
    "/usr/local/bin/$binary_name"; do
    if [ -x "$discovered" ]; then
      printf '%s\n' "$discovered"
      return 0
    fi
  done
  printf '%s\n' "$binary_name"
}
add_runtime_path "$(resolve_nvm_node_bin || true)" "$HOME/.local/bin" "$HOME/.npm-global/bin" /opt/homebrew/bin /usr/local/bin
DEFAULT_STATE="${XDG_STATE_HOME:-$HOME/.local/state}/loopx-workbench"
if [ -z "${WORKBENCH_STATE_DIR:-}" ] && [ ! -e "$DEFAULT_STATE" ] && [ -d "${XDG_STATE_HOME:-$HOME/.local/state}/loochat-workbench" ]; then
  DEFAULT_STATE="${XDG_STATE_HOME:-$HOME/.local/state}/loochat-workbench"
fi
STATE="${WORKBENCH_STATE_DIR:-$DEFAULT_STATE}"
PORT="${WORKBENCH_PORT:-8796}"
mkdir -p "$STATE"
ENVF="$STATE/.env"
if [ ! -f "$ENVF" ]; then
  umask 077
  printf 'LOOPX_WORKBENCH_TOKEN=%s\n' "$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32)" > "$ENVF"
fi
read_token(){ sed -nE 's/^(LOOPX_WORKBENCH|LOOCHAT)_TOKEN=//p' "$ENVF" | tail -1; }
PIDF="$STATE/daemon.pid"
alive(){ [ -f "$PIDF" ] && kill -0 "$(cat "$PIDF")" 2>/dev/null; }
# Keep the background PID as the server PID on both Linux and macOS (which has no setsid command).
detach(){
  if command -v setsid >/dev/null 2>&1; then
    exec setsid nohup "$@"
  else
    exec nohup python3 -c 'import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])' "$@"
  fi
}
# The LoopX core (Python chat server) the daemon proxies to. A Goal can only be created in a directory the
# core has been given, one --scan-path each, the way the dashboard is started. Add projects with
# LOOPX_GOAL_WORKSPACES=/path/a,/path/b and restart the core: scripts/workbench.sh core restart
CORE_PORT="${LOOPX_CORE_PORT:-8767}"
CORE_PIDF="$STATE/core.pid"
core_alive(){ [ -f "$CORE_PIDF" ] && kill -0 "$(cat "$CORE_PIDF")" 2>/dev/null; }
sync_root_oar_deps(){
  [ -f "$REPO_ROOT/package.json" ] && [ -f "$REPO_ROOT/package-lock.json" ] || return 0
  local want_oar have_oar
  want_oar="$(python3 -c 'import json,sys; p=json.load(open(sys.argv[1])); print((p.get("dependencies") or {}).get("@botiverse/oar") or (p.get("devDependencies") or {}).get("@botiverse/oar") or "")' "$REPO_ROOT/package.json" 2>/dev/null || true)"
  [ -n "$want_oar" ] || return 0
  have_oar="$(python3 -c 'import json,sys; p=json.load(open(sys.argv[1])); print(p.get("version") or "")' "$REPO_ROOT/node_modules/@botiverse/oar/package.json" 2>/dev/null || true)"
  if [ "$have_oar" != "$want_oar" ]; then
    echo "syncing root npm dependencies (@botiverse/oar: ${have_oar:-missing} -> $want_oar)..."
    ( cd "$REPO_ROOT" && (npm ci --prefer-offline --no-audit --no-fund || npm ci --no-audit --no-fund) )
  fi
}
core_start(){
  sync_root_oar_deps
  local WS="${LOOPX_GOAL_WORKSPACES:-$REPO_ROOT/loopx}" scan=() assets=() lark_args=() item
  local codex_bin="${LOOPX_CODEX_BIN:-$(resolve_agent_binary codex)}"
  local claude_bin="${LOOPX_CLAUDE_BIN:-$(resolve_agent_binary claude)}"
  [ -n "${LOOPX_CHAT_ASSETS:-}" ] && assets=(--assets-dir "$LOOPX_CHAT_ASSETS")
  [ -n "${LOOPX_LARK_CLI_BIN:-}" ] && lark_args=(--lark-cli-bin "$LOOPX_LARK_CLI_BIN")
  IFS=',' read -ra items <<< "$WS"
  for item in "${items[@]}"; do [ -n "$item" ] && scan+=(--scan-path "$item"); done
  ( cd "$REPO_ROOT"; LOOPX_USAGE_PING=0 detach python3 -m loopx.cli chat --global-registry --host 127.0.0.1 --port "$CORE_PORT" --no-open \
      --codex-bin "$codex_bin" --claude-bin "$claude_bin" "${lark_args[@]}" \
      "${assets[@]}" "${scan[@]}" --project-workspace-grant workspace_read \
      > "$STATE/core.log" 2>&1 < /dev/null & echo $! > "$CORE_PIDF" )
  sleep 6; core_alive || { tail -20 "$STATE/core.log"; return 1; }
}
case "${1:-start}" in
  stop) alive && kill "$(cat "$PIDF")" && echo stopped || echo "not running";;
  status) alive && echo "running pid $(cat "$PIDF") on :$PORT" || echo "not running";;
  # The permanent token, for filling into 设置 › 访问 after arriving through a login link.
  token) read_token;;
  core)
    case "${2:-start}" in
      stop) core_alive && kill "$(cat "$CORE_PIDF")" && echo "core stopped" || echo "core not running";;
      status) core_alive && echo "core running pid $(cat "$CORE_PIDF") on :$CORE_PORT" || echo "core not running";;
      restart) core_alive && kill "$(cat "$CORE_PIDF")"; sleep 2; core_start; echo "core restarted, log $STATE/core.log";;
      start) if core_alive; then echo "core already running"; else core_start; echo "core started, log $STATE/core.log"; fi;;
    esac;;
  start)
    if alive; then echo "already running pid $(cat "$PIDF")"; exit 0; fi
    # Older builds only have index.js and cannot acknowledge this launcher's ready descriptor.
    if [ ! -f "$HERE/packages/web/dist/index.html" ]; then
      (cd "$HERE" && npm run build)
    elif [ ! -f "$HERE/packages/daemon/dist/daemon-main.js" ]; then
      (cd "$HERE" && npm run build -w @loopx/workbench-daemon)
    fi
    cd "$HERE/packages/daemon"
    # Do not inherit an enclosing Workbench/LooChat/Calli session's credentials, web build or hub wiring:
    # the UI served must be this checkout's own packages/web/dist, and no socket may point at
    # another daemon. All name generations are unset: the daemon's legacy adoption would
    # otherwise turn a stray LOOCHAT_* / CALLI_* back into LOOPX_WORKBENCH_*.
    unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN ANTHROPIC_BASE_URL CLAUDE_CODE_EXECPATH CLAUDECODE \
      LOOPX_WORKBENCH_WEB_DIR LOOPX_WORKBENCH_TOKEN LOOPX_WORKBENCH_AGENTS_JSON LOOPX_WORKBENCH_HUB_URL LOOPX_WORKBENCH_HUB_TOKEN \
      LOOPX_WORKBENCH_BIN_DIR LOOPX_WORKBENCH_TOOLS_SOCKET LOOPX_WORKBENCH_TOOLS_KEY LOOPX_WORKBENCH_TEAM_SOCKET LOOPX_WORKBENCH_TEAM_KEY \
      LOOPX_WORKBENCH_HANDOVER_SOCKET LOOPX_WORKBENCH_HANDOVER_KEY LOOPX_WORKBENCH_TODO_SOCKET LOOPX_WORKBENCH_TODO_KEY \
      LOOPX_WORKBENCH_STEWARD_SOCKET LOOPX_WORKBENCH_MAIN_SOCKET LOOPX_WORKBENCH_MAIN_TOKEN \
      LOOPX_WORKBENCH_OAR_CORE_ROOT LOOPX_WORKBENCH_OAR_CORE_HOST_ENTRY \
      LOOPX_WORKBENCH_OAR_CORE_PYTHON LOOPX_WORKBENCH_OAR_CORE_ENTRY LOOPX_WORKBENCH_OAR_CORE_ENV \
      LOOCHAT_WEB_DIR LOOCHAT_TOKEN LOOCHAT_AGENTS_JSON LOOCHAT_HUB_URL LOOCHAT_HUB_TOKEN \
      LOOCHAT_BIN_DIR LOOCHAT_TOOLS_SOCKET LOOCHAT_TOOLS_KEY LOOCHAT_TEAM_SOCKET LOOCHAT_TEAM_KEY \
      LOOCHAT_HANDOVER_SOCKET LOOCHAT_HANDOVER_KEY LOOCHAT_TODO_SOCKET LOOCHAT_TODO_KEY \
      LOOCHAT_STEWARD_SOCKET LOOCHAT_MAIN_SOCKET LOOCHAT_MAIN_TOKEN \
      LOOCHAT_OAR_CORE_ROOT LOOCHAT_OAR_CORE_HOST_ENTRY \
      LOOCHAT_OAR_CORE_PYTHON LOOCHAT_OAR_CORE_ENTRY LOOCHAT_OAR_CORE_ENV \
      CALLI_WEB_DIR CALLI_TOKEN CALLI_AGENTS_JSON CALLI_HUB_URL CALLI_HUB_TOKEN \
      CALLI_BIN_DIR CALLI_TOOLS_SOCKET CALLI_TOOLS_KEY CALLI_TEAM_SOCKET CALLI_TEAM_KEY \
      CALLI_HANDOVER_SOCKET CALLI_HANDOVER_KEY CALLI_TODO_SOCKET CALLI_TODO_KEY \
      RAH_WEB_DIR RAH_TOKEN RAH_AGENTS_JSON RAH_HUB_URL RAH_HUB_TOKEN RAH_BIN_DIR \
      LIMI_SOCKET LIMI_KEY LIMI_TOOLS_KEY
    # An enclosing agent session cannot choose roots for this independent Workbench.
    unset LOOPX_WORKBENCH_WORKDIRS LOOCHAT_WORKDIRS CALLI_WORKDIRS RAH_WORKDIRS LIMI_WORKDIRS
    if [ -n "${WORKBENCH_WORKDIRS:-}" ]; then export LOOPX_WORKBENCH_WORKDIRS="$WORKBENCH_WORKDIRS"; fi
    # Only the child that bound the public HTTP listener can acknowledge this launch.
    ready_file=$(mktemp "$STATE/.http-ready.XXXXXX")
    trap 'rm -f "$ready_file"' EXIT
    LOOPX_WORKBENCH_LOOPX_CMD="${LOOPX_WORKBENCH_LOOPX_CMD:-${LOOCHAT_LOOPX_CMD:-python3 -m loopx.cli}}" \
    LOOPX_WORKBENCH_LOOPX_CWD="${LOOPX_WORKBENCH_LOOPX_CWD:-${LOOCHAT_LOOPX_CWD:-$REPO_ROOT}}" \
    LOOPX_WORKBENCH_LOOPX_REGISTRY="${LOOPX_WORKBENCH_LOOPX_REGISTRY:-${LOOCHAT_LOOPX_REGISTRY:-$HOME/.loopx/registry.global.json}}" \
    LOOPX_WORKBENCH_ENV_FILE="$ENVF" LOOPX_WORKBENCH_HOST="${WORKBENCH_HOST:-127.0.0.1}" LOOPX_WORKBENCH_PORT="$PORT" LOOPX_WORKBENCH_PREVIEW_PORT=$((PORT+1)) \
    LOOPX_WORKBENCH_DATA_DIR="$STATE/data" LOOPX_WORKBENCH_SOCKET="$STATE/daemon.sock" \
      detach node dist/daemon-main.js --discover-workdirs "$REPO_ROOT" --ready-fd=3 3>"$ready_file" > "$STATE/daemon.log" 2>&1 < /dev/null &
    daemon_pid=$!
    echo "$daemon_pid" > "$PIDF"
    # Registry discovery has its own 20-second timeout. Fail promptly if the child exits.
    deadline=$((SECONDS + 60))
    while [ ! -s "$ready_file" ]; do
      if ! kill -0 "$daemon_pid" 2>/dev/null; then
        echo "Workbench exited before HTTP was ready; see $STATE/daemon.log" >&2
        exit 1
      fi
      if (( SECONDS >= deadline )); then
        kill "$daemon_pid" 2>/dev/null || true
        echo "Workbench timed out before HTTP was ready; see $STATE/daemon.log" >&2
        exit 1
      fi
      sleep 0.1
    done
    echo "started pid $(cat "$PIDF"), log $STATE/daemon.log"
    # A login link to hand to a phone: a fresh 7-day link token, printed once as a full address.
    # WORKBENCH_PRINT_LINK=0 skips it (links can also be made and revoked in 设置 › 访问).
    if [ "${WORKBENCH_PRINT_LINK:-1}" != 0 ] && command -v python3 >/dev/null; then
      TOKEN="$(read_token)" PORT="$PORT" python3 - <<'PY' || echo "login link not issued; make one in Settings → Access"
import json, os, urllib.request
req = urllib.request.Request(f"http://127.0.0.1:{os.environ['PORT']}/api/auth/link-tokens", method="POST",
    headers={"Authorization": "Bearer " + os.environ["TOKEN"]}, data=b"{}")
link = json.load(urllib.request.urlopen(req, timeout=10))
print(f"login link (valid until {link['expiresAt']}): http://127.0.0.1:{os.environ['PORT']}/#token={link['token']}")
PY
    fi
    # First start of a state dir only: switch on the built-in extensions the Workbench wants (the session board),
    # as the Extensions page would. Done once, so uninstalling one later sticks. WORKBENCH_EXTENSIONS="" turns it off.
    if [ ! -f "$STATE/.extensions-seeded" ]; then
      TOKEN="$(read_token)" PORT="$PORT" EXTS="${WORKBENCH_EXTENSIONS-board}" python3 - <<'PY' && : > "$STATE/.extensions-seeded" || echo "extensions not seeded; enable them in Settings → Extensions"
import json, os, urllib.request
base, head = f"http://127.0.0.1:{os.environ['PORT']}/api/extensions", {"Authorization": "Bearer " + os.environ["TOKEN"], "Content-Type": "application/json"}
def call(method, url, body=None):
    req = urllib.request.Request(url, method=method, headers=head, data=None if body is None else json.dumps(body).encode())
    return json.load(urllib.request.urlopen(req, timeout=10))
catalog = {e["manifest"]["id"]: e for e in call("GET", base)}
for ext in filter(None, os.environ["EXTS"].split(",")):
    state = catalog.get(ext)
    if state is None or state["installed"]: continue
    call("POST", f"{base}/{ext}/install", {"granted": state["manifest"]["permissions"]})
    call("PATCH", f"{base}/{ext}", {"enabled": True})
PY
    fi;;
esac
