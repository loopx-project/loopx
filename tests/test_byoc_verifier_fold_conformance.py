"""Run the fork-to-fold contract with a local Python 3.11+ Docker image.

With a local image and Node.js with native TypeScript support, run:
    LOOPX_BYOC_TEST_IMAGE=python:3.12-slim python -m pytest tests/test_byoc_verifier_fold_conformance.py

Docker uses the cached image with --pull never.
The SPI provider and VerifiedClose reader are conformance fixtures. The external
operator, Linux isolation guard, and Stage-then-Swap reducer are real.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess

import pytest

from loopx.control_plane.turn_driver.todo_unit_settlement import (
    _apply_fold_to_next_request,
    _covered_exploratory_digests,
    compute_turn_parent_prefix_digest,
)
from tests.test_sandbox_snapshot_fork_spi_conformance import InMemorySandboxSpiProvider


ROOT = Path(__file__).resolve().parents[1]
OPERATOR = ROOT / "examples/byoc-domain-operator-template/loopx-byoc-operator"
GUARD = ROOT / "loopx/control_plane/runtime/byoc_zero_egress.py"
DRIVER = ROOT / "tests/control_plane_ts/fixtures/byoc_verifier_fold.ts"
# Run the production isolation check before making the synthetic request
# available to the operator. exec preserves the checked namespace and privileges.
GUARDED_OPERATOR = """\
import os, runpy, sys
guard = runpy.run_path('/guard.py')['inspect_byoc_zero_egress']()
if not guard or not guard['ready'] or not guard['telemetry_suppressed']:
    raise SystemExit('BYOC isolation unavailable')
os.execv(sys.executable, [sys.executable, '-B', '/byoc-domain-operator'])
"""


def assert_marker_absent(marker: bytes, *public_outputs: bytes) -> None:
    if any(marker in output for output in public_outputs):
        raise AssertionError("private fixture marker reached a public output")


def test_same_snapshot_verifier_branches_in_offline_namespace() -> None:
    image = os.environ.get("LOOPX_BYOC_TEST_IMAGE")
    if not image:
        pytest.skip("set LOOPX_BYOC_TEST_IMAGE to run offline Docker conformance")

    marker = "order-" + secrets.token_hex(16)
    request = json.loads((OPERATOR.parent / "request.example.json").read_bytes())
    state = request["domain_state"]
    state["order"] = marker
    candidate = json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
    candidate_sha = "sha256:" + hashlib.sha256(candidate).hexdigest()
    packet = json.dumps(request)
    provider = InMemorySandboxSpiProvider()
    parent = provider.create_sandbox(sandbox_id="parent", rootfs={"request": packet})
    provider.pause(parent.sandbox_id)
    snapshot = provider.snapshot(parent.sandbox_id, target_tier="filesystem_only")

    # A deliberately contaminated synthetic transcript must trip the detector.
    with pytest.raises(AssertionError, match="private fixture marker"):
        assert_marker_absent(marker.encode(), packet.encode())

    host_request = {
        "parent_prefix": "Retain the acceptance criteria.",
        "exploratory_context": [{"todo_id": "allocation", "text": "allocation trace " * 2048}],
    }
    original_host_request = json.dumps(host_request)
    prefix_digest = compute_turn_parent_prefix_digest(
        host_request, goal_id="offline", agent_id="verifier", context_epoch="parent", ignore_exploratory_todo_id="allocation",
    )
    covered = _covered_exploratory_digests(recorded_baseline=None, request=host_request, todo_id="allocation")

    for accepted, store in ((False, "postgresql:" + "f" * 32), (True, state["store_identity"])):
        branch, _ = provider.fork(snapshot.snapshot_id, child_id="pass" if accepted else "fail")
        run = subprocess.run([
            "docker", "run", "--pull", "never", "--rm", "-i", "--read-only", "--network", "none",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", "65534:65534",
            "--mount", f"type=bind,src={GUARD},dst=/guard.py,ro",
            "--mount", f"type=bind,src={OPERATOR},dst=/byoc-domain-operator,ro",
            "-e", "LOOPX_BYOC_ZERO_EGRESS=1", "-e", f"LOOPX_BYOC_EXAMPLE_STORE_ID={store}",
            "--entrypoint", "python", image, "-B", "-c", GUARDED_OPERATOR,
        ], input=branch.rootfs["request"].encode(), capture_output=True, timeout=30)
        assert_marker_absent(marker.encode(), run.stdout, run.stderr)
        run.check_returncode()
        result = json.loads(run.stdout)
        assert set(result) == {"ok", "accepted", "checks", "candidate_sha", "schema_version"}
        assert result["ok"] is True
        assert result["schema_version"] == request["schema_version"]
        assert result["candidate_sha"] == candidate_sha
        assert result["accepted"] is accepted
        assert result["checks"] == {
            "shape": "passed", "store_binding": "passed" if accepted else "failed", "allocation": "passed",
        }
        fold = subprocess.run(["node", str(DRIVER), prefix_digest], input=run.stdout, capture_output=True, timeout=15)
        assert_marker_absent(marker.encode(), fold.stdout, fold.stderr)
        fold.check_returncode()
        decision = json.loads(fold.stdout)
        assert decision["fold"]["operator"] == ("FoldToReceipt" if accepted else "KeepRaw")
        assert decision["counterexample"] == (None if accepted else "check:store_binding")
        assert decision["fold"]["preserves_prefix_kv"] is True
        latest_fold = {**decision["fold"], "covered_exploratory_digests": covered}
        projection, delivered = _apply_fold_to_next_request(
            request=host_request, latest_fold=latest_fold, fold_cfg={},
            goal_id="offline", agent_id="verifier", context_epoch="parent",
            conflict_reason=None, renderer=json.dumps,
        )
        assert projection["operator"] == decision["fold"]["operator"]
        assert json.dumps(host_request) == original_host_request
        assert delivered["parent_prefix"] == host_request["parent_prefix"]
        assert_marker_absent(marker.encode(), json.dumps(delivered).encode())
        if accepted:
            exploration = delivered["exploratory_context"]
            assert isinstance(exploration, list)
            replacement, = exploration
            assert replacement["replaced_by_semantic_unit_fold"] is True
            assert replacement["completion_receipt_id"] == "fixture-completion"
        else:
            assert delivered["exploratory_context"] == host_request["exploratory_context"]
        assert parent.rootfs["request"] == packet
        provider.destroy_sandbox(branch.sandbox_id)
        provider.release_snapshot(snapshot.snapshot_id, holder_id=branch.snapshot_holder_id)
    provider.release_snapshot(snapshot.snapshot_id)
    assert snapshot.snapshot_id not in provider.snapshots
