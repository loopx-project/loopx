"""Complete consumer costs and the explicit experimental hash transition."""
from copy import deepcopy
import json
from hashlib import sha256

import pytest

from loopx.control_plane.quota import turn_envelope as turn
from loopx.control_plane.turn_driver.host_candidate import complete_host_input
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime
from tests.control_plane.test_complete_turn_decision import _complete_digest
from tests.control_plane.test_replan_host_context_projection import _quota_payload


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="complete-num-tx-rt-"):
        yield


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _native_scope(contract):
    identity = contract.get("agent_identity") or {}
    return {
        "goal_id": str(contract.get("goal_id") or ""),
        "agent_id": str(identity.get("agent_id") or ""),
        "session_id": "native",
        "context_epoch": "epoch",
    }


@pytest.mark.parametrize("native", [False, True])
def test_checked_complete_progressive_projection_keeps_sparse_numeric_source(tmp_path, native):
    from tests.control_plane.test_progressive_native_context import payload, outcome

    source = _quota_payload()
    source["planning_horizon"] = payload()["planning_horizon"]
    source["observations"] = [0.5, 1.0, -0.0, 2**60 + 1, 1e-7]
    contract = turn.compose_turn_decision(source)
    before = _json(contract)
    reference = {"path": str(tmp_path / "original.json"), "sha256": "a" * 64}
    if native:
        result = turn.prepare_context_delivery(contract, scope=_native_scope(contract), capture_id="original",
            surface="complete_turn", native_projection=reference, include_initial_read_plan=True)
        assert result["delivery"]["context"] == result["context"]
        context_snapshot = deepcopy(result["context"])
        delivered_observations = result["delivery"]["context"]["observations"]
        assert len(delivered_observations) == 5
        delivered_observations.append(6.0)
        assert result["context"] == context_snapshot
        assert _json(result["delivery"]["context"]["observations"]) == _json(
            [*source["observations"], 6.0]
        )
        assert "initial_read_plan" in result and "read_sections" in result
    else:
        result = turn.prepare_progressive_context(contract, surface="complete_turn", source_reference=reference)
    assert result["projected"] is True
    required = result["context"]
    assert "sources" not in outcome(required)
    assert outcome(required)["requirements"][0]["description"] == outcome(source)["requirements"][0]["description"]
    assert _json(required["observations"]) == _json(source["observations"])
    assert _json(contract) == before
    turn.assert_complete_turn_decision(contract)


def test_prior_complete_numeric_binding_needs_its_pinned_reader():
    source = _quota_payload()
    source["observations"] = [0.5, 1.0, -0.0, 2**60 + 1, 1e-7]
    contract = turn.compose_turn_decision(source)
    assert contract["contract_binding"]["hash_codec"] == "context_source_numbers_v2"
    legacy = deepcopy(contract)
    binding = legacy["contract_binding"]
    binding["hash_codec"] = "context_source_numbers_v1"
    binding.pop("content_hash")
    original_source = {key: value for key, value in legacy.items()
                       if key not in {"schema_version", "contract_binding"}}
    binding["source_decision_hash"] = _complete_digest(original_source, include_fractional_tokens=True)
    binding["content_hash"] = _complete_digest(legacy, include_fractional_tokens=True)
    before = _json(legacy)
    envelope = turn.build_turn_envelope(contract)
    # This is a correctly signed earlier experimental binding, not corruption
    # that happens to reject after reinterpretation under the new hash rules.
    for read in (
        lambda: turn.assert_complete_turn_decision(legacy),
        lambda: turn.compose_turn_decision(legacy),
        lambda: turn.build_turn_envelope(legacy),
        lambda: complete_host_input({"work_contract": legacy, "turn_envelope": envelope}),
        lambda: turn._turn_envelope_result("driver_lineage", payload=legacy, envelope=envelope),
        lambda: turn._turn_envelope_result("replan_view", payload=legacy,
            source_hash=binding["content_hash"], stage="review"),
        lambda: turn.bind_turn_decision_capture(legacy, envelope,
            captured_decision_path="/capture/original.json", turn_instance_id="original-turn",
            turn_key="sha256:" + "a" * 64),
    ):
        with pytest.raises(RuntimeError, match="unsupported complete Turn decision hash codec"):
            read()
    assert _json(legacy) == before
    turn.assert_complete_turn_decision(contract)


