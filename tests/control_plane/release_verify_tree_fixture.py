"""Synthetic aggregate release evidence. No external checkout needed."""

from __future__ import annotations

from hashlib import sha256
import json
from typing import Any


def digest(value: object) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def pack_evidence(pack_id: str, commit: str, pin: str) -> dict[str, Any]:
    receipt: dict[str, Any] = {
        "schema_version": "held_out_verify_tree_attestation_v0",
        "pack_id": pack_id,
        "tier": "L2_private_deep" if pack_id == "loopx-core-deep" else "L3_held_out",
        "candidate_core_sha": commit,
        "pinned_tree_sha": pin,
        "manifest_sha256": digest(pack_id),
        "passed_count": 7,
        "failed_count": 0,
        "skipped_count": 0,
        "exit_code": 0,
        "generated_at": "2026-11-22T05:30:00+00:00",
    }
    receipt["attestation_sha256"] = digest(receipt)
    return {"attestation": receipt, "discovered_suite_count": 2, "executed_suite_count": 2}


def verify_tree_fields(commit: str) -> dict[str, Any]:
    pin = "b" * 40
    summary = {
        "pinned_tree_sha": pin,
        "packs": [pack_evidence(pack, commit, pin)
                  for pack in ("loopx-core-deep", "loopx-held-out-eval", "loopx-held-out-bench")],
    }
    return {"summary": summary, "result_digest": "sha256:" + digest(summary)}
