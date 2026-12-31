from __future__ import annotations

import argparse
import re
from collections.abc import Collection
from typing import Any

from . import __version__
from .cli_runtime import (
    GLOBAL_OPTIONS_WITH_EQUALS, GLOBAL_OPTIONS_WITH_VALUE, add_subcommand_format,
)

HELP_FLAGS = {"-h", "--help"}
_CODEX_GOAL = "$loopx <goal>"


def register_command_reference(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "commands",
        help="Show grouped LoopX command reference for operators and contributors.",
    )
    parser.add_argument(
        "--registered",
        action="store_true",
        help="List every top-level command registered on the current parser.",
    )
    add_subcommand_format(parser)


COMMAND_GROUPS: list[dict[str, object]] = [
    {
        "title": "Start here",
        "commands": [
            {
                "command": "/loopx",
                "purpose": "Ask the agent to inspect LoopX status, gates, todos, and next action.",
            },
            {
                "command": "/loopx <goal text>",
                "purpose": f"Start or continue a goal on slash-command hosts. In Codex use `{_CODEX_GOAL}`.",
            },
            {
                "command": "loopx doctor",
                "purpose": "Check install, PATH, release snapshot, skills, and import health.",
            },
            {
                "command": "loopx first-run-report",
                "purpose": "Print a local first-run receipt and an optional public feedback issue link.",
            },
            {
                "command": "loopx usage-ping [status|enable|disable]",
                "purpose": "Show or change the default-on basic usage statistics and its exact payload.",
            },
            {
                "command": "loopx slash-commands --install",
                "purpose": "Refresh host slash-command prompt and skill files.",
            },
            {
                "command": "loopx preset list",
                "purpose": "Show beginner-safe and opt-in advanced loop start packets.",
            },
            {
                "command": "loopx domain-pack list",
                "purpose": "List neutral Standard Loop Packs (issue-fix, exact-head-pr-review, long-horizon-ablation).",
            },
            {
                "command": "loopx ready-score --goal-id <goal-id>",
                "purpose": "Score install, status, quota, scheduler, todo, and evidence readiness without writing badges.",
            },
            {
                "command": 'loopx start-goal --guided --project . --goal-text "<goal>"',
                "purpose": "Preview the shell fallback for the same agent-safe `/loopx <goal>` path.",
            },
            {
                "command": "loopx agent-onboard --agent-type codex-cli --project .",
                "purpose": "Generate the exact host-loop activation packet for one agent runtime.",
            },
            {
                "command": "loopx agent-onboard --agent-type codex-app-ssh --project .",
                "purpose": "Use visible /goal when Codex App runs over SSH without automation tools.",
            },
            {
                "command": "loopx bootstrap-command-pack --project .",
                "purpose": "Generate the lower-level host handoff packet.",
            },
        ],
    },
    {
        "title": "Daily operator commands",
        "commands": [
            {"command": "loopx status", "purpose": "Show goals, gates, attention queue, and next action."},
            {
                "command": "loopx workbench start --with-core / loopx workbench status / loopx workbench stop",
                "purpose": "Start, inspect or stop LoopX Workbench (reusing or starting its local Core); preserve data across restarts.",
            },
            {
                "command": "loopx dsh-launch [dsh args...]",
                "purpose": (
                    "Launch DeepSeek Harness with this machine's stored provider "
                    "credential and no secret in argv or output."
                ),
            },
            {
                "command": "loopx chat --goal-id <goal-id>",
                "purpose": "Open Goal Studio, ask the read-only Agent for a bounded Todo, and approve its preview before writeback.",
            },
            {
                "command": "loopx diagnose --goal-id <goal-id>",
                "purpose": "Build a compact evidence packet when behavior is surprising.",
            },
            {
                "command": "loopx review-packet --goal-id <goal-id>",
                "purpose": "Render a handoff or review packet with host-projected replan context.",
            },
            {
                "command": "loopx goal-channel --help",
                "purpose": "Set up, inspect, sync, or notify the provider channel bound to one goal.",
            },
            {
                "command": "loopx goal-portfolio --help",
                "purpose": "Read bounded, source-covered evidence across explicitly selected Goals.",
            },
            {
                "command": "loopx manager-inbox --help",
                "purpose": "Read source-bound Manager context and record the receiving Agent's decision.",
            },
            {
                "command": "loopx goal-lifecycle --help",
                "purpose": "Preview, stop, or resume a Goal without deleting its history, todos, or evidence.",
            },
            {
                "command": "loopx agent-capabilities --help",
                "purpose": "Inspect or correct a registered Agent's observed runtime capabilities.",
            },
            {
                "command": "loopx handoff --help",
                "purpose": "Prepare, inspect, or adopt one explicit cross-agent Todo handoff.",
            },
            {
                "command": "loopx machine-config --help",
                "purpose": "Inspect typed machine policy, preview changes, and apply an exact plan revision.",
            },
            {
                "command": "loopx migrate-local-state --help",
                "purpose": "Preview an explicit local-state path migration or receipt-bound rollback; stop writers before execution.",
            },
            {"command": "loopx todo --help", "purpose": "Show todo lifecycle commands."},
            {
                "command": "loopx remote-authority inspect --goal-id <goal-id> --agent-id <agent-id>",
                "purpose": "Read a configured remote probe Todo and report safe diagnostics; never admit execution.",
            },
            {
                "command": "loopx coordination-shadow --help",
                "purpose": "Inspect, bootstrap, or revision-fenced rollback the default-off Stage 2C file shadow.",
            },
            {"command": "loopx quota should-run", "purpose": "Decide whether the next agent turn should run."},
            {"command": "loopx history --goal-id <goal-id>", "purpose": "Read compact run history."},
            {
                "command": "loopx history trajectory-hygiene --goal-id <goal-id> --limit 100",
                "purpose": "Measure controller density and attribution gaps from compact history without reading raw sessions.",
            },
        ],
    },
    {
        "title": "Loop driver hints",
        "commands": [
            {
                "command": "Codex App automation",
                "purpose": f"Use `{_CODEX_GOAL}` and let the app create or refresh the heartbeat automation.",
            },
            {
                "command": "Codex CLI visible goal",
                "purpose": f"Use `{_CODEX_GOAL}` in the visible TUI. Run `loopx codex-cli-bootstrap-message` for setup when needed.",
            },
            {
                "command": "Claude Code /loop",
                "purpose": "Use installed slash skills for `/loopx`; enable the adapter only when native `/loop` should be gated by LoopX.",
            },
            {
                "command": "OpenCode goal bridge",
                "purpose": "Opt into `--with-goal-bridge`, then use `loopx_goal_activate` to bind the quota-gated bridge.",
            },
            {
                "command": "KunlunCode native Goal controller",
                "purpose": (
                    "Run `loopx-kunluncode connect`, verify the managed MCP entry, then let "
                    "`loopx-kunluncode run` create or resume a verifier-gated native Goal Pro."
                ),
            },
            {
                "command": "Other agent or shell",
                "purpose": "Use a CLI, task, automation, heartbeat, or scheduler hook; otherwise drive LoopX manually.",
            },
            {
                "command": "loopx turn plan --goal-id <goal-id> --agent-id <agent-id>",
                "purpose": "Plan one governed external-host turn from live LoopX state without launching an agent or writing state.",
            },
            {
                "command": "loopx host-mode-plan --goal-id <goal-id> --intent <intent> --host-capability <capability>",
                "purpose": "Select a safe host mode (visible, isolated headless Turn, gateway, timer, hybrid) and show the matching Turn/quota preview commands.",
            },
        ],
    },
    {
        "title": "Setup and automation commands",
        "commands": [
            {"command": "loopx bootstrap / loopx connect", "purpose": "Create or connect project-local state."},
            {
                "command": "loopx project --help",
                "purpose": "Register a durable Project and bind, unbind, or resolve its foreground Goal.",
            },
            {
                "command": "loopx new-project-prompt",
                "purpose": "Generate a copy-paste project connection prompt for an agent.",
            },
            {
                "command": "loopx bind-agent-thread",
                "purpose": "Persist one stable host thread binding to an already registered LoopX agent.",
            },
            {
                "command": "loopx resolve-agent-thread",
                "purpose": (
                    "Read one exact host thread binding from an opaque id or copied "
                    "Codex task deep link without mutating authority."
                ),
            },
            {
                "command": "loopx unbind-agent-thread",
                "purpose": "Remove one exact host thread binding without unregistering its agent or peer sessions.",
            },
            {
                "command": "loopx codex-cli-bootstrap-message",
                "purpose": "Generate the visible Codex CLI TUI setup message.",
            },
            {"command": "loopx heartbeat-prompt", "purpose": "Generate a guarded heartbeat automation body."},
            {
                "command": "loopx supervisor-prompt",
                "purpose": "Generate the dedicated task body for an opt-in proposal-only peer supervisor.",
            },
            {
                "command": "loopx supervisor-observe",
                "purpose": "Read one public-safe supervisor packet over peer status and evidence.",
            },
            {
                "command": "loopx supervisor-event",
                "purpose": "Preview, append, or read supervisor proposals and host execution receipts.",
            },
            {"command": "loopx upgrade-plan", "purpose": "Plan default heartbeat upgrade propagation."},
            {
                "command": "loopx update check / loopx update plan / loopx update apply / loopx upgrade",
                "purpose": (
                    "Inspect installation ownership, then explicitly apply archive updates, "
                    "or run one command that upgrades the CLI and the installed macOS App."
                ),
            },
            {
                "command": "loopx project-skill --help",
                "purpose": "Install, inspect, or remove release-owned skills in selected project agent hosts.",
            },
            {
                "command": "loopx workflow-skills",
                "purpose": "Inspect, install, or remove packaged user-level LoopX workflow skills.",
            },
        ],
    },
    {
        "title": "Maintainer and adapter commands",
        "commands": [
            {
                "command": "loopx task-lease --help",
                "purpose": "Host/adapter execution ownership protocol; ordinary task work uses todo claim and update.",
            },
            {"command": "loopx check", "purpose": "Run contract and public/private boundary checks."},
            {
                "command": "loopx change-quality --help",
                "purpose": "Qualify one exact final diff against an enabled project policy and receipt contract.",
            },
            {
                "command": "loopx goal-acceptance",
                "purpose": "Configure, inspect or verify a versioned Goal acceptance basis.",
            },
            {
                "command": "loopx integration-branch --help",
                "purpose": "Detect reviewed source-branch drift and rebuild one local integration branch.",
            },
            {
                "command": "loopx change-window --help",
                "purpose": "Apply a repository-local schedule and inspect blocked unmerged work in the shared ledger.",
            },
            {"command": "loopx registry", "purpose": "Inspect registered goals and adapters."},
            {"command": "loopx sync-global", "purpose": "Merge project state into the shared registry."},
            {
                "command": "loopx retire-global-goal",
                "purpose": "Safely retire explicitly named orphaned global goal routes.",
            },
            {"command": "loopx register-agent", "purpose": "Register an automation agent."},
            {
                "command": "loopx agent-directory",
                "purpose": "Produce the local, goal-scoped peer agent directory this host can hand work to.",
            },
            {
                "command": "loopx resolve-peer-route",
                "purpose": "Resolve an existing peer to one exact host route before sending work.",
            },
            {
                "command": "loopx lark-bridge",
                "purpose": "List and manage native Feishu/Lark connections through the running Chat service.",
            },
            {"command": "loopx lark-kanban", "purpose": "Project LoopX state into a Feishu/Lark Base board."},
            {
                "command": "loopx presentation",
                "purpose": "Package, roll back, and verify provider-neutral static presentation artifacts.",
            },
            {
                "command": "loopx explore",
                "purpose": "Record the exploration topology (nodes, edges, findings) and project it to a Feishu/Lark result board.",
            },
            {
                "command": "loopx domain-pack",
                "purpose": "List, scaffold, validate, and qualify neutral LoopX Domain Packs without escalating authority.",
            },
            {
                "command": "loopx extension",
                "purpose": "Inspect and manage doctor-verified subprocess extension activations.",
            },
            {
                "command": "loopx connector",
                "purpose": "List, register, rank, and record usage for public connector providers.",
            },
            {
                "command": "loopx external-evidence",
                "purpose": "Plan, admit, and retire provenance-bound external evidence.",
            },
            {"command": "loopx issue-fix", "purpose": "Build public-safe issue or PR fix workflow packets."},
            {
                "command": "loopx review-batch",
                "purpose": "Compose provider-neutral bounded review packets and bind exact decisions.",
            },
            {
                "command": "loopx periodic-report",
                "purpose": "Resolve a portable weekly profile, evaluate report triggers, and compose provider-neutral run receipts.",
            },
            {
                "command": "loopx deepresearch",
                "purpose": "Run a bounded, citation-auditable research ledger and report workflow.",
            },
            {
                "command": "loopx agent-turn-recall",
                "purpose": "Prepare goal-scoped memory guidance for one admitted autonomous agent turn.",
            },
            {"command": "loopx canary", "purpose": "Plan or run catalog-informed smoke profiles."},
            {
                "command": "loopx performance-diagnosis --help",
                "purpose": "Plan an explicit local capture or inspect an existing profile without executing or uploading it.",
            },
            {
                "command": "loopx goal-direction --help",
                "purpose": "Inspect or explicitly configure a Goal material basis; writes require --execute.",
            },
            {
                "command": "loopx zcode-goal --help",
                "purpose": "Explicitly bind and inspect one managed ZCode CLI native Goal session.",
            },
            {
                "command": "loopx research-checkpoint --help",
                "purpose": "Explicitly capture, verify, or adopt a sealed checkpoint through current Goal and native Host owners.",
            },
            {
                "command": "loopx promotion-readiness",
                "purpose": "Record release-scoped canary readiness evidence in the shared runtime ledger.",
            },
            {"command": "loopx benchmark", "purpose": "Use fixture-only benchmark runner skeletons by default."},
        ],
    },
]


