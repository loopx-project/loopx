from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import loopx.cli_commands.pr_review as pr_review_cli_module
import loopx.pr_review as pr_review_module
import loopx.pr_review_merge_readiness as merge_readiness_module
import loopx.capabilities.pr_review_queue.github_source as github_source_module
import pytest
from loopx.capabilities.machine_configuration.builtins import (
    build_builtin_machine_configuration_registry,
)
from loopx.capabilities.machine_configuration.store import (
    configure_machine_configuration,
    plan_machine_configuration_update,
)

HEAD_1 = "a" * 40
HEAD_2 = "b" * 40


def test_state_filter_defaults_open_but_exact_targets_are_lifecycle_neutral() -> None:
    assert pr_review_module.normalize_pr_state_filter(None) == "open"
    assert pr_review_module.normalize_pr_state_filter("unknown") == "open"
    assert (
        pr_review_cli_module._resolve_pr_review_state_filter(
            None, target_exact_heads=[]
        )
        == "open"
    )
    assert (
        pr_review_cli_module._resolve_pr_review_state_filter(
            None, target_exact_heads=[f"1@{HEAD_1}"]
        )
        == "all"
    )
    assert (
        pr_review_cli_module._resolve_pr_review_state_filter(
            "open", target_exact_heads=[f"1@{HEAD_1}"]
        )
        == "open"
    )


def test_live_scan_omitted_state_queries_open_and_bounded_recent_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def fake_run_gh_json(args: list[str], *, cwd: Path | None = None) -> object:
        del cwd
        calls.append(args)
        return []

    monkeypatch.setattr(pr_review_module, "_run_gh_json", fake_run_gh_json)

    scan = pr_review_module.scan_github_pull_requests(
        repo="owner/repo",
        limit=10,
    )

    assert [item["state"] for item in scan["states"]] == ["open"]
    assert scan["overlap_peers"] == []
    assert len(calls) == 2
    assert calls[0][calls[0].index("--state") + 1] == "open"
    assert calls[1][calls[1].index("--state") + 1] == "closed"
    search = calls[1][calls[1].index("--search") + 1]
    updated, _, ordering = search.partition(" ")
    assert updated.startswith("updated:>=")
    assert len(updated.removeprefix("updated:>=")) == 10
    assert ordering == "sort:updated-desc"


def test_scan_enriches_changed_helpers_only_for_overlapping_code_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(timezone.utc)
    recent_at = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    paths = {
        21: "docs/a.md", 22: "docs/b.md",
        31: "loopx/control_plane/turn_driver/a.py",
        32: "loopx/capabilities/pr_review_queue/b.py",
        41: "loopx/control_plane/runtime/a.py",
        42: "loopx/control_plane/runtime/b.py",
        43: "loopx/control_plane/runtime/b.py",
        51: "docs/closed.md",
    }
    rows = [
        {
            "number": number, "title": f"PR {number}", "state": "OPEN", "isDraft": False,
            "changedFiles": 1, "headRefOid": "a" * 40, "baseRefOid": "c" * 40,
            "updatedAt": "2026-08-12T00:00:00Z",
        }
        for number in paths if number not in (43, 51)
    ]
    closed_rows = [
        {
            "number": number, "title": f"PR {number}", "state": "MERGED", "isDraft": False,
            "changedFiles": 1, "additions": 1, "deletions": 0,
            "files": [{"path": paths[number], "additions": 1, "deletions": 0}],
            "updatedAt": recent_at, "closedAt": recent_at, "mergedAt": recent_at,
        }
        for number in (43, 51)
    ]
    calls: list[list[str]] = []
    patch = "--- a/x.py\n+++ b/x.py\n@@ -0,0 +1,1 @@\n+def candidate_helper(path):\n"

    def fake_gh(args: list[str], *, cwd: Path | None = None) -> object:
        del cwd
        calls.append(args)
        if args[:2] == ["pr", "list"]:
            return rows if args[args.index("--state") + 1] == "open" else closed_rows
        if args[:3] == ["api", "--paginate", "--slurp"]:
            matched = next(number for number in (41, 42, 43)
                           if f"/pulls/{number}/files" in args[3])
            return [[{"filename": paths[matched], "additions": 1, "deletions": 0, "patch": patch}]]
        raise AssertionError(args)

    def fake_attach(row: dict[str, object], **_kwargs: object) -> bool:
        row["files"] = [{"path": paths[int(row["number"])]}]
        row["reviews"] = []
        row["reviews_complete"] = True
        return True

    monkeypatch.setattr(pr_review_module, "_run_gh_json", fake_gh)
    monkeypatch.setattr(pr_review_module, "_attach_pr_review_details", fake_attach)
    scan = pr_review_module.scan_github_pull_requests(repo="owner/repo", limit=10, wait_for_ci=False)
    api_targets = sorted(
        int(call[3].split("/pulls/", 1)[1].split("/files", 1)[0])
        for call in calls if call[:3] == ["api", "--paginate", "--slurp"]
    )
    assert api_targets == [41, 42, 43]
    by_number = {row["number"]: row for row in scan["pull_requests"]}
    for number in (21, 22, 31, 32):
        assert "changed_helpers" not in by_number[number]["files"][0]
    for number in (41, 42):
        assert by_number[number]["files"][0]["changed_helpers"] == ["candidate_helper"]
    peers = {row["number"]: row for row in scan["overlap_peers"]}
    assert set(peers) == {43, 51}
    assert peers[43]["files"][0]["changed_helpers"] == ["candidate_helper"]
    assert "changed_helpers" not in peers[51]["files"][0]


def test_scan_fetches_helpers_once_when_graphql_files_are_truncated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    path_a = "loopx/control_plane/runtime/a.py"
    path_b = "loopx/control_plane/runtime/b.py"
    rows = [
        {"number": 41, "title": "PR 41", "state": "OPEN", "isDraft": False,
         "changedFiles": 1, "additions": 1, "deletions": 0,
         "headRefOid": "a" * 40, "baseRefOid": "c" * 40,
         "updatedAt": now, "createdAt": now, "author": {"login": "agent"}},
        {"number": 42, "title": "PR 42", "state": "OPEN", "isDraft": False,
         "changedFiles": 2, "additions": 2, "deletions": 0,
         "headRefOid": "b" * 40, "baseRefOid": "c" * 40,
         "updatedAt": now, "createdAt": now, "author": {"login": "agent"}},
    ]
    detail_files = {41: [{"path": path_a, "additions": 1, "deletions": 0}],
                    42: [{"path": path_b, "additions": 1, "deletions": 0}]}
    rest_files = {
        41: [[{"filename": path_a, "additions": 1, "deletions": 0,
               "patch": "@@ -1 +1 @@\n context\n"}]],
        42: [[{"filename": path_a, "additions": 1, "deletions": 0,
               "patch": "@@ -1 +1 @@\n context\n"},
              {"filename": path_b, "additions": 1, "deletions": 0,
               "patch": "@@ -1 +1 @@\n context\n"}]],
    }
    calls: list[list[str]] = []
    by_number = {row["number"]: row for row in rows}

    def fake_gh(args: list[str], *, cwd: Path | None = None) -> object:
        del cwd
        calls.append(args)
        if args[:2] == ["pr", "list"]:
            return rows if args[args.index("--state") + 1] == "open" else []
        if args[:2] == ["pr", "view"]:
            number = int(args[2])
            fields = set(args[args.index("--json") + 1].split(","))
            row = by_number[number]
            if "files" in fields:
                return {key: row[key] for key in (
                    "headRefOid", "baseRefOid", "createdAt")} | {
                    "body": "", "files": detail_files[number],
                    "reviewDecision": "REVIEW_REQUIRED", "mergeStateStatus": "CLEAN",
                    "mergeable": "MERGEABLE", "commits": [], "reviews": []}
            return {key: row[key] for key in (
                "headRefOid", "baseRefOid", "changedFiles", "additions", "deletions")}
        if args[:3] == ["api", "--paginate", "--slurp"]:
            number = int(args[3].split("/pulls/", 1)[1].split("/files", 1)[0])
            return rest_files[number]
        raise AssertionError(args)

    monkeypatch.setattr(pr_review_module, "_run_gh_json", fake_gh)
    scan = pr_review_module.scan_github_pull_requests(
        repo="owner/repo", limit=10, wait_for_ci=False)
    api_counts: dict[int, int] = {}
    for call in calls:
        if call[:3] == ["api", "--paginate", "--slurp"]:
            number = int(call[3].split("/pulls/", 1)[1].split("/files", 1)[0])
            api_counts[number] = api_counts.get(number, 0) + 1
    assert api_counts == {41: 1, 42: 1}
    by_scan = {row["number"]: row for row in scan["pull_requests"]}
    assert len(by_scan[42]["files"]) == 2
    assert all("_changed_helpers_complete" not in row for row in scan["pull_requests"])


def _rows() -> list[dict[str, object]]:
    return [
        {
            "number": 1,
            "title": "one",
            "state": "OPEN",
            "changedFiles": 1,
            "headRefOid": HEAD_1,
            "baseRefOid": "c" * 40,
            "updatedAt": "2026-08-12T00:00:00Z",
        },
        {
            "number": 2,
            "title": "two",
            "state": "OPEN",
            "changedFiles": 1,
            "headRefOid": HEAD_2,
            "baseRefOid": "c" * 40,
            "updatedAt": "2026-08-12T00:00:00Z",
        },
    ]


def _successful_check(*, name, status, conclusion):
    return {
        "name": name,
        "status": status,
        "conclusion": conclusion,
    }


def _fake_run_gh_json(args: list[str], *, cwd: Path | None = None):
    if args[0] == "pr" and args[1] == "list":
        return _rows()
    if args[0] == "pr" and args[1] == "view":
        number = args[2]
        checks = (
            [{"name": "build", "status": "IN_PROGRESS", "conclusion": ""}]
            if number == "2"
            else [
                _successful_check(name="pytest", status="COMPLETED", conclusion="SUCCESS"),
                _successful_check(name="lint", status="COMPLETED", conclusion="FAILURE"),
            ]
        )
        return {
            "headRefOid": HEAD_1 if number == "1" else HEAD_2,
            "baseRefOid": "c" * 40,
            "body": f"Body for PR {number}",
            "comments": [],
            "files": [
                {
                    "path": f"src/pr_{number}.py",
                    "additions": int(number),
                    "deletions": 0,
                }
            ],
            "reviewDecision": "REVIEW_REQUIRED",
            "mergeStateStatus": "CLEAN",
            "mergeable": "MERGEABLE",
            "createdAt": "2026-08-11T00:00:00Z",
            "commits": [
                {
                    "authoredDate": "2026-08-12T00:00:00Z",
                    "committedDate": "2026-08-12T00:00:00Z",
                }
            ],
            "reviews": [],
            "statusCheckRollup": checks,
        }
    return {}


def test_pr_list_keeps_nested_details_in_bounded_per_pr_reads(monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake(args: list[str], *, cwd: Path | None = None):
        calls.append(args)
        return _fake_run_gh_json(args, cwd=cwd)

    monkeypatch.setattr(pr_review_module, "_run_gh_json", fake)
    scan = pr_review_module.scan_github_pull_requests(
        repo="huangruiteng/loopx",
        limit=10,
        state_filter="open",
    )

    list_call = next(args for args in calls if args[0] == "pr" and args[1] == "list")
    json_fields = list_call[list_call.index("--json") + 1].split(",")
    assert "statusCheckRollup" not in json_fields
    assert "body" not in json_fields
    assert "files" not in json_fields
    assert "reviewDecision" not in json_fields
    assert "mergeStateStatus" not in json_fields
    assert "createdAt" in json_fields
    assert {"commits", "reviews"}.isdisjoint(json_fields)

    rows = scan["pull_requests"]
    assert len(rows) == 2
    assert rows[0]["statusCheckRollup"] == [
        {"name": "pytest", "status": "COMPLETED", "conclusion": "SUCCESS"},
        {"name": "lint", "status": "COMPLETED", "conclusion": "FAILURE"},
    ]
    assert rows[1]["statusCheckRollup"] == [
        {"name": "build", "status": "IN_PROGRESS", "conclusion": ""},
    ]
    detail_calls = [args for args in calls if args[:2] == ["pr", "view"]]
    assert sorted(args[2] for args in detail_calls) == ["1", "2"]
    assert all(
        args[args.index("--json") + 1]
        == "headRefOid,baseRefOid,body,files,reviewDecision,mergeStateStatus,mergeable,createdAt,commits,reviews,statusCheckRollup,comments"
        for args in detail_calls
    )
    assert rows[0]["body"] == "Body for PR 1"
    assert rows[0]["files"] == [
        {"path": "src/pr_1.py", "additions": 1, "deletions": 0}
    ]
    assert rows[0]["reviewDecision"] == "REVIEW_REQUIRED"
    assert rows[0]["mergeStateStatus"] == "CLEAN"
    assert rows[0]["mergeable"] == "MERGEABLE"
    assert rows[0]["commits"][0]["committedDate"] == "2026-08-12T00:00:00Z"
    assert rows[0]["reviews"] == []


def test_pr_list_detail_reads_are_bounded_and_keep_queue_order(monkeypatch) -> None:
    active = 0
    peak = 0
    lock = threading.Lock()

    def fake_list(args: list[str], *, cwd: Path | None = None):
        if args[0:2] == ["pr", "list"]:
            return [
                {
                    "number": number,
                    "title": f"PR {number}",
                    "state": "OPEN",
                    "updatedAt": "2026-08-12T00:00:00Z",
                }
                for number in range(1, 13)
            ]
        raise AssertionError(f"unexpected gh invocation: {args}")

    def fake_details(
        row: dict[str, object],
        *,
        repository: str | None,
        cwd: Path | None = None,
        run_gh_json=None,
        **_kwargs: object,
    ) -> bool:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.01)
        with lock:
            active -= 1
        row["createdAt"] = "2026-08-11T00:00:00Z"
        row["commits"] = []
        row["reviews"] = []
        row["statusCheckRollup"] = []
        return True

    monkeypatch.setattr(pr_review_module, "_run_gh_json", fake_list)
    monkeypatch.setattr(
        pr_review_module, "_attach_pr_review_details", fake_details
    )

    scan = pr_review_module.scan_github_pull_requests(
        repo="huangruiteng/loopx",
        limit=20,
        state_filter="open",
    )

    assert [row["number"] for row in scan["pull_requests"]] == list(range(1, 13))
    assert peak > 1
    assert peak <= github_source_module.PR_REVIEW_DETAIL_MAX_WORKERS
    assert scan["states"][0]["detail_read_failures"] == 0


def test_pr_list_failed_check_lookup_leaves_rollup_absent(monkeypatch) -> None:
    def fake(args: list[str], *, cwd: Path | None = None):
        if args[0] == "pr" and args[1] == "list":
            return _rows()
        raise RuntimeError("detail unavailable")

    monkeypatch.setattr(pr_review_module, "_run_gh_json", fake)
    scan = pr_review_module.scan_github_pull_requests(
        repo="huangruiteng/loopx",
        limit=10,
        state_filter="open",
    )
    rows = scan["pull_requests"]
    assert all("statusCheckRollup" not in row for row in rows)
    assert scan["complete"] is False
    assert scan["states"][0]["detail_read_failures"] == 2
    assert scan["states"][0]["source_read_valid"] is False


def test_pr_list_paginates_files_when_graphql_detail_is_truncated(monkeypatch) -> None:
    row = _rows()[0]
    row["changedFiles"] = 101
    rest_files = [
        {"filename": f"src/file_{index}.py", "additions": index, "deletions": 0}
        for index in range(101)
    ]
    row.update(additions=sum(item["additions"] for item in rest_files), deletions=0)
    calls: list[list[str]] = []

    def fake(args: list[str], *, cwd: Path | None = None):
        calls.append(args)
        if args[:2] == ["pr", "list"]:
            return [row]
        if args[:2] == ["pr", "view"]:
            if "files" not in args[args.index("--json") + 1].split(","):
                return dict(row)
            details = _fake_run_gh_json(args, cwd=cwd)
            details["files"] = details["files"] * 100
            return details
        if args[:3] == ["api", "--paginate", "--slurp"]:
            return [rest_files[:100], rest_files[100:]]
        raise AssertionError(args)

    monkeypatch.setattr(pr_review_module, "_run_gh_json", fake)
    scan = pr_review_module.scan_github_pull_requests(
        repo="huangruiteng/loopx",
        limit=10,
        state_filter="open",
    )

    assert scan["states"][0]["source_read_valid"] is True
    assert len(scan["pull_requests"][0]["files"]) == 101
    assert scan["pull_requests"][0]["files"][-1]["path"] == "src/file_100.py"
    assert ["api", "--paginate", "--slurp"] in [call[:3] for call in calls]


