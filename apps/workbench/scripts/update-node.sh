#!/usr/bin/env sh
# Runs in a separate user-service unit so updating the node cannot interrupt the updater.
set -u
service=$1 socket=$2 repo=$3 dry=$4 poll=$5
say() { echo "[$(date '+%H:%M:%S')] $*"; }
fail() { echo "fail $*"; exit 0; }
case "$repo" in
  '')
    repo="$HOME/code/loopx"
    for candidate in "${XDG_DATA_HOME:-$HOME/.local/share}/loopx-workbench" "$HOME/.local/share/loopx-workbench" "${XDG_DATA_HOME:-$HOME/.local/share}/loochat" "$HOME/.local/share/loochat" "$HOME/code/loopx" "$HOME/code/loochat"; do
      if [ -d "$candidate/.git" ]; then repo="$candidate"; break; fi
    done
    ;;
  '~'*) repo="$HOME/${repo#\~/}" ;;
esac
if [ -z "$socket" ]; then
  socket="$(node -p '(process.env.LOOPX_WORKBENCH_SOCKET || "").trim()')" || fail "cannot read the node socket setting"
  case "$socket" in
    '')
      # Match the daemon's directory order on nodes installed before the rename.
      state="$HOME/.local/state"
      socket="$state/loopx-workbench/daemon.sock"
      for name in loopx-workbench loochat calli remote-agent-hub; do
        if [ -d "$state/$name" ]; then socket="$state/$name/daemon.sock"; break; fi
      done
      ;;
    /*) ;;
    *) fail "set an absolute LOOPX_WORKBENCH_SOCKET on the node before updating" ;;
  esac
fi
case "$socket" in '~'*) socket="$HOME/${socket#\~/}" ;; esac

unit="$(systemctl --user show -p FragmentPath --value "$service" 2>/dev/null || true)"
[ -n "$unit" ] && [ -f "$unit" ] || fail "no $service user service on this machine"
workdir="$(systemctl --user show -p WorkingDirectory --value "$service")"

git_root=''
if [ -d "$repo/.git" ]; then
  git_root="$(cd "$repo" 2>/dev/null && pwd -P || true)"
elif [ -d "$repo" ]; then
  top="$(git -C "$repo" rev-parse --show-toplevel 2>/dev/null || true)"
  if [ -n "$top" ] && [ -d "$top/.git" ] && [ -d "$top/apps/workbench" ] \
    && [ "$(cd "$repo" && pwd -P)" = "$(cd "$top/apps/workbench" && pwd -P)" ]; then
    git_root="$(cd "$top" && pwd -P)"
  fi
fi
[ -n "$git_root" ] || fail "no clone at $repo (set \"repo\" in the hub's hosts.json)"
cd "$git_root" || fail "cannot enter $git_root"

running_rev=''
if [ -n "$workdir" ] && [ -f "$workdir/.loopx-workbench-release" ]; then
  running_rev="$(cat "$workdir/.loopx-workbench-release")"
elif [ -n "$workdir" ] && [ -f "$workdir/.loochat-release" ]; then
  running_rev="$(cat "$workdir/.loochat-release")"
fi

[ -z "$(git status --porcelain --untracked-files=no 2>/dev/null)" ] \
  || fail "the clone has local changes; it needs a person"
head_branch="$(git symbolic-ref -q --short HEAD 2>/dev/null || true)"
candidate=HEAD
upstream=''
if [ -n "$head_branch" ]; then
  git fetch --quiet origin 2>/dev/null || fail "git fetch from origin failed (offline?)"
  upstream="$(git rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>/dev/null || echo "origin/$head_branch")"
elif [ -f .git/loopx-workbench-installed-revision ] || [ -f .git/loochat-installed-revision ]; then
  rev_file=.git/loopx-workbench-installed-revision
  [ -f "$rev_file" ] || rev_file=.git/loochat-installed-revision
  [ "$(git rev-parse HEAD)" = "$(cat "$rev_file")" ] \
    || fail "the clone has local commits; it needs a person"
  git fetch --quiet --depth 1 origin main 2>/dev/null || fail "git fetch from origin failed (offline?)"
  candidate=FETCH_HEAD
else
  git fetch --quiet origin 2>/dev/null || fail "git fetch from origin failed (offline?)"
  upstream="origin/main"
fi
# The service may still run from this checkout. Select the same fast-forward target without
# moving HEAD, its files or the install marker, even after switching to a separate release.
if [ -n "$upstream" ] && ! git merge-base --is-ancestor "$upstream" HEAD; then
  git merge-base --is-ancestor HEAD "$upstream" \
    || fail "the clone has moved away from $upstream; it needs a person"
  candidate="$upstream"
fi
revision="$(git rev-parse --verify "$candidate^{commit}")" || fail "cannot resolve update revision"
new="$(git rev-parse --short "$revision")"

# Keep the same layout as install.sh. Vite resolves shared sources relative to
# apps/workbench, so both directories must come from one immutable revision.
app_path=''
if git cat-file -e "$revision:apps/workbench/package.json" 2>/dev/null; then
  if git cat-file -e "$revision:loopx/control_plane" 2>/dev/null; then
    if git cat-file -e "$revision:packages/loopx-lark" 2>/dev/null; then
      set -- "$revision" -- apps/workbench loopx/control_plane packages/loopx-lark
    else
      set -- "$revision" -- apps/workbench loopx/control_plane
    fi
    app_path=/apps/workbench
  elif git cat-file -e "$revision:packages/loopx-lark" 2>/dev/null; then
    set -- "$revision" -- apps/workbench packages/loopx-lark
    app_path=/apps/workbench
  else
    set -- "$revision:apps/workbench"
  fi
elif git cat-file -e "$revision:package.json" 2>/dev/null; then
  set -- "$revision"
else
  fail "no workbench package in $git_root"
fi

# A daemon-reload changes the unit's WorkingDirectory before the old process exits.
# The installed service runs npm from the application root. Verify that live process too.
running_from() {
  pid="$(systemctl --user show -p MainPID --value "$service")" || return 1
  case "$pid" in ''|0|*[!0-9]*) return 1 ;; esac
  actual="$(readlink "/proc/$pid/cwd" 2>/dev/null)" || return 1
  [ "$actual" -ef "$1" ]
}
serving() {
  [ "$(systemctl --user show -p WorkingDirectory --value "$service")" = "$1" ] \
    && curl --noproxy '*' -sf -m 2 --unix-socket "$socket" http://localhost/api/health >/dev/null 2>&1 \
    && running_from "$1"
}

if [ "$(basename "$workdir")" = "loopx-workbench-$new" ] || [ "$(basename "$workdir")" = "loochat-$new" ] || [ "$running_rev" = "$new" ]; then
  serving "$workdir" || fail "cannot verify the running $service release; check the user service and socket"
  echo "current: the service already runs loopx-workbench-$new"
  exit 0
fi
if [ "$dry" = 1 ]; then
  echo "would update: ${workdir##*/} -> loopx-workbench-$new"
  exit 0