# Every top-level parser command must either be represented in COMMAND_GROUPS
# or be explicitly kept on its command-specific help surface. This makes a new
# command an intentional manual-visibility decision instead of a silent omission.
MANPAGE_COMMAND_HELP_ONLY = frozenset(
    {
        "agent-context",
        "anti-entropy",
        "archive-runtime",
        "automation-prompts",
        "automation-cadence",
        "authority-archive",
        "authority-shadow",
        "backup-state",
        "capability",
        "chat-endpoint",
        "checkpoint-context",
        "configure-goal",
        "configuration-backup",
        "delegation",
        "content-ops",
        "dashboard",
        "decision-context",
        "dash",
        "material-lifecycle",
        "demo",
        "dreaming",
        "global-gates",
        "global-lifecycle",
        "global-risks",
        "global-summary",
        "global-todos",
        "goal-actions",
        "goal-alignment",
        "amendment-proposal",
        "goal-amendment-proposal",
        "handoff-mode",
        "heartbeat-prequota",
        "import-doc-registry-authority",
        "authority-sources",
        "lark-inbox",
        "migrate-state",
        "native-child",
        "ml-experiment",
        "opencode2-goal-worker",
        "operator-gate",
        "pr-review",
        "promotion-gate",
        "read-only-map",
        "refresh-state",
        "reliability-diagnostics",
        "register-authority-source",
        "update-authority-source",
        "registry-boundary",
        "reward",
        "reward-memory",
        "semantic-preference",
        "serve-status",
        "shared-goal-alignment",
        "spend-ceiling",
        "uninstall-project",
        "value-connectors",
        "version",
        "worker-bridge",
    }
)