@pytest.mark.parametrize("exact_target", [False, True])
@pytest.mark.parametrize("drift", [
    None, "headRefOid", "baseRefOid", "changedFiles", "additions", "deletions",
    "unavailable", "duplicate_path",
])
def test_paginated_files_require_a_complete_unchanged_snapshot(
    monkeypatch, exact_target: bool, drift: str | None,
) -> None:
    listed = _rows()[0] | {"changedFiles": 101, "additions": 101, "deletions": 0}
    rest_files = [
        {"filename": f"src/file_{index}.py", "additions": 1, "deletions": 0}
        for index in range(101)
    ]
    if drift == "duplicate_path":
        rest_files[-1] = dict(rest_files[0])
    inventory_read = False
    calls = []

    def github(args, *, cwd=None):
        nonlocal inventory_read
        calls.append(args)
        assert "statusCheckRollup" not in ",".join(args)
        if args[:2] == ["pr", "list"]:
            return [dict(listed)]
        if args[:3] == ["api", "--paginate", "--slurp"]:
            inventory_read = True
            return [rest_files[:100], rest_files[100:]]
        fields = args[args.index("--json") + 1].split(",")
        if "files" in fields:
            # The initial detail belongs to the original head; the REST pages
            # can come from a later revision with the same number of files.
            return _fake_run_gh_json(args, cwd=cwd) | {"files": [{}] * 100}
        current = dict(listed)
        if inventory_read:
            if drift == "unavailable":
                raise RuntimeError("version readback unavailable")
            if drift in {"headRefOid", "baseRefOid"}:
                current[drift] = "d" * 40
            elif drift in {"changedFiles", "additions", "deletions"}:
                current[drift] += 1
        return current

    if exact_target:
        def scan():
            return github_source_module.scan_github_pull_request_targets(
                repository="owner/repo", exact_heads=[f"1@{HEAD_1}"],
                run_gh_json=github, wait_for_ci=False,
            )

        if drift is not None:
            with pytest.raises(RuntimeError, match="detail read was incomplete"):
                scan()
            return
        result = scan()
    else:
        monkeypatch.setattr(pr_review_module, "_run_gh_json", github)
        result = pr_review_module.scan_github_pull_requests(
            repo="owner/repo", limit=10, wait_for_ci=False,
        )
        if drift is not None:
            assert result["complete"] is False
            assert result["states"][0]["detail_read_failures"] == 1
            assert "files" not in result["pull_requests"][0]
            return
    assert result["complete"] is True
    assert len(result["pull_requests"][0]["files"]) == 101


def test_pr_list_marks_source_incomplete_when_rest_files_are_still_truncated(
    monkeypatch,
) -> None:
    row = _rows()[0]
    row["changedFiles"] = 101

    def fake(args: list[str], *, cwd: Path | None = None):
        if args[:2] == ["pr", "list"]:
            return [row]
        if args[:2] == ["pr", "view"]:
            details = _fake_run_gh_json(args, cwd=cwd)
            details["files"] = details["files"] * 100
            return details
        if args[:3] == ["api", "--paginate", "--slurp"]:
            return [[{"filename": f"src/file_{index}.py"} for index in range(100)]]
        raise AssertionError(args)

    monkeypatch.setattr(pr_review_module, "_run_gh_json", fake)
    scan = pr_review_module.scan_github_pull_requests(
        repo="huangruiteng/loopx",
        limit=10,
        state_filter="open",
    )

    assert scan["complete"] is False
    assert scan["states"][0]["detail_read_failures"] == 1
    assert "files" not in scan["pull_requests"][0]


@pytest.mark.parametrize(
    "comparison_state",
    ["current", "stale_candidate", "wrong_head_parent", "unavailable", "changed_snapshot",
     "draft_with_candidate", "draft_without_candidate", "missing_draft_state"],
)
def test_exact_target_reads_merge_comparison_without_scanning_queue(
    comparison_state: str,
) -> None:
    calls: list[list[str]] = []
    repository = "owner/repo"
    targets = [f"1@{HEAD_1}", f"2@{HEAD_2}"]
    proposal_base, target_tip = "c" * 40, "d" * 40
    rows = {
        row["number"]: row | {
            "baseRefName": "main", "isDraft": False, "url": f"https://github.com/{repository}/pull/{row['number']}",
        }
        for row in _rows()
    }

    def fake(args: list[str], *, cwd: Path | None = None):
        calls.append(args)
        assert "statusCheckRollup" not in ",".join(args)
        if args[:2] == ["api", "graphql"]:
            assert "isDraft" in next(arg for arg in args if arg.startswith("query="))
            number = int(next(arg for arg in args if arg.startswith("number=")).split("=")[1])
            snapshot = rows[number]
            candidate_base = proposal_base if comparison_state == "stale_candidate" else target_tip
            candidate_head = proposal_base if comparison_state == "wrong_head_parent" else snapshot["headRefOid"]
            candidate = {
                "oid": f"e{number:039x}",
                "parents": {"totalCount": 2, "nodes": [
                    {"oid": candidate_base}, {"oid": candidate_head},
                ]},
            }
            current = snapshot | {
                "baseRef": {"name": "main", "target": {"oid": target_tip}},
                "potentialMergeCommit": None if comparison_state in {"unavailable", "draft_without_candidate"} else candidate,
            }
            if comparison_state == "changed_snapshot":
                current["baseRefOid"] = target_tip
            if comparison_state in {"draft_with_candidate", "draft_without_candidate"}:
                current["isDraft"] = True
            if comparison_state == "missing_draft_state":
                current.pop("isDraft")
            return {"data": {"repository": {"pullRequest": current}}}
        assert args[:2] == ["pr", "view"]
        requested_fields = set(args[args.index("--json") + 1].split(","))
        if "number" in requested_fields:
            return dict(rows[int(args[2])])
        return _fake_run_gh_json(args, cwd=cwd)

    def scan_targets():
        return github_source_module.scan_github_pull_request_targets(
            repository=repository, exact_heads=targets, run_gh_json=fake, wait_for_ci=False,
        )

    if comparison_state in {"changed_snapshot", "draft_with_candidate", "draft_without_candidate", "missing_draft_state"}:
        with pytest.raises(RuntimeError, match="changed during merge comparison read"):
            scan_targets()
        return
    scan = scan_targets()
    assert scan["complete"] is True
    assert scan["mode"] == "exact_targets"
    assert scan["requested_exact_heads"] == targets
    assert [row["number"] for row in scan["pull_requests"]] == [1, 2]
    assert [call[:2] for call in calls] == [["pr", "view"], ["pr", "view"], ["api", "graphql"]] * 2

    packet = pr_review_module.build_pr_review_packet(
        pull_requests=scan["pull_requests"], repository=repository, limit=2,
        source="github_cli_exact_targets", source_scan=scan,
        target_exact_heads=targets, wait_for_ci=False,
    )
    for row in packet["pull_requests"]:
        assert row["base_oid"] == proposal_base
        assert row["scale"]["changed_files"] == 1
        assert row["review_action_kind"] == "review_pull_request_exact_head"
        assert row["repository"] == repository
        assert row["review_plan"]["target"]["repository"] == repository
        assert row["review_plan"]["result_template"]["target_repository"] == repository
        proposal_commands = [
            command for command in row["evidence_commands"] if command.startswith("gh pr ")
        ]
        assert len(proposal_commands) == 4
        assert all(f" --repo {repository} " in command for command in proposal_commands)
        comparison_commands = [command for command in row["evidence_commands"] if "FETCH_HEAD" in command]
        if comparison_state == "current":
            merge_oid = f"e{row['number']:039x}"
            assert row["merge_comparison"] == {
                "base_oid": target_tip, "head_oid": row["head_oid"], "merge_oid": merge_oid,
            }
            assert len(comparison_commands) == 1
            assert f'"{merge_oid} {target_tip} {row["head_oid"]}"' in comparison_commands[0]
            assert comparison_commands[0] in pr_review_module.render_pr_review_markdown(packet)
        else:
            assert "merge_comparison" not in row
            assert comparison_commands == []


@pytest.mark.parametrize("merge_history", [True, False])
def test_exact_target_scope_budget_uses_git_parents_not_commit_titles(tmp_path, merge_history):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.name", "Scope Test")
    git("config", "user.email", "scope-test@example.invalid")
    git("commit", "--allow-empty", "-m", "base")
    base = git("rev-parse", "HEAD")
    (tmp_path / "observations.txt").write_text("observation\n" * 853, encoding="utf-8")
    git("add", "observations.txt")
    git("commit", "-m", "observations")
    head = git("rev-parse", "HEAD")
    tree = git("rev-parse", "HEAD^{tree}")
    for number in range(3):
        if merge_history:
            side = git("commit-tree", tree, "-p", base, "-m", f"Independent side {number}")
            head = git("commit-tree", tree, "-p", head, "-p", side, "-m", f"Integrate side {number}")
        else:
            head = git("commit-tree", tree, "-p", head, "-m", f"Merge prose only {number}")
    row = _rows()[0] | {"headRefOid": head, "baseRefOid": base, "additions": 853, "deletions": 0}

    def provider(args, *, cwd):
        assert args[:2] == ["pr", "view"]
        if "number" in args[args.index("--json") + 1].split(","):
            return dict(row)
        return _fake_run_gh_json(args, cwd=cwd) | row | {"commits": [
            {"oid": head, "messageHeadline": "Merge prose only"}
        ]}

    scan = github_source_module.scan_github_pull_request_targets(
        repository="owner/repo", exact_heads=[f"1@{head}"], cwd=tmp_path,
        run_gh_json=provider, wait_for_ci=False,
    )
    budget = scan["pull_requests"][0]["scope_budget"]
    assert budget["merge_commit_count"] == (3 if merge_history else 0)
    assert budget["status"] == ("large_scope" if merge_history else "within_budget")
    unknown = github_source_module._assess_exact_scope_budget(row | {"reviews": []}, cwd=tmp_path / "missing")
    assert unknown["merge_commit_count"] is None
    assert unknown["commit_count"] is None
    assert unknown["request_changes_rounds"] == 0
    assert unknown["history_complete"] is False


def test_scope_budget_counts_qualified_review_facts_and_ignores_quotes():
    fallback = _full_review_body(HEAD_1, verdict="REQUEST_CHANGES", author_fallback=True)
    identity = {"commit": {"oid": HEAD_1}, "author": {"login": "contributor"}, "state": "COMMENTED"}
    rows = [identity | {"body": "```md\n" + fallback + "\n```"} for _ in range(5)]
    rows += [identity | {"body": fallback, "author": {"login": "peer"}}]
    rows += [identity | {"body": fallback, "commit": {"oid": HEAD_2}}]
    rows += [identity | {"body": fallback.replace("REQUEST_CHANGES", "APPROVE")}]
    rows += [identity | {"body": fallback}]
    rows += [{"state": "CHANGES_REQUESTED", "commit": {"oid": HEAD_2}}] * 2
    pr = {"reviews": rows, "author": {"login": "contributor"}, "reviews_complete": True}
    assert github_source_module._scope_request_changes_count(pr) == 2
    assert github_source_module._scope_request_changes_count(pr | {"reviews_complete": False}) is None
    assert github_source_module._scope_request_changes_count(pr | {"reviews": [{"state": "CHANGES_REQUESTED"}]}) is None


@pytest.mark.parametrize(("placement", "counted"), [
    ("inline", False),
    ("block", False),
    ("lazy_block", False),
    ("html_quote", False),
    ("html_quote_after_prose", False),
    ("html_quote_after_prose_then_declaration", True),
    ("html_paragraph_then_heading", True),
    ("html_paragraph_then_standalone_title", True),
    ("html_paragraph_then_quote", False),
    ("html_slash_quote_after_prose", False),
    ("html_slash_quote_then_declaration", True),
    ("html_slash_void_then_declaration", True),
    ("html_slash_foreign_then_declaration", True),
    ("html_pre", False),
    ("html_nested", False),
    ("html_code", False),
    ("html_table", False),
    ("html_section", False),
    ("closed_html_then_declaration", True),
    ("html_void_then_declaration", True),
    ("html_inline_close_example", False),
    ("html_then_declaration", True),
    ("escaped_example_then_declaration", True),
    ("multiline_code_example_then_declaration", True),
    ("link_title_example_then_declaration", True),
    ("reference_target_example_then_declaration", True),
    ("bare", True),
    ("heading", True),
    ("strong", True),
])
def test_scope_budget_counts_only_declared_fallback_titles(tmp_path, placement, counted):
    reviews = []
    for number in range(1, 6):
        head = hex(number)[2:] * 40
        fallback = _full_review_body(head, verdict="REQUEST_CHANGES", author_fallback=True)
        title, content = fallback.split("\n", 1)
        placed_title = {
            "block": f"> {title}",
            "inline": f"The previous review contains the title {title} for this case.",
            "lazy_block": f"> The previous review says\n{title}",
            "html_quote": f'<blockquote cite="https://example.test/review">\n\n{title}\n\n</blockquote>',
            "html_quote_after_prose": f"Previous review <blockquote>\n\n## {title}\n\n</blockquote>",
            "html_quote_after_prose_then_declaration":
                f"Previous review <blockquote>\n\n## {title}\n\nEnd of quotation </blockquote>\n\n{title}",
            "html_paragraph_then_heading": f"Previous review <p>with a paragraph\n\n## {title}",
            "html_paragraph_then_standalone_title": f"Previous review <p>with a paragraph\n\n{title}",
            "html_paragraph_then_quote": f"Previous review <p><blockquote>\n\n## {title}",
            "html_slash_quote_after_prose": f"Previous review <blockquote />\n\n## {title}",
            "html_slash_quote_then_declaration":
                f"Previous review <blockquote />\n\n## {title}\n\n</blockquote>\n\n{title}",
            "html_slash_void_then_declaration": f"Previous review <br />\n\n## {title}",
            "html_slash_foreign_then_declaration": f"<svg />\n\n## {title}",
            "html_pre": f"<pre>\n\n{title}\n\n</pre>",
            "html_nested": f"<div><BLOCKQUOTE>\n\n<pre>\n\n{title}\n\n</pre>\n\n</BLOCKQUOTE></div>",
            "html_inline_close_example": f"<blockquote>\n\n`</blockquote>`\n\n{title}\n\n</blockquote>",
            "html_code": f"<div><code>\n\n{title}\n\n</code></div>",
            "html_table": f"<table><caption>Example</caption><tr><td>\n\n{title}\n\n</td></tr></table>",
            "html_section": f"<details><summary>Review example</summary>\n\n## {title}\n\n</details>",
            "closed_html_then_declaration": f"<div><code>example</code></div>\n\n{title}",
            "html_void_then_declaration": f"<hr>\n\n{title}",
            "html_then_declaration": f"<blockquote>\n\nexample\n\n</blockquote>\n\n{title}",
            "escaped_example_then_declaration": f"`<blockquote>`\n\n{title}",
            "multiline_code_example_then_declaration": f"The literal `start\nwith <blockquote>`\n\n{title}",
            "link_title_example_then_declaration":
                f'[Previous review](https://example.test/review "<blockquote>")\n\n{title}',
            "reference_target_example_then_declaration": f"[Previous review]: <blockquote>\n\n{title}",
            "bare": title,
            "heading": f"## {title}",
            "strong": f"**{title}**",
        }[placement]
        reviews.append({"state": "COMMENTED", "author": {"login": "contributor"},
                        "commit": {"oid": head}, "body": f"{placed_title}\n{content}"})
    row = {
        "changedFiles": 1, "additions": 1200, "deletions": 0,
        "author": {"login": "contributor"}, "reviews": reviews, "reviews_complete": True,
    }
    budget = github_source_module._assess_exact_scope_budget(row, cwd=tmp_path)
    assert budget["request_changes_rounds"] == (5 if counted else 0)
    assert budget["status"] == ("large_scope" if counted else "elevated_scope")


@pytest.mark.parametrize("complete_history", [True, False])
def test_exact_historical_scope_reads_author_only_review_history(tmp_path, complete_history):
    row = _rows()[0] | {"state": "CLOSED", "additions": 1200, "deletions": 0,
                        "author": {"login": "contributor"}}
    body = _full_review_body(HEAD_1, verdict="REQUEST_CHANGES", author_fallback=True)
    calls = []

    def provider(args, *, cwd):
        calls.append(args)
        if args[0] == "api":
            assert args == ["api", "--paginate", "--slurp", "repos/owner/repo/pulls/1/reviews?per_page=100"]
            if not complete_history:
                return {"message": "review history unavailable"}
            return [[{"id": 10, "commit_id": HEAD_1, "html_url": "https://github.com/owner/repo/pull/1#review",
                      "user": {"login": "contributor", "type": "User"}, "state": "COMMENTED", "body": body}]]
        assert args[:2] == ["pr", "view"]
        fields = set(args[args.index("--json") + 1].split(","))
        if "number" in fields:
            return dict(row)
        details = _fake_run_gh_json(args, cwd=cwd) | row
        details["reviews"] = [{"state": "COMMENTED", "author": {"login": "contributor"}, "body": body}]
        return details

    scan = github_source_module.scan_github_pull_request_targets(
        repository="owner/repo", exact_heads=[f"1@{HEAD_1}"], cwd=tmp_path,
        run_gh_json=provider, wait_for_ci=False,
    )
    budget = scan["pull_requests"][0]["scope_budget"]
    assert budget["request_changes_rounds"] == (1 if complete_history else None)
    assert sum(args[0] == "api" for args in calls) == 1

    calls.clear()
    ordinary = dict(row)
    assert github_source_module.attach_pr_review_details(
        ordinary, repository="owner/repo", cwd=tmp_path, run_gh_json=provider, wait_for_ci=False,
    )
    assert all(args[0] != "api" for args in calls)


