# loopx Claude Code adapter

LoopX is a deterministic (no-LLM) control plane. On Claude Code the **run loop is
Claude Code's native `/loop`**; LoopX provides the control-plane protocol. We do
**not** use `/goal` (it judges completion from the transcript, which conflicts
with LoopX's deterministic gate).

- **Runtime** — native `/loop`, which executes a project `.claude/loop.md`.
- **Control plane** — the LoopX MCP tools `should_run` / `claim_task` /
  `complete_task` (`should_run` is the deterministic per-tick gate).
- **Setup** — the `/loopx` command writes `.claude/loop.md` and registers the
  goal/agent. It only SETS UP a goal; the work runs under native `/loop`.
- **Optional hardening** — an opt-in `PreToolUse` `should_run` gate (`--harden`).

The native loop requests `should_run(context_delivery="auto")`. When an
oversized guard requires binding a replan before work can start, the first
reply includes the exact binding action and a digest-checked read command for
the original guard. After binding, start with `first_read_command` if the
CLI returns a navigation receipt. Read the current bound contract before
planning or writing back. `should_run()` and `context_delivery="off"` return
the full guard. The `LOOPX_CONTEXT_DELIVERY=off` setting also keeps the full reply.

An oversized successful `complete_task` reply keeps the Todo status, Turn
identity and spend result inline. Run `result_details.command` to read the
complete original receipt when needed, including after Claude exits. Follow
`next_command` for additional pages. Reading a receipt adds no quota spend.

## Install (opt-in)

When upgrading from the former top-level adapter, rerun the installer below
with the same scope, project and options (including `--harden` if previously
enabled). Update manual hook paths to `loopx/hosts/claude_goal_mode/` and
Python imports to `loopx.hosts.claude_goal_mode`. The old scripts are removed.

The adapter is **never** installed by the normal LoopX installer. You enable it
explicitly, and nothing is written to `~/.claude` unless you ask. `install.py`
**requires** an explicit `--scope`; **project** scope is preferred (it only
touches that project's `.claude/`), and **user** scope is announced because it
affects all your Claude Code projects.

### A. via the LoopX installer (opt-in env var, user scope)

```bash
LOOPX_INSTALL_CLAUDE=1 scripts/install-local.sh
```

Installs the MCP server + the `/loopx` command at **user** scope. **No hooks.**
Without `LOOPX_INSTALL_CLAUDE=1` the installer skips the adapter entirely.

### B. directly, with an explicit scope (project preferred)

```bash
# this project only (recommended)
python3 loopx/hosts/claude_goal_mode/scripts/install.py --scope project --project /path/to/project

# all your Claude Code projects (announced at install time)
python3 loopx/hosts/claude_goal_mode/scripts/install.py --scope user

# preview without writing anything
python3 loopx/hosts/claude_goal_mode/scripts/install.py --scope project --project /path/to/project --dry-run
```

### Optional hardening (`--harden`)

Adds an opt-in, **project-scoped** `PreToolUse` gate (plus a statusline). It is a
deterministic policy layer, **not a sandbox**. Off by default. While goal-mode is
armed, for each tool call it:

- **allows** read-only tools (`Read` / `Glob` / `Grep` / …) unconditionally,
  before consulting the gate;
- otherwise consults `should_run` and **denies** the (non-read-only) tool when
  `should_run` is `false`, or when the probe is unreachable (fail-closed);
- **denies** an event it cannot read at all (undecodable stdin, malformed or
  non-object JSON, a missing or unusable session `cwd`, a missing/non-string
  tool name, or - for a non-read-only tool - a non-object `tool_input` or a
  `command` / `file_path` / `notebook_path` field that is present but not a
  string) rather than exiting with no decision, which Claude Code reports as a
  non-blocking hook error and follows with an ungated tool call;
- when `should_run` is `true`: **allows** `Edit` / `Write` whose path is inside
  `write_scope` and **denies** them outside it; gates `Bash` only by a
  **denylist** of destructive commands (everything else is allowed); and **defers
  unknown tools** to Claude Code's normal permission flow.

Because `Bash` is gated by a denylist rather than confined to `write_scope`, this
is **not strong isolation** — a determined shell command can still write outside
the scope or reach the network. For untrusted or high-stakes work, run Claude Code
in a container/VM instead. So `/loop` can run largely unattended without auto mode,
within that boundary.

Claude Code exchanges the event and every answer as UTF-8, so the `/loopx`
command, the gate and the statusline pin their own stdio to UTF-8. On a host with
another default codec (`cp936` on zh-CN Windows stays `gbk` even when the input is
UTF-8) an unpinned gate would decode the event into mojibake, miss the project
goal and answer `{}` — no gate at all — and `/loopx status` would raise on its own
state glyphs. `tests/test_claude_goal_mode_stdio_utf8.py` guards all three.

Claude Code also runs those baked command strings through a shell - `/bin/sh`
on macOS/Linux, Git Bash on Windows when it is installed, PowerShell on a
Windows host without Git Bash (hooks reference, "Exec form and shell form";
Claude Code switched Windows hooks from `cmd.exe` to Git Bash in 2.1.47 and
added the PowerShell fallback in 2.1.120). The installer detects that same
choice and encodes every path it bakes - the interpreter and the script it
starts - as one literal token for it: `shlex.quote`'s single-quoted form under
`/bin/sh` and Git Bash, a single-quoted `& '...'` token under PowerShell. A
Windows path is always quoted, because Git Bash eats the backslashes of a bare
`C:\Users\me\Python\python.exe`. Unencoded, the shell splits the path at the
first space, expands `$NAME`, drops backslashes, or closes the token at an
inner `"`: the `--harden` gate fails OPEN, the statusline renders nothing and
`/loopx` never runs. Two boundaries stay explicit: the `/loopx` `!` line runs
through the Bash tool, so it is always POSIX-encoded and a Windows host without
Git Bash cannot run it at all; and the shell choice is made when the installer
runs - installing or removing Git Bash later, or pointing Claude Code at one
with `CLAUDE_CODE_GIT_BASH_PATH` in an environment the installer cannot see,
changes which shell Claude Code picks, so re-run `install.py --harden` after
that change. Claude Code honors that override only for a file named `bash.exe`,
`sh.exe`, `bash` or `sh`; anything else, existing or not, is ignored and
detection proceeds as if it were unset, and the installer follows the same
rule.
`tests/test_claude_goal_install_python_launcher.py` executes the installed
hook, statusline and `/loopx` commands through the selected shell for a plain
path, an ordinary spaced path and literal `$`/quote paths.

```bash
python3 loopx/hosts/claude_goal_mode/scripts/install.py --scope project --project /path/to/project --harden
```

The installer **never** deletes existing permission rules: a legacy LoopX
credential-deny (`Read(~/.ssh/**)` / `Read(~/.aws/**)`) gets a printed
manual-cleanup suggestion instead of being removed.

### One-shot connect (set up a goal + project-scoped install)

```bash
python3 loopx/hosts/claude_goal_mode/scripts/connect.py \
    --project /path/to/project --goal-id GOAL [--objective "..."] [--harden]
```

After installing, **restart any open Claude Code session** so the command and MCP
server load.

## Use

```
/loopx <task>     # set up a goal for this project + write .claude/loop.md
/loop             # native runtime drives the loop  (or `/loop 10m` for a fixed cadence)
/loopx status     # goal objective, state, and todos
/loopx off        # disarm LoopX Goal mode for this project
```

The Claude MCP adapter reads the project's armed binding from the `loopx:armed`
marker in `.claude/loop.md` on every call. After `/loopx off` — including if
you later write an ordinary native Claude `.claude/loop.md` without a valid
LoopX Goal and Agent marker — a pending Claude wakeup cannot start LoopX work
through that adapter. The Goal and its Todos remain available via `/loopx status`.
Use `/loopx on` to re-arm the project. Claude owns the native timer. Press Esc
while a self-paced loop waits, or ask Claude to cancel a fixed-interval job.
See [Claude Code's scheduling controls](https://code.claude.com/docs/en/scheduled-tasks#stop-a-loop).

## Uninstall

```bash
claude mcp remove --scope <user|project> loopx        # MCP server
rm <scope>/.claude/commands/loopx.md                  # the /loopx command
```

If you ran `--harden`, remove the loopx `PreToolUse` block (and the `statusLine`)
from `<scope>/.claude/settings.json` by hand — the installer never edits your
existing rules for you.

## Test

```bash
python3 examples/claude-install-optin-smoke.py
```

Proves the normal install does not touch `~/.claude`, that an explicit `--scope`
is required, that project scope is isolated, that hooks are opt-in (`--harden`),
and that existing permission rules are preserved.