def manpage_top_level_commands() -> frozenset[str]:
    commands = {"commands"}
    for group in COMMAND_GROUPS:
        entries = group.get("commands")
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            command = str(entry.get("command") or "")
            commands.update(
                re.findall(r"(?:^| / )loopx ([a-z0-9][a-z0-9-]*)", command)
            )
    return frozenset(commands)


def _program_name(program: str) -> str:
    name = program.rsplit("/", 1)[-1]
    if name in {"loopx", "cli.py", "__main__.py"}:
        return "loopx"
    if program.endswith("loopx.cli") or " -m loopx.cli" in program:
        return "loopx"
    return program or "loopx"


def top_level_help_requested(argv: list[str]) -> bool:
    if not argv:
        return True
    help_positions = [index for index, value in enumerate(argv) if value in HELP_FLAGS]
    if not help_positions:
        return False
    help_index = help_positions[0]
    index = 0
    while index < help_index:
        value = argv[index]
        if value in GLOBAL_OPTIONS_WITH_VALUE:
            index += 2
            continue
        if value.startswith(GLOBAL_OPTIONS_WITH_EQUALS):
            index += 1
            continue
        return False
    return True


def render_concise_help(
    program: str = "loopx", *, standalone_core: bool = False, workspace_installed: bool = False,
) -> str:
    program = _program_name(program)
    if standalone_core:
        workspace = [
            "  loopx chat                     Open the local Goal Studio workspace.",
            "  loopx worker-bridge --help     Bind and serve an attached host session.",
        ] if workspace_installed else []
        return "\n".join([
            "LoopX keeps long-running agent work moving with durable state and evidence.",
            "", "Usage:", f"  {program} [global options] <command> [command options]",
            "", "Start:",
            '  loopx start-goal --guided --project . --goal-text "<goal>"',
            "                                Start from a goal with your existing model host.",
            "  loopx connect --help           Connect a project and its objective.",
            "  loopx configure-goal --help    Configure its Agent and execution budget.",
            "  loopx todo --help              Create, claim and complete work.",
            "", "Execute and recover:",
            "  loopx turn run-once --help     Execute one task with a selected host and validation.",
            "  loopx turn inspect-journal --help",
            "                                Inspect an original attempt before resuming it.",
            "  loopx status                   Read current work and its next action.",
            *workspace,
            "  loopx doctor --installation-only",
            "                                Check this installation.",
            "  loopx update plan              Inspect the installed split runtime and update path.",
            "", "Global options: --registry PATH   --runtime-root PATH   --format markdown|json   --cli-bin PROGRAM",
            "More: loopx commands; loopx <command> --help", "",
        ])
    return "\n".join(
        [
            "LoopX keeps long-running agent work moving with durable state and evidence.",
            "",
            "Usage:",
            f"  {program} [global options] <command> [command options]",
            "",
            "Start here:",
            "  /loopx                         Ask the agent to inspect LoopX state.",
            f"  /loopx <goal text>             Start or continue a goal. In Codex use {_CODEX_GOAL}.",
            "  loopx doctor                   Check install, PATH, release snapshot, and skills.",
            "  loopx slash-commands --install Refresh host slash-command skill files.",
            "  loopx preset list              Show safe preset start packets.",
            "  loopx domain-pack list         List neutral Standard Loop Packs.",
            "  loopx ready-score --goal-id ID Score install/status/quota readiness.",
            "  loopx start-goal --guided --project . --goal-text \"<goal>\"",
            "                                  Preview the shell fallback for /loopx <goal>.",
            "",
            "Daily operator commands:",
            "  loopx workbench start --with-core",
            "                                  Open LoopX Workbench with local Core.",
            "  loopx status                   Show current goals, gates, and next action.",
            "  loopx diagnose --goal-id ID    Build a compact evidence packet.",
            "  loopx todo --help              Add, claim, complete, update, or archive todos.",
            "  loopx coordination-shadow --help",
            "                                  Inspect, bootstrap, or roll back the default-off file shadow.",
            "  loopx quota should-run         Decide whether the next agent turn should run.",
            "",
            "Run the loop:",
            f"  Codex App      use {_CODEX_GOAL} and let the app set the heartbeat automation.",
            f"  Codex CLI      use {_CODEX_GOAL} in the visible TUI. Setup: loopx codex-cli-bootstrap-message.",
            "  Claude Code    use installed /loopx skills; adapter only for gated native /loop.",
            "  OpenCode       opt into the goal bridge, then use loopx_goal_activate.",
            "  KunlunCode     run loopx-kunluncode connect, then loopx-kunluncode run.",
            "  Other agents   need a CLI/task/automation/loop hook, or run LoopX manually.",
            "",
            "Global options: --registry PATH   --runtime-root PATH   --format markdown|json   --cli-bin PROGRAM",
            "More:",
            "  loopx commands                 Show grouped command reference.",
            "  loopx <command> --help         Show flags for one command.",
            "  man loopx                      Open the installed manual page.",
        ]
    )