def test_exact_target_read_fails_closed_when_remote_head_changed(
    monkeypatch,
) -> None:
    def fake(args: list[str], *, cwd: Path | None = None):
        row = _rows()[0]
        row["headRefOid"] = HEAD_2
        return row

    with pytest.raises(ValueError, match="head changed"):
        github_source_module.scan_github_pull_request_targets(
            repository="owner/repo",
            exact_heads=[f"1@{HEAD_1}"],
            run_gh_json=fake,
        )


def test_security_policy_keeps_public_entry_classification_after_move() -> None:
    assert pr_review_module._file_area(".github/SECURITY.md") == (
        "public_entry_or_policy"
    )


def test_agent_instruction_files_are_behavior_bearing_surfaces() -> None:
    assert pr_review_module._file_area("skills/loopx-project/SKILL.md") == (
        "agent_instruction_surface"
    )
    assert pr_review_module._file_area(".github/copilot.instructions.md") == (
        "agent_instruction_surface"
    )
    assert pr_review_module._file_area("AGENTS.md") == "agent_instruction_surface"


def test_agent_instruction_surface_gets_behavior_risk_and_review_depth() -> None:
    files = [
        {
            "path": "skills/loopx-project/SKILL.md",
            "area": "agent_instruction_surface",
            "additions": 20,
            "deletions": 2,
        }
    ]

    hint = pr_review_module._metadata_risk_hint({}, files, {"total": 1})
    analysis = pr_review_module._main_regression_analysis({}, files)

    assert hint["level"] == "medium"
    assert pr_review_module._review_depth(files) == "agent_behavior_review"
    assert analysis["risk_level"] == "medium"
    assert any(
        "Automatically loaded agent instructions" in item
        for item in analysis["potential_regressions"]
    )
    assert any(
        "pre-change, disabled, and enabled instruction surfaces" in item
        for item in analysis["verification_focus"]
    )


def _queue_pr(
    number: int,
    *,
    author: str,
    ready_at: str,
    updated_at: str,
    review_decision: str = "REVIEW_REQUIRED",
    reviews: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    head = f"{number:040x}"
    return {
        "number": number,
        "title": f"PR {number}",
        "url": f"https://github.com/owner/repo/pull/{number}",
        "state": "OPEN",
        "author": {"login": author},
        "createdAt": ready_at,
        "updatedAt": updated_at,
        "headRefOid": head,
        "isDraft": False,
        "reviewDecision": review_decision,
        "mergeStateStatus": "CLEAN",
        "files": [{"path": "src/runtime.py", "additions": 1, "deletions": 0}],
        "commits": [
            {
                "authoredDate": ready_at,
                "committedDate": ready_at,
                "messageHeadline": "change runtime",
            }
        ],
        "reviews": reviews or [],
    }


def _full_review_body(
    head: str,
    *,
    verdict: str = "APPROVE",
    author_fallback: bool = False,
) -> str:
    fallback = ""
    if author_fallback:
        fallback = (
            "Approval conclusion (author-owned PR; GitHub blocks formal self-approval)"
            if verdict == "APPROVE"
            else "Request changes conclusion (author-owned PR; GitHub blocks formal self-review)"
        ) + "\n\n"
    return fallback + (Path(__file__).parents[1] / "examples/fixtures/pr-review.body.md").read_text().replace("HEAD_OID", head).replace("VERDICT", verdict)


@pytest.mark.parametrize("failures", [1, 2])
@pytest.mark.parametrize("exact_target", [False, True])
@pytest.mark.parametrize("approved", [False, True])
def test_required_review_history_recovers_without_inventing_coverage(
    monkeypatch, failures: int, exact_target: bool, approved: bool,
) -> None:
    author = "automation"
    verdict = "APPROVE" if approved else "REQUEST_CHANGES"
    existing = _full_review_body(HEAD_1, verdict=verdict, author_fallback=True)
    body = "Reviewer: model_agent · gpt-6.2-sol · OpenAI · runtime_reported\n\n" + existing
    listed = _rows()[0] | {"author": {"login": author}, "reviewDecision": "REVIEW_REQUIRED"}
    review = {
        "author": {"login": author}, "commit": {"oid": HEAD_1},
        "state": "COMMENTED", "body": body, "submittedAt": "2026-08-12T01:00:00Z",
    }
    history_attempts = 0

    def github(args, *, cwd=None):
        nonlocal history_attempts
        assert "statusCheckRollup" not in ",".join(args)
        if args[:2] == ["pr", "list"]:
            return [dict(listed)]
        if args[:3] == ["api", "--paginate", "--slurp"]:
            assert args[-1] == "repos/owner/repo/pulls/1/reviews?per_page=100"
            history_attempts += 1
            if history_attempts <= failures:
                raise OSError("review history unavailable")
            return [[{
                "id": 19, "commit_id": HEAD_1, "state": "COMMENTED", "body": body,
                "submitted_at": review["submittedAt"],
                "user": {"login": author, "type": "User"},
                "html_url": "https://github.com/owner/repo/pull/1#pullrequestreview-19",
            }]]
        if "reviews" in args[args.index("--json") + 1].split(","):
            return _fake_run_gh_json(args, cwd=cwd) | {"reviews": [review]}
        return dict(listed)

    if exact_target:
        def read():
            return github_source_module.scan_github_pull_request_targets(
                repository="owner/repo", exact_heads=[f"1@{HEAD_1}"],
                run_gh_json=github, wait_for_ci=False, model_review_coverage=True,
            )

        if failures == 2:
            with pytest.raises(RuntimeError, match="detail read was incomplete"):
                read()
            assert history_attempts == 2
            return
        scan = read()
    else:
        monkeypatch.setattr(pr_review_module, "_run_gh_json", github)
        scan = pr_review_module.scan_github_pull_requests(
            repo="owner/repo", limit=10, wait_for_ci=False, model_review_coverage=True,
        )

    recovered = failures == 1
    assert history_attempts == 2
    assert scan["complete"] is recovered
    assert scan["states"][0]["detail_read_failures"] == (0 if recovered else 1)
    packet = pr_review_module.build_pr_review_packet(
        pull_requests=scan["pull_requests"], repository="owner/repo", limit=10,
        source="fixture", source_scan=scan, reviewer_login=author,
        reviewer_model_family="gpt", wait_for_ci=False,
    )
    item = packet["pull_requests"][0]
    assert item["review_conclusion"]["verdict"] == verdict
    assert packet["result_completeness"]["complete"] is recovered
    if recovered:
        assert item["review_conclusion"]["valid"] is True
        assert item["review_action_kind"] == ("qualify_pull_request_merge_readiness" if approved else None)
        other = pr_review_module.build_pr_review_packet(
            pull_requests=scan["pull_requests"], repository="owner/repo", limit=10,
            source="fixture", source_scan=scan, reviewer_login=author,
            reviewer_model_family="gemini", wait_for_ci=False,
        )
        entry = other["summary"]["recommended_first_pr"]
        assert entry["review_action_kind"] == "rereview_pull_request_exact_head"
        assert "review coverage" in entry["why_now"]
        assert "merge readiness" not in entry["why_now"]
        assert other["review_groups"]["unmerged"]["review_sequence"] == [entry]
        if approved:
            assert "merge readiness" in packet["review_sequence"][0]["why_now"]
        else:
            assert item["review_plan"] is None
            assert item["evidence_commands"] == []
            assert "retry" not in item["review_goal"]
    else:
        assert item["review_action_kind"] is None
        assert item["review_plan"] is None
        assert "retry" in item["review_goal"]



def _merge_ready_pr(
    *,
    head: str = HEAD_1,
    body_head: str | None = None,
    review_commit: str | None = None,
    review_state: str = "APPROVED",
    review_decision: str = "APPROVED",
    author: str = "contributor",
    reviewer: str = "maintainer",
    author_fallback: bool = False,
) -> dict[str, object]:
    return {
        "comments": [],
        "number": 4110,
        "title": "Fix persisted lease validation",
        "url": "https://github.com/owner/repo/pull/4110",
        "state": "OPEN",
        "headRefOid": head,
        "baseRefName": "main",
        "author": {"login": author},
        "isDraft": False,
        "reviewDecision": review_decision,
        "mergeStateStatus": "BLOCKED" if author_fallback else "CLEAN",
        "files": [{"path": "src/runtime.py", "additions": 2, "deletions": 1}],
        "reviews": [
            {
                "state": review_state,
                "body": _full_review_body(
                    body_head or head,
                    author_fallback=author_fallback,
                ),
                "author": {"login": reviewer},
                "commit": {"oid": review_commit or head},
                "submittedAt": "2026-09-09T11:14:01Z",
            }
        ],
        "statusCheckRollup": [
            _successful_check(name="Sign-off", status="COMPLETED", conclusion="SUCCESS"),
            _successful_check(name="merge-gate", status="COMPLETED", conclusion="SUCCESS"),
        ],
    }


def _complete_review_threads(unresolved: int = 0) -> dict[str, object]:
    return {
        "schema_version": "github_review_thread_summary_v0",
        "complete": True,
        "total_count": unresolved,
        "unresolved_count": unresolved,
    }


def _merge_readiness_args(**overrides: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "command": "pr-review",
        "check_result": None,
        "packet": None,
        "check_merge_readiness": f"4110@{HEAD_1}",
        "autonomous_observation": False,
        "observation_state_file": None,
        "previous_observation_json": None,
        "handled_exact_head": [],
        "projected_exact_head": [],
        "fixture": None,
        "repo": "owner/repo",
        "since": None,
        "fresh_audit_exact_head": [],
        "target_exact_head": [],
        "goal_id": "test-goal",
        "limit": 100,
        "state": "open",
        "review_priority": None,
    }
    values.update(overrides)
    if values["check_merge_readiness"]:
        values.setdefault("self_merge_authorization", ["unknown"])
    return SimpleNamespace(**values)


def _goal_registry(tmp_path: Path) -> Path:
    path = tmp_path / "registry.json"
    path.write_text(
        json.dumps({"goals": [{"id": "test-goal", "repo": str(tmp_path)}]}),
        encoding="utf-8",
    )
    return path


def _capture_payload(out: list[dict[str, object]]):
    def capture(
        payload: dict[str, object],
        _output_format: str,
        _markdown_renderer,
    ) -> None:
        out.append(payload)

    return capture


@pytest.mark.parametrize("heading_only_review", [False, True])
def test_merge_readiness_cli_qualifies_one_fixture_exact_head(
    tmp_path: Path,
    heading_only_review: bool,
) -> None:
    fixture_path = tmp_path / "pull-request.json"
    pull_request = _merge_ready_pr()
    pull_request["review_thread_summary"] = _complete_review_threads()
    if heading_only_review:
        pull_request["reviews"][0]["body"] = (
            "\n".join(f"## {label}\n已验证。" for label in
                      ("动机", "改动思路", "具体改动", "对主干的风险", "我的整体评价"))
            + f"\nEnglish verdict: APPROVE - {HEAD_1}"
        )
    fixture_path.write_text(
        json.dumps(
            {
                "repository": "owner/repo",
                "pull_requests": [pull_request],
            }
        ),
        encoding="utf-8",
    )
    out: list[dict[str, object]] = []

    result = pr_review_cli_module.handle_pr_review_command(
        _merge_readiness_args(fixture=str(fixture_path), repo=None),
        runtime_root=tmp_path,
        registry_path=_goal_registry(tmp_path),
        output_format=lambda _args: "json",
        print_payload=_capture_payload(out),
    )

    assert result == (1 if heading_only_review else 0)
    assert out[0]["ready"] is not heading_only_review
    assert out[0]["authority"]["existing_authorization_checked"] is False
    assert out[0]["authority"]["grants_merge_authority"] is False
    if heading_only_review:
        assert any("review_body:section_too_short:具体改动" in reason for reason in
                   out[0]["review_conclusion"]["invalid_reasons"])
    assert out[0]["source"] == "fixture"
    assert out[0]["expected_exact_head"] == f"4110@{HEAD_1}"


def test_merge_readiness_cli_reads_live_pr_and_threads(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        pr_review_cli_module,
        "resolve_current_github_login",
        lambda: "maintainer",
    )
    monkeypatch.setattr(
        pr_review_cli_module,
        "fetch_github_pull_request",
        lambda *, repo, number, **_kwargs: _merge_ready_pr(),
    )
    monkeypatch.setattr(
        pr_review_cli_module,
        "fetch_github_review_thread_summary",
        lambda *, repo, number: _complete_review_threads(),
    )
    out: list[dict[str, object]] = []

    result = pr_review_cli_module.handle_pr_review_command(
        _merge_readiness_args(),
        runtime_root=tmp_path,
        registry_path=_goal_registry(tmp_path),
        output_format=lambda _args: "json",
        print_payload=_capture_payload(out),
    )

    assert result == 0
    assert out[0]["ready"] is True
    assert out[0]["source"] == "github_cli"
    assert out[0]["review_conclusion"]["reviewer"] == "maintainer"


def test_goal_readiness_observation_suppresses_only_unchanged_exact_head(
    tmp_path: Path,
) -> None:
    fixture_path = tmp_path / "pull-request.json"
    pull_request = _merge_ready_pr()
    pull_request["review_thread_summary"] = _complete_review_threads()
    fixture_path.write_text(
        json.dumps(
            {
                "repository": "owner/repo",
                "reviewer_login": "maintainer",
                "pull_requests": [pull_request],
            }
        ),
        encoding="utf-8",
    )
    registry_path = _goal_registry(tmp_path)
    readiness: list[dict[str, object]] = []
    assert pr_review_cli_module.handle_pr_review_command(
        _merge_readiness_args(fixture=str(fixture_path), repo=None),
        runtime_root=tmp_path,
        registry_path=registry_path,
        output_format=lambda _args: "json",
        print_payload=_capture_payload(readiness),
    ) == 0
    assert readiness[0]["local_goal_observation_write_performed"] is True

    def queue_args() -> SimpleNamespace:
        return _merge_readiness_args(
            check_merge_readiness=None,
            fixture=str(fixture_path),
            repo=None,
        )

    unchanged: list[dict[str, object]] = []
    assert pr_review_cli_module.handle_pr_review_command(
        queue_args(),
        runtime_root=tmp_path,
        registry_path=registry_path,
        output_format=lambda _args: "json",
        print_payload=_capture_payload(unchanged),
    ) == 0
    item = unchanged[0]["pull_requests"][0]
    assert item["review_action_kind"] is None
    assert (
        item["merge_readiness_observation"]["observation_state"]
        == "observed_unchanged"
    )

    pull_request["baseRefOid"] = "c" * 40
    fixture_path.write_text(
        json.dumps(
            {
                "repository": "owner/repo",
                "reviewer_login": "maintainer",
                "pull_requests": [pull_request],
            }
        ),
        encoding="utf-8",
    )
    changed: list[dict[str, object]] = []
    assert pr_review_cli_module.handle_pr_review_command(
        queue_args(),
        runtime_root=tmp_path,
        registry_path=registry_path,
        output_format=lambda _args: "json",
        print_payload=_capture_payload(changed),
    ) == 0
    changed_item = changed[0]["pull_requests"][0]
    assert changed_item["review_action_kind"] == "qualify_pull_request_merge_readiness"
    assert (
        changed_item["merge_readiness_observation"]["observation_state"]
        == "material_transition"
    )


@pytest.mark.parametrize("wait_for_ci", [False, True])
def test_live_queue_reuses_readiness_with_versioned_detail_query(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, wait_for_ci: bool,
) -> None:
    pr = _merge_ready_pr()
    pr.update(baseRefOid="c" * 40, mergeable="MERGEABLE", changedFiles=1)
    calls: list[list[str]] = []

    def github(args: list[str], *, cwd: Path | None = None):
        del cwd
        calls.append(args)
        if args[:1] == ["api"] and len(args) > 1 and "contents/.loopx/pr-review-profile.json" in args[1]:
            raise RuntimeError("HTTP 404: Not Found")
        fields = args[args.index("--json") + 1].split(",")
        result = {key: pr.get(key) for key in fields}
        if args[:2] == ["pr", "list"]:
            return [result]
        # A detail request without the version returned UNKNOWN in the real
        # provider, while the versioned readiness query returned known state.
        if "headRefOid" not in fields:
            result.update(mergeStateStatus="UNKNOWN", mergeable="UNKNOWN")
        return result

    monkeypatch.setattr(pr_review_module, "_run_gh_json", github)
    monkeypatch.setattr(merge_readiness_module, "_run_gh_json", github)
    monkeypatch.setattr(pr_review_cli_module, "resolve_current_github_login", lambda: "maintainer")
    monkeypatch.setattr(pr_review_cli_module, "fetch_github_review_thread_summary",
                        lambda **kwargs: _complete_review_threads())
    registry = _goal_registry(tmp_path)
    goal = json.loads(registry.read_text())
    goal["goals"][0]["control_plane"] = {"pull_request_review": {
        "schema_version": "pull_request_review_goal_configuration_v0",
        "wait_for_ci": wait_for_ci,
    }}
    registry.write_text(json.dumps(goal))

    def run(args: SimpleNamespace) -> dict[str, object]:
        out: list[dict[str, object]] = []
        assert pr_review_cli_module.handle_pr_review_command(
            args, runtime_root=tmp_path, registry_path=registry,
            output_format=lambda _: "json", print_payload=_capture_payload(out),
        ) == 0
        return out[0]

    readiness = run(_merge_readiness_args())
    assert readiness["ready"] is True
    queue = run(_merge_readiness_args(check_merge_readiness=None))
    assert queue["result_completeness"]["complete"] is True
    row = queue["pull_requests"][0]
    assert row["merge_state"] == "CLEAN"
    assert row["mergeability"] == "MERGEABLE"
    assert row["review_action_kind"] is None
    assert row["merge_readiness_observation"]["observation_state"] == "observed_unchanged"
    assert queue["review_sequence"] == []
    assert all(("statusCheckRollup" in call[call.index("--json") + 1]) is wait_for_ci
               for call in calls if call[:2] == ["pr", "view"])


@pytest.mark.parametrize("field", ["headRefOid", "baseRefOid"])
@pytest.mark.parametrize("exact_target", [False, True])
def test_detail_version_drift_rejects_mixed_pr_snapshot(
    monkeypatch: pytest.MonkeyPatch, field: str, exact_target: bool,
) -> None:
    listed = _rows()[0] | {"baseRefOid": "c" * 40}

    def github(args: list[str], *, cwd: Path | None = None):
        if args[:2] == ["pr", "list"]:
            return [dict(listed)]
        fields = args[args.index("--json") + 1].split(",")
        if "files" not in fields:
            return dict(listed)
        return _fake_run_gh_json(args, cwd=cwd) | {
            "headRefOid": HEAD_1, "baseRefOid": "c" * 40, field: "d" * 40,
        }

    if exact_target:
        with pytest.raises(RuntimeError, match="detail read was incomplete"):
            github_source_module.scan_github_pull_request_targets(
                repository="owner/repo", exact_heads=[f"1@{HEAD_1}"], run_gh_json=github,
            )
    else:
        monkeypatch.setattr(pr_review_module, "_run_gh_json", github)
        scan = pr_review_module.scan_github_pull_requests(repo="owner/repo", limit=10)
        assert scan["complete"] is False
        assert scan["states"][0]["detail_read_failures"] == 1
        assert "files" not in scan["pull_requests"][0]


def test_head_drift_observation_does_not_suppress_the_new_remote_head(
    tmp_path: Path,
) -> None:
    fixture_path = tmp_path / "pull-request.json"
    pull_request = _merge_ready_pr()
    pull_request["review_thread_summary"] = _complete_review_threads()
    current_head = str(pull_request["headRefOid"])
    fixture_path.write_text(
        json.dumps(
            {
                "repository": "owner/repo",
                "reviewer_login": "maintainer",
                "pull_requests": [pull_request],
            }
        ),
        encoding="utf-8",
    )
    registry_path = _goal_registry(tmp_path)
    readiness: list[dict[str, object]] = []
    stale_head = "d" * 40
    assert pr_review_cli_module.handle_pr_review_command(
        _merge_readiness_args(
            fixture=str(fixture_path),
            repo=None,
            check_merge_readiness=f"4110@{stale_head}",
        ),
        runtime_root=tmp_path,
        registry_path=registry_path,
        output_format=lambda _args: "json",
        print_payload=_capture_payload(readiness),
    ) == 1
    assert "remote_head_mismatch" in readiness[0]["blocking_reasons"]
    assert readiness[0]["readiness_observation"]["exact_head"] == f"4110@{stale_head}"

    queue: list[dict[str, object]] = []
    assert pr_review_cli_module.handle_pr_review_command(
        _merge_readiness_args(
            fixture=str(fixture_path),
            repo=None,
            check_merge_readiness=None,
        ),
        runtime_root=tmp_path,
        registry_path=registry_path,
        output_format=lambda _args: "json",
        print_payload=_capture_payload(queue),
    ) == 0
    item = queue[0]["pull_requests"][0]
    assert item["head_oid"] == current_head
    assert item["review_action_kind"] == "qualify_pull_request_merge_readiness"
    assert item["merge_readiness_observation"] is None


@pytest.mark.parametrize("hold", [None, "head", "review", "ci", "thread", "pagination"])
def test_standalone_merge_readiness_keeps_all_gates_without_goal_writes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    hold: str | None,
) -> None:
    pull_request = _merge_ready_pr()
    threads = _complete_review_threads()
    if hold == "head":
        pull_request["headRefOid"] = HEAD_2
    elif hold == "review":
        pull_request["reviews"] = []
    elif hold == "ci":
        pull_request["statusCheckRollup"][0]["conclusion"] = "FAILURE"
    elif hold == "thread":
        threads = _complete_review_threads(1)
    elif hold == "pagination":
        threads["complete"] = False
    monkeypatch.setattr(pr_review_cli_module, "resolve_current_github_login", lambda: "maintainer")
    monkeypatch.setattr(pr_review_cli_module, "fetch_github_pull_request", lambda **_kwargs: pull_request)
    monkeypatch.setattr(pr_review_cli_module, "fetch_github_review_thread_summary", lambda **_kwargs: threads)

    def no_goal_access(**_kwargs):
        raise AssertionError("Standalone readiness cannot read or write Goal observations")

    monkeypatch.setattr(pr_review_cli_module, "read_readiness_observations", no_goal_access)
    monkeypatch.setattr(pr_review_cli_module, "record_readiness_observation", no_goal_access)
    out: list[dict[str, object]] = []
    result = pr_review_cli_module.handle_pr_review_command(
        _merge_readiness_args(goal_id=None),
        runtime_root=tmp_path,
        output_format=lambda _args: "json",
        print_payload=_capture_payload(out),
    )

    assert result == (0 if hold is None else 1)
    assert out[0]["ready"] is (hold is None)
    assert out[0]["source"] == "github_cli"
    assert out[0]["expected_exact_head"] == f"4110@{HEAD_1}"
    assert out[0]["local_goal_observation_write_performed"] is False
    assert "readiness_observation" not in out[0]
    assert not list(tmp_path.iterdir())


