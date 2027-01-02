"""Release qualification and lease safety have independent canary triggers."""

import pytest

from loopx.canary.planner import build_catalog_canary_plan
from loopx.canary.premerge import build_premerge_validation_gate


RELEASE = "tests/control_plane/test_release_commit_qualification.py"
LEASE = "loopx/control_plane/turn_driver/leased_host_process.ts"
STATE = "state-write-correctness"


def test_standard_release_selection_keeps_lease_checks_for_mixed_diffs() -> None:
    def commands(*files: str) -> list[str]:
        gate = build_premerge_validation_gate(changed_files=list(files), tier="standard", execute=False)
        return [row["command"] for row in gate["catalog_run"]["selected_checks"]]

    qualification = "python3 examples/release/exact-release-commit-qualification-smoke.py"
    lease = "python3 examples/control_plane/task-lease-runtime-smoke.py"
    release_only = commands(RELEASE)
    assert qualification in release_only
    assert lease not in release_only
    mixed = commands(RELEASE, LEASE)
    assert mixed.count(lease) == mixed.count(qualification) == 1
    assert commands(LEASE, RELEASE) == mixed


@pytest.mark.parametrize("path", [
    "loopx/capabilities/native_chat/turn_release.py",
    "tests/control_plane/test_verify_tree_release_invariants.py",
    "examples/control_plane/task-lease-runtime-smoke.py",
    "loopx/control_plane/coordination/lease_acquisition_proof.ts",
])
def test_release_owners_and_lease_paths_keep_state_checks(path: str) -> None:
    plan = build_catalog_canary_plan(changed_files=[path])
    assert STATE in {profile["id"] for profile in plan["domain_profiles"]}


def test_release_does_not_mask_other_triggers_or_explicit_requests() -> None:
    def selected(**kwargs: list[str]) -> bool:
        plan = build_catalog_canary_plan(changed_files=[RELEASE], **kwargs)
        return any(profile["id"] == STATE for profile in plan["domain_profiles"])

    assert not selected(surfaces=["RELEASE promotion"])
    assert selected(surfaces=["release lease"])
    assert selected(surfaces=["acquireLease"])
    assert selected(surfaces=["refresh-state"])
    assert selected(profiles=[STATE])
