"""Run the fork-to-fold contract with a local Python 3.11+ Docker image.

With a local image and Node.js with native TypeScript support, run:
    LOOPX_BYOC_TEST_IMAGE=python:3.12-slim python -m pytest tests/test_byoc_verifier_fold_conformance.py

Docker uses the cached image with --pull never and the committed CLI sources at HEAD.
The SPI provider and VerifiedClose reader are conformance fixtures. The external
operator, Linux isolation guard, and Stage-then-Swap reducer are real.
"""
from __future__ import annotations

from collections.abc import Iterator

import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile

import pytest

from loopx.control_plane.turn_driver.epoch_prefetch import resolve_host_input_renderer
from loopx.control_plane.turn_driver.host_process_transport import run_generic_cli_host
from loopx.control_plane.turn_driver.todo_unit_settlement import (
    _apply_fold_to_next_request,
    _covered_exploratory_digests,
    compute_turn_parent_prefix_digest,
)
from tests.test_sandbox_snapshot_fork_spi_conformance import InMemorySandboxSpiProvider


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = Path("examples/byoc-domain-operator-template")
DRIVER = ROOT / "tests/control_plane_ts/fixtures/byoc_verifier_fold.ts"
# Each branch gets a disposable extension registry in the container's tmpfs.
# Setup receipts go to stderr so both streams remain covered by the marker check.
RUN_EXTENSION = """\
set -eu
export PATH="/src/examples/byoc-domain-operator-template:$PATH"
python -B -c 'from loopx.control_plane.runtime.byoc_zero_egress import inspect_byoc_zero_egress
guard = inspect_byoc_zero_egress()
if not (guard and guard["ready"] and guard["telemetry_suppressed"]):
    raise SystemExit("offline boundary unavailable")'
cli() { python -B -m loopx.cli --format json extension "$@" --execute; }
cli install --manifest /src/examples/byoc-domain-operator-template/extension.toml >&2
cli enable loopx-byoc-operator-example >&2
cli doctor loopx-byoc-operator-example >&2
cli run loopx-byoc-operator-example --input-json -
"""


@pytest.fixture
def public_source() -> Iterator[Path]:
    if not os.environ.get("LOOPX_BYOC_TEST_IMAGE"):
        pytest.skip("set LOOPX_BYOC_TEST_IMAGE to run offline Docker conformance")
    # Keep the export Docker-readable and outside Git's untracked-file scan.
    # Only the individual temporary directory is mounted in the container.
    export_root = ROOT / ".local" / "byoc-qualification"
    export_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=export_root) as directory:
        archive = subprocess.check_output(
            ["git", "archive", "HEAD", "loopx", "examples/byoc-domain-operator-template"], cwd=ROOT,
        )
        subprocess.run(["tar", "-xf", "-", "-C", directory], input=archive, check=True)
        Path(directory).chmod(0o755)  # The container runs as an unprivileged UID.
        yield Path(directory)


def assert_marker_absent(marker: bytes, *public_outputs: bytes) -> None:
    if any(marker in output for output in public_outputs):
        raise AssertionError("private fixture marker reached a public output")