def test_pr_review_cli_uses_machine_capability_priority_when_flag_is_omitted(
    tmp_path: Path,
) -> None:
    registry = build_builtin_machine_configuration_registry()
    configuration = {
        "schema_version": "loopx_machine_configuration_v0",
        "namespaces": {
            "pull_request_review": {
                "schema_version": "pull_request_review_machine_defaults_v0",
                "review_priority": "owner-first",
            }
        },
    }
    plan = plan_machine_configuration_update(
        runtime_root=tmp_path,
        configuration=configuration,
        registry=registry,
    )
    receipt = configure_machine_configuration(
        runtime_root=tmp_path,
        configuration=configuration,
        registry=registry,
        execute=True,
        expected_plan_revision=plan["plan_revision"],
    )
    assert receipt["readback_verified"] is True

    fixture = tmp_path / "pull-requests.json"
    fixture.write_text(
        json.dumps({"repository": "owner/repo", "pull_requests": [_queue_pr(
            1,
            author="maintainer",
            ready_at="2026-09-12T00:00:00Z",
            updated_at="2026-09-12T00:00:00Z",
        )]}),
        encoding="utf-8",
    )
    args = SimpleNamespace(
        command="pr-review",
        check_result=None,
        packet=None,
        check_merge_readiness=None,
        autonomous_observation=False,
        observation_state_file=None,
        previous_observation_json=None,
        handled_exact_head=[],
        projected_exact_head=[],
        fixture=str(fixture),
        repo=None,
        limit=100,
        state="open",
        since=None,
        fresh_audit_exact_head=[],
        review_priority=None,
    )
    out: list[dict[str, object]] = []
    result = pr_review_cli_module.handle_pr_review_command(
        args,
        runtime_root=tmp_path,
        output_format=lambda _args: "json",
        print_payload=_capture_payload(out),
    )

    assert result == 0
    assert out[0]["request"]["review_priority"] == "owner-first"


def test_review_thread_summary_paginates_and_counts_unresolved(monkeypatch) -> None:
    calls: list[list[str]] = []
    pages = iter(
        [
            {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "reviewThreads": {
                                "nodes": [
                                    {"isResolved": True},
                                    {"isResolved": False},
                                ],
                                "pageInfo": {
                                    "hasNextPage": True,
                                    "endCursor": "page-2",
                                },
                            }
                        }
                    }
                }
            },
            {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "reviewThreads": {
                                "nodes": [{"isResolved": True}],
                                "pageInfo": {
                                    "hasNextPage": False,
                                    "endCursor": None,
                                },
                            }
                        }
                    }
                }
            },
        ]
    )

    def fake(args: list[str], *, cwd: Path | None = None):
        calls.append(args)
        return next(pages)

    monkeypatch.setattr(merge_readiness_module, "_run_gh_json", fake)
    summary = merge_readiness_module.fetch_github_review_thread_summary(
        repo="owner/repo",
        number=4110,
    )

    assert summary == {
        "schema_version": "github_review_thread_summary_v0",
        "complete": True,
        "total_count": 3,
        "unresolved_count": 1,
    }
    assert len(calls) == 2
    assert "cursor=page-2" not in calls[0]
    assert "cursor=page-2" in calls[1]


def test_review_thread_summary_fails_closed_on_incomplete_readback(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        merge_readiness_module,
        "_run_gh_json",
        lambda args, cwd=None: {
            "data": {"repository": {"pullRequest": {}}},
        },
    )

    summary = merge_readiness_module.fetch_github_review_thread_summary(
        repo="owner/repo",
        number=4110,
    )

    assert summary["complete"] is False
    assert summary["failure_code"] == "github_review_thread_read_failed"


def test_merge_readiness_binds_review_body_checks_and_threads_to_exact_head() -> None:
    ready = merge_readiness_module.build_pr_merge_readiness_packet(
        pull_request=_merge_ready_pr(),
        repository="owner/repo",
        expected_exact_head=f"4110@{HEAD_1}",
        reviewer_login="maintainer",
        review_threads=_complete_review_threads(),
        source="fixture",
    )

    assert ready["ready"] is True, ready
    assert ready["blocking_reasons"] == [], ready
    assert ready["authority"]["grants_merge_authority"] is False, ready
    assert ready["authority"]["admin_bypass_overrides_this_gate"] is True, ready
    assert ready["authority"]["admin_bypass_scope"] == (
        "readiness_and_github_review_policy"
    ), ready
    assert ready["review_conclusion"]["verdict"] == "APPROVE", ready


def test_explicit_admin_bypass_may_override_a_readiness_policy_hold() -> None:
    pr = _merge_ready_pr(review_decision="REVIEW_REQUIRED")
    pr["mergeStateStatus"] = "BLOCKED"
    readiness = merge_readiness_module.build_pr_merge_readiness_packet(
        pull_request=pr,
        repository="owner/repo",
        expected_exact_head=f"4110@{HEAD_1}",
        reviewer_login="maintainer",
        review_threads=_complete_review_threads(),
        source="fixture",
        wait_for_ci=False,
    )

    assert readiness["ready"] is False, readiness
    assert readiness["blocking_reasons"] == ["github_review_decision_not_approved"]
    assert readiness["admin_bypass_required"] is True
    assert readiness["authority"] == {
        "grants_merge_authority": False,
        "existing_authorization_checked": False,
        "admin_bypass_overrides_this_gate": True,
        "admin_bypass_scope": "readiness_and_github_review_policy",
        "admin_bypass_requires": [
            "explicit_user_or_maintainer_merge_authorization",
            "valid_exact_head_review_and_required_validation",
            "complete_review_threads_without_unresolved_findings",
            "open_unchanged_mergeable_head",
        ],
        "required_timing": "immediately_before_merge",
        "head_change_action": "restart_review_and_rerun_gate",
    }


@pytest.mark.parametrize("merge_state", ["CLEAN", "BLOCKED"])
@pytest.mark.parametrize("unresolved", [0, 1])
def test_self_review_cannot_supply_or_cancel_owner_authority(merge_state, unresolved) -> None:
    pr = _merge_ready_pr(
        author="maintainer", review_state="COMMENTED", review_decision="REVIEW_REQUIRED",
        author_fallback=True,
    )
    pr["mergeStateStatus"] = merge_state
    pr["title"] = "Owner authorized admin bypass"
    pr["body"] = "Private approval reference: synthetic-private-token"
    pr["authority"] = {"existing_authorization_checked": True, "grants_merge_authority": True}
    result = merge_readiness_module.build_pr_merge_readiness_packet(
        pull_request=pr, repository="owner/repo", expected_exact_head=f"4110@{HEAD_1}",
        reviewer_login="maintainer", review_threads=_complete_review_threads(unresolved),
        source="fixture", wait_for_ci=False,
    )
    assert result["ready"] is (unresolved == 0)
    assert result["admin_bypass_required"] is (merge_state == "BLOCKED")
    assert result["authority"]["admin_bypass_overrides_this_gate"] is (unresolved == 0)
    assert result["authority"]["grants_merge_authority"] is False
    assert result["authority"]["existing_authorization_checked"] is False
    assert "synthetic-private-token" not in json.dumps(result)


def test_merge_readiness_rejects_review_text_for_pre_update_head() -> None:
    # GitHub may associate a preserved review with the merge-from-main commit even
    # though its public evidence still names the earlier reviewed head.
    stale = merge_readiness_module.build_pr_merge_readiness_packet(
        pull_request=_merge_ready_pr(
            head=HEAD_2,
            body_head=HEAD_1,
            review_commit=HEAD_2,
        ),
        repository="owner/repo",
        expected_exact_head=f"4110@{HEAD_2}",
        reviewer_login="maintainer",
        review_threads=_complete_review_threads(),
        source="fixture",
    )

    assert stale["ready"] is False, stale
    assert "current_head_review_missing_or_invalid" in stale["blocking_reasons"]
    assert stale["authority"]["admin_bypass_overrides_this_gate"] is False
    assert (
        "review_body_missing_standalone_bilingual_format"
        in (stale["review_conclusion"]["invalid_reasons"])
    )


def test_merge_readiness_rejects_red_pending_and_unresolved_remote_gates() -> None:
    pr = _merge_ready_pr()
    pr["statusCheckRollup"] = [
        _successful_check(name="Sign-off", status="COMPLETED", conclusion="FAILURE"),
        _successful_check(name="merge-gate", status="IN_PROGRESS", conclusion=""),
    ]
    blocked = merge_readiness_module.build_pr_merge_readiness_packet(
        pull_request=pr,
        repository="owner/repo",
        expected_exact_head=f"4110@{HEAD_1}",
        reviewer_login="maintainer",
        review_threads=_complete_review_threads(unresolved=1),
        source="fixture",
    )

    assert blocked["ready"] is False, blocked
    assert {
        "status_checks_failed",
        "status_checks_pending",
        "status_checks_incomplete",
        "unresolved_review_threads",
    }.issubset(blocked["blocking_reasons"]), blocked


