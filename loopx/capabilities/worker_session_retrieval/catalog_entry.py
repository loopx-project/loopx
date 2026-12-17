"""Capability catalog declaration for `worker-session-retrieval` (RFC v0 Milestone M0)."""

from __future__ import annotations

from typing import Any

from .contract import (
    WORKER_SESSION_RETRIEVAL_CAPABILITY_ID,
    WORKER_SESSION_RETRIEVAL_CONTEXT_SCHEMA_VERSION,
    WORKER_SESSION_RETRIEVAL_PACKET_SCHEMA_VERSION,
    WORKER_SESSION_RETRIEVAL_RECEIPT_SCHEMA_VERSION,
    WORKER_SESSION_SCOPE_SCHEMA_VERSION,
)

_README = "loopx/capabilities/worker_session_retrieval/README.md"
_RFC = "docs/architecture/rfcs/worker-session-retrieval-v0.md"

WORKER_SESSION_RETRIEVAL_CATALOG_ENTRY: dict[str, Any] = {
    "id": WORKER_SESSION_RETRIEVAL_CAPABILITY_ID,
    "origin": "builtin",
    "visibility": "public",
    "provider_id": "loopx-core",
    "documentation": {
        "source_root": "loopx/capabilities/worker_session_retrieval",
        "site_root": "capabilities/worker-session-retrieval",
        "canonical": "README.md",
    },
    "title": "Provider-neutral worker session retrieval",
    "status": "experimental",
    "default_enabled": False,
    "real_world_anchor": (
        "bounded, redacted diagnostic inspection of delegated worker sessions without workspace forking"
    ),
    "user_value": (
        "Locate verified worker session bindings and pull bounded, redacted timeline, "
        "search, and event slices without mutating LoopX state or spending quota."
    ),
    "entry_command": (
        "loopx worker-session-retrieval locate --goal-id <goal-id> "
        "--caller-agent-id <caller-agent-id> --target-agent-id <worker-agent-id> --format json"
    ),
    "commands": [
        {
            "command": (
                "loopx worker-session-retrieval locate --goal-id <goal-id> "
                "--caller-agent-id <caller-agent-id> --target-agent-id <worker-agent-id> --format json"
            ),
            "purpose": "Preview scope and handle validation for worker binding discovery with zero provider calls.",
            "write_boundary": "preview-only scope validation; provider_call_count=0, no state write or quota spend",
        },
        {
            "command": (
                "loopx worker-session-retrieval locate --goal-id <goal-id> "
                "--caller-agent-id <caller-agent-id> --target-agent-id <worker-agent-id> --execute --format json"
            ),
            "purpose": "Resolve verified work bindings, session generation, and coverage uncertainty before reading snippets.",
            "write_boundary": "read-only provider query + transient content-free receipt; no LoopX state write or quota spend",
        },
        {
            "command": (
                "loopx worker-session-retrieval timeline --goal-id <goal-id> "
                "--caller-agent-id <caller-agent-id> --binding-ref <binding-ref> --limit 20 --execute --format json"
            ),
            "purpose": "Inspect the turn/event skeleton and retry-collapsed status items for a locate-verified binding.",
            "write_boundary": "read-only provider query pinned to binding_ref; advisory_only=true, writes_loopx_state=false",
        },
        {
            "command": (
                "loopx worker-session-retrieval search --goal-id <goal-id> "
                "--caller-agent-id <caller-agent-id> --binding-ref <binding-ref> --query <text> --limit 10 --execute --format json"
            ),
            "purpose": "Search bounded, redacted snippets within a verified worker binding under strict per-hit and total budgets.",
            "write_boundary": "read-only provider query; <=420 chars/hit, <=3400 chars/search, credentials and local paths stripped",
        },
        {
            "command": (
                "loopx worker-session-retrieval read-slice --goal-id <goal-id> "
                "--caller-agent-id <caller-agent-id> --binding-ref <binding-ref> --event-ref <event-ref> --offset 0 --max-chars 2000 --execute --format json"
            ),
            "purpose": "Read one deterministically paged, redacted window from a located worker event.",
            "write_boundary": "read-only provider query; capped at 8000 chars with binding-fenced continuation cursor",
        },
    ],
    "implemented_protocols": [
        {
            "schema_version": WORKER_SESSION_SCOPE_SCHEMA_VERSION,
            "module": "loopx.capabilities.worker_session_retrieval.contract",
            "doc": _README,
        },
        {
            "schema_version": WORKER_SESSION_RETRIEVAL_CONTEXT_SCHEMA_VERSION,
            "module": "loopx.capabilities.worker_session_retrieval.contract",
            "doc": _README,
        },
        {
            "schema_version": WORKER_SESSION_RETRIEVAL_RECEIPT_SCHEMA_VERSION,
            "module": "loopx.capabilities.worker_session_retrieval.contract",
            "doc": _README,
        },
        {
            "schema_version": WORKER_SESSION_RETRIEVAL_PACKET_SCHEMA_VERSION,
            "module": "loopx.capabilities.worker_session_retrieval.contract",
            "doc": _README,
        },
    ],
    "smokes": [
        "python3 examples/worker-session-retrieval-smoke.py",
        "python3 -m pytest tests/capabilities/test_worker_session_retrieval.py -q",
    ],
    "docs": [_README, _RFC],
    "boundaries": [
        "Default-off and preview-first: calls without `--execute` validate scope and return `status=preview`, `reason_code=preview_only`, `provider_call_count=0`.",
        "Scope, handle, and continuation-cursor validation fails closed (`status=scope_rejected`) before invoking any provider.",
        "Locate-before-read reports `multiple_bindings`, `target_not_found`, and `target_unreadable` explicitly without timestamp guessing.",
        "Provider unavailability or timeout fails open (`status=degraded` or `provider_unavailable`, `spends_quota=false`, no user gate).",
        "Retrieved content is strictly transient and advisory (`advisory_only=true`, `grants_new_action_authority=false`, `replaces_independent_validator=false`, `writes_loopx_state=false`).",
        "Public receipts (`worker_session_retrieval_receipt_v0`) carry only opaque handles, closed enums, counts, latency, and `redaction_categories`.",
    ],
    "next_real_step": (
        "Deliver Milestone M1 opt-in local provider adapter and read-only doctor check per worker-session-retrieval-v0 §11."
    ),
}