def build_command_reference_payload(*, available_commands: Collection[str] | None = None) -> dict[str, Any]:
    groups = COMMAND_GROUPS
    more = ["loopx <command> --help", "man loopx", "docs/guides/getting-started.md#command-reference"]
    if available_commands is not None:
        # Filter display entries against the actual dispatcher, without loading
        # omitted registrars. This is discovery, never execution admission.
        groups = []
        for group in COMMAND_GROUPS:
            entries = group.get("commands")
            if not isinstance(entries, list):
                continue
            commands = []
            for entry in entries:
                if not isinstance(entry, dict) or not isinstance(entry.get("command"), str):
                    continue
                match = re.match(r"loopx ([a-z0-9-]+)(?: |$)", entry["command"])
                if match and match[1] in available_commands:
                    commands.append(entry)
            if commands:
                groups.append({**group, "commands": commands})
        remaining = set(available_commands) - manpage_top_level_commands()
        if remaining:
            groups.append({"title": "Command-specific help", "commands": [
                {"command": f"loopx {name} --help", "purpose": "Show available command options."}
                for name in sorted(remaining)]})
        more = ["loopx <command> --help"]
    return {
        "ok": True,
        "schema_version": "loopx_command_reference_v0",
        "summary": "Grouped LoopX command reference for operators and contributors.",
        "groups": groups,
        "more": more,
        "features": {
            "codex_controller_session_readback": available_commands is None or "turn" in available_commands,
        },
    }