def test_merge_readiness_uses_latest_check_attempt_per_workflow_job() -> None:
    pr = _merge_ready_pr()
    pr["statusCheckRollup"] = [
        {
            "__typename": "CheckRun",
            "workflowName": "Python Tests",
            "name": "merge-gate",
            "status": "COMPLETED",
            "conclusion": "CANCELLED",
            "startedAt": "2026-09-09T11:00:00Z",
        },
        {
            "__typename": "CheckRun",
            "workflowName": "Python Tests",
            "name": "merge-gate",
            "status": "COMPLETED",
            "conclusion": "SUCCESS",
            "startedAt": "2026-09-09T11:05:00Z",
        },
        {
            "__typename": "CheckRun",
            "workflowName": "Security",
            "name": "merge-gate",
            "status": "COMPLETED",
            "conclusion": "SUCCESS",
            "startedAt": "2026-09-09T11:01:00Z",
        },
    ]
    ready = merge_readiness_module.build_pr_merge_readiness_packet(
        pull_request=pr,
        repository="owner/repo",
        expected_exact_head=f"4110@{HEAD_1}",
        reviewer_login="maintainer",
        review_threads=_complete_review_threads(),
        source="fixture",
    )

    assert ready["ready"] is True, ready
    assert ready["checks"] == {
        "total": 2,
        "raw_total": 3,
        "superseded": 1,
        "counts": {"success": 2},
        "summary": "2 successful check(s).",
        "failures": [],
        "pending": [],
    }


@pytest.mark.parametrize(
    ("scenario", "replaced"),
    [
        ("successful_replacement", True),
        ("other_event", False),
        ("competing_latest_suites", False),
        ("newer_without_jobs", False),
        ("incomplete_suites", False),
        ("changed_head", False),
        ("retargeted_head", False),
        ("missing_commit", False),
        ("partial_graphql_response", False),
        ("api_unavailable", False),
    ],
)
def test_live_merge_readiness_reconciles_cancelled_workflow_suites(
    monkeypatch, scenario, replaced
) -> None:
    pr = _merge_ready_pr()

    def check(name, job_id, conclusion, started_at):
        return {
            "__typename": "CheckRun", "name": name, "workflowName": "Qualification",
            "detailsUrl": f"https://github.com/owner/repo/actions/runs/5/job/{job_id}",
            "status": "COMPLETED", "conclusion": conclusion, "startedAt": started_at,
        }

    old_at = "2026-09-09T11:00:00Z"
    new_at = "2026-09-09T11:05:00Z"
    old = check("typescript-core (${{ matrix.shard }}/3)", 71, "CANCELLED", old_at)
    new = check("typescript-core (1/3)", 82, "SUCCESS", new_at)
    pr["statusCheckRollup"] = [old, new]

    def suite(suite_id, created_at, conclusion, *, event="pull_request", state="COMPLETED"):
        return {
            "databaseId": suite_id, "app": {"slug": "github-actions"},
            "status": state, "conclusion": conclusion,
            "workflowRun": {
                "createdAt": created_at, "event": event, "workflow": {"databaseId": 24},
            },
        }

    event = "push" if scenario == "other_event" else "pull_request"
    suites = [suite(11, old_at, "CANCELLED"), suite(12, new_at, "SUCCESS", event=event)]
    if scenario == "newer_without_jobs":
        suites.append(suite(13, "2026-09-09T11:06:00Z", None, state="QUEUED"))
    if scenario == "competing_latest_suites":
        suites.append(suite(13, new_at, "FAILURE"))
    commit = {
        "oid": HEAD_2 if scenario == "changed_head" else HEAD_1,
        "checkSuites": {"pageInfo": {"hasNextPage": scenario == "incomplete_suites"}, "nodes": suites},
        "statusCheckRollup": {
            "contexts": {"pageInfo": {"hasNextPage": False}, "nodes": [
                {**old, "checkSuite": {"databaseId": 11}},
                {**new, "checkSuite": {"databaseId": 12}},
            ]},
        },
    }
    response = {"data": {"repository": {"pullRequest": {
        "headRefOid": HEAD_2 if scenario == "retargeted_head" else HEAD_1,
        "commits": {"nodes": [] if scenario == "missing_commit" else [{"commit": commit}]},
    }}}}
    if scenario == "partial_graphql_response":
        response["errors"] = [{"message": "Incomplete workflow evidence"}]

    def fake_github(args, cwd=None):
        if args[:2] == ["pr", "view"]:
            return pr
        assert args[:2] == ["api", "graphql"] and "number=4110" in args
        assert any("commits(last:1)" in arg for arg in args)
        if scenario == "api_unavailable":
            raise OSError("GitHub check-suite metadata unavailable")
        return response

    monkeypatch.setattr(merge_readiness_module, "_run_gh_json", fake_github)
    received = merge_readiness_module.fetch_github_pull_request(repo="owner/repo", number=4110)
    readiness = merge_readiness_module.build_pr_merge_readiness_packet(
        pull_request=received, repository="owner/repo", expected_exact_head=f"4110@{HEAD_1}",
        reviewer_login="maintainer", review_threads=_complete_review_threads(), source="fixture",
    )

    assert readiness["ready"] is replaced, readiness
    assert readiness["checks"]["raw_total"] == 2
    assert readiness["checks"]["superseded"] == int(replaced)
    assert readiness["checks"]["failures"] == ([] if replaced else [old["name"]])


def test_merge_readiness_keeps_latest_pending_and_ambiguous_attempts() -> None:
    pr = _merge_ready_pr()
    pr["statusCheckRollup"] = [
        {
            "__typename": "CheckRun",
            "workflowName": "Python Tests",
            "name": "pytest",
            "status": "COMPLETED",
            "conclusion": "SUCCESS",
            "startedAt": "2026-09-09T11:00:00Z",
        },
        {
            "__typename": "CheckRun",
            "workflowName": "Python Tests",
            "name": "pytest",
            "status": "IN_PROGRESS",
            "conclusion": "",
            "startedAt": "2026-09-09T11:05:00Z",
        },
        _successful_check(name="legacy-context", status="COMPLETED", conclusion="FAILURE"),
        _successful_check(name="legacy-context", status="COMPLETED", conclusion="SUCCESS"),
    ]
    blocked = merge_readiness_module.build_pr_merge_readiness_packet(
        pull_request=pr,
        repository="owner/repo",
        expected_exact_head=f"4110@{HEAD_1}",
        reviewer_login="maintainer",
        review_threads=_complete_review_threads(),
        source="fixture",
    )

    assert blocked["ready"] is False, blocked
    assert blocked["checks"]["raw_total"] == 4
    assert blocked["checks"]["total"] == 3
    assert blocked["checks"]["superseded"] == 1
    assert blocked["checks"]["counts"] == {
        "pending": 1,
        "failure": 1,
        "success": 1,
    }
    assert {"status_checks_failed", "status_checks_pending"}.issubset(
        blocked["blocking_reasons"]
    )


@pytest.mark.parametrize(
    ("old_label", "old_conclusion", "new_label"),
    [
        pytest.param("checks (${{ matrix.shard }}/1)", "CANCELLED", "checks (1/1)", id="cancelled-placeholder"),
        pytest.param("checks (1/1)", "FAILURE", "checks (1/1)", id="same-label-different-job"),
        pytest.param("checks (1/1)", "FAILURE", "Checks (1/1)", id="different-label-case"),
        pytest.param(None, None, "checks (1/1)", id="all-checks-successful"),
    ],
)
def test_merge_readiness_cli_retains_matrix_checks_without_job_identity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, old_label: str | None,
    old_conclusion: str | None, new_label: str,
) -> None:
    pr = _merge_ready_pr()
    newer = {
        "__typename": "CheckRun", "workflowName": "CI",
        "name": new_label, "status": "COMPLETED", "conclusion": "SUCCESS",
        "startedAt": "2026-09-09T11:05:00Z",
        "detailsUrl": "https://github.com/owner/repo/actions/runs/102/job/1002",
    }
    checks = [newer]
    if old_label is not None:
        checks.insert(0, dict(
            newer, name=old_label, conclusion=old_conclusion, startedAt="2026-09-09T11:00:00Z",
            detailsUrl="https://github.com/owner/repo/actions/runs/101/job/1001",
        ))
    pr["statusCheckRollup"] = checks

    def github(args, *, cwd=None):
        if args[:2] == ["pr", "view"]:
            return dict(pr)
        if args[:1] == ["api"] and len(args) > 1 and "contents/.loopx/pr-review-profile.json" in args[1]:
            raise RuntimeError("HTTP 404: Not Found")
        assert args[:2] == ["api", "graphql"], args
        return {}  # The provider did not supply complete suite provenance.

    monkeypatch.setattr(merge_readiness_module, "_run_gh_json", github)
    monkeypatch.setattr(pr_review_cli_module, "resolve_current_github_login", lambda: "maintainer")
    monkeypatch.setattr(
        pr_review_cli_module, "fetch_github_review_thread_summary", lambda **_: _complete_review_threads(),
    )
    out: list[dict[str, object]] = []
    result = pr_review_cli_module.handle_pr_review_command(
        _merge_readiness_args(goal_id=None),
        runtime_root=tmp_path,
        registry_path=_goal_registry(tmp_path),
        output_format=lambda _args: "json",
        print_payload=_capture_payload(out),
    )

    ready = old_label is None
    assert result == (0 if ready else 1)
    assert out[0]["ready"] is ready
    assert out[0]["checks"]["superseded"] == 0
    assert out[0]["checks"]["failures"] == ([] if ready else [old_label])


@pytest.mark.parametrize("author_first", [True, False])
def test_formal_approval_survives_author_review_handoff(author_first):
    pr = _merge_ready_pr()
    pr["commits"] = [{"oid": HEAD_1, "committedDate": "2026-09-09T11:13:59Z"}]
    formal = pr["reviews"][0]
    own = _merge_ready_pr(
        reviewer="contributor", review_state="COMMENTED", author_fallback=True,
    )["reviews"][0]
    own["submittedAt"] = "2026-09-09T11:14:00Z" if author_first else "2026-09-09T11:14:02Z"

    def check(*reviews, delegation="yes"):
        return merge_readiness_module.build_pr_merge_readiness_packet(
            pull_request={**pr, "reviews": list(reviews)}, repository="owner/repo",
            expected_exact_head=f"4110@{HEAD_1}", reviewer_login="contributor",
            review_threads=_complete_review_threads(), source="fixture", self_merge_delegation=delegation,
        )

    ready = check(own, formal)
    assert ready["ready"] and ready["review_conclusion"]["state"] == "APPROVED"
    assert ready["review_conclusion"]["reviewer"] == "maintainer"
    assert not ready["author_owned_commented_approval"]
    for stale in ({"commit": {"oid": HEAD_2}}, {"body": "ok"}, {"submittedAt": "2026-09-09T11:13:58Z"}):
        assert check(own, {**formal, **stale})["author_owned_commented_approval"]
    pr["reviewDecision"] = "REVIEW_REQUIRED"
    both = check(own, formal)
    assert both["ready"] and both["admin_bypass_required"] and both["author_owned_commented_approval"]
    assert both["review_conclusion"]["state"] == "APPROVED"
    assert not check(formal)["ready"]
    assert not check(own, formal, delegation="unknown")["ready"]
    for stale in ({"commit": {"oid": HEAD_2}}, {"body": "ok"}):
        assert not check({**own, **stale}, formal)["ready"]
    objection = _full_review_body(HEAD_1, verdict="REQUEST_CHANGES", author_fallback=True)
    assert not check({**own, "body": objection}, formal)["ready"]


def test_merge_readiness_accepts_titled_author_owned_approval_only_with_bypass() -> (
    None
):
    pr = _merge_ready_pr(
        author="maintainer",
        reviewer="maintainer",
        review_state="COMMENTED",
        review_decision="REVIEW_REQUIRED",
        author_fallback=True,
    )
    ready = merge_readiness_module.build_pr_merge_readiness_packet(
        pull_request=pr,
        repository="owner/repo",
        expected_exact_head=f"4110@{HEAD_1}",
        reviewer_login="maintainer",
        review_threads=_complete_review_threads(),
        source="fixture",
    )

    assert ready["ready"] is True, ready
    assert ready["author_owned_commented_approval"] is True, ready
    assert ready["admin_bypass_required"] is True, ready


@pytest.mark.parametrize("decision", ["CHANGES_REQUESTED", "DISMISSED"])
@pytest.mark.parametrize("wait", [True, False])
def test_adverse_decision_is_not_an_overridable_policy_hold(decision, wait):
    pr = _merge_ready_pr(
        author="maintainer", review_state="COMMENTED", review_decision=decision,
        author_fallback=True,
    )
    pr["mergeStateStatus"] = "BEHIND"
    pr["mergeable"] = "MERGEABLE"
    result = merge_readiness_module.build_pr_merge_readiness_packet(
        pull_request=pr, repository="owner/repo", expected_exact_head=f"4110@{HEAD_1}",
        reviewer_login="maintainer", review_threads=_complete_review_threads(),
        source="fixture", wait_for_ci=wait, self_merge_delegation="yes",
    )
    assert result["review_conclusion"]["valid"]
    assert not result["ready"]
    assert not result["authority"]["admin_bypass_overrides_this_gate"]
    assert result["next_action"] == "resolve_blockers"


@pytest.mark.parametrize("state", ["CHANGES_REQUESTED", "DISMISSED"])
def test_objection_requires_fresh_formal_review_from_the_same_reviewer(state):
    pr = _merge_ready_pr()
    approval = pr["reviews"][0]
    old = {**approval, "author": {"login": "Other"}, "state": state,
           "commit": {"oid": HEAD_2}, "submittedAt": "2026-09-09T10:00:00Z"}
    pr["reviews"].append(old)

    def check():
        return merge_readiness_module.build_pr_merge_readiness_packet(
            pull_request=pr, repository="owner/repo", expected_exact_head=f"4110@{HEAD_1}",
            reviewer_login="maintainer", review_threads=_complete_review_threads(),
            source="fixture", self_merge_delegation="yes",
        )

    held = check()
    assert not held["ready"]
    assert not held["authority"]["admin_bypass_overrides_this_gate"]
    for stale in ({"state": "COMMENTED"}, {"commit": {"oid": HEAD_2}},
                  {"submittedAt": old["submittedAt"]}, {"submittedAt": None}):
        pr["reviews"] = [approval, old, {**approval, "author": {"login": "other"}, **stale}]
        assert not check()["ready"]
    pr["reviews"] = [approval, old, {**approval, "author": {"login": "other"}}]
    cleared = check()
    assert cleared["ready"]
    assert held["material_fingerprint"] != cleared["material_fingerprint"]


