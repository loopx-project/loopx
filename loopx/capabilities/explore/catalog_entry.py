from __future__ import annotations

from typing import Any


_TURN_CONTEXT = "loopx explore turn-context --goal-id <goal-id> --agent-id <agent-id>"
_READ_CONTEXT = "read-only; no evidence, claim, lease, worker or quota writes"

EXPLORE_CATALOG_ENTRY: dict[str, Any] = {
    "id": "explore",
    "requires_network": False,
    "origin": "builtin",
    "visibility": "public",
    "provider_id": "loopx-core",
    "documentation": {
        "source_root": "loopx/capabilities/explore",
        "site_root": "capabilities/explore",
        "canonical": "README.md",
    },
    "title": "Explore Harness",
    "status": "active-preview",
    "real_world_anchor": (
        "goal-scoped questions, hypotheses, experiments, findings, and result projections"
    ),
    "user_value": (
        "Find prior results and their sources. Compare scores and costs for two runs from the same checkpoint."
    ),
    "entry_command": "loopx explore summary --goal-id <goal-id> --format json",
    "commands": [
        {
            "command": "loopx capability inspect --goal-id <goal-id> --setting explore_harness --format json",
            "purpose": "Check the Goal's effective Explore mode, source and revision before choosing a route.",
            "write_boundary": "read-only, no execution authority",
        },
        {
            "command": "loopx configure-goal --goal-id <goal-id> --explore-mode planning",
            "purpose": "Preview evidence-and-planning mode; use evidence for graph only or off to disable.",
            "write_boundary": "preview only; --execute applies configuration without granting spawn authority",
        },
        {
            "command": f"{_TURN_CONTEXT} --format json",
            "purpose": "Read the bounded context requested by the enabled turn-start hook.",
            "write_boundary": _READ_CONTEXT,
        },
        {
            "command": f"{_TURN_CONTEXT} --todo-id <todo-id> --result-limit 1 --format json",
            "purpose": (
                "With Explore evidence enabled, read one result, prioritizing questions linked to an open task "
                "available to you. Check applicability and follow graph.result_page.next_command for more."
            ),
            "write_boundary": _READ_CONTEXT,
        },
        {
            "command": "loopx explore counterfactual-eval --document <pairs.json> --strict-identification --format json",
            "purpose": (
                "Compare recorded runs from the same checkpoint. Check complete_marginal_costs.missing_pair_counts "
                "before interpreting cost deltas. See examples/explore-checkpoint-pair.example.json in the source tree."
            ),
            "write_boundary": "read-only local evaluation with a ready provider, no runs started or findings written",
        },
        {
            "command": "loopx explore finding --goal-id <goal-id> --title <finding> --evidence-ref <ref> --format json",
            "purpose": "Append one public-safe, attributable finding to the canonical result log.",
            "write_boundary": "goal-scoped local result log only; no sink or external write",
        },
        {
            "command": "loopx explore summary --goal-id <goal-id> --format json",
            "purpose": "Fold canonical result events into the bounded operator projection.",
            "write_boundary": "read-only projection over the goal result log",
        },
        {
            "command": "loopx explore observe-external --goal-id <goal-id> --node <node-id> --plan-json <plan.json> --receipt-json <receipt.json> --admission-json <admission.json> --format json",
            "purpose": "Preview or record sanitized external-evidence admissions onto an existing same-goal Explore node without auto-executing providers.",
            "write_boundary": "read-only preview unless --execute; writes sanitized refs to the goal result log only",
        },
        {
            "command": "loopx explore import-citations --goal-id <goal-id> --node <node-id> --project <project> --format json",
            "purpose": "Preview or export sanitized references from authorized answered deepresearch citations without mutating the source ledger.",
            "write_boundary": "read-only deepresearch read; writes sanitized citation refs to the goal result log only when --execute is set",
        },
    ],
    "implemented_protocols": [
        {
            "schema_version": "loopx_explore_result_event_v0",
            "module": "loopx.capabilities.explore.result_log",
            "doc": "loopx/capabilities/explore/README.md",
        },
        {
            "schema_version": "loopx_explore_result_projection_v0",
            "module": "loopx.capabilities.explore.result_log",
            "doc": "loopx/capabilities/explore/README.md",
        },
    ],
    "smokes": [
        "python3 examples/explore-result-layer-smoke.py",
        "python3 examples/explore-todo-result-node-linkage-smoke.py",
    ],
    "docs": ["loopx/capabilities/explore/README.md"],
    "boundaries": [
        "Canonical result events are the source of truth; Lark and other sinks render projections only.",
        "Evidence refs must be public-safe relative refs or opaque ids, never credentials, raw private payloads, or local absolute paths.",
    ],
    "next_real_step": (
        "Register findings and terminal outcomes through the result log before refreshing any display sink."
    ),
}
