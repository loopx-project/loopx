"""Argument-parser registration for the governed Turn command surface."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path

from ..control_plane.operator_provider import operator_provider_environ
from ..control_plane.quota.turn_envelope import COMPLETE_TURN_HOST_REQUEST_SCHEMA, LOOPX_TURN_HOST_REQUEST_SCHEMA
from ..control_plane.turn_driver.driver import SessionBindingScope, SUPPORTED_ITERATION_CONTEXT_POLICIES
from ..control_plane.turn_driver.host_binding import (
    MANAGED_TURN_HOST,
    resolve_default_turn_host,
)
from ..control_plane.turn_driver.execution_profile import (
    CODEX_CLI_SANDBOXES,
    DEFAULT_CODEX_TURN_SANDBOX,
    OAR_TURN_RUNTIME_CHOICES,
    REASONING_EFFORTS,
)
from .turn_dsh_options import register_dsh_turn_options

# Explicit host choices stay per-command: planning may name any host the Turn
# driver routes, while run-once ships built-in adapters for codex-cli, dsh,
# unified OAR runtimes, and generic-cli.
PLANNED_TURN_HOST_CHOICES = ["codex-cli", "claude-code", "dsh", "oar", "ark-managed-agent", "generic-cli"]
RUN_ONCE_TURN_HOST_CHOICES = ["codex-cli", "dsh", "oar", "ark-managed-agent", "generic-cli"]

AddFormat = Callable[[argparse.ArgumentParser], None]


def turn_cli_execution_mode(host: str, requested: str | None) -> str:
    """Resolve the mode from the selected public host before planning."""
    if requested is None:
        return (
            "isolated-headless"
            if host in (MANAGED_TURN_HOST, "oar", "ark-managed-agent", "generic-cli")
            else "interactive-visible"
        )
    if (requested == "isolated-headless" and host in PLANNED_TURN_HOST_CHOICES
            and host not in RUN_ONCE_TURN_HOST_CHOICES):
        raise ValueError(
            f"Use --execution-mode interactive-visible for {host}. "
            "For isolated-headless execution, select --host generic-cli and "
            "supply a typed --host-adapter-command-json to turn run-once."
        )
    return requested


def register_turn_commands(
    subparsers: argparse._SubParsersAction,
    add_subcommand_format: AddFormat,
) -> None:
    parser = subparsers.add_parser(
        "turn",
        help="Plan, run, or inspect one governed external-host Turn.",
    )
    command_sub = parser.add_subparsers(dest="turn_command", required=True)
    inspect_journal = command_sub.add_parser(
        "inspect-journal",
        help="Inspect one canonical fenced Turn journal without executing effects.",
    )
    add_subcommand_format(inspect_journal)
    inspect_journal.add_argument("--goal-id")
    inspect_journal.add_argument("--agent-id")
    journal_address = inspect_journal.add_mutually_exclusive_group()
    journal_address.add_argument("--turn-key")
    journal_address.add_argument(
        "--turn-instance-id",
        help="Read the original Turn by its exact request identity, even if its reply was lost.",
    )
    inspect_journal.add_argument(
        "--match-codex-controller-session",
        help="Read the exact Turn, or discover it from its original Controller session.",
    )
    inspect_journal.add_argument(
        "--retry-failed-turn",
        action="store_true",
        help=(
            "Evaluate an explicit failed-Turn retry, including any current "
            "Host Session binding check."
        ),
    )
    inspect_journal.add_argument(
        "--watch",
        action="store_true",
        help=(
            "Poll the read-only journal projection and emit one progress event "
            "per changed phase/status until the Turn is terminal. With --format "
            "json, events are newline-delimited JSON."
        ),
    )
    inspect_journal.add_argument(
        "--watch-interval",
        type=float,
        default=1.0,
        help="Seconds between journal reads while --watch is active (default: 1).",
    )

    controller_input = command_sub.add_parser(
        "submit-controller-input", help="Queue one operator input for the original C1 Worker call.",
    )
    add_subcommand_format(controller_input)
    controller_input.add_argument("--goal-id", required=True)
    controller_input.add_argument("--agent-id", required=True)
    controller_input.add_argument("--turn-key", required=True)
    controller_input.add_argument("--match-codex-controller-session", required=True)
    controller_input.add_argument("--worker-sequence", type=int, required=True)
    controller_input.add_argument("--operation-id", required=True)
    controller_input.add_argument("--execute", action="store_true", required=True, help="Queue UTF-8 input from stdin.")

    plan = command_sub.add_parser(
        "plan",
        help="Build one typed read-only host decision without launching or writing.",
    )
    add_subcommand_format(plan)
    resolved_default_host = resolve_default_turn_host(operator_provider_environ())
    _add_turn_decision_arguments(
        plan,
        default_host=resolved_default_host,
        host_choices=list(PLANNED_TURN_HOST_CHOICES),
        default_execution_mode=None,
    )
    plan.add_argument(
        "--include-transaction-detail",
        action="store_true",
        help="Include session binding, registered host capabilities, and transaction receipt planning detail.",
    )
    plan.add_argument("--limit", type=int, default=5)

    managed_step = command_sub.add_parser(
        "managed-step",
        help=(
            "Decide one bounded same-Turn continuation for a failed Turn "
            "without executing it."
        ),
        description=(
            "Read one canonical Turn journal, rebuild its validated receipt, "
            "and ask the pure Turn Loop Controller for a disposition against "
            "the current decision. Grants no execution authority: it never "
            "launches a host, writes state, or spends quota. The Turn journal "
            "remains the authority for the attempt count and retry budget."
        ),
    )
    add_subcommand_format(managed_step)
    # A managed step decides a bounded headless continuation for a Turn that
    # already failed, so it selects from the shipped run-once hosts and never
    # plans a visible interactive mode.
    _add_turn_decision_arguments(
        managed_step,
        default_host=resolved_default_host,
        host_choices=list(RUN_ONCE_TURN_HOST_CHOICES),
        execution_mode_choices=["isolated-headless"],
        default_execution_mode="isolated-headless",
        allow_todo_selection=False,
    )
    managed_step.add_argument(
        "--turn-key",
        required=True,
        help="Exact sha256 Turn key of the failed Turn to decide about.",
    )
    managed_step.add_argument(
        "--observed-attempt",
        type=int,
        help=(
            "Caller's observed attempt count, reconciled against the Turn "
            "journal. A disagreement is refused rather than adopted."
        ),
    )
    managed_step.add_argument(
        "--observed-max-attempts",
        type=int,
        help=(
            "Caller's observed retry ceiling, reconciled against the Turn "
            "journal retry policy."
        ),
    )
    managed_step.add_argument("--limit", type=int, default=5)

    run_once = command_sub.add_parser(
        "run-once",
        help="Preview or execute one governed Turn.",
        usage="%(prog)s --goal-id GOAL_ID --agent-id AGENT_ID --project PROJECT [options]",
        description=(
            "Preview a governed Turn for the selected Goal and Agent. "
            "Add --execute to invoke the host and settle a validated result."
        ),
        epilog=(
            "To recover an original Turn's Journal, use its recorded Turn key or instance ID. "
            "Only eligible interrupted host sessions resume; for agent-scoped terminal startup "
            "or missing-session failures, repair the host or pass --iteration-context fresh. "
            "The generic CLI host takes a typed adapter command, and the independent validator "
            "receives the normalized result on standard input."
        ),
    )
    add_subcommand_format(run_once)
    selection = run_once.add_argument_group("Turn and host")
    context = run_once.add_argument_group("Context and Controller roles")
    validation = run_once.add_argument_group("Permissions and validation")
    recovery = run_once.add_argument_group("Recovery and orchestration")
    adapters = run_once.add_argument_group("Host adapter configuration")
    _add_turn_decision_arguments(
        run_once,
        default_host=resolved_default_host,
        host_choices=list(RUN_ONCE_TURN_HOST_CHOICES),
        execution_mode_choices=["isolated-headless"],
        selection_group=selection,
        context_group=context,
        recovery_group=recovery,
        adapters_group=adapters,
        default_execution_mode="isolated-headless",
        default_iteration_context=None,
    )
    selection.add_argument("--project", required=True)
    recovery.add_argument(
        "--delegation-context-json",
        help="Host locator for an existing delegation operation; original work is verified and captured, never an execution grant.",
    )
    recovery.add_argument(
        "--automation-id",
        help="Stable automation identity for an automation-scoped execution interval.",
    )
    recovery.add_argument(
        "--manual-interval-bypass-reason",
        help="Explicit manual intent; bypass only the interval and record this start.",
    )
    run_once.add_argument(
        "--spend-ceiling-guard",
        action="store_true",
        default=False,
        help=(
            "Opt this Turn into the managed spend-ceiling admission gate. "
            "Inactive by default; a hard rule also needs an explicit "
            "provider-enforced launch bound."
        ),
    )
    run_once.add_argument(
        "--spend-estimate-amount",
        type=float,
        default=None,
        help=(
            "Operator spend estimate, in the rule's unit. Advisory only: soft "
            "mode keeps using it as a hint, and it never satisfies a hard "
            "ceiling, which needs the Host launcher's executable bound."
        ),
    )
    run_once.add_argument(
        "--spend-estimate-unit",
        choices=["tokens", "usd"],
        default=None,
        help="Unit of --spend-estimate-amount.",
    )
    adapters.add_argument(
        "--host-hard-token-budget",
        type=int,
        default=None,
        help=(
            "Per-Turn token cap the chosen generic-cli adapter must enforce. "
            "Requires --spend-ceiling-guard: without the managed gate no "
            "bound reaches the Host, so the Turn is refused before launch. "
            "With the gate, LoopX writes the bound into this Turn's host "
            "request and requires the adapter to read it back before the "
            "result is accepted. Only --host generic-cli exposes this bound "
            "today."
        ),
    )
    adapters.add_argument(
        "--host-command-json",
        "--host-adapter-command-json",
        dest="host_command_json",
        help=(
            "JSON argv array for a typed generic host adapter. The adapter reads "
            "the Turn request from stdin and emits one result JSON object; shell "
            "parsing is never used. Omit this on journal recovery that needs no "
            "new host invocation."
        ),
    )
    adapters.add_argument(
        "--host-adapter-request-schema",
        choices=[LOOPX_TURN_HOST_REQUEST_SCHEMA, COMPLETE_TURN_HOST_REQUEST_SCHEMA],
        help="Request schema supported by the generic CLI adapter. Required for a v1 Host invocation.",
    )
    adapters.add_argument(
        "--host-recovery-command-json",
        help=(
            "Trusted generic-cli argv prefix for read-only receipt lookup. LoopX appends "
            "the original Turn key and sends the captured request on stdin. Supply the same "
            "prefix at dispatch and explicit resume, with an independent validation command."
        ),
    )
    validation_source = validation.add_mutually_exclusive_group()
    validation_source.add_argument(
        "--validation-command-json",
        help=(
            "Trusted JSON argv array for independent task/postcondition validation. "
            "The normalized host result is provided on stdin; shell parsing is never used."
        ),
    )
    validation_source.add_argument(
        "--validation-from-task", action="store_true",
        help="Use the selected Todo's existing independent executable for a scoped Codex role Turn.",
    )
    context.add_argument(
        "--expect-role-launch-fingerprint",
        help="When executing a fresh reviewed role launch, require the same exact preview.",
    )
    validation.add_argument(
        "--validation-command-scope",
        choices=["all", "selected_todo"],
        default="all",
        help=(
            "When --validation-command-json applies: all (default, including "
            "Todo-less governance replans) or selected_todo (skip Todo-less "
            "governance replans without reflection)."
        ),
    )
    validation.add_argument(
        "--validation-timeout-seconds",
        type=float,
        default=30.0,
        help="Timeout for the independent validation command.",
    )
    validation.add_argument(
        "--validation-failure-kind",
        choices=["repair_required", "replan_required"],
        default="repair_required",
        help="Typed recovery disposition when the independent validator rejects the result.",
    )
    adapters.add_argument(
        "--codex-bin",
        default="codex",
        help="Codex CLI executable used by the built-in codex-cli host.",
    )
    adapters.add_argument(
        "--oar-executable",
        help="Optional explicit CLI executable path passed to the selected OAR runtime.",
    )
    validation.add_argument(
        "--oar-sandbox",
        choices=CODEX_CLI_SANDBOXES,
        default="workspace-write",
        help=(
            "Permission posture enforced by LoopX session policy for --host oar "
            "(default: workspace-write). danger-full-access explicitly authorizes "
            "unrestricted_explicit for runtimes without verified native sandbox "
            "enforcement; callers must provide their own isolation."
        ),
    )
    adapters.add_argument("--codex-model")
    adapters.add_argument(
        "--codex-operation-tools",
        action="store_true",
        help="Opt in to the owned app-server operation transport for this admitted codex-cli Turn. Reuses the original Todo/session; does not authenticate an attached Desktop or grant domain effects.",
    )
    recovery.add_argument(
        "--confirmed-operation-id",
        "--codex-confirmed-operation-id",
        dest="codex_confirmed_operation_id",
        help="Internal exact-operation resume fence for an operator-granted callback continuation. Requires operation tools; does not authenticate a caller or permit a domain effect.",
    )
    recovery.add_argument(
        "--operation-source-route-json",
        "--codex-operation-source-route-json",
        dest="codex_operation_source_route_json",
        type=json.loads,
        help="Registered return audience {host_surface,thread_id} for operation proposals. Required when this Agent has several source routes; not executor authentication or execution permission.",
    )
    recovery.add_argument(
        "--operation-request-file",
        help="Operator-frozen operation request file. Requires its SHA-256 and an owned operation transport; the model receives only an invocation-bound locator. Not approval or execution permission.",
    )
    recovery.add_argument(
        "--operation-request-sha256",
        help="Exact lowercase SHA-256 of --operation-request-file bytes; rechecked after native call authentication before canonical prepare.",
    )
    adapters.add_argument(
        "--codex-reasoning-effort",
        choices=list(REASONING_EFFORTS),
        help=(
            "Reasoning effort for the independent Codex CLI Turn. This is an "
            "operator-bound independent Agent profile, not the native child-agent "
            "model preference."
        ),
    )
    validation.add_argument(
        "--codex-sandbox",
        choices=CODEX_CLI_SANDBOXES,
        help=(
            f"Codex CLI permissions for selection and work (new ordinary Turns default to {DEFAULT_CODEX_TURN_SANDBOX}). "
            "An existing read-only agent binding stays read-only when omitted. "
            "Operation tools default to read-only. Use danger-full-access only with independent isolation."
        ),
    )
    adapters.add_argument(
        "--codex-mcp-server-json",
        type=json.loads,
        help=(
            "Trusted codex_stdio_mcp_server_v0 JSON for one invocation-scoped "
            "stdio MCP server. The command is passed to fresh and resumed Codex "
            "sessions without modifying user configuration."
        ),
    )
    register_dsh_turn_options(run_once)
    selection.add_argument("--timeout-seconds", type=float, default=None,
                          help="Optional execution deadline; by default wait for host completion or cancellation.")
    recovery.add_argument(
        "--retry-failed-turn",
        action="store_true",
        help=(
            "Retry a failed transaction from its last side-effect-safe phase. "
            "Use --resume-turn-key with the original key to avoid planning a new Turn."
        ),
    )
    resume = recovery.add_mutually_exclusive_group()
    resume.add_argument(
        "--resume-turn-key",
        help="Resume the exact journaled transaction without recomputing its plan.",
    )
    resume.add_argument(
        "--resume-turn-instance-id",
        help="After a lost reply, resume only the unique original journal for this Goal, Agent and Turn instance.",
    )
    recovery.add_argument(
        "--no-global-sync",
        action="store_true",
        help="Keep disposable fixture writeback out of the shared global registry.",
    )
    selection.add_argument(
        "--execute",
        action="store_true",
        help="Invoke the host and commit validated writeback/quota effects.",
    )
    context.add_argument(
        "--codex-controller-worker-preview",
        type=Path,
        metavar="WORKSPACE_SUBDIR",
        help="Preview two native roles in a scoped project subdirectory. Starts fresh unless a predecessor Turn is selected.",
    )
    context.add_argument(
        "--codex-controller-worker-continue-from", metavar="TURN_KEY",
        help="Admit a new preview Turn using the verified role sessions of this committed Turn.",
    )
    context.add_argument(
        "--codex-controller-input", action="store_true",
        help="Allow one bounded operator exchange in this original Controller session.",
    )
    context.add_argument(
        "--epoch-prefetch-json",
        type=json.loads,
        default=None,
        help="Opt-in Stage-then-Swap EpochReset prefetch configuration JSON (default-off).",
    )
    context.add_argument(
        "--quiet-turn",
        action="store_true",
        help="Opt-in Quiet-Turn zero-tax skip metadata evaluation when Turn state is unchanged (default-off).",
    )
    context.add_argument(
        "--semantic-unit-fold-json",
        type=json.loads,
        default=None,
        help="Opt-in Todo semantic-unit fold & prefetch policy JSON (default-off).",
    )
    selection.add_argument("--limit", type=int, default=5)


def _add_turn_decision_arguments(
    parser: argparse.ArgumentParser,
    *,
    default_host: str,
    host_choices: list[str] | None = None,
    execution_mode_choices: list[str] | None = None,
    default_execution_mode: str | None = "interactive-visible",
    default_iteration_context: str | None = "resume",
    allow_todo_selection: bool = True,
    selection_group: argparse._ArgumentGroup | None = None,
    context_group: argparse._ArgumentGroup | None = None,
    recovery_group: argparse._ArgumentGroup | None = None,
    adapters_group: argparse._ArgumentGroup | None = None,
) -> None:
    selection = selection_group if selection_group is not None else parser
    context = context_group if context_group is not None else parser
    recovery = recovery_group if recovery_group is not None else parser
    adapters = adapters_group if adapters_group is not None else parser
    selection.add_argument("--goal-id", required=True)
    selection.add_argument("--agent-id", required=True)
    selection.add_argument(
        "--host",
        choices=host_choices or ["codex-cli", "claude-code", "oar", "ark-managed-agent", "generic-cli"],
        default=default_host,
    )
    adapters.add_argument(
        "--ark-ma-agent-id",
        help="Ark Managed Agent ID to execute when --host ark-managed-agent is selected.",
    )
    adapters.add_argument(
        "--ark-ma-environment-id",
        help="Optional Ark Managed Agent environment ID.",
    )
    adapters.add_argument(
        "--ark-ma-env",
        help="Optional Ark Managed Agent control-plane environment token.",
    )
    adapters.add_argument(
        "--ark-ma-profile",
        help="Optional managed-agent CLI profile name for --host ark-managed-agent.",
    )
    adapters.add_argument(
        "--ark-ma-base-url",
        help="Optional Ark Managed Agent data-plane base URL.",
    )
    adapters.add_argument(
        "--ark-ma-vault-id",
        action="append",
        default=[],
        help="Optional Ark MA credential vault ID (repeatable).",
    )
    adapters.add_argument(
        "--ark-ma-cli",
        help="Managed-agent CLI executable name/path for --host ark-managed-agent (or LOOPX_ARK_MA_CLI).",
    )
    selection.add_argument(
        "--oar-runtime",
        choices=list(OAR_TURN_RUNTIME_CHOICES),
        help="OAR built-in runtime ID to execute when --host oar is selected.",
    )
    selection.add_argument(
        "--oar-model",
        help="Optional explicit model identifier passed to the selected OAR runtime.",
    )
    selection.add_argument(
        "--oar-reasoning-effort",
        choices=list(REASONING_EFFORTS),
        help="Optional reasoning effort passed to the selected OAR runtime.",
    )
    selection.add_argument(
        "--execution-mode",
        choices=execution_mode_choices or ["interactive-visible", "isolated-headless"],
        default=default_execution_mode,
    )
    recovery.add_argument(
        "--scheduler-owner",
        choices=["host_automation", "agent_cli_loop", "outer_controller", "none"],
        help=(
            "Cadence owner; defaults to outer_controller for generic-cli and "
            "agent_cli_loop otherwise."
        ),
    )
    if allow_todo_selection:
        selection.add_argument(
            "--todo-id",
            help="Select this currently eligible Todo through the existing quota owner; never fall back to another task.",
        )
    recovery.add_argument(
        "--turn-instance-id",
        help=(
            "Caller-stable public-safe identity for one logical Turn. Reusing the "
            "same id replays idempotently; use a new id for a new Turn with the "
            "same semantic action."
        ),
    )
    context.add_argument(
        "--iteration-context",
        choices=sorted(SUPPORTED_ITERATION_CONTEXT_POLICIES),
        default=default_iteration_context,
        help=(
            "Host context policy for this iteration. fresh starts a clean "
            "session even when a compatible prior session exists; "
            "resume continues an eligible recorded session (terminal startup "
            "or missing agent-scoped sessions require host repair or explicit fresh)."
        ),
    )
    context.add_argument(
        "--session-scope",
        choices=[scope.value for scope in SessionBindingScope],
        default=SessionBindingScope.AGENT.value,
        help="Codex exec conversation binding: todo isolates each Todo; agent continues across Todos in the same Goal/Agent. Turn authority and settlement stay Todo-scoped.",
    )
    recovery.add_argument(
        "--resume-goal-id",
        help="Goal identity bound to an available opaque host session.",
    )
    recovery.add_argument(
        "--resume-agent-id",
        help="Agent identity bound to an available opaque host session.",
    )
    recovery.add_argument(
        "--resume-todo-id",
        help="Todo identity bound to an available opaque host session.",
    )
    selection.add_argument(
        "--available-capability",
        dest="available_capabilities",
        action="append",
    )
    context.add_argument(
        "--context-strategy-mode",
        choices=["off", "auto"],
        default=None,
        help=(
            "Opt-in autonomous context working-set strategy mode (default off; "
            "auto piggybacks KeepRaw / FoldToReceipt / EpochReset proposals onto "
            "continuation/settlement Turns with HostCapabilities and Core gates)."
        ),
    )
    context.add_argument(
        "--context-strategy-json",
        type=json.loads,
        default=None,
        help="Optional context-strategy threshold and policy parameters JSON (default-off).",
    )
    context.add_argument(
        "--fold-mode",
        choices=["off", "high_watermark"],
        default=None,
        help=(
            "Opt-in Todo semantic-unit fold mode (default off; high_watermark "
            "activates shared FoldAndPrefetch settlement folding across all hosts, "
            "overriding Goal policy.turn_execution.fold_mode when explicit)."
        ),
    )
    research_mode_group = context.add_mutually_exclusive_group()
    research_mode_group.add_argument(
        "--research-mode",
        dest="research_mode",
        action="store_true",
        default=None,
        help=(
            "Opt-in 5-stage H2 research mode (checkpoint-ratchet probe, multi-file "
            "Git tree restore, automatic clean-session fork, and bounded dead_end_ledger "
            "injection). Uses Goal policy or --research-mode-json parameters."
        ),
    )
    research_mode_group.add_argument(
        "--no-research-mode",
        dest="research_mode",
        action="store_false",
        help="Explicitly disable H2 research mode, overriding Goal policy.",
    )
    context.add_argument(
        "--research-mode-json",
        type=json.loads,
        default=None,
        help=(
            "Opt-in 5-stage H2 research-mode JSON configuration (profiles_path or "
            "inline authoritative/proxy profile, shell=False eval_cmd argv, "
            "eval_timeout_seconds, node_id, min_stall_steps, theoretical_bound, "
            "settle_trigger; default-off)."
        ),
    )