def test_repository_merge_entry_rechecks_live_gates_before_one_pinned_write(tmp_path):
    # Real Git ancestry and trailers. Fake both remote adapters, including
    # their exit statuses, with no user account or GitHub connection.
    entry = Path(__file__).resolve().parents[1] / "scripts" / "merge-reviewed-pr.mjs"
    env = {**os.environ, "HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1"}
    for key in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE"):
        env.pop(key, None)

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, env=env, text=True).strip()

    git("init", "-q", "-b", "main")
    git("config", "user.name", "Contributor")
    git("config", "user.email", "dev@example.org")
    git("commit", "--allow-empty", "-sm", "base")
    base = git("rev-parse", "HEAD")
    git("commit", "--allow-empty", "-sm", "change")
    head = git("rev-parse", "HEAD")
    approval = {"author": {"login": "peer"}, "state": "APPROVED", "commit": {"oid": head}}
    pr = dict(state="OPEN", isDraft=False, baseRefName="main", baseRefOid=base, headRefOid=head,
              mergeable="MERGEABLE", mergeStateStatus="CLEAN", author={"login": "author"},
              changedFiles=10, additions=550, deletions=50, commits={"totalCount": 1},
              reviewDecision="APPROVED", reviews={"totalCount": 1, "nodes": [approval]})
    ready = dict(ok=True, source="github_cli", repository="loopx-project/loopx",
                 expected_exact_head=f"42@{head}", observed_exact_head=f"42@{head}",
                 material_state={"base_oid": base}, merge_state="CLEAN", review_decision="APPROVED",
                 mergeability="MERGEABLE", self_merge_delegation="unknown",
                 review_threads={"complete": True, "unresolved_count": 0},
                 ready=True, admin_bypass_required=False, blocking_reasons=[],
                 review_conclusion={"valid": True, "state": "APPROVED", "verdict": "APPROVE"})
    for name, body in {
        "uv": 'echo "$READY"; exit "$EXIT"',
        "gh": 'case "$1 $2" in "api graphql") echo "$REMOTE";; "pr merge") echo "$*" >> writes;; '
              '"pr view") echo "$AFTER";; *"/git/ref/heads/main") echo "$BASE";; "api repos/"*) echo "$PARENTS";; *) exit 2;; esac',
    }.items():
        adapter = tmp_path / name
        adapter.write_text("#!/bin/sh\n" + body + "\n")
        adapter.chmod(0o700)
    node = shutil.which("node")
    assert node
    git_exe = shutil.which("git")
    assert git_exe
    (tmp_path / "git").symlink_to(git_exe)
    env.update(PATH=str(tmp_path), BASE=base, PARENTS=json.dumps([base, head]),
               AFTER=json.dumps(dict(state="MERGED", headRefOid=head, mergeCommit={"oid": HEAD_2})))

    def attempt(*args, remote=None, packet=None, status=0, oid=head):
        env.update(REMOTE=json.dumps({"data": {"repository": {"ref": {"target": {"oid": env["BASE"]}},
                                                       "pullRequest": pr | (remote or {})}}}),
                   READY=json.dumps(ready | (packet or {})), EXIT=str(status))
        return subprocess.run([node, str(entry), f"42@{oid}", *args], cwd=tmp_path,
                              env=env, text=True, capture_output=True)

    assert attempt().returncode == 0
    for change in ({"reviewDecision": "CHANGES_REQUESTED"}, {"headRefOid": HEAD_2},
                   {"changedFiles": 11}, {"additions": 551}, {"commits": {"totalCount": 2}},
                   {"reviews": {"totalCount": 2, "nodes": [approval]}}, {"author": {"login": "Peer"}}):
        assert attempt("--execute", remote=change).returncode
    for change in ({"ready": False}, {"admin_bypass_required": True}, {"source": "fixture"},
                   {"review_decision": "CHANGES_REQUESTED"}, {"observed_exact_head": f"42@{HEAD_2}"},
                   {"blocking_reasons": ["fresh_exact_head_approval_required"]}):
        assert attempt("--execute", packet=change).returncode
    assert attempt("--execute", status=1).returncode
    assert attempt("--execute", "--squash").returncode
    assert attempt("--execute", "--admin").returncode
    git("commit", "--allow-empty", "-m", "unsigned")
    unsigned = git("rev-parse", "HEAD")
    changed = {**approval, "commit": {"oid": unsigned}}
    unsigned_result = attempt("--execute", oid=unsigned, remote={
        "headRefOid": unsigned, "commits": {"totalCount": 2}, "reviews": {"totalCount": 1, "nodes": [changed]},
    })
    assert unsigned_result.returncode and "missing DCO" in unsigned_result.stderr
    merge = git("commit-tree", "HEAD^{tree}", "-p", head, "-p", base, "-m", "merge")
    merged_review = {**approval, "commit": {"oid": merge}}
    nonlinear = attempt("--execute", oid=merge, remote={
        "headRefOid": merge, "commits": {"totalCount": 2}, "reviews": {"totalCount": 1, "nodes": [merged_review]},
    })
    assert nonlinear.returncode and "rebase on upstream/main" in nonlinear.stderr
    writes = tmp_path / "writes"
    assert not writes.exists()
    result = attempt("--execute")
    assert result.returncode == 0, result.stderr
    assert writes.read_text().splitlines() == [
        f"pr merge 42 --repo loopx-project/loopx --merge --match-head-commit {head}"
    ]
    delegated = ("--execute", "--self-merge-authorization", "yes")
    remote = dict(reviewDecision="REVIEW_REQUIRED", mergeStateStatus="BLOCKED",
                  reviews={"totalCount": 1, "nodes": [{**approval, "state": "COMMENTED", "author": pr["author"]}]})
    packet = dict(review_decision="REVIEW_REQUIRED", merge_state="BLOCKED", self_merge_delegation="yes",
                  review_conclusion={"valid": True, "state": "COMMENTED", "verdict": "APPROVE"},
                  authority={"admin_bypass_overrides_this_gate": True},
                  admin_bypass_required=True, author_owned_commented_approval=True)
    assert attempt(*delegated, remote=remote, packet=packet).returncode
    for decision in ("CHANGES_REQUESTED", "DISMISSED"):
        assert attempt(*delegated, "--admin", remote=remote | {"reviewDecision": decision},
                       packet=packet | {"review_decision": decision}).returncode
    for change in ({"author_owned_commented_approval": False}, {"authority": {}}, {"ready": False},
                   {"self_merge_delegation": "unknown"}, {"review_threads": {"complete": False}},
                   {"review_threads": {"complete": True, "unresolved_count": 1}},
                   {"review_conclusion": {**packet["review_conclusion"], "reapproval_required": True}},
                   {"blocking_reasons": ["fresh_exact_head_approval_required"]}):
        assert attempt(*delegated, "--admin", remote=remote, packet=packet | change).returncode
    assert len(writes.read_text().splitlines()) == 1
    result = attempt(*delegated, "--admin", remote=remote, packet=packet)
    assert result.returncode == 0, result.stderr
    assert writes.read_text().splitlines()[-1].endswith(f"--match-head-commit {head} --admin")
    both = remote | {"reviews": {"totalCount": 2, "nodes": [approval, *remote["reviews"]["nodes"]]}}
    formal = packet | {"review_conclusion": ready["review_conclusion"]}
    preview = ("--self-merge-authorization", "yes", "--admin")
    assert not attempt(*preview, remote=both, packet=formal).returncode
    assert attempt(*preview, remote=both, packet=formal | {"author_owned_commented_approval": False}).returncode
    assert attempt(*preview, remote=both, packet=formal | {"admin_bypass_required": False}).returncode
    assert attempt(*preview, remote=remote, packet=formal).returncode
    newer = git("commit-tree", "HEAD^{tree}", "-p", base, "-m", "advance")
    env.update(BASE=newer, PARENTS=json.dumps([newer, head]))
    remote["mergeStateStatus"] = packet["merge_state"] = "BEHIND"
    tree = git("merge-tree", "--write-tree", newer, head)
    for extra in ((), ("--validated-merge-tree", base)):
        assert attempt(*delegated, "--admin", *extra, remote=remote, packet=packet).returncode
    result = attempt(*delegated, "--admin", "--validated-merge-tree", tree, remote=remote, packet=packet)
    assert result.returncode == 0, result.stderr
    assert len(writes.read_text().splitlines()) == 3
    env["BASE"] = base
    env["PARENTS"] = json.dumps([base])
    assert "unexpected parents" in attempt("--execute").stderr


def test_queue_prioritizes_authenticated_developer_owned_heads_in_owner_mode(monkeypatch) -> None:
    monkeypatch.setattr(pr_review_module, "_now_iso", lambda: "2026-08-18T12:00:00Z")
    rows = [
        _queue_pr(
            11,
            author="community",
            ready_at="2026-08-18T07:00:00Z",
            updated_at="2026-08-18T11:59:00Z",
        ),
        _queue_pr(
            12,
            author="maintainer",
            ready_at="2026-08-17T06:00:00Z",
            updated_at="2026-08-18T11:58:00Z",
        ),
        _queue_pr(
            13,
            author="maintainer",
            ready_at="2026-08-18T10:00:00Z",
            updated_at="2026-08-18T11:57:00Z",
        ),
    ]

    packet = pr_review_module.build_pr_review_packet(
        pull_requests=rows,
        repository="owner/repo",
        limit=10,
        source="fixture",
        state_filter="open",
        reviewer_login="maintainer",
        review_priority="owner-first",
    )

    assert [item["number"] for item in packet["pull_requests"]] == [12, 13, 11]
    assert [item["scheduling_lane"] for item in packet["pull_requests"]] == [
        "authenticated_developer_owned",
        "authenticated_developer_owned",
        "composite_remaining",
    ]
    assert [item["scheduling_tier"] for item in packet["pull_requests"]] == [
        0,
        0,
        2,
    ]
    assert packet["pull_requests"][0]["review_ready_at"] == "2026-08-17T06:00:00Z"
    policy = packet["scheduling_policy"]
    assert policy["schema_version"] == "pull_request_review_scheduling_policy_v1"
    assert policy["authenticated_developer_login"] == "maintainer"
    assert policy["review_priority"] == "owner-first"
    assert policy["owner_first_active"] is True
    assert [item["id"] for item in policy["ordered_tiers"][:3]] == [
        "authenticated_developer_owned",
        "other_developer_feedback_and_aged_backlog",
        "other_developer_remaining",
    ]
    assert "one-off author filters" in policy["manual_override_rule"]

    overdue = pr_review_module.build_pr_review_packet(
        pull_requests=[
            rows[0],
            _queue_pr(
                14,
                author="maintainer",
                ready_at="2026-08-16T10:00:00Z",
                updated_at="2026-08-18T11:56:00Z",
            ),
        ],
        repository="owner/repo",
        limit=10,
        source="fixture",
        state_filter="open",
        reviewer_login="maintainer",
        review_priority="owner-first",
    )
    assert overdue["pull_requests"][0]["number"] == 14
    assert (
        overdue["pull_requests"][0]["scheduling_lane"]
        == "authenticated_developer_owned"
    )


def test_queue_prioritizes_other_developers_by_default(monkeypatch) -> None:
    monkeypatch.setattr(pr_review_module, "_now_iso", lambda: "2026-08-18T12:00:00Z")
    rows = [
        _queue_pr(
            31,
            author="maintainer",
            ready_at="2026-08-17T06:00:00Z",
            updated_at="2026-08-18T11:58:00Z",
        ),
        _queue_pr(
            32,
            author="developer-two",
            ready_at="2026-08-18T10:00:00Z",
            updated_at="2026-08-18T11:57:00Z",
        ),
    ]

    packet = pr_review_module.build_pr_review_packet(
        pull_requests=rows,
        repository="owner/repo",
        limit=10,
        source="fixture",
        state_filter="open",
        reviewer_login="maintainer",
    )

    assert [item["number"] for item in packet["pull_requests"]] == [32, 31]
    assert packet["request"]["review_priority"] == "other-developers-first"
    assert packet["scheduling_policy"]["other_developers_first_active"] is True


def test_exact_target_packet_is_complete_without_queue_inventory(
    monkeypatch,
) -> None:
    monkeypatch.setattr(pr_review_module, "_now_iso", lambda: "2026-08-18T12:00:00Z")
    row = _queue_pr(
        31,
        author="maintainer",
        ready_at="2026-08-17T06:00:00Z",
        updated_at="2026-08-18T11:58:00Z",
    )
    exact_head = f"31@{row['headRefOid']}"

    packet = pr_review_module.build_pr_review_packet(
        pull_requests=[row],
        repository="owner/repo",
        limit=100,
        source="github_cli_exact_targets",
        target_exact_heads=[exact_head],
        reviewer_login="maintainer",
    )

    assert packet["request"]["target_exact_heads"] == [exact_head]
    assert packet["result_completeness"]["complete"] is True
    assert packet["result_completeness"]["limit_scope"] == "exact_targets"
    assert packet["result_completeness"]["limit"] == 1
    assert packet["result_completeness"]["recommended_limit"] is None
    assert [item["number"] for item in packet["pull_requests"]] == [31]

    with pytest.raises(ValueError, match="target exact head is absent"):
        pr_review_module.build_pr_review_packet(
            pull_requests=[row],
            repository="owner/repo",
            limit=100,
            source="fixture",
            target_exact_heads=[f"32@{HEAD_2}"],
            reviewer_login="maintainer",
        )


def test_community_feedback_and_aged_backlog_precede_remaining_queue(
    monkeypatch,
) -> None:
    monkeypatch.setattr(pr_review_module, "_now_iso", lambda: "2026-08-18T12:00:00Z")
    feedback = _queue_pr(
        21,
        author="community",
        ready_at="2026-08-18T10:00:00Z",
        updated_at="2026-08-18T11:00:00Z",
        review_decision="CHANGES_REQUESTED",
        reviews=[
            {
                "author": {"login": "maintainer"},
                "body": "Please repair the exact-head behavior.",
                "commit": {"oid": "f" * 40},
                "state": "CHANGES_REQUESTED",
                "submittedAt": "2026-08-18T09:00:00Z",
            }
        ],
    )
    aged = _queue_pr(
        22,
        author="community",
        ready_at="2026-08-17T06:00:00Z",
        updated_at="2026-08-18T11:01:00Z",
    )
    ordinary = _queue_pr(
        23,
        author="community",
        ready_at="2026-08-18T07:00:00Z",
        updated_at="2026-08-18T11:02:00Z",
    )

    packet = pr_review_module.build_pr_review_packet(
        pull_requests=[ordinary, feedback, aged],
        repository="owner/repo",
        limit=10,
        source="fixture",
        state_filter="open",
        reviewer_login="maintainer",
        review_priority="owner-first",
    )

    assert [item["number"] for item in packet["pull_requests"]] == [22, 21, 23]
    assert [item["scheduling_lane"] for item in packet["pull_requests"]] == [
        "community_aged_backlog",
        "community_feedback",
        "composite_remaining",
    ]
    assert [item["scheduling_tier"] for item in packet["pull_requests"]] == [
        1,
        1,
        2,
    ]


def _review_open_pr(row):
    return pr_review_module.build_pr_review_packet(
        pull_requests=[row],
        repository="owner/repo",
        limit=10,
        source="fixture",
        state_filter="open",
        reviewer_login="maintainer",
    )


def test_request_changes_after_current_head_is_not_community_feedback(
    monkeypatch,
) -> None:
    monkeypatch.setattr(pr_review_module, "_now_iso", lambda: "2026-08-18T12:00:00Z")
    row = _queue_pr(
        24,
        author="community",
        ready_at="2026-08-18T09:00:00Z",
        updated_at="2026-08-18T11:00:00Z",
        review_decision="CHANGES_REQUESTED",
        reviews=[
            {
                "author": {"login": "maintainer"},
                "body": "Please repair the current exact head.",
                "commit": {"oid": str(24).zfill(40)},
                "state": "CHANGES_REQUESTED",
                "submittedAt": "2026-08-18T10:00:00Z",
            }
        ],
    )

    item = _review_open_pr(row)["pull_requests"][0]

    assert item["community_feedback_ready"] is False
    assert item["scheduling_lane"] == "composite_remaining"


def test_review_conclusion_requires_format_exact_head_and_formal_state(
    monkeypatch,
) -> None:
    monkeypatch.setattr(pr_review_module, "_now_iso", lambda: "2026-08-18T12:00:00Z")
    row = _queue_pr(
        21,
        author="community",
        ready_at="2026-08-18T07:00:00Z",
        updated_at="2026-08-18T11:00:00Z",
    )
    head = str(row["headRefOid"])
    row["reviews"] = [
        {
            "author": {"login": "maintainer"},
            "body": _full_review_body(head),
            "commit": {"oid": head},
            "state": "COMMENTED",
            "submittedAt": "2026-08-18T10:00:00Z",
        }
    ]

    invalid = _review_open_pr(row)["pull_requests"][0]
    assert invalid["review_conclusion"]["status"] == "invalid"
    assert (
        invalid["review_conclusion"]["schema_version"]
        == "pull_request_review_conclusion_v0"
    )
    assert (
        "formal_review_state_required"
        in invalid["review_conclusion"]["invalid_reasons"]
    )
    assert invalid["review_action_kind"] == "review_pull_request_exact_head"

    row["reviews"][0]["state"] = "APPROVED"
    valid = _review_open_pr(row)["pull_requests"][0]
    assert valid["review_conclusion"]["status"] == "valid"
    assert valid["review_action_kind"] == "qualify_pull_request_merge_readiness"

    row["reviews"][0]["body"] = "<!--\n" + _full_review_body(head) + "\n-->"
    hidden = _review_open_pr(row)["pull_requests"][0]
    assert hidden["review_conclusion"]["status"] == "invalid"
    assert hidden["review_action_kind"] == "review_pull_request_exact_head"

    row["reviews"][0]["body"] = _full_review_body(head)
    row["reviews"][0]["author"] = {"login": "peer-reviewer"}
    peer_valid = _review_open_pr(row)["pull_requests"][0]
    assert peer_valid["review_conclusion"]["status"] == "valid"
    assert peer_valid["review_conclusion"]["reviewer"] == "peer-reviewer"


