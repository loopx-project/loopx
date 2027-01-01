"""Pure regression tests for cross-PR change-window overlap facts and shadow preflight."""

from __future__ import annotations

import copy
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, cast

import pytest

from loopx.capabilities.pr_review_queue import approval_closeout as approval_closeout_module
from loopx.capabilities.pr_review_queue import github_source as github_source_module
from loopx.capabilities.pr_review_queue.approval_closeout import classify_risk_lane
import loopx.pr_review as pr_review_module
from loopx.capabilities.pr_review_queue.multirepo_scan import scan_multirepo_pull_requests
from loopx.pr_review import (
    _compute_open_pr_module_overlaps, _extract_pr_module_roots, _helpers_from_patch_text,
    build_pr_review_packet,
)

REPO = "loopx-project/loopx"


def _by_number(rows: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    return {cast(int, row["number"]): row for row in rows}


def _pr(number: int, files: list[object], *, state: str = "OPEN", **extra: object) -> dict[str, object]:
    return {"number": number, "title": f"fixture PR {number}", "state": state,
            "author": {"login": "loopx-agent"}, "headRefOid": f"{number % 10}" * 40,
            "changedFiles": len(files), "additions": 20, "deletions": 5, "files": files,
            "reviews_complete": True, "reviews": [], **extra}


def _patch(*lines: str) -> str:
    return "--- a/file\n+++ b/file\n@@ -0,0 +1,3 @@\n" + "\n".join(lines)


def test_extract_pr_module_roots_and_top_level_file_overlap() -> None:
    assert _extract_pr_module_roots(["loopx/control_plane/operator_provider.py"]) == ["loopx/control_plane"]
    assert _extract_pr_module_roots(["loopx/file_lock.py"]) == []
    assert _extract_pr_module_roots(["loopx/control_plane/runtime/safe_state_io.py"]) == ["loopx/control_plane/runtime"]
    assert _extract_pr_module_roots(["docs/guides/overview.md"]) == []
    top, root = "loopx/control_plane/operator_provider.py", "loopx/pr_review.py"
    prs = [_pr(1, [{"path": top}, {"path": root}]), _pr(2, [{"path": top}, {"path": root}])]
    row = _compute_open_pr_module_overlaps(prs, default_repository=REPO)[(REPO, 1)][0]
    assert row["overlapping_modules"] == ["loopx/control_plane"]
    assert row["overlapping_files"] == [top, root] and row["overlapping_symbols"] == []
    assert row["same_scope_duplicate"] is True and row["pending_base_pr"] is False
    unrelated_top = _compute_open_pr_module_overlaps(
        [_pr(1, [{"path": "loopx/file_lock.py"}]), _pr(2, [{"path": "loopx/dashboard_launcher.py"}])],
        default_repository=REPO,
    )
    assert unrelated_top == {}
    same_top = _compute_open_pr_module_overlaps(
        [_pr(1, [{"path": "loopx/file_lock.py"}]), _pr(2, [{"path": "loopx/file_lock.py"}])],
        default_repository=REPO,
    )[(REPO, 1)][0]
    assert (same_top["overlapping_modules"], same_top["overlapping_files"], same_top["pending_base_pr"]) == (
        [], ["loopx/file_lock.py"], True)
    files = [{"path": "tests/control_plane/test_x.py", "changed_helpers": ["/Users/alice/secret.py"]}, {"path": "pyproject.toml"}]
    file_only = _compute_open_pr_module_overlaps([_pr(1, files), _pr(2, files)], default_repository=REPO)[(REPO, 1)][0]
    assert file_only["overlapping_modules"] == []
    assert file_only["overlapping_files"] == ["pyproject.toml", "tests/control_plane/test_x.py"]
    assert file_only["overlapping_symbols"] == []
    assert _helpers_from_patch_text(_patch(
        "+export const object = (value: unknown): JsonObject => {", "+const x = (a: string) => a")) == ["object"]


def test_overlap_reports_files_symbols_pending_base_and_recent_window() -> None:
    journal, base = "loopx/control_plane/turn_driver/journal_store.py", "loopx/control_plane/runtime/safe_state_io.py"
    helper = _patch("+def _ensure_unlinked_regular_leaf(path):", "+    return path",
                    "+export const object = (value: unknown): JsonObject => {")
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    prs = [
        _pr(1, [{"path": journal, "patch": helper}, {"path": base}]),
        _pr(2, [{"path": journal, "patch": helper}, {"path": base}]),
        _pr(3, [{"path": journal, "patch": helper}, {"path": "loopx/control_plane/turn_driver/other.py"}]),
        _pr(4, [{"path": "loopx/control_plane/runtime/result_reader.py"}]),
        _pr(5, [{"path": journal}], state="MERGED", mergedAt="2026-12-25T12:00:00Z"),
        _pr(6, [{"path": journal}], state="CLOSED", closedAt="2026-12-20T12:00:00Z"),
        _pr(7, [{"path": "loopx/control_plane/turn_driver/other.py"}], state="MERGED",
            mergedAt="2026-12-26T06:00:00Z"),
        _pr(8, [{"path": base}]),
    ]
    overlaps = _compute_open_pr_module_overlaps(prs, default_repository=REPO, reference_time=now)
    first = _by_number(overlaps[(REPO, 1)])
    assert first[2]["overlapping_modules"] == ["loopx/control_plane/runtime", "loopx/control_plane/turn_driver"]
    assert first[2]["overlapping_files"] == [base, journal]
    assert first[2]["overlapping_symbols"] == ["_ensure_unlinked_regular_leaf", "object"]
    assert first[2]["peer_state"] == "OPEN" and first[2]["within_recent_window"] is True
    assert first[2]["same_scope_duplicate"] is True and first[2]["pending_base_pr"] is True
    assert first[3]["same_scope_duplicate"] is False and first[3]["overlapping_symbols"] == [
        "_ensure_unlinked_regular_leaf", "object"]
    assert first[4]["pending_base_pr"] and first[8]["pending_base_pr"] and not first[8]["same_scope_duplicate"]
    assert [cast(int, row["number"]) for row in overlaps[(REPO, 1)]] == [2, 3, 4, 5, 8]
    merged = first[5]
    assert (merged["peer_state"], merged["overlapping_files"], merged["within_recent_window"]) == (
        "MERGED", [journal], True)
    assert _by_number(overlaps[(REPO, 2)])[1]["pending_base_pr"] is True
    no_window = _compute_open_pr_module_overlaps(prs, default_repository=REPO, recent_closed_window_hours=None, reference_time=now)
    assert 5 not in _by_number(no_window[(REPO, 1)])


def test_github_provider_patch_populates_bounded_changed_helpers() -> None:
    patch = _patch("+export const object = (value: unknown): JsonObject => {",
                   "+def _ensure_unlinked_regular_leaf(path):")
    path = "loopx/control_plane/runtime/safe_state_io.py"

    def fake(args: list[str], *, cwd: Path | None = None) -> object:
        del cwd
        assert args[:3] == ["api", "--paginate", "--slurp"]
        return [[{"filename": path, "additions": 2, "deletions": 0, "patch": patch}]]

    files = github_source_module._fetch_complete_pr_files(
        repository=REPO, number="7", expected_count=1, cwd=None, run_gh_json=fake)
    expected = ["_ensure_unlinked_regular_leaf", "object"]
    assert files == [{"path": path, "additions": 2, "deletions": 0, "changed_helpers": expected}]
    merged = github_source_module._with_changed_helpers(
        [{"path": path}], row={"state": "MERGED"}, repository=REPO, number="8", cwd=None, run_gh_json=fake)
    assert merged == [{"path": path, "changed_helpers": expected}]
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    open_pr = _pr(1, [{"path": "loopx/control_plane/turn_driver/other.py", "patch": patch}])
    recent = {"number": 8, "title": "merged", "state": "MERGED", "files": merged, "mergedAt": "2026-12-26T10:00:00Z"}
    assert _compute_open_pr_module_overlaps(
        [open_pr, recent], default_repository=REPO, reference_time=now) == {}
    related = recent | {"files": [{"path": "loopx/control_plane/turn_driver/other.py",
            "changed_helpers": expected}]}
    row = _compute_open_pr_module_overlaps(
        [open_pr, related], default_repository=REPO, reference_time=now)[(REPO, 1)][0]
    assert row["overlapping_modules"] == ["loopx/control_plane/turn_driver"]
    assert row["overlapping_files"] == ["loopx/control_plane/turn_driver/other.py"]
    assert row["overlapping_symbols"] == expected


def test_attach_changed_window_helper_files_discards_head_drift() -> None:
    path = "loopx/control_plane/runtime/a.py"
    row: dict[str, object] = {
        "number": 42, "state": "OPEN", "isDraft": False, "headRefOid": "a" * 40,
        "baseRefOid": "c" * 40, "changedFiles": 1, "additions": 1, "deletions": 0,
        "files": [{"path": path}],
    }
    calls: list[list[str]] = []

    def fake(args: list[str], *, cwd: Path | None = None) -> object:
        del cwd
        calls.append(args)
        if args[:2] == ["pr", "view"]:
            return {"headRefOid": "b" * 40, "baseRefOid": "c" * 40,
                    "changedFiles": 1, "additions": 1, "deletions": 0}
        if args[:3] == ["api", "--paginate", "--slurp"]:
            return [[{"filename": path, "additions": 1, "deletions": 0,
                      "patch": "@@ -0,0 +1 @@\n+def drifted_helper():\n"}]]
        raise AssertionError(args)

    assert github_source_module.attach_changed_window_helper_files(
        row, repository=REPO, cwd=None, run_gh_json=fake) is False
    assert row["files"] == [{"path": path}]
    assert "_changed_helpers_complete" not in row
    assert len(calls) == 2


def test_default_open_scan_feeds_bounded_recent_closed_peer_into_preflight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = "loopx/control_plane/runtime/safe_state_io.py"
    patch = _patch("+export function readBoundedRegularBytes(path: string) {",
                   "+  return path;", "+}")
    now = datetime.now(timezone.utc)
    recent_at = (now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    old_at = (now - timedelta(hours=72)).strftime("%Y-%m-%dT%H:%M:%SZ")
    open_row: dict[str, Any] = {
        "number": 11, "title": "open change", "state": "OPEN", "isDraft": False,
        "url": f"https://github.com/{REPO}/pull/11", "headRefOid": "a" * 40, "baseRefOid": "c" * 40,
        "changedFiles": 1, "additions": 2, "deletions": 0, "createdAt": recent_at,
        "updatedAt": recent_at, "author": {"login": "agent"},
    }
    old_created = (now - timedelta(days=14)).strftime("%Y-%m-%dT%H:%M:%SZ")
    recent_peer: dict[str, Any] = {
        "number": 12, "title": "recent merged", "state": "MERGED", "isDraft": False,
        "url": f"https://github.com/{REPO}/pull/12", "headRefOid": "b" * 40,
        "baseRefOid": "c" * 40, "changedFiles": 1, "additions": 2, "deletions": 0,
        "createdAt": old_created, "updatedAt": recent_at, "closedAt": recent_at,
        "mergedAt": recent_at, "author": {"login": "agent"},
    }
    old_peer = recent_peer | {
        "number": 13, "title": "old merged", "closedAt": old_at, "mergedAt": old_at,
        "updatedAt": old_at, "url": f"https://github.com/{REPO}/pull/13",
    }
    calls: list[list[str]] = []

    def fake_gh(args: list[str], *, cwd: Path | None = None) -> object:
        del cwd
        calls.append(args)
        if args[:2] == ["pr", "list"]:
            state = args[args.index("--state") + 1]
            if state == "open":
                return [open_row]
            if state == "closed":
                search = args[args.index("--search") + 1]
                assert search.startswith("updated:>=") and search.endswith(" sort:updated-desc")
                return [old_peer, recent_peer]
            raise AssertionError(args)
        if args[:2] == ["pr", "view"]:
            assert args[2] == "12"
            return {key: recent_peer[key] for key in (
                "headRefOid", "baseRefOid", "changedFiles", "additions", "deletions")}
        if args[:3] == ["api", "--paginate", "--slurp"] and "/pulls/12/files" in args[3]:
            return [[{"filename": base, "additions": 2, "deletions": 0, "patch": patch}]]
        raise AssertionError(args)

    def fake_attach(row: dict[str, Any], **_kwargs: object) -> bool:
        row["files"] = [{"path": base, "patch": patch}]
        row["reviews"] = []
        row["reviews_complete"] = True
        return True

    monkeypatch.setattr(pr_review_module, "_run_gh_json", fake_gh)
    monkeypatch.setattr(pr_review_module, "_attach_pr_review_details", fake_attach)
    scan = pr_review_module.scan_github_pull_requests(
        repo=REPO, limit=10, wait_for_ci=False,
    )
    assert [item["state"] for item in scan["states"]] == ["open"]
    assert [row["number"] for row in scan["pull_requests"]] == [11]
    assert [row["number"] for row in scan["overlap_peers"]] == [12]
    assert scan["overlap_peers"][0]["files"][0]["changed_helpers"] == ["readBoundedRegularBytes"]
    packet = build_pr_review_packet(
        pull_requests=scan["pull_requests"], repository=REPO, limit=10, source="fixture",
        source_scan=scan, reviewer_login="reviewer", wait_for_ci=False,
    )
    lane = _by_number(packet["pull_requests"])[11]["risk_lane"]
    preflight = lane["change_window_preflight"]
    assert (preflight["shadow"], preflight["blocking"]) == (True, False)
    assert preflight["reasons"] == ["file_overlap_with_recent_pr"]
    peer = preflight["peers"][0]
    assert (peer["number"], peer["peer_state"]) == (12, "MERGED")
    assert peer["overlapping_files"] == [base]
    assert peer["overlapping_symbols"] == ["readBoundedRegularBytes"]
    assert "file_overlap_with_recent_pr" in lane["advisory_reasons"]
    assert "file_overlap_with_recent_pr" not in lane["reasons"]


def test_multirepo_scan_stamps_recent_peer_repository_for_preflight() -> None:
    repo_a, repo_b = "owner/repo-a", "owner/repo-b"
    shared = "loopx/control_plane/runtime/safe_state_io.py"
    now = datetime.now(timezone.utc)
    recent_at = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def fake_scan(
        *, repo: str | None, limit: int, state_filter: str, since: str | None, **kwargs: object
    ) -> dict[str, Any]:
        del limit, state_filter, since, kwargs
        peer_number = 10 if repo == repo_a else 20
        return {
            "schema_version": "pr_review_source_scan_v0",
            "complete": True,
            "pull_requests": [_pr(1, [{"path": shared}])],
            "overlap_peers": [
                _pr(peer_number, [{"path": shared}], state="MERGED", mergedAt=recent_at, closedAt=recent_at)
            ],
            "states": [{"state": "open", "source_read_valid": True, "source_saturated": False}],
        }

    source_scan, source, pull_requests = scan_multirepo_pull_requests(
        active_repositories=[repo_a, repo_b],
        target_exact_heads=[],
        limit=10,
        state_filter="open",
        since=None,
        scan_options={},
        scan_github_pull_request_targets=lambda **_kwargs: {},
        scan_github_pull_requests=fake_scan,
    )
    assert source == "github_cli"
    assert [(row["repository"], row["number"]) for row in pull_requests] == [
        (repo_a, 1), (repo_b, 1)]
    assert [(peer["repository"], peer["number"]) for peer in source_scan["overlap_peers"]] == [
        (repo_a, 10), (repo_b, 20)]
    packet = build_pr_review_packet(
        pull_requests=pull_requests, repository=", ".join([repo_a, repo_b]), limit=10,
        source=source, source_scan=source_scan, reviewer_login="reviewer", wait_for_ci=False,
    )
    by_repo = {item["repository"]: item for item in packet["pull_requests"]}
    assert set(by_repo) == {repo_a, repo_b}
    assert [peer["number"] for peer in by_repo[repo_a]["risk_lane"]["change_window_preflight"]["peers"]] == [10]
    assert [peer["number"] for peer in by_repo[repo_b]["risk_lane"]["change_window_preflight"]["peers"]] == [20]
    assert all(
        item["risk_lane"]["change_window_preflight"]["reasons"] == ["file_overlap_with_recent_pr"]
        for item in by_repo.values()
    )
    assert all(
        item["risk_lane"]["change_window_preflight"]["blocking"] is False
        for item in by_repo.values()
    )


def test_build_packet_change_window_preflight_is_shadow_non_blocking() -> None:
    base, consumer = "loopx/control_plane/runtime/safe_state_io.py", "loopx/control_plane/runtime/result_reader.py"
    helper = _patch("+export function readBoundedRegularBytes(path: string) {", "+  return path;", "+}")
    prs = [
        _pr(201, [{"path": base, "patch": helper}]),
        _pr(202, [{"path": base, "patch": helper}, {"path": consumer}]),
        _pr(203, [{"path": "loopx/control_plane/runtime/extra.py"}]),
    ]
    packet = build_pr_review_packet(pull_requests=prs, repository=REPO, limit=10, source="fixture", reviewer_login="loopx-agent", wait_for_ci=False)
    by_num = _by_number(packet["pull_requests"])
    for number in (201, 202, 203):
        risk_lane = by_num[number]["risk_lane"]
        assert risk_lane["risk_lane"] == "fast_lane" and risk_lane["reasons"] == []
        preflight = risk_lane["change_window_preflight"]
        assert (preflight["shadow"], preflight["blocking"], preflight["recent_window_hours"]) == (True, False, 48.0)
    for number in (201, 202):
        assert set(by_num[number]["risk_lane"]["change_window_preflight"]["reasons"]) == {"file_overlap_with_open_pr", "pending_base_overlap"}
        for reason in ("file_overlap_with_open_pr", "pending_base_overlap"):
            assert reason in by_num[number]["risk_lane"]["advisory_reasons"]
        assert any(note.startswith("[Shadow Change-Window Preflight]") for note in by_num[number]["risk_notes"])
    assert by_num[203]["risk_lane"]["advisory_reasons"] == ["in_flight_module_collision", "pending_base_overlap"]


def test_classify_risk_lane_rejects_malformed_change_window_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    peer = {"number": 9, "title": "peer", "peer_state": "OPEN", "overlapping_modules": ["loopx/control_plane"],
            "overlapping_files": ["loopx/control_plane/operator_provider.py"], "overlapping_symbols": [],
            "pending_base_pr": False, "pending_base_overlap": False,
            "same_scope_duplicate": False, "within_recent_window": True}
    valid = {"schema_version": "pr_review_change_window_preflight_v0", "shadow": True, "blocking": False, "reasons": ["file_overlap_with_open_pr"], "peer_count": 1, "peers": [peer], "recent_window_hours": 48.0}

    def stub(payload: dict[str, object]) -> Callable[..., dict[str, object]]:
        return lambda *_args, **_kwargs: copy.deepcopy(payload)

    def classify(preflight: object) -> dict[str, object]:
        monkeypatch.setattr(
            approval_closeout_module, "effect_runtime_result",
            stub({"schema_version": "pr_review_risk_lane_v0", "risk_lane": "fast_lane",
                  "change_window_preflight": preflight}))
        return classify_risk_lane({})

    assert classify(valid)["change_window_preflight"] == valid
    for bad in (
        valid | {"blocking": True}, valid | {"shadow": False}, valid | {"reasons": ["unknown"]},
        valid | {"peer_count": -1}, valid | {"peers": [peer | {"peer_state": "UNKNOWN"}]},
        valid | {"peers": [peer | {"pending_base_pr": "yes"}]},
        valid | {"peers": [peer | {"pending_base_overlap": "yes"}]},
        valid | {"peers": [{key: value for key, value in peer.items() if key != "pending_base_overlap"}]},
        valid | {"recent_window_hours": "bad"}, valid | {"recent_window_hours": -1},
        valid | {"recent_window_hours": float("nan")}):
        with pytest.raises(TypeError, match="change-window preflight mismatch"):
            classify(bad)
    monkeypatch.setattr(
        approval_closeout_module, "effect_runtime_result",
        stub({"schema_version": "pr_review_risk_lane_v0", "risk_lane": "fast_lane"}))
    assert classify_risk_lane({}) == {"schema_version": "pr_review_risk_lane_v0", "risk_lane": "fast_lane"}


def test_pending_base_attribution_is_per_peer_and_requires_actual_pending_scope_overlap() -> None:
    runtime_a = "loopx/control_plane/runtime/a.py"
    runtime_b = "loopx/control_plane/runtime/b.py"
    capability_a = "loopx/capabilities/pr_review_queue/a.py"
    capability_b = "loopx/capabilities/pr_review_queue/b.py"
    pending_then_unrelated = _compute_open_pr_module_overlaps(
        [_pr(1, [{"path": runtime_a}, {"path": capability_a}]), _pr(2, [{"path": capability_b}])],
        default_repository=REPO,
    )
    peer_for_unrelated = _by_number(pending_then_unrelated[(REPO, 2)])[1]
    assert peer_for_unrelated["overlapping_modules"] == ["loopx/capabilities/pr_review_queue"]
    assert peer_for_unrelated["pending_base_pr"] is True
    assert peer_for_unrelated["pending_base_overlap"] is False
    peer_for_pending_target = _by_number(pending_then_unrelated[(REPO, 1)])[2]
    assert peer_for_pending_target["pending_base_pr"] is False
    assert peer_for_pending_target["pending_base_overlap"] is False
    actual_overlap = _by_number(_compute_open_pr_module_overlaps(
        [_pr(1, [{"path": runtime_a}, {"path": capability_a}]), _pr(3, [{"path": runtime_b}])],
        default_repository=REPO,
    )[(REPO, 3)])[1]
    assert actual_overlap["pending_base_pr"] is True
    assert actual_overlap["pending_base_overlap"] is True
    declared_overlap = _by_number(_compute_open_pr_module_overlaps(
        [
            _pr(4, [{"path": capability_a}], pending_base_paths=["loopx/capabilities/pr_review_queue/"]),
            _pr(5, [{"path": capability_b}]),
        ],
        default_repository=REPO,
    )[(REPO, 5)])[4]
    assert declared_overlap["pending_base_pr"] is True
    assert declared_overlap["pending_base_overlap"] is True
    now = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)
    closed_pending = _by_number(_compute_open_pr_module_overlaps(
        [
            _pr(7, [{"path": runtime_a}]),
            _pr(8, [{"path": runtime_a}], state="MERGED", mergedAt="2026-12-26T10:00:00Z"),
        ],
        default_repository=REPO, reference_time=now,
    )[(REPO, 7)])[8]
    assert closed_pending["pending_base_pr"] is True
    assert closed_pending["pending_base_overlap"] is False
    shallow_pending = _by_number(_compute_open_pr_module_overlaps(
        [
            _pr(9, [{"path": "loopx/control_plane/scheduler/a.py"}],
                pending_base_paths=["loopx/control_plane/"]),
            _pr(10, [{"path": "loopx/control_plane/scheduler/b.py"}]),
        ],
        default_repository=REPO,
    )[(REPO, 10)])[9]
    assert shallow_pending["pending_base_pr"] is True
    assert shallow_pending["pending_base_overlap"] is True
