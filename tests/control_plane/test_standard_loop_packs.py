"""Contract tests for the neutral 5-minute Standard Loop Packs starter."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from loopx.control_plane.domain_pack_manifest import (
    qualify_domain_pack_execution,
    validate_domain_pack_manifest,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKS_ROOT = REPO_ROOT / "examples" / "loop-packs"
RUNNER = PACKS_ROOT / "run-standard-packs.py"
EXPECTED_PACKS = ("issue-fix", "exact-head-pr-review", "long-horizon-ablation")


def test_standard_loop_pack_manifests_are_valid_neutral_and_non_escalating() -> None:
    seen_pack_ids: set[str] = set()
    seen_capability_ids: set[str] = set()

    for slug in EXPECTED_PACKS:
        manifest_path = PACKS_ROOT / slug / "manifest.json"
        assert manifest_path.is_file(), f"missing manifest for {slug}"
        raw_text = manifest_path.read_text(encoding="utf-8")
        assert "lark" not in raw_text.lower(), f"standard pack {slug} must stay neutral"
        raw = json.loads(raw_text)

        validated = validate_domain_pack_manifest(raw)
        assert validated["ok"] is True, validated
        manifest = validated["manifest"]
        assert manifest["pack_id"] not in seen_pack_ids
        seen_pack_ids.add(manifest["pack_id"])
        assert manifest["authority_policy"]["grants_goal_authority"] is False
        assert manifest["authority_policy"]["grants_merge_authority"] is False

        cap_ids: list[str] = []
        for cap in manifest["capabilities"]:
            cap_id = cap["capability_id"]
            assert cap_id not in seen_capability_ids
            seen_capability_ids.add(cap_id)
            cap_ids.append(cap_id)
            assert (REPO_ROOT / cap["entrypoint"]).is_file(), cap["entrypoint"]

        receipt = qualify_domain_pack_execution(
            raw,
            env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
            byoc_guard={
                "ready": True,
                "reason": "loopback_only",
                "telemetry_suppressed": True,
            },
            mounted_verify_tree_packs=[],
            available_capabilities=cap_ids,
        )
        assert receipt["qualified"] is True, receipt


def test_standard_loop_pack_runner_validate_only_and_single_pack_execution() -> None:
    validated_proc = subprocess.run(
        [sys.executable, str(RUNNER), "--validate-only", "--format", "json"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    validated_payload = json.loads(validated_proc.stdout)
    assert validated_payload["ok"] is True
    assert validated_payload["validate_only"] is True
    assert [item["slug"] for item in validated_payload["packs"]] == list(EXPECTED_PACKS)
    assert all(len(item["manifest_digest"]) == 64 for item in validated_payload["packs"])

    exec_proc = subprocess.run(
        [
            sys.executable,
            str(RUNNER),
            "--pack",
            "exact-head-pr-review",
            "--format",
            "json",
        ],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=True,
    )
    exec_payload = json.loads(exec_proc.stdout)
    assert exec_payload["ok"] is True
    assert len(exec_payload["packs"]) == 1
    assert exec_payload["packs"][0]["slug"] == "exact-head-pr-review"
    assert exec_payload["packs"][0]["smoke_executed"] is True


def test_standard_loop_pack_runner_rejects_unknown_pack() -> None:
    rejected = subprocess.run(
        [sys.executable, str(RUNNER), "--pack", "nonexistent-pack"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    assert rejected.returncode != 0