fi

# Never install over an earlier build or remove somebody else's snapshot on failure.
releases="$HOME/.local/share"
mkdir -p "$releases" || fail "cannot create release directory"
bundle="$releases/loopx-workbench-$new"
if ! mkdir "$bundle" 2>/dev/null; then
  bundle="$(mktemp -d "$bundle.XXXXXXXX")" || fail "cannot create release snapshot"
fi
snap="$bundle$app_path"
say "extracting the committed tree into ${bundle##*/}"
archive="$bundle/source.tar"
if ! git archive --format=tar --output="$archive" "$@" || ! tar -C "$bundle" -xf "$archive"; then
  rm -rf "$bundle"
  fail "cannot extract release snapshot"
fi
rm -f "$archive"
say "building ${bundle##*/}"
if ! ( cd "$snap" && npm install --no-audit --no-fund >/dev/null 2>&1 && npm run build >/dev/null 2>&1 \
    && echo "$new" >.loopx-workbench-release ); then
  rm -rf "$bundle"
  fail "build failed; the running daemon was left alone"
fi

# The detached updater must work across releases, including when the old
# restart helper cannot distinguish a partial poll from a stopped service.
node_activity() {
  set --
  for suffix in '' '?archived=1'; do
    rc=0
    body="$(curl --noproxy '*' -sf -m 5 -w '%{http_code}' --unix-socket "$socket" \
      "http://localhost/api/threads$suffix" 2>/dev/null)" || rc=$?
    case "$rc:$body" in
      22:401|22:403) echo denied; return ;;
      0:*200) set -- "$@" "${body%200}" ;;
      *) echo '?'; return ;;
    esac
  done
  # Keep both lists out of argv, including when a response exceeds ARG_MAX.
  printf '%s\0' "$@" | node -e '
    let buf = "";
    process.stdin.setEncoding("utf8");
    process.stdin.on("data", chunk => buf += chunk);
    process.stdin.on("end", () => {
      try {
        const docs = buf.split("\0");
        if (docs.length !== 3 || docs.pop() !== "") throw Error();
        let busy = 0;
        for (const doc of docs) {
          const threads = JSON.parse(doc);
          if (!Array.isArray(threads)) throw Error();
          for (const t of threads) {
            if (!["idle", "running", "error"].includes(t?.status)) throw Error();
            if (t.status === "running" || t.loopx?.handoffInProgress === true) busy++;
          }
        }
        console.log(busy);
      } catch { console.log("?"); }
    });' || echo '?'
}
busy_seen=''
unreadable=0
while :; do
  busy="$(node_activity)"
  case "$busy" in
    denied) fail "the node rejected the idle check; check the service socket and its settings" ;;
    '?')
      unreadable=$((unreadable + 1))
      [ "$unreadable" -lt 3 ] || fail "node idle check failed three times; check the service socket and retry"
      say "cannot read node activity; retrying the idle check"
      ;;
    0) break ;;
    *)
      unreadable=0
      [ "$busy" = "$busy_seen" ] || say "waiting for $busy running thread(s) over there"
      busy_seen="$busy"
      ;;
  esac
  sleep "$poll"