def test_complete_numeric_observations_keep_full_transport_cost_proportional(tmp_path, monkeypatch):
    original_rpc, costs = turn.effect_runtime_projection_result, []

    def measured_rpc(method, params, **kwargs):
        result = original_rpc(method, params, **kwargs)
        costs.append(len(_json(params).encode()) + len(_json(result).encode()))
        return result

    monkeypatch.setattr(turn, "effect_runtime_projection_result", measured_rpc)
    totals, source_sizes = [], []
    template = _quota_payload()
    for fraction in (False, True):
        costs.clear()
        before = deepcopy(template)
        before["observations"] = [i + 0.5 if fraction else i for i in range(1000)]
        after = deepcopy(before)
        after["observations"][-1] += 1
        first, current = turn.compose_turn_decision(before), turn.compose_turn_decision(after)
        envelope = turn.build_turn_envelope(current)
        turn.assert_complete_turn_decision(current)
        model_input = complete_host_input({"work_contract": current, "turn_envelope": envelope})
        assert model_input is not None and _json(model_input["work_contract"]) == _json(current)
        assert _json(current["observations"]) == _json(after["observations"])
        scope = _native_scope(first)
        cold = turn.prepare_context_delivery(first, scope=scope, capture_id="before")
        full = turn.prepare_context_delivery(current, scope=scope, capture_id="after")
        delta = turn.prepare_context_delivery(current, scope=scope, capture_id="after", baseline=cold,
            continuity={"basis": "captured_file", "capture_bytes_verified": True, "target": cold["target"]})
        assert delta["mode"] == "delta"
        for baseline in (cold, None):
            restored = turn.restore_context_delivery(delta, baseline=baseline, current=full)
            assert _json(restored["context"]) == _json(current)
            turn.assert_complete_turn_decision(restored["context"])
        assert len(costs) == 12
        totals.append(sum(costs))
        source_sizes.append(len(_json(before).encode()) + len(_json(after).encode()))
    # The matched source differs only in numeric representation. Count both
    # RPC directions through composition, Host input, cold/delta and recovery;
    # larger fractional spellings do not justify per-value provenance growth.
    assert totals[1] / totals[0] <= 1.25 * source_sizes[1] / source_sizes[0]


def test_bounded_guard_transport_matches_inline_through_native_readback(tmp_path, monkeypatch):
    source = _quota_payload()
    source["observations"] = {"text": "repeatable synthesis evidence. " * 960,
                              "values": [-0.0, 1.0, 2**60 + 1]}
    additions = {"projection_evidence": {"value": 2**60 + 3}}
    scope = _native_scope(turn.compose_turn_decision(source))
    requests = []
    rpc = turn.effect_runtime_projection_result

    def observe(method, params):
        requests.append(params)
        return rpc(method, params)

    def guard():
        decision = turn.compose_turn_decision(source)
        bound = turn.attach_complete_turn_context(decision, additions)
        delivered = turn.prepare_context_delivery(bound, scope=scope, capture_id="original", surface="complete_turn",
            native_projection={"path": str(tmp_path / "original.json"), "sha256": "a" * 64},
            include_initial_read_plan=True)
        return decision, bound, delivered

    monkeypatch.setattr(turn, "effect_runtime_projection_result", observe)
    compact = guard()
    fields = ["payload", "payload", "context"]
    assert len(requests) == len(fields)
    for request, field in zip(requests, fields, strict=True):
        assert field not in request and "source_transport" in request
        with pytest.raises(RuntimeError, match="invalid Turn composition source transport"):
            rpc("quota.turn_envelope.evaluate", {**request, field: {}})
    compact_bytes = sum(len(_json(request).encode()) for request in requests)
    requests.clear()
    with monkeypatch.context() as patch:
        patch.setattr(turn, "pack_turn_source", lambda source, **kwargs: None)
        inline = guard()
    assert compact_bytes < sum(len(_json(request).encode()) for request in requests)
    assert _json(compact) == _json(inline)
    bound, delivered = compact[1:]
    assert _json(delivered["context"]["observations"]) == _json(source["observations"])
    assert delivered["context"]["projection_evidence"] == additions["projection_evidence"]
    bound["observations"]["values"][-1] -= 1
    with pytest.raises(RuntimeError, match="integrity mismatch"):
        turn.attach_complete_turn_context(bound, {})


def test_guard_preserves_inline_transport_for_dense_evidence(monkeypatch):
    source = {"evidence": [sha256(str(index).encode()).hexdigest() for index in range(512)]}
    # The optional capability transport can save bytes here, but the modest
    # saving would send mostly base64 through each ordinary admission request.
    assert turn.pack_turn_source(source) is not None
    requests = []

    def observe(method, params):
        requests.append(params)
        return {}

    monkeypatch.setattr(turn, "effect_runtime_projection_result", observe)
    for operation, field in (("compose_complete", "payload"),
                             ("attach_complete_turn_context", "payload"),
                             ("context_delivery", "context")):
        turn._turn_envelope_result(operation, **{field: source})
        assert requests[-1][field] is source
        assert "source_transport" not in requests[-1]
