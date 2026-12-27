"""Argument registration for the Lark event inbox CLI."""
from __future__ import annotations

import argparse
from collections.abc import Callable


def register_lark_inbox_commands(
    subparsers: argparse._SubParsersAction,
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    parser = subparsers.add_parser(
        "lark-inbox",
        help="Inspect and acknowledge a host-collected local Lark event inbox.",
    )
    sub = parser.add_subparsers(dest="lark_inbox_command", required=True)
    drain = sub.add_parser(
        "drain",
        help="Return bounded unprocessed local-private events without acknowledging them.",
    )
    add_subcommand_format(drain)
    drain.add_argument("--project")
    drain.add_argument("--config")
    drain.add_argument("--goal-id")
    drain.add_argument("--agent-id")
    drain.add_argument("--limit", type=int, default=20)
    drain.add_argument("--expect-material-page", metavar="REF",
                       help="Read only the material review page bound by the current quota decision.")
    lookup = sub.add_parser("material-read", help="Read the disposition of one captured message.")
    add_subcommand_format(lookup)
    lookup.add_argument("--project")
    lookup.add_argument("--config")
    lookup.add_argument("--goal-id")
    lookup.add_argument("--agent-id")
    lookup.add_argument("--message-id", required=True)
    lookup.add_argument("--route-key", help="Limit the lookup to this collector route.")
    verify = sub.add_parser("material-verify", help="Verify receipts and ACKs for the original JSON drain on stdin.")
    add_subcommand_format(verify)
    verify.add_argument("--project")
    verify.add_argument("--config")
    verify.add_argument("--goal-id")
    verify.add_argument("--agent-id")
    verify.add_argument("--expect-material-page", metavar="REF", required=True)
    ack = sub.add_parser(
        "ack",
        help="Acknowledge events only after their actionable feedback is written back.",
    )
    add_subcommand_format(ack)
    ack.add_argument("--project")
    ack.add_argument("--config")
    ack.add_argument("--goal-id")
    ack.add_argument("--agent-id")
    ack.add_argument("--message-id", action="append", required=True)
    ack.add_argument("--execute", action="store_true")
    material_review = sub.add_parser(
        "material-review",
        help=(
            "Settle one unaddressed message or attachment with a committed "
            "effect receipt or an explicit no-follow-up rationale."
        ),
    )
    add_subcommand_format(material_review)
    material_review.add_argument("--project")
    material_review.add_argument("--config")
    material_review.add_argument("--goal-id")
    material_review.add_argument("--agent-id")
    material_review.add_argument("--message-id", required=True)
    disposition = material_review.add_mutually_exclusive_group(required=True)
    disposition.add_argument("--effect-receipt-json")
    disposition.add_argument("--no-follow-up")
    material_review.add_argument("--execute", action="store_true")
    reply = sub.add_parser(
        "reply",
        help=(
            "Reply once in the source thread with the inbox-configured bot profile; "
            "never falls back to the default app."
        ),
    )
    add_subcommand_format(reply)
    reply.add_argument("--project")
    reply.add_argument("--config")
    reply.add_argument("--goal-id")
    reply.add_argument("--agent-id")
    reply.add_argument("--message-id", required=True)
    reply.add_argument("--text", required=True)
    reply.add_argument(
        "--provider-preflight",
        action="store_true",
        help="Run identity, membership, and provider dry-run checks without sending.",
    )
    reply.add_argument("--execute", action="store_true")
    send = sub.add_parser(
        "send",
        help=(
            "Send one verified chat-root message with the inbox-configured bot; "
            "structured mentions must match provider readback exactly."
        ),
    )
    add_subcommand_format(send)
    send.add_argument("--project")
    send.add_argument("--config")
    send.add_argument("--goal-id")
    send.add_argument("--agent-id")
    send.add_argument("--route-key")
    send.add_argument("--text", required=True)
    send.add_argument(
        "--provider-preflight",
        action="store_true",
        help="Run identity, membership, mention, and provider dry-run checks.",
    )
    send.add_argument("--execute", action="store_true")
    for outbound in (send, reply):
        outbound.add_argument(
            "--content-format",
            choices=("text", "markdown"),
            default=None,
            help=(
                "Outbound Lark message format (defaults to reply.default_content_format in inbox config, "
                "or text when unset to preserve legacy provider idempotency keys across CLI upgrades; "
                "pass markdown for Lark post rendering, falling back to text when mentions require plain text)."
            ),
        )
        outbound.add_argument(
            "--message-purpose",
            choices=("unspecified", "help", "progress", "urgent"),
            default="unspecified",
            help="Context for opt-in guidance recall, not send authority.",
        )
        outbound.add_argument(
            "--reviewed-guidance-digest",
            help="Agent acknowledgement of the exact current pre-send guidance digest; not user approval.",
        )
    processing = sub.add_parser(
        "processing",
        help=(
            "Mark one captured message as actively processing and replace its "
            "received reaction when configured."
        ),
    )
    add_subcommand_format(processing)
    processing.add_argument("--project")
    processing.add_argument("--config")
    processing.add_argument("--goal-id")
    processing.add_argument("--agent-id")
    processing.add_argument("--message-id", required=True)
    processing.add_argument("--execute", action="store_true")
    reaction_complete = sub.add_parser(
        "reaction-complete",
        help="Remove bot-owned lifecycle reactions for one captured message.",
    )
    add_subcommand_format(reaction_complete)
    reaction_complete.add_argument("--project")
    reaction_complete.add_argument("--config")
    reaction_complete.add_argument("--goal-id")
    reaction_complete.add_argument("--agent-id")
    reaction_complete.add_argument("--message-id", required=True)
    reaction_complete.add_argument("--execute", action="store_true")
    ingest = sub.add_parser(
        "ingest",
        help=(
            "Persist canonical compact events from stdin JSON/NDJSON for host "
            "collection or bounded history reconciliation."
        ),
    )
    add_subcommand_format(ingest)
    ingest.add_argument("--project")
    ingest.add_argument("--config")
    ingest.add_argument("--goal-id")
    ingest.add_argument("--agent-id")
    ingest.add_argument("--execute", action="store_true")
    history_catch_up = sub.add_parser(
        "history-catch-up",
        help=(
            "Read one bounded group-history page into the configured route inbox; "
            "preview by default and commit the inbox plus private cursor with --execute."
        ),
    )
    add_subcommand_format(history_catch_up)
    history_catch_up.add_argument("--project")
    history_catch_up.add_argument("--config")
    history_catch_up.add_argument("--goal-id")
    history_catch_up.add_argument("--agent-id")
    history_catch_up.add_argument("--route-key", required=True)
    source = history_catch_up.add_mutually_exclusive_group(required=True)
    source.add_argument("--start")
    source.add_argument(
        "--root-message-id",
        help="Revisit a retained topic root on this route for late replies, using a separate cursor.",
    )
    history_catch_up.add_argument("--page-size", type=int, default=50)
    history_catch_up.add_argument("--lark-cli-executable", default="lark-cli")
    history_catch_up.add_argument("--node-executable")
    history_catch_up.add_argument("--execute", action="store_true")
    collector_plan = sub.add_parser(
        "collector-plan",
        help="Validate a local-private collector config and preview host setup.",
    )
    add_subcommand_format(collector_plan)
    collector_plan.add_argument("--project", default=".")
    collector_plan.add_argument("--config", required=True)
    collector_install = sub.add_parser(
        "collector-install",
        help="Preview or explicitly install the configured launchd/systemd collector.",
    )
    add_subcommand_format(collector_install)
    collector_install.add_argument("--project", default=".")
    collector_install.add_argument("--config", required=True)
    collector_install.add_argument("--execute", action="store_true")
    collector_route = sub.add_parser(
        "collector-route-reconcile",
        help=(
            "Plan or atomically add one collector route; receipts redact chat and "
            "local inbox bindings."
        ),
    )
    add_subcommand_format(collector_route)
    collector_route.add_argument("--project", default=".")
    collector_route.add_argument("--config", required=True)
    collector_route.add_argument("--route-key", required=True)
    collector_route.add_argument("--chat-id", required=True)
    collector_route.add_argument("--event-inbox-config", required=True)
    collector_route.add_argument("--execute", action="store_true")
    collector_route.add_argument(
        "--sync-registry-binding",
        action="store_true",
        help=(
            "Atomically refresh matching previously-verified lark_event_inboxes "
            "config_digest entries in --registry after updating the collector config."
        ),
    )
    collector_route.add_argument(
        "--goal-id",
        default=None,
        help="Optional Goal id to narrow --sync-registry-binding.",
    )
    collector_status = sub.add_parser(
        "collector-status",
        help="Inspect collector installation, supervisor state, and event evidence.",
    )
    add_subcommand_format(collector_status)
    collector_status.add_argument("--project", default=".")
    collector_status.add_argument("--config", required=True)
    collector_status.add_argument("--probe-event-bus", action="store_true")
    collector_run = sub.add_parser("collector-run", help=argparse.SUPPRESS)
    add_subcommand_format(collector_run)
    collector_run.add_argument("--project", required=True)
    collector_run.add_argument("--config", required=True)
    collector_run.add_argument("--lark-cli-executable", required=True)
    collector_run.add_argument("--node-executable")
    speak_status = sub.add_parser(
        "speak-status",
        help="Inspect per-chat speak policies and pending Speak-Grant requests for joined Lark groups.",
    )
    add_subcommand_format(speak_status)
    speak_status.add_argument("--project", default=".")
    speak_status.add_argument("--config", required=True)
    speak_request = sub.add_parser(
        "speak-request",
        help="Preview or submit a strong (@Bot) or weak (proactive ambient) Speak-Grant request.",
    )
    add_subcommand_format(speak_request)
    speak_request.add_argument("--project", default=".")
    speak_request.add_argument("--config", required=True)
    speak_request.add_argument("--chat-id", required=True)
    speak_request.add_argument(
        "--trigger-kind",
        choices=("mention_in_observe_only_chat", "proactive_ambient_intervention"),
        default="proactive_ambient_intervention",
    )
    speak_request.add_argument("--message-id")
    speak_request.add_argument("--sender-id")
    speak_request.add_argument("--intent", default="")
    speak_request.add_argument("--preview", default="")
    speak_request.add_argument(
        "--reopen",
        action="store_true",
        help="Open a new generation request_id if an identical request was already decided.",
    )
    speak_request.add_argument("--execute", action="store_true")
    speak_decide = sub.add_parser(
        "speak-decide",
        help="Preview or apply an Owner Speak-Grant decision without restarting ingress.",
    )
    add_subcommand_format(speak_decide)
    speak_decide.add_argument("--project", default=".")
    speak_decide.add_argument("--config", required=True)
    speak_decide.add_argument("--request-id")
    speak_decide.add_argument("--chat-id")
    speak_decide.add_argument(
        "--decision",
        required=True,
        choices=(
            "approve_once",
            "grant_reply_on_mention",
            "grant_full_participant",
            "set_read_only_alert",
            "deny",
        ),
    )
    speak_decide.add_argument("--actor-id")
    speak_decide.add_argument("--execute", action="store_true")
    speak_reg = sub.add_parser(
        "speak-register-created",
        help="Fast-track register an Agent-created collaboration group as reply_on_mention.",
    )
    add_subcommand_format(speak_reg)
    speak_reg.add_argument("--project", default=".")
    speak_reg.add_argument("--config", required=True)
    speak_reg.add_argument("--chat-id", required=True)
    speak_reg.add_argument("--agent-id", required=True)
    speak_reg.add_argument("--reason")
    speak_reg.add_argument("--execute", action="store_true")
    speak_cards = sub.add_parser(
        "speak-cards",
        help="Render Lark Interactive Approval Cards for pending Speak-Grant requests.",
    )
    add_subcommand_format(speak_cards)
    speak_cards.add_argument("--project", default=".")
    speak_cards.add_argument("--config", required=True)
    speak_cards.add_argument("--only-unnotified", action="store_true")
    speak_cards.add_argument("--execute", action="store_true")
    card_templates = sub.add_parser(
        "card-templates",
        help="List, describe, or render built-in preset Lark interactive card templates.",
    )
    add_subcommand_format(card_templates)
    card_templates.add_argument(
        "card_template_action",
        choices=("list", "describe", "render"),
        help="Preset card template catalog action.",
    )
    card_templates.add_argument(
        "--template",
        help="Preset template id (required for describe and render).",
    )
    card_templates.add_argument(
        "--include-examples",
        action="store_true",
        help="Include example payloads when listing preset templates.",
    )
    card_templates.add_argument(
        "--payload-file",
        help="Path to a JSON payload file for rendering (use '-' to read stdin).",
    )
    card_templates.add_argument(
        "--payload-json",
        help="Inline JSON payload object for rendering.",
    )
    card_templates.add_argument(
        "--out",
        help="Optional file path to write the rendered Feishu card JSON.",
    )