@pytest.mark.parametrize("requested_delta", [-1, 0, 1], ids=["below-capacity", "at-capacity", "over-capacity"])
def test_same_snapshot_verifier_branches_in_offline_namespace(
    public_source: Path, tmp_path: Path, requested_delta: int,
) -> None:
    image = os.environ["LOOPX_BYOC_TEST_IMAGE"]

    marker = "order-" + secrets.token_hex(16)
    request = json.loads((public_source / EXAMPLE / "request.example.json").read_bytes())
    state = request["domain_state"]
    state["order"] = marker
    state["requested"] = state["reserved"] + requested_delta
    within_reservation = requested_delta <= 0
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
        "turn_envelope": {"schema_version": "loopx_turn_envelope_v0"},
        "parent_prefix": "Retain the acceptance criteria.",
        "exploratory_context": [{"todo_id": "allocation", "text": "allocation trace " * 2048}],
    }
    original_host_request = json.dumps(host_request)
    prefix_digest = compute_turn_parent_prefix_digest(
        host_request, goal_id="offline", agent_id="verifier", context_epoch="parent", ignore_exploratory_todo_id="allocation",
    )
    covered = _covered_exploratory_digests(recorded_baseline=None, request=host_request, todo_id="allocation")

    for store_matches, store in ((False, "postgresql:" + "f" * 32), (True, state["store_identity"])):
        accepted = store_matches and within_reservation
        branch, _ = provider.fork(snapshot.snapshot_id, child_id="matched-store" if store_matches else "other-store")
        run = subprocess.run([
            "docker", "run", "--pull", "never", "--rm", "-i", "--read-only", "--network", "none",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", "65534:65534",
            "--tmpfs", "/tmp:rw,nosuid,nodev,mode=1777",
            "--mount", f"type=bind,src={public_source},dst=/src,ro",
            "-e", "HOME=/tmp", "-e", "PYTHONPATH=/src", "-e", "PYTHONDONTWRITEBYTECODE=1",
            "-e", "LOOPX_BYOC_ZERO_EGRESS=1", "-e", f"LOOPX_BYOC_EXAMPLE_STORE_ID={store}",
            "--entrypoint", "sh", image, "-c", RUN_EXTENSION,
        ], input=branch.rootfs["request"].encode(), capture_output=True, timeout=30)
        assert_marker_absent(marker.encode(), run.stdout, run.stderr)
        run.check_returncode()
        receipt = json.loads(run.stdout)
        assert receipt["executed"] is True
        assert receipt["extension_id"] == "loopx-byoc-operator-example"
        result = receipt["provider_result"]
        assert set(result) == {"ok", "accepted", "checks", "candidate_sha", "schema_version"}
        assert result["ok"] is True
        assert result["schema_version"] == request["schema_version"]
        assert result["candidate_sha"] == candidate_sha
        assert result["accepted"] is accepted
        assert result["checks"] == {
            "shape": "passed",
            "store_binding": "passed" if store_matches else "failed",
            "allocation": "passed" if within_reservation else "failed",
        }
        fold = subprocess.run(["node", str(DRIVER), prefix_digest], input=json.dumps(result).encode(), capture_output=True, timeout=15)
        assert_marker_absent(marker.encode(), fold.stdout, fold.stderr)
        fold.check_returncode()
        decision = json.loads(fold.stdout)
        assert decision["fold"]["operator"] == ("FoldToReceipt" if accepted else "KeepRaw")
        if accepted:
            assert decision["counterexample"] is None
        else:
            kind, failed_checks = decision["counterexample"].split(":", 1)
            assert kind == "check"
            expected_failures = sorted(name for name, status in result["checks"].items() if status == "failed")
            assert sorted(failed_checks.split(",")) == expected_failures
        assert decision["fold"]["preserves_prefix_kv"] is True
        latest_fold = {**decision["fold"], "covered_exploratory_digests": covered}
        for host in ("codex-cli", "generic-cli"):
            render = resolve_host_input_renderer(host)
            assert render is not None
            projection, delivered = _apply_fold_to_next_request(
                request=host_request, latest_fold=latest_fold, fold_cfg={},
                goal_id="offline", agent_id="verifier", context_epoch="parent",
                conflict_reason=None, renderer=render,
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
            rendered = render(delivered)
            assert isinstance(rendered, str)
            assert "Retain the acceptance criteria." in rendered
            assert ("allocation trace " in rendered) is not accepted
            if not accepted:
                assert decision["counterexample"] in rendered
            assert_marker_absent(marker.encode(), rendered.encode())
            if host == "generic-cli":
                # Observe the bytes that reach a child process through the production stdin transport.
                receiver = (
                    "import hashlib, json, sys\n"
                    "data = sys.stdin.buffer.read()\n"
                    "print(json.dumps({'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)}))"
                )
                wire = run_generic_cli_host(
                    delivered, argv=[sys.executable, "-I", "-c", receiver], project=tmp_path, timeout_seconds=10,
                )
                assert wire["ok"], wire.get("reason")
                expected = rendered.encode("utf-8")
                assert wire["value"] == {"sha256": hashlib.sha256(expected).hexdigest(), "bytes": len(expected)}
        assert parent.rootfs["request"] == packet
        provider.destroy_sandbox(branch.sandbox_id)
        provider.release_snapshot(snapshot.snapshot_id, holder_id=branch.snapshot_holder_id)
    provider.release_snapshot(snapshot.snapshot_id)
    assert snapshot.snapshot_id not in provider.snapshots