done

# Which file pins the running release: the lexically last drop-in that sets WorkingDirectory — a
# drop-in outranks the unit file's own line, so editing the unit file alone switches nothing on a
# machine that pins releases this way — or the conventional 90-loopx-workbench-release.conf when there is
# none yet. The unit file itself is never touched.
pin_dir="$HOME/.config/systemd/user/${service}.service.d"
pin="$(ls "$pin_dir"/*.conf 2>/dev/null | sort | while IFS= read -r f; do grep -q '^WorkingDirectory=' "$f" && printf '%s\n' "$f"; done | tail -n 1)"
[ -n "$pin" ] || pin="$pin_dir/90-loopx-workbench-release.conf"
# Keep unrelated local Service directives. Rollback restores the original bytes.
prior_pin=''
pin_contents() {
  if [ -z "$prior_pin" ]; then
    printf '[Service]\nWorkingDirectory=%s\n' "$1"
  elif [ "$1" = "$workdir" ]; then
    cat "$prior_pin"
  else
    WORKBENCH_NEXT_DIR="$1" awk '
      /^[[:space:]]*\[/ { service = ($0 ~ /^[[:space:]]*\[Service\][[:space:]]*$/) }
      service && /^[[:space:]]*WorkingDirectory[[:space:]]*=/ {
        print "WorkingDirectory=" ENVIRON["WORKBENCH_NEXT_DIR"]
        changed = 1
        next
      }
      { print }
      END { if (!changed) print "[Service]\nWorkingDirectory=" ENVIRON["WORKBENCH_NEXT_DIR"] }
    ' "$prior_pin"
  fi
}
pin_write() {
  temp="$(mktemp "$pin.tmp.XXXXXXXX")" || return 1
  if ! pin_contents "$1" >"$temp" || ! mv -f "$temp" "$pin"; then
    rm -f "$temp"
    return 1
  fi
}
healthy() {
  for _ in $(seq 1 30); do
    serving "$1" && return 0
    sleep 1
  done
  return 1
}
restore_service() {
  [ "$(systemctl --user show -p WorkingDirectory --value "$service")" = "$workdir" ] || return 1
  previous_pid="$(systemctl --user show -p MainPID --value "$service")" || return 1
  case "$previous_pid" in
    0) systemctl --user start "$service" ;;
    ''|*[!0-9]*) return 1 ;;
    *)
      # The old process may still be serving. Leave it up even if the
      # candidate claimed to have restarted successfully.
      if running_from "$workdir"; then return 0; fi
      # Only replace this exact candidate after two complete idle polls.
      # A busy or unreadable service needs attention, never a forced restart.
      running_from "$snap" && [ "$pid" = "$previous_pid" ] \
        && [ "$(node_activity)" = 0 ] && sleep 1 && [ "$(node_activity)" = 0 ] \
        && running_from "$snap" && [ "$pid" = "$previous_pid" ] \
        && [ "$(systemctl --user show -p WorkingDirectory --value "$service")" = "$workdir" ] \
        && systemctl --user restart "$service" ;;
  esac
}
put_back() {
  [ -n "$workdir" ] && pin_write "$workdir" && systemctl --user daemon-reload \
    && restore_service && healthy "$workdir" \
    || fail "rollback failed; check the $service service before retrying"
}

running_from "$workdir" || fail "the running $service changed or could not be verified before the switch"
say "switching the service onto loopx-workbench-$new"
mkdir -p "$pin_dir" || fail "cannot create service pin directory"
[ ! -L "$pin" ] || fail "the service pin is a symbolic link; it needs a person"
if [ -f "$pin" ]; then
  prior_pin="$(mktemp "$pin.bak.XXXXXXXX")" || fail "cannot create service pin backup"
  cp "$pin" "$prior_pin" || fail "cannot save the previous service pin"
fi
pin_write "$snap" || fail "cannot pin the new release"
if ! systemctl --user daemon-reload || ! "$snap/scripts/restart.sh" --no-build; then
  put_back
  fail "the switch failed; back on ${workdir##*/}"
fi
if ! healthy "$snap"; then
  put_back
  fail "new release could not be verified; rolled back onto ${workdir##*/}"
fi
echo "done: the service runs loopx-workbench-$new (was ${workdir##*/})"