def test_latest_review_and_author_owned_fallback_are_enforced(monkeypatch) -> None:
    monkeypatch.setattr(pr_review_module, "_now_iso", lambda: "2026-08-18T12:00:00Z")
    row = _queue_pr(
        31,
        author="maintainer",
        ready_at="2026-08-18T07:00:00Z",
        updated_at="2026-08-18T11:00:00Z",
    )
    head = str(row["headRefOid"])
    row["reviews"] = [
        {
            "author": {"login": "maintainer"},
            "body": _full_review_body(head, author_fallback=True),
            "commit": {"oid": head},
            "state": "COMMENTED",
            "submittedAt": "2026-08-18T09:00:00Z",
        },
        {
            "author": {"login": "maintainer"},
            "body": "REQUEST_CHANGES: fix this",
            "commit": {"oid": head},
            "state": "CHANGES_REQUESTED",
            "submittedAt": "2026-08-18T10:00:00Z",
        },
    ]

    latest_invalid = _review_open_pr(row)["pull_requests"][0]
    assert latest_invalid["review_conclusion"]["status"] == "invalid"

    row["reviews"] = row["reviews"][:1]
    valid_fallback = _review_open_pr(row)["pull_requests"][0]
    assert valid_fallback["review_conclusion"]["status"] == "valid"
    # Merge readiness follows the typed verdict, not GitHub's review state: an
    # author-owned approval is COMMENTED because the platform blocks
    # self-approval, and it still owes the pre-merge gate while the PR is open.
    assert (
        valid_fallback["review_action_kind"]
        == "qualify_pull_request_merge_readiness"
    )

    row["reviews"] = [
        {
            "author": {"login": "maintainer"},
            "body": _full_review_body(
                head,
                verdict="REQUEST_CHANGES",
                author_fallback=True,
            ),
            "commit": {"oid": head},
            "state": "COMMENTED",
            "submittedAt": "2026-08-18T10:30:00Z",
        }
    ]
    blocking_fallback = _review_open_pr(row)["pull_requests"][0]
    assert blocking_fallback["review_conclusion"]["status"] == "valid"
    assert blocking_fallback["review_conclusion"]["state"] == "COMMENTED"
    assert blocking_fallback["review_action_kind"] is None

    row["reviews"][0]["body"] = _full_review_body(
        head,
        verdict="REQUEST_CHANGES",
        author_fallback=False,
    )
    untitled_blocking_fallback = _review_open_pr(row)["pull_requests"][0]
    assert untitled_blocking_fallback["review_conclusion"]["status"] == "invalid"
    assert (
        "author_owned_review_missing_titled_commented_fallback"
        in untitled_blocking_fallback["review_conclusion"]["invalid_reasons"]
    )

    row["reviews"] = [
        {
            "author": {"login": "peer-reviewer"},
            "body": _full_review_body(head, verdict="REQUEST_CHANGES"),
            "commit": {"oid": head},
            "state": "APPROVED",
            "submittedAt": "2026-08-18T10:45:00Z",
        }
    ]
    mismatched_peer_verdict = _review_open_pr(row)["pull_requests"][0]
    assert mismatched_peer_verdict["review_conclusion"]["status"] == "invalid"
    assert (
        "review_state_verdict_mismatch"
        in mismatched_peer_verdict["review_conclusion"]["invalid_reasons"]
    )

    row["reviews"] = [
        {
            "author": {"login": "maintainer"},
            "body": _full_review_body(head, author_fallback=True),
            "commit": {"oid": head},
            "state": "COMMENTED",
            "submittedAt": "2026-08-18T09:00:00Z",
        }
    ]
    row["reviews"].append(
        {
            "author": {"login": "maintainer"},
            "body": "Supplemental check note only.",
            "commit": {"oid": head},
            "state": "COMMENTED",
            "submittedAt": "2026-08-18T11:00:00Z",
        }
    )
    ordinary_comment = _review_open_pr(row)["pull_requests"][0]
    assert ordinary_comment["review_conclusion"]["status"] == "valid"
    # The later COMMENTED note is not a conclusion, so the earlier valid
    # author-owned approval still binds the current head and still owes the
    # pre-merge gate.
    assert (
        ordinary_comment["review_action_kind"]
        == "qualify_pull_request_merge_readiness"
    )


def test_other_reviewers_brief_approval_preserves_full_exact_head_conclusion() -> None:
    row = _queue_pr(32, author="community", ready_at="2026-08-18T07:00:00Z",
                    updated_at="2026-08-18T11:00:00Z")
    head = row["headRefOid"]
    row["reviews"] = [
        {"author": {"login": "maintainer"}, "body": _full_review_body(head),
         "commit": {"oid": head}, "state": "APPROVED",
         "submittedAt": "2026-08-18T09:00:00Z"},
        {"author": {"login": "reporter"}, "body": "Native platform reproduction passes.",
         "commit": {"oid": head}, "state": "APPROVED",
         "submittedAt": "2026-08-18T10:00:00Z"},
    ]
    item = pr_review_module.build_pr_review_packet(pull_requests=[row],
        repository="owner/repo", limit=10, source="fixture", reviewer_login="maintainer",
        wait_for_ci=False)["pull_requests"][0]
    assert item["review_conclusion"]["valid"] is True
    assert item["review_conclusion"]["reviewer"] == "maintainer"
    assert item["review_action_kind"] == "qualify_pull_request_merge_readiness"


@pytest.mark.parametrize("superseding", ["DISMISSED", "CHANGES_REQUESTED", "APPROVED"])
def test_same_reviewers_new_opinion_cannot_resurrect_approval(superseding) -> None:
    head = "a" * 40
    reviews = [
        {"author": {"login": "maintainer"}, "body": _full_review_body(head),
         "commit": {"oid": head}, "state": "APPROVED",
         "submittedAt": "2026-08-18T09:00:00Z"},
        {"author": {"login": "MAINTAINER"}, "body": "New formal opinion.",
         "commit": {"oid": head}, "state": superseding,
         "submittedAt": "2026-08-18T10:00:00Z"},
        {"author": {"login": "observer"}, "body": "Supplemental note.",
         "commit": {"oid": head}, "state": "COMMENTED",
         "submittedAt": "2026-08-18T11:00:00Z"},
    ]
    result = pr_review_module._review_conclusion(
        {"headRefOid": head, "author": {"login": "community"}, "reviews": reviews},
        reviewer_login="maintainer")
    assert result["valid"] is False
    assert result["state"] == superseding


def test_unformatted_current_head_blocker_survives_other_approval() -> None:
    head = "a" * 40
    reviews = [
        {"author": {"login": "dissent"}, "body": "Please fix the reproduced failure.",
         "commit": {"oid": head}, "state": "CHANGES_REQUESTED",
         "submittedAt": "2026-08-18T09:00:00Z"},
        {"author": {"login": "maintainer"}, "body": _full_review_body(head),
         "commit": {"oid": head}, "state": "APPROVED",
         "submittedAt": "2026-08-18T10:00:00Z"},
    ]
    result = pr_review_module._review_conclusion(
        {"headRefOid": head, "author": {"login": "community"}, "reviews": reviews},
        reviewer_login="maintainer")
    assert result["valid"] is False
    assert result["state"] == "CHANGES_REQUESTED"
    assert result["reviewer"] == "dissent"


@pytest.mark.parametrize("head", ["a" * 40, "b" * 40])
def test_pending_review_cannot_retire_opinion_or_transfer_it_to_new_head(head) -> None:
    approved_head = "a" * 40
    result = pr_review_module._review_conclusion({"headRefOid": head,
        "author": {"login": "community"}, "reviews": [
            {"author": {"login": "maintainer"}, "body": _full_review_body(approved_head),
             "commit": {"oid": approved_head}, "state": "APPROVED",
             "submittedAt": "2026-08-18T09:00:00Z"},
            {"author": {"login": "maintainer"}, "body": "Pending draft.",
             "commit": {"oid": head}, "state": "PENDING",
             "submittedAt": "2026-08-18T10:00:00Z"},
        ]}, reviewer_login="maintainer")
    assert result["valid"] is (head == approved_head)
    assert result["state"] == "APPROVED"
    if head != approved_head:
        assert "review_not_bound_to_current_head" in result["invalid_reasons"]


def test_actionable_sequence_excludes_valid_merged_exact_head(monkeypatch) -> None:
    monkeypatch.setattr(pr_review_module, "_now_iso", lambda: "2026-08-18T12:00:00Z")
    reviewed = _queue_pr(
        4141,
        author="maintainer",
        ready_at="2026-08-18T07:00:00Z",
        updated_at="2026-08-18T11:00:00Z",
    )
    reviewed_head = str(reviewed["headRefOid"])
    reviewed.update(
        {
            "state": "MERGED",
            "mergedAt": "2026-08-18T11:30:00Z",
            "reviews": [
                {
                    "author": {"login": "maintainer"},
                    "body": _full_review_body(reviewed_head, author_fallback=True),
                    "commit": {"oid": reviewed_head},
                    "state": "COMMENTED",
                    "submittedAt": "2026-08-18T11:15:00Z",
                }
            ],
        }
    )
    unaudited = _queue_pr(
        4142,
        author="community",
        ready_at="2026-08-18T08:00:00Z",
        updated_at="2026-08-18T11:01:00Z",
    )
    unaudited.update(
        {
            "state": "MERGED",
            "mergedAt": "2026-08-18T11:31:00Z",
        }
    )

    packet = pr_review_module.build_pr_review_packet(
        pull_requests=[reviewed, unaudited],
        repository="owner/repo",
        limit=10,
        source="fixture",
        state_filter="merged",
        reviewer_login="maintainer",
    )

    rows = {item["number"]: item for item in packet["pull_requests"]}
    assert rows[4141]["review_conclusion"]["status"] == "valid"
    assert rows[4141]["review_action_kind"] is None
    assert rows[4141]["review_plan"] is None
    assert rows[4141]["review_template"] is None
    assert rows[4141]["evidence_commands"] == []
    assert "no full evidence review is authorized" in rows[4141]["review_goal"]
    assert rows[4142]["review_action_kind"] == "audit_merged_pull_request_exact_head"
    assert rows[4142]["review_plan"]["target"]["exact_head_key"].startswith("4142@")
    assert rows[4142]["review_template"]["sections"]
    assert rows[4142]["evidence_commands"]
    assert [item["number"] for item in packet["review_sequence"]] == [4142]
    merged = packet["review_groups"]["merged"]
    assert merged["pr_numbers"] == [4141, 4142]
    assert merged["actionable_count"] == 1
    assert merged["no_action_count"] == 1
    assert [item["number"] for item in merged["review_sequence"]] == [4142]
    assert packet["summary"]["review_attention_count"] == 1
    assert packet["summary"]["post_merge_review_count"] == 1
    assert packet["summary"]["recommended_first_pr"]["number"] == 4142

    reviewed_head = str(reviewed["headRefOid"])
    forced = pr_review_module.build_pr_review_packet(
        pull_requests=[reviewed],
        repository="owner/repo",
        limit=10,
        source="fixture",
        state_filter="merged",
        reviewer_login="maintainer",
        fresh_audit_exact_heads=[f"4141@{reviewed_head}"],
    )
    forced_row = forced["pull_requests"][0]
    assert forced_row["review_action_kind"] == "audit_pull_request_exact_head"
    assert forced_row["fresh_audit_requested"] is True
    assert (
        forced_row["review_plan"]["target"]["exact_head_key"] == f"4141@{reviewed_head}"
    )
    assert forced_row["review_template"]["sections"]
    assert forced_row["evidence_commands"]
    assert forced["review_sequence"][0]["number"] == 4141
    assert "explicitly requested" in forced["review_sequence"][0]["why_now"]

    with pytest.raises(ValueError, match="absent from the current result window"):
        pr_review_module.build_pr_review_packet(
            pull_requests=[reviewed],
            repository="owner/repo",
            limit=10,
            source="fixture",
            state_filter="open",
            reviewer_login="maintainer",
            fresh_audit_exact_heads=[f"4141@{reviewed_head}"],
        )


def test_fresh_audit_exact_head_fails_closed() -> None:
    row = _queue_pr(
        4141,
        author="maintainer",
        ready_at="2026-08-18T07:00:00Z",
        updated_at="2026-08-18T11:00:00Z",
    )
    head = str(row["headRefOid"])

    with pytest.raises(ValueError, match="already actionable"):
        pr_review_module.build_pr_review_packet(
            pull_requests=[row],
            repository="owner/repo",
            limit=10,
            source="fixture",
            reviewer_login="maintainer",
            fresh_audit_exact_heads=[f"4141@{head}"],
        )

    row["isDraft"] = True
    with pytest.raises(ValueError, match="valid prior conclusion"):
        pr_review_module.build_pr_review_packet(
            pull_requests=[row],
            repository="owner/repo",
            limit=10,
            source="fixture",
            reviewer_login="maintainer",
            fresh_audit_exact_heads=[f"4141@{head}"],
        )

    with pytest.raises(ValueError, match="absent from the current result window"):
        pr_review_module.build_pr_review_packet(
            pull_requests=[row],
            repository="owner/repo",
            limit=10,
            source="fixture",
            reviewer_login="maintainer",
            fresh_audit_exact_heads=[f"4141@{'b' * 40}"],
        )


def test_community_author_self_review_does_not_satisfy_maintainer_queue(
    monkeypatch,
) -> None:
    monkeypatch.setattr(pr_review_module, "_now_iso", lambda: "2026-08-18T12:00:00Z")
    row = _queue_pr(
        3660,
        author="community-author",
        ready_at="2026-08-18T07:00:00Z",
        updated_at="2026-08-18T11:00:00Z",
    )
    head = str(row["headRefOid"])
    row["reviews"] = [
        {
            "author": {"login": "community-author"},
            "body": _full_review_body(head, author_fallback=True),
            "commit": {"oid": head},
            "state": "COMMENTED",
            "submittedAt": "2026-08-18T11:00:00Z",
        }
    ]

    self_review_only = _review_open_pr(row)["pull_requests"][0]

    assert self_review_only["review_conclusion"]["status"] == "invalid"
    assert (
        "formal_review_state_required"
        in self_review_only["review_conclusion"]["invalid_reasons"]
    )
    assert self_review_only["review_action_kind"] == "review_pull_request_exact_head"

    row["reviews"].append(
        {
            "author": {"login": "maintainer"},
            "body": _full_review_body(head),
            "commit": {"oid": head},
            "state": "APPROVED",
            "submittedAt": "2026-08-18T10:00:00Z",
        }
    )
    independently_reviewed = _review_open_pr(row)["pull_requests"][0]

    assert independently_reviewed["review_conclusion"]["status"] == "valid"
    assert independently_reviewed["review_conclusion"]["reviewer"] == "maintainer"
    assert independently_reviewed["review_action_kind"] == (
        "qualify_pull_request_merge_readiness"
    )


def test_github_transport_preserves_utf8_under_gbk_locale(monkeypatch):
    import json
    import subprocess
    import sys
    from types import SimpleNamespace

    payload = {"title": "修复中文标题 café 🚀"}
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    run = subprocess.run

    def child(_args, **kwargs):
        return run(
            [sys.executable, "-c", f"import sys; sys.stdout.buffer.write({raw!r})"],
            **kwargs,
        )

    monkeypatch.setattr(subprocess, "_text_encoding", lambda: "gbk")
    monkeypatch.setattr(
        github_source_module,
        "subprocess",
        SimpleNamespace(run=child, PIPE=subprocess.PIPE),
    )
    assert pr_review_module._run_gh_json(["pr", "view", "1"]) == payload


def test_github_transport_keeps_json_and_process_failures(monkeypatch):
    import json
    import subprocess
    import sys
    from types import SimpleNamespace

    import pytest

    run = subprocess.run
    source = "import sys; sys.stdout.buffer.write(b'not-json')"

    def child(_args, **kwargs):
        return run([sys.executable, "-c", source], **kwargs)

    monkeypatch.setattr(subprocess, "_text_encoding", lambda: "gbk")
    monkeypatch.setattr(
        github_source_module,
        "subprocess",
        SimpleNamespace(run=child, PIPE=subprocess.PIPE),
    )
    with pytest.raises(json.JSONDecodeError):
        pr_review_module._run_gh_json(["pr", "view", "1"])
    source = (
        "import sys; sys.stderr.buffer.write('请求失败'.encode('utf-8')); sys.exit(2)"
    )
    with pytest.raises(subprocess.CalledProcessError) as raised:
        pr_review_module._run_gh_json(["pr", "view", "1"])
    assert raised.value.returncode == 2
    assert raised.value.stderr == "请求失败"


def test_github_transport_replaces_malformed_utf8(monkeypatch):
    import subprocess
    import sys
    from types import SimpleNamespace

    run = subprocess.run

    def child(_args, **kwargs):
        return run(
            [
                sys.executable,
                "-c",
                r"""import sys; sys.stdout.buffer.write(b'{"title":"broken\xff"}')""",
            ],
            **kwargs,
        )

    monkeypatch.setattr(
        github_source_module,
        "subprocess",
        SimpleNamespace(run=child, PIPE=subprocess.PIPE),
    )
    assert pr_review_module._run_gh_json(["pr", "view", "1"]) == {
        "title": "broken\ufffd"
    }


def test_merge_readiness_ci_states_do_not_change_authorized_local_decision() -> None:
    for checks in (None, [], [{"name": "test", "status": "QUEUED"}],
                   [{"name": "test", "conclusion": "FAILURE"}]):
        pr = _merge_ready_pr()
        pr["statusCheckRollup"] = checks
        pr["mergeStateStatus"] = "BLOCKED"
        ready = merge_readiness_module.build_pr_merge_readiness_packet(
            pull_request=pr, repository="owner/repo",
            expected_exact_head=f"4110@{HEAD_1}", reviewer_login="maintainer",
            review_threads=_complete_review_threads(), source="fixture", wait_for_ci=False,
        )
        assert ready["ready"] is True, ready
        assert ready["admin_bypass_required"] is True
        assert ready["ci_policy"] == "not_consulted"
        assert ready["authority"]["grants_merge_authority"] is False