def render_registered_commands_markdown(payload: dict[str, Any]) -> str:
    """List parser-registered command names, including ones the short home page omits."""

    commands = payload.get("commands")
    lines = ["# Registered commands", ""]
    if isinstance(commands, list):
        for name in commands:
            text = str(name).strip()
            if text:
                lines.append(f"- {text}")
    lines.append("")
    return "\n".join(lines)


def render_command_reference_markdown(payload: dict[str, Any]) -> str:
    lines = [
        "# LoopX command reference",
        "",
        str(payload.get("summary") or ""),
        "",
    ]
    groups = payload.get("groups")
    if not isinstance(groups, list):
        groups = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        title = str(group.get("title") or "Commands")
        lines.extend([f"## {title}", ""])
        commands = group.get("commands")
        if not isinstance(commands, list):
            commands = []
        for command in commands:
            if not isinstance(command, dict):
                continue
            name = str(command.get("command") or "").strip()
            purpose = str(command.get("purpose") or "").strip()
            if name and purpose:
                lines.append(f"- `{name}` - {purpose}")
        lines.append("")
    lines.extend(
        [
            "For command-specific flags, run `loopx <command> --help`.",
            "For the manual page, run `man loopx` after installing LoopX.",
            "",
        ]
    )
    return "\n".join(lines)


