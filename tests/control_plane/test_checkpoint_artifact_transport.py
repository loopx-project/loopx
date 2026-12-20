"""Complete checkpoint witnesses cross the existing private Effect transport."""
import hashlib
import json
import time

import pytest

from loopx.cli import main
from loopx.control_plane.effect_runtime import (
    MAX_REQUEST_BYTES,
    MAX_RESPONSE_BYTES,
    EffectRuntimeConflict,
    EffectRuntimeRejected,
    EffectRuntimeRemoteError,
    effect_runtime_result,
)


# This is a complete-transport functional check, not a storage latency SLO.
# A complete inventory performs durable per-file copy/flush work; keep its
# finite RPC allowance separate from artifact deadlines
# or the benchmark's separate live-capture/sealing clocks.
LARGE_ARTIFACT_RPC_SECONDS = 240


def _probe_members(tmp_path, count):
    source = tmp_path / "research"
    source.mkdir(mode=0o700)
    expected = [{"path": "", "kind": "directory", "mode": 0o700}]
    for index in range(count):
        name = f"{index:05}-" + "e" * 150 + ".txt"
        path = source / name
        content = f"retained negative evidence {index:05}\n".encode()
        path.write_bytes(content)
        path.chmod(0o600)
        expected.append({"path": name, "kind": "file", "mode": 0o600,
                         "size": len(content), "sha256": hashlib.sha256(content).hexdigest()})
    witness = {"research": expected}
    components = [{"id": "research", "source_path": str(source)}]
    request = {"action": "probe", "components": components}
    inline = effect_runtime_result("runtime.checkpoint_artifacts", request, timeout=LARGE_ARTIFACT_RPC_SECONDS)
    assert inline["source_witness"] == witness
    observed = effect_runtime_result("runtime.checkpoint_artifacts", request,
                                     timeout=LARGE_ARTIFACT_RPC_SECONDS, large_local_snapshot=True)
    assert observed["source_witness"] == witness
    assert observed["source_sha256"] == inline["source_sha256"]
    return components, witness, observed["source_sha256"]


def test_large_member_transport_with_explicit_rpc_budget_preserves_inventory(tmp_path):
    _, witness, _ = _probe_members(tmp_path, 8192)
    # The expected inventory is independent of the production walker. A count
    # alone would miss dropped, reordered or substituted scientific members.
    # Keep the full inventory within the ordinary wire budget.
    assert 2 * 1024 * 1024 < len(json.dumps(witness, separators=(",", ":")).encode()) <= MAX_RESPONSE_BYTES


def test_checkpoint_restore_preserves_members_and_rejects_occupied_or_damaged_copies(tmp_path, capsys):
    # Copies flush each member. First, middle and last entries suffice to
    # distinguish ordering, truncation, a refused overwrite and a missing file.
    components, witness, source_digest = _probe_members(tmp_path, 3)
    expected = witness["research"]
    unit = tmp_path / "point"
    captured = effect_runtime_result("runtime.checkpoint_artifacts", {
        "action": "capture", "components": components, "destination": str(unit),
        "point_metadata": {}, "expected_source_sha256": source_digest,
    }, timeout=LARGE_ARTIFACT_RPC_SECONDS, retry_safe=False, large_local_snapshot=True)
    manifest = json.loads((unit / "checkpoint.json").read_bytes())
    assert manifest["source_witness"] == witness and manifest["artifact_witness"] == witness
    assert captured["source_stability_verified"] and not captured["execution_authority_granted"]
    assert main(["--format", "json", "research-checkpoint", "verify", "--root", str(unit),
                 "--expected-sha256", captured["sha256"]]) == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified["integrity_verified"] and not verified["research_point_qualified"]
    destination = tmp_path / "receiver"
    restored = effect_runtime_result("runtime.checkpoint_artifacts", {
        "action": "materialize", "root": str(unit), "expected_sha256": captured["sha256"],
        "destination": str(destination),
    }, timeout=LARGE_ARTIFACT_RPC_SECONDS, retry_safe=False, large_local_snapshot=True)
    assert restored["materialized"] and not restored["activation_performed"]
    assert (destination / "checkpoint.json").read_bytes() == (unit / "checkpoint.json").read_bytes()
    members = destination / "components/research"
    assert sorted(p.name for p in members.iterdir()) == [
        row["path"] for row in expected[1:]]
    with pytest.raises(EffectRuntimeConflict, match="^checkpoint destination already exists$") as rejected:
        effect_runtime_result("runtime.checkpoint_artifacts", {
            "action": "materialize", "root": str(unit), "expected_sha256": captured["sha256"],
            "destination": str(destination),
        }, timeout=LARGE_ARTIFACT_RPC_SECONDS, retry_safe=False, large_local_snapshot=True)
    assert rejected.value.diagnostic_code == "state_conflict"
    for row in expected[1:]:
        assert hashlib.sha256((members / row["path"]).read_bytes()).hexdigest() == row["sha256"]
    (members / expected[-1]["path"]).unlink()
    with pytest.raises(EffectRuntimeRemoteError):
        effect_runtime_result("runtime.checkpoint_artifacts", {"action": "verify", "root": str(destination),
            "expected_sha256": captured["sha256"]}, timeout=LARGE_ARTIFACT_RPC_SECONDS, large_local_snapshot=True)