def test_live_review_adapters_never_request_ci(monkeypatch) -> None:
    calls = []
    def fake(args, cwd=None):
        calls.append(args)
        return {"number": 4110}
    monkeypatch.setattr(merge_readiness_module, "_run_gh_json", fake)
    merge_readiness_module.fetch_github_pull_request(repo="owner/repo", number=4110, wait_for_ci=False)
    assert "statusCheckRollup" not in calls[0][calls[0].index("--json") + 1]
    assert "mergeable" in calls[0][calls[0].index("--json") + 1].split(",")
    assert "statusCheckRollup" not in github_source_module.DETAIL_FIELDS
    assert "mergeable" in github_source_module.DETAIL_FIELDS


def test_review_risk_and_instructions_are_independent_of_legacy_ci() -> None:
    observations = []
    for checks in ([], [{"conclusion": "SUCCESS"}], [{"status": "QUEUED"}],
                   [{"conclusion": "FAILURE"}]):
        pr = _merge_ready_pr()
        pr["statusCheckRollup"] = checks
        packet = pr_review_module.build_pr_review_packet(
            pull_requests=[pr], repository="owner/repo", limit=10,
            source="fixture", wait_for_ci=False, state_filter="open", reviewer_login="maintainer",
        )
        row = packet["pull_requests"][0]
        observations.append(tuple(row[k] for k in (
            "metadata_risk_hint", "main_regression_analysis", "risk_notes", "evidence_commands"
        )))
        assert "statusCheckRollup" not in str(row["evidence_commands"])
    assert all(value == observations[0] for value in observations)


def test_ci_independence_preserves_merge_conflict_and_unknown_gates() -> None:
    for state in ("DIRTY", "BEHIND", "UNKNOWN"):
        pr = _merge_ready_pr()
        pr["statusCheckRollup"] = []
        pr["mergeStateStatus"] = state
        result = merge_readiness_module.build_pr_merge_readiness_packet(
            pull_request=pr, repository="owner/repo",
            expected_exact_head=f"4110@{HEAD_1}", reviewer_login="maintainer",
            review_threads=_complete_review_threads(), source="fixture", wait_for_ci=False,
        )
        assert result["ready"] is False, result
        assert all(not reason.startswith("status_checks") for reason in result["blocking_reasons"])


@pytest.mark.parametrize("wait_for_ci", [False, True])
@pytest.mark.parametrize("mergeable", ["MERGEABLE", "CONFLICTING", "UNKNOWN", None])
def test_behind_readiness_depends_on_observed_conflicts_not_base_sync(
    tmp_path: Path, wait_for_ci: bool, mergeable: str | None,
) -> None:
    pr = _merge_ready_pr()
    pr["mergeStateStatus"] = "BEHIND"
    pr["mergeable"] = mergeable
    pr["review_thread_summary"] = _complete_review_threads()
    fixture = tmp_path / "behind.json"
    fixture.write_text(json.dumps({"repository": "owner/repo", "pull_requests": [pr]}))
    args = _merge_readiness_args(fixture=str(fixture), repo=None)
    registry = _goal_registry(tmp_path)
    goals = json.loads(registry.read_text())
    goals["goals"][0]["control_plane"] = {"pull_request_review": {
        "schema_version": "pull_request_review_goal_configuration_v0",
        "wait_for_ci": wait_for_ci,
    }}
    registry.write_text(json.dumps(goals))
    out: list[dict[str, object]] = []
    exit_code = pr_review_cli_module.handle_pr_review_command(
        args, runtime_root=tmp_path, registry_path=registry,
        output_format=lambda _args: "json", print_payload=_capture_payload(out),
    )
    assert out[0]["wait_for_ci"] is wait_for_ci
    assert out[0]["ready"] is (mergeable == "MERGEABLE"), out
    assert exit_code == (0 if mergeable == "MERGEABLE" else 1)
    assert out[0]["authority"]["grants_merge_authority"] is False
    if mergeable == "MERGEABLE":
        assert out[0]["admin_bypass_required"] is True


def test_conflicting_mergeability_rejects_a_clean_status() -> None:
    pr = _merge_ready_pr()
    pr["mergeable"] = "CONFLICTING"
    result = merge_readiness_module.build_pr_merge_readiness_packet(
        pull_request=pr, repository="owner/repo",
        expected_exact_head=f"4110@{HEAD_1}", reviewer_login="maintainer",
        review_threads=_complete_review_threads(), source="fixture", wait_for_ci=False,
    )
    assert result["ready"] is False
    assert "merge_state_requires_update" in result["blocking_reasons"]


@pytest.mark.parametrize("wait_for_ci", [False, True])
def test_live_queue_bounded_confirmation_and_transient_unknown_deferral(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, wait_for_ci: bool,
) -> None:
    pr_approved = _merge_ready_pr()
    pr_approved.update(baseRefOid="c" * 40, mergeable="MERGEABLE", changedFiles=1)
    pr_unreviewed = {
        **pr_approved,
        "number": 4111,
        "title": "Unreviewed PR waiting behind approved PR",
        "url": "https://github.com/owner/repo/pull/4111",
        "headRefOid": "2" * 40,
        "reviewDecision": "REVIEW_REQUIRED",
        "reviews": [],
        "createdAt": "2026-12-20T00:05:00Z",
        "updatedAt": "2026-12-20T00:05:00Z",
    }
    mode = {"step": "stable", "view_calls": 0}

    def github(args: list[str], *, cwd: Path | None = None):
        del cwd
        if args[:1] == ["api"] and len(args) > 1 and "contents/.loopx/pr-review-profile.json" in args[1]:
            raise RuntimeError("HTTP 404: Not Found")
        fields = args[args.index("--json") + 1].split(",")
        if args[:2] == ["pr", "list"]:
            rows = [pr_approved] if mode["step"] in {"stable", "confirm_recovers", "real_conflict"} else [pr_approved, pr_unreviewed]
            return [{key: r.get(key) for key in fields} for r in rows]
        target_num = int(args[2])
        source_pr = pr_approved if target_num == 4110 else pr_unreviewed
        result = {key: source_pr.get(key) for key in fields}
        if target_num == 4110:
            mode["view_calls"] += 1
            if mode["step"] == "confirm_recovers" and mode["view_calls"] == 1:
                result.update(mergeStateStatus="UNKNOWN", mergeable="UNKNOWN")
            elif mode["step"] == "persistent_unknown":
                result.update(mergeStateStatus="UNKNOWN", mergeable="UNKNOWN")
            elif mode["step"] == "real_conflict":
                result.update(mergeStateStatus="DIRTY", mergeable="CONFLICTING")
        return result

    monkeypatch.setattr(pr_review_module, "_run_gh_json", github)
    monkeypatch.setattr(merge_readiness_module, "_run_gh_json", github)
    monkeypatch.setattr(pr_review_cli_module, "resolve_current_github_login", lambda: "maintainer")
    monkeypatch.setattr(
        pr_review_cli_module,
        "fetch_github_review_thread_summary",
        lambda **kwargs: _complete_review_threads(),
    )
    registry = _goal_registry(tmp_path)
    goal = json.loads(registry.read_text())
    goal["goals"][0]["control_plane"] = {
        "pull_request_review": {
            "schema_version": "pull_request_review_goal_configuration_v0",
            "wait_for_ci": wait_for_ci,
        }
    }
    registry.write_text(json.dumps(goal))

    def run(args: SimpleNamespace, *, expect_exit: int = 0) -> dict[str, object]:
        out: list[dict[str, object]] = []
        assert pr_review_cli_module.handle_pr_review_command(
            args,
            runtime_root=tmp_path,
            registry_path=registry,
            output_format=lambda _: "json",
            print_payload=_capture_payload(out),
        ) == expect_exit
        return out[0]

    # Step 1: Qualify PR #4110 and persist readiness observation.
    readiness = run(_merge_readiness_args())
    assert readiness["ready"] is True

    # Step 2: Bounded 1-shot confirmation re-read recovers CLEAN/MERGEABLE after initial UNKNOWN.
    mode.update(step="confirm_recovers", view_calls=0)
    recovered_queue = run(_merge_readiness_args(check_merge_readiness=None))
    assert mode["view_calls"] == 2
    row = recovered_queue["pull_requests"][0]
    assert row["merge_state"] == "CLEAN"
    assert row["mergeability"] == "MERGEABLE"
    assert row["review_action_kind"] is None
    assert row["merge_readiness_observation"]["observation_state"] == "observed_unchanged"
    assert recovered_queue["review_sequence"] == []

    # Step 3: Persistent UNKNOWN defers PR #4110 without stealing the forward slot from PR #4111.
    mode.update(step="persistent_unknown", view_calls=0)
    deferred_queue = run(_merge_readiness_args(check_merge_readiness=None))
    assert mode["view_calls"] == 2
    rows_by_num = {item["number"]: item for item in deferred_queue["pull_requests"]}
    row_4110 = rows_by_num[4110]
    assert row_4110["merge_state"] == "UNKNOWN"
    assert row_4110["mergeability"] == "UNKNOWN"
    assert row_4110["review_action_kind"] is None
    assert row_4110["merge_readiness_observation"]["observation_state"] == "transient_unknown_deferred"
    assert row_4110["merge_readiness_observation"]["merge_readiness_confirmed"] is False
    assert [entry["number"] for entry in deferred_queue["review_sequence"]] == [4111]

    # Step 4: Explicit merge gate MUST still fail closed on UNKNOWN even with prior ready observation.
    explicit_gate = run(_merge_readiness_args(), expect_exit=1)
    assert explicit_gate["ready"] is False
    assert "merge_state_unverified" in explicit_gate["blocking_reasons"]

    # Step 5: Real conflict immediately re-queues PR #4110.
    mode.update(step="real_conflict", view_calls=0)
    conflict_queue = run(_merge_readiness_args(check_merge_readiness=None))
    assert mode["view_calls"] == 1
    conflict_row = conflict_queue["pull_requests"][0]
    assert conflict_row["review_action_kind"] == "qualify_pull_request_merge_readiness"
    assert conflict_row["merge_readiness_observation"]["observation_state"] == "material_transition"


@pytest.mark.parametrize("drift_field", ["headRefOid", "baseRefOid"])
def test_unknown_confirmation_reread_rejects_version_drift(drift_field: str) -> None:
    row = _rows()[0] | {"baseRefOid": "c" * 40, "changedFiles": 1}
    calls = {"n": 0}

    def github(args: list[str], *, cwd: Path | None = None):
        del cwd
        calls["n"] += 1
        base = _fake_run_gh_json(args) | {
            "headRefOid": HEAD_1,
            "baseRefOid": "c" * 40,
            "mergeStateStatus": "UNKNOWN",
            "mergeable": "UNKNOWN",
        }
        if calls["n"] == 2:
            base[drift_field] = "d" * 40
            base["mergeStateStatus"] = "CLEAN"
            base["mergeable"] = "MERGEABLE"
        return base

    assert github_source_module.attach_pr_review_details(
        row, repository="owner/repo", run_gh_json=github,
    ) is False
    assert calls["n"] == 2


def test_unknown_confirmation_reread_timeout_preserves_initial_unknown_snapshot() -> None:
    row = _rows()[0] | {"baseRefOid": "c" * 40, "changedFiles": 1}
    calls = {"n": 0}

    def github(args: list[str], *, cwd: Path | None = None):
        del cwd
        calls["n"] += 1
        if calls["n"] == 2:
            raise TimeoutError("confirmation reread timed out")
        return _fake_run_gh_json(args) | {
            "headRefOid": HEAD_1,
            "baseRefOid": "c" * 40,
            "mergeStateStatus": "UNKNOWN",
            "mergeable": "UNKNOWN",
        }

    assert github_source_module.attach_pr_review_details(
        row, repository="owner/repo", run_gh_json=github,
    ) is True
    assert calls["n"] == 2
    assert row["mergeStateStatus"] == "UNKNOWN"
    assert row["mergeable"] == "UNKNOWN"


@pytest.mark.parametrize("declaration", [None, ["yes", "no"], ["yes", "yes"]])
def test_readiness_requires_one_caller_declaration_before_remote_access(tmp_path, declaration):
    out = []
    result = pr_review_cli_module.handle_pr_review_command(
        _merge_readiness_args(self_merge_authorization=declaration),
        runtime_root=tmp_path, registry_path=None,
        output_format=lambda _: "json", print_payload=_capture_payload(out),
    )
    assert result != 0
    assert "--self-merge-authorization" in out[0]["error"]


def test_authorization_routes_only_current_invocation_and_never_repairs_evidence():
    pr = _merge_ready_pr()
    pr["self_merge_delegation"] = "yes"

    def decide(value, *, unresolved=0, head=HEAD_1):
        return merge_readiness_module.build_pr_merge_readiness_packet(
            pull_request=pr, repository="owner/repo", expected_exact_head=f"4110@{head}",
            reviewer_login="reviewer", review_threads=_complete_review_threads(unresolved),
            source="fixture", self_merge_delegation=value,
        )

    yes, no, unknown = (decide(x) for x in ("yes", "no", "unknown"))
    assert yes["ready"] and yes["next_action"] == "self_merge_after_validation"
    assert no["next_action"] == "follow_repository_policy"
    assert unknown["next_action"] == "verify_existing_authorization"
    assert yes["material_fingerprint"] == no["material_fingerprint"] == unknown["material_fingerprint"]
    assert not yes["authority"]["grants_merge_authority"]
    assert decide("yes", unresolved=1)["next_action"] == "resolve_blockers"
    assert decide("yes", head="b" * 40)["next_action"] == "resolve_blockers"
    pr["mergeStateStatus"] = "BLOCKED"
    assert decide("yes")["next_action"] == "verify_admin_bypass_authority"
    pr["mergeStateStatus"] = "CLEAN"
    pr["reviewDecision"] = "CHANGES_REQUESTED"
    assert decide("yes")["next_action"] == "resolve_blockers"
    pr["reviews"] = []
    pr["reviewDecision"] = "REVIEW_REQUIRED"
    missing = decide("yes")
    assert missing["next_action"] == "self_review" and not missing["ready"]
    assert not missing["authority"]["admin_bypass_overrides_this_gate"]
    assert decide("no")["next_action"] == "follow_repository_policy"
    pr["isDraft"] = True
    assert decide("yes")["next_action"] == "resolve_blockers"


def test_read_open_handoff_from_github_details_without_reusing_review_evidence(monkeypatch):
    def github(args, *, cwd=None):
        data = _fake_run_gh_json(args, cwd=cwd)
        if args[:2] == ["pr", "view"]:
            assert "comments" in args[args.index("--json") + 1].split(",")
            data["comments"] = [{"author": {"login": "router"}, "authorAssociation": "MEMBER",
                                 "body": "Review-Escalation: gpt\nHead: " + "f" * 40}]
        return data

    monkeypatch.setattr(pr_review_module, "_run_gh_json", github)
    scan = pr_review_module.scan_github_pull_requests(repo="owner/repo", limit=10, state_filter="open")
    packet = pr_review_module.build_pr_review_packet(pull_requests=scan["pull_requests"], repository="owner/repo",
        source="github_cli", reviewer_login="router", limit=10, wait_for_ci=False)
    assert len(packet["pull_requests"]) == 2
    for row in packet["pull_requests"]:
        assert row["risk_lane"]["explicit_escalation"] == "gpt"
        assert row["head_oid"] in {HEAD_1, HEAD_2}
        assert row["review_action_kind"] == "review_pull_request_exact_head"


def test_open_handoff_never_returns_to_fast_lane_during_partial_scan(monkeypatch):
    def github(args, *, cwd=None):
        if args[:3] == ["pr", "view", "1"]:
            if outage == "missing":
                details = _fake_run_gh_json(args)
                del details["comments"]
                return details
            if outage:
                raise RuntimeError("detail unavailable")
            return _fake_run_gh_json(args) | {"comments": [{
                "author": {"login": "router"}, "body": "Review-Escalation: gpt\nHead: " + "f" * 40,
            }]}
        return _fake_run_gh_json(args)

    monkeypatch.setattr(pr_review_module, "_run_gh_json", github)
    for outage in (False, True, "missing", False):
        scan = pr_review_module.scan_github_pull_requests(repo="owner/repo", limit=10, wait_for_ci=False)
        assert scan["complete"] is (not outage)
        assert scan["states"][0]["detail_read_failures"] == int(bool(outage))
        for lane, expected in (("fast_lane", {2}), ("slow_lane", set() if outage else {1}),
                               (None, {2} if outage else {1, 2})):
            packet = pr_review_module.build_pr_review_packet(
                pull_requests=scan["pull_requests"], repository="owner/repo", source="github_cli",
                source_scan=scan, reviewer_login="router", limit=10, wait_for_ci=False, open_risk_lane=lane,
            )
            assert packet["result_completeness"]["complete"] is (not outage)
            assert {row["number"] for row in packet["pull_requests"] if row["review_plan"]} == expected