def _roff_text(value: object) -> str:
    text = str(value).replace("\\", r"\e").replace("-", r"\-")
    if text.startswith((".", "'")):
        return rf"\&{text}"
    return text


def render_manpage(*, version: str = __version__) -> str:
    """Render the CLI manual from the canonical command catalog."""

    lines = [
        f'.TH LOOPX 1 "" "LoopX {_roff_text(version)}" "User Commands"',
        ".SH NAME",
        r"loopx \- control-plane helper for long-running agent work",
        ".SH SYNOPSIS",
        ".B loopx",
        r"[\fB\-\-registry\fR \fIPATH\fR]",
        r"[\fB\-\-runtime\-root\fR \fIPATH\fR]",
        r"[\fB\-\-format\fR \fImarkdown|json\fR]",
        r"[\fB\-\-cli\-bin\fR \fIPROGRAM\fR]",
        r"\fICOMMAND\fR",
        r"[\fIARGS\fR]",
        ".br",
        ".B loopx",
        r"\fICOMMAND\fR",
        r"\fB\-\-help\fR",
        ".br",
        ".B loopx commands",
        ".SH DESCRIPTION",
        "LoopX keeps long-running agent work moving by preserving goals, todos, gates,",
        "quota, and evidence between agent turns.",
        ".PP",
        "The command sections below are generated from the same canonical catalog used by",
        r"\fBloopx commands\fR. Command-specific flags remain available through",
        r"\fBloopx COMMAND \-\-help\fR.",
    ]

    for group in COMMAND_GROUPS:
        title = _roff_text(str(group.get("title") or "Commands").upper())
        lines.append(f".SH {title}")
        commands = group.get("commands")
        if not isinstance(commands, list):
            continue
        for entry in commands:
            if not isinstance(entry, dict):
                continue
            command = str(entry.get("command") or "").strip()
            purpose = str(entry.get("purpose") or "").strip()
            if not command or not purpose:
                continue
            lines.extend(
                [
                    ".TP",
                    rf"\fB{_roff_text(command)}\fR",
                    _roff_text(purpose),
                ]
            )

    lines.extend(
        [
            ".SH MORE",
            ".TP",
            r"\fBloopx COMMAND \-\-help\fR",
            "Show flags for one command.",
            ".TP",
            r"\fBman loopx\fR",
            "Open this installed manual page.",
            ".TP",
            r"\fBdocs/guides/getting\-started.md#command\-reference\fR",
            "Read the longer operator and contributor guide.",
            ".SH INSTALL NOTES",
            "The LoopX local installer writes this manual to",
            r"\fI$HOME/.local/share/man/man1/loopx.1.gz\fR by default and adds",
            r"\fI$HOME/.local/share/man\fR to MANPATH in the selected shell profile.",
            "If the current shell has not reloaded that profile, run:",
            ".PP",
            r"\fBMANPATH=\"$HOME/.local/share/man:${MANPATH:\-}\" man loopx\fR",
            ".SH SEE ALSO",
            ".BR man (1)",
            "",
        ]
    )
    return "\n".join(lines)