def test_large_checkpoint_metadata_uses_private_request_and_response(tmp_path):
    source = tmp_path / "candidate"
    source.write_bytes(b"candidate")
    components = [{"id": "code", "source_path": str(source)}]
    observed = effect_runtime_result("runtime.checkpoint_artifacts", {
        "action": "probe", "components": components}, large_local_snapshot=True)
    request = {"action": "capture", "components": components, "destination": str(tmp_path / "point"),
        "point_metadata": {"retained_basis": "x" * (MAX_REQUEST_BYTES + 1)},
        "expected_source_sha256": observed["source_sha256"]}
    result = effect_runtime_result("runtime.checkpoint_artifacts", request,
        timeout=30, retry_safe=False, large_local_snapshot=True)
    basis = effect_runtime_result("runtime.checkpoint_artifacts", {
        "action": "read_basis", "root": request["destination"], "expected_sha256": result["sha256"]},
        timeout=30, large_local_snapshot=True)
    assert basis["point_metadata"] == request["point_metadata"]
    assert result["source_stability_verified"] and not result["execution_authority_granted"]


def test_large_rpc_allowance_cannot_extend_artifact_capture_deadline(tmp_path):
    source = tmp_path / "candidate"
    source.write_bytes(b"retained evidence")
    components = [{"id": "code", "source_path": str(source)}]
    observed = effect_runtime_result("runtime.checkpoint_artifacts", {
        "action": "probe", "components": components}, large_local_snapshot=True)
    # The same valid request succeeds with a future artifact deadline. The
    # known expired-window refusal must survive the real typed RPC boundary.
    live = effect_runtime_result("runtime.checkpoint_artifacts", {
        "action": "capture", "components": components,
        "destination": str(tmp_path / "live"), "point_metadata": {},
        "expected_source_sha256": observed["source_sha256"],
        "deadline_epoch_ms": (time.time() + LARGE_ARTIFACT_RPC_SECONDS) * 1000,
    }, timeout=LARGE_ARTIFACT_RPC_SECONDS, retry_safe=False, large_local_snapshot=True)
    assert live["source_stability_verified"]
    unit = tmp_path / "expired"
    with pytest.raises(EffectRuntimeRejected) as rejected:
        effect_runtime_result("runtime.checkpoint_artifacts", {
            "action": "capture", "components": components,
            "destination": str(unit), "point_metadata": {},
            "expected_source_sha256": observed["source_sha256"], "deadline_epoch_ms": 0,
        }, timeout=LARGE_ARTIFACT_RPC_SECONDS, retry_safe=False, large_local_snapshot=True)
    assert rejected.value.error_kind == "request_rejected"
    assert rejected.value.diagnostic_code == "checkpoint_capture_window_closed"
    assert str(rejected.value) == "checkpoint capture window has closed"
    assert not unit.exists()


def test_wrong_reviewed_digest_is_rejected_across_the_runtime(tmp_path, capsys):
    source = tmp_path / "candidate"
    source.write_bytes(b"reviewed candidate\n")
    components = [{"id": "code", "source_path": str(source)}]
    point = tmp_path / "point"
    destination = tmp_path / "receiver"
    observed = effect_runtime_result("runtime.checkpoint_artifacts", {
        "action": "probe", "components": components})
    captured = effect_runtime_result("runtime.checkpoint_artifacts", {
        "action": "capture", "components": components, "destination": str(point),
        "point_metadata": {"experiment": "digest control"},
        "expected_source_sha256": observed["source_sha256"]}, retry_safe=False)
    manifest = (point / "checkpoint.json").read_bytes()
    actual = captured["sha256"]
    foreign = "0" * 64 if actual != "0" * 64 else "1" * 64
    wrong = {"root": str(point), "expected_sha256": foreign}
    message = "checkpoint reviewed digest mismatch"
    for action in ("verify", "read_basis", "materialize"):
        payload = {"action": action, **wrong}
        if action == "materialize":
            payload["destination"] = str(destination)
        with pytest.raises(EffectRuntimeRejected) as rejected:
            effect_runtime_result("runtime.checkpoint_artifacts", payload, retry_safe=False,
                                  large_local_snapshot=True)
        assert rejected.value.error_kind == "request_rejected"
        assert rejected.value.diagnostic_code == "invalid_request"
        assert str(rejected.value) == message

    cli = ["--format", "json", "research-checkpoint", "verify", "--root", str(point)]
    assert main([*cli, "--expected-sha256", foreign]) == 1
    failure = json.loads(capsys.readouterr().out)
    assert failure["ok"] is False and failure["error"] == message
    assert failure["execution_authority_granted"] is False
    assert not destination.exists() and not list(tmp_path.glob(".loopx-checkpoint-*"))
    assert (point / "checkpoint.json").read_bytes() == manifest

    assert main([*cli, "--expected-sha256", actual]) == 0
    verified = json.loads(capsys.readouterr().out)
    assert verified["integrity_verified"] and not verified["execution_authority_granted"]
    basis = effect_runtime_result("runtime.checkpoint_artifacts", {
        "action": "read_basis", "root": str(point), "expected_sha256": actual})
    assert basis["point_metadata"] == {"experiment": "digest control"}
    assert not basis["integrity_verified"] and not basis["execution_authority_granted"]
