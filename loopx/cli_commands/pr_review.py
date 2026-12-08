from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path
from typing import Any

from ..capabilities.pr_review_queue import (
    DEFAULT_REVIEW_PRIORITY,
    build_pull_request_review_queue_observation,
    normalize_fresh_audit_exact_heads,
    resolve_private_verify_tree_mount,
)
from ..capabilities.machine_configuration.builtins import (
    build_builtin_machine_configuration_registry,
)
from ..capabilities.machine_configuration.store import read_machine_configuration
from ..capabilities.pr_review_queue.model_coverage import current_review_model_family
from ..capabilities.pr_review_queue.result_check import check_review_result
from ..capabilities.pr_review_queue.readiness_observation import (
    observation_key,
    read_readiness_observations,
    record_readiness_observation,
)
from ..capabilities.pr_review_queue.core import repositories_match_scope
from ..capabilities.pr_review_queue.github_source import (
    GitHubPullRequestHeadMismatchError,
    GitHubPullRequestNotFoundError,
    scan_github_pull_request_targets,
)
from ..file_lock import exclusive_file_lock
from ..codex_app_thread_activity import current_codex_execution_identity
from ..control_plane.projects.registry_codec import load_registry
from ..pr_review import (
    build_pr_review_packet,
    load_pr_fixture,
    normalize_pr_state_filter,
    render_pr_review_markdown,
    resolve_current_github_login,
    resolve_current_github_repository,
    scan_github_pull_requests,
)
from ..pr_review_merge_readiness import (
    build_pr_merge_readiness_packet,
    fetch_github_pull_request,
    fetch_github_review_thread_summary,
)
from ..registry import atomic_write_json, find_registry_goal
from ..capabilities.pr_review_queue.goal_configuration import resolve_configuration
from ..capabilities.pr_review_queue.order import configuration as order_configuration
from ..thread_agent_binding import resolve_thread_agent_binding
from ._host_thread import ambient_host_thread_id

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
FormatSelector = Callable[..., str]
CHECKPOINT_SCHEMA_VERSION = "pull_request_review_monitor_checkpoint_v0"


class _IncompleteMultiRepoTargetScanError(RuntimeError):
    """Fail-closed error carrying partial multi-repo exact-target scan completeness."""

    def __init__(self, message: str, *, source_scan: dict[str, Any]) -> None:
        super().__init__(message)
        self.source_scan = source_scan


class _IncompleteMultiRepoReadinessError(RuntimeError):
    """Fail-closed error carrying failed repositories for multi-repo merge readiness."""

    def __init__(self, message: str, *, failed_repositories: Sequence[str]) -> None:
        super().__init__(message)
        self.failed_repositories = list(failed_repositories)


def _file_digest(path: Path) -> str | None:
    if not path.exists():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read_json_object(path: Path, *, label: str) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError(f"{label} must be an object")
    return payload


def _read_checkpoint(path: Path) -> tuple[dict[str, object] | None, str | None]:
    with exclusive_file_lock(path, operation="pr_review_checkpoint_read"):
        digest = _file_digest(path)
        if digest is None:
            return None, None
        payload = _read_json_object(path, label="observation state file")
    if payload.get("schema_version") != CHECKPOINT_SCHEMA_VERSION:
        raise ValueError("observation state file has an unsupported schema_version")
    return payload, digest


def _write_checkpoint(
    path: Path,
    *,
    expected_digest: str | None,
    repository: str | None,
    autonomous_review: dict[str, object],
) -> None:
    checkpoint = {
        "schema_version": CHECKPOINT_SCHEMA_VERSION,
        "repository": repository,
        "autonomous_review": autonomous_review,
    }
    with exclusive_file_lock(path, operation="pr_review_checkpoint_write"):
        if _file_digest(path) != expected_digest:
            raise RuntimeError(
                "observation state changed concurrently; retry from the latest checkpoint"
            )
        atomic_write_json(path, checkpoint, preserve_mode=True)


def register_pr_review_command(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    parser = subparsers.add_parser(
        "pr-review",
        help="Build a public-safe /loopx-pr-review queue for the current project's pull requests.",
    )
    add_subcommand_format(parser)
    parser.add_argument("--goal-id", help="Use this Goal PR review configuration; otherwise use machine defaults.")
    parser.add_argument(
        "--check-result",
        help="Check a saved review result for verdict/evidence consistency; no GitHub writes.",
    )
    parser.add_argument(
        "--check-approval-closeout", metavar="NUMBER@HEAD_OID",
        help="Read effective blocking reviews after exact-head approval; no GitHub writes or merge authority.",
    )
    parser.add_argument(
        "--check-merge-readiness",
        metavar="NUMBER@HEAD_OID",
        help=(
            "Re-read one open PR and fail closed unless this exact reviewed head, "
            "its configured CI policy, approval, and review threads are ready immediately before merge; "
            "requires --goal-id and records a compact local Goal readiness observation."
        ),
    )
    parser.add_argument(
        "--packet",
        help="Saved pr-review packet required with --check-result; remote freshness is checked separately.",
    )
    parser.add_argument(
        "--repo",
        help="GitHub owner/repo to review. Defaults to the current project's gh repository context.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Maximum PRs to include per selected lifecycle group.",
    )
    parser.add_argument(
        "--state",
        choices=("open", "merged", "all"),
        default=None,
        help=(
            "PR lifecycle state to include. Ordinary queues default to open; "
            "use merged/all explicitly for lifecycle or post-merge audits."
        ),
    )
    parser.add_argument(
        "--review-priority",
        choices=("other-developers-first", "owner-first"),
        default=None,
        help="Deprecated alias: other-developers-first maps to forward; owner-first maps to reverse (complete actionable queue).",
    )
    parser.add_argument("--review-order", choices=("forward", "reverse"), help="Override this call's configured review direction. Reverse inverts the complete actionable forward queue (within each repository priority tier when multiple repositories are configured).")
    parser.add_argument("--agent-id", help="Registered Goal Agent whose capability direction is used; a bound Codex App thread is resolved automatically.")
    parser.add_argument(
        "--since",
        help="Only include PRs active since this ISO timestamp or YYYY-MM-DD date.",
    )
    parser.add_argument(
        "--fixture",
        help="Read public-safe PR metadata from a JSON fixture instead of live gh output.",
    )
    parser.add_argument(
        "--target-exact-head",
        action="append",
        default=[],
        metavar="NUMBER@HEAD_OID",
        help=(
            "Read only this exact PR head instead of scanning a lifecycle queue. "
            "Repeatable for a small explicit review batch."
        ),
    )
    parser.add_argument(
        "--fresh-audit-exact-head",
        action="append",
        default=[],
        metavar="NUMBER@HEAD_OID",
        help=(
            "Explicitly request a fresh evidence audit for one unchanged exact head "
            "that already has a valid conclusion or independent review. Repeatable."
        ),
    )
    parser.add_argument(
        "--autonomous-observation",
        action="store_true",
        help="Add a read-only autonomous queue observation and at most one exact-head candidate.",
    )
    parser.add_argument(
        "--previous-observation-json",
        help="Compare against a prior autonomous observation or full pr-review packet.",
    )
    parser.add_argument(
        "--observation-state-file",
        help=(
            "Atomically persist and reuse one public-safe autonomous observation "
            "checkpoint across Codex tasks."
        ),
    )
    parser.add_argument(
        "--projected-exact-head",
        action="append",
        default=[],
        metavar="NUMBER@HEAD_OID",
        help=(
            "Acknowledge that one previously emitted exact-head candidate was "
            "durably projected to its Todo target. Repeatable."
        ),
    )
    parser.add_argument(
        "--handled-exact-head",
        action="append",
        default=[],
        metavar="NUMBER@HEAD_OID",
        help=(
            "Record one externally completed exact-head candidate so an autonomous "
            "monitor can advance to the next unhandled PR. Repeatable."
        ),
    )


def _resolve_pr_review_state_filter(
    raw_state: object,
    *,
    target_exact_heads: Sequence[str],
) -> str:
    if raw_state is None and target_exact_heads:
        return "all"
    return normalize_pr_state_filter(raw_state)


def handle_pr_review_command(
    args: argparse.Namespace,
    *,
    output_format: FormatSelector,
    print_payload: PrintPayload,
    runtime_root: Path | None = None,
    registry_path: Path | None = None,
) -> int | None:
    if args.command != "pr-review":
        return None
    checkpoint_path: Path | None = None
    execution: dict[str, Any] | None = None
    resolved_review_priority = DEFAULT_REVIEW_PRIORITY
    target_exact_heads = list(getattr(args, "target_exact_head", []) or [])
    readiness_observations: dict[str, dict[str, object]] = {}
    resolved_state_filter = _resolve_pr_review_state_filter(
        getattr(args, "state", None),
        target_exact_heads=target_exact_heads,
    )
    try:
        machine_configuration = (read_machine_configuration(
            runtime_root, registry=build_builtin_machine_configuration_registry(),
            namespace_ids=("pull_request_review",),
        ) if runtime_root is not None else None)
        goal = None
        goal_id = getattr(args, "goal_id", None)
        if goal_id:
            if registry_path is None or not registry_path.exists():
                raise ValueError("--goal-id requires an available Goal registry")
            goal = find_registry_goal(load_registry(registry_path), goal_id)
            if goal is None:
                raise ValueError("PR review Goal was not found: " + goal_id)
        review_agent_id = getattr(args, "agent_id", None)
        if review_agent_id and goal is None:
            raise ValueError("--agent-id requires --goal-id")
        thread = ambient_host_thread_id("codex-app")
        if goal is not None and thread:
            binding = resolve_thread_agent_binding(goal, host_surface="codex-app", thread_id=thread)
            if binding["status"] == "conflict":
                raise ValueError("PR review thread has conflicting Agent bindings")
            if binding["status"] == "bound":
                if review_agent_id and review_agent_id != binding["agent_id"]:
                    raise ValueError("PR review --agent-id conflicts with the current thread binding")
                review_agent_id = binding["agent_id"]
        review_configuration = resolve_configuration(goal, machine_configuration, review_agent_id)
        configured_repositories = list(review_configuration.get("repositories") or [])
        wait_for_ci = review_configuration["wait_for_ci"]
        ci_options: dict[str, Any] = {"wait_for_ci": False} if not wait_for_ci else {}
        if getattr(args, "check_approval_closeout", None):
            from ..capabilities.pr_review_queue.approval_closeout import read_github_approval_closeout
            if any((args.check_result, args.packet, args.check_merge_readiness, args.fixture,
                    args.autonomous_observation, args.observation_state_file,
                    args.previous_observation_json, args.handled_exact_head,
                    args.projected_exact_head, args.since, args.fresh_audit_exact_head, target_exact_heads)):
                raise ValueError("approval closeout cannot be combined with scan, fixture, result, or readiness options")
            repository = args.repo or (
                configured_repositories[0]
                if goal_id and len(configured_repositories) == 1
                else resolve_current_github_repository()
            )
            if not repository:
                raise ValueError("approval closeout requires a GitHub repository")
            payload = read_github_approval_closeout(repository=repository, exact_head=args.check_approval_closeout)
            if goal_id and runtime_root is not None:
                from ..control_plane.agents.capability_memory import (
                    record_verified_agent_capability_observation,
                )

                record_verified_agent_capability_observation(
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    goal_id=goal_id,
                    goal=goal,
                    agent_id=review_agent_id,
                    available=("network", "external_evidence_poll"),
                )
            print_payload(payload, output_format(args), lambda value: json.dumps(value, indent=2))
            return 1 if payload["status"] == "hold" else 0
        if goal_id:
            if runtime_root is None:
                raise ValueError("--goal-id requires an available runtime root")
            readiness_observations = read_readiness_observations(
                runtime_root=runtime_root,
                goal_id=goal_id,
            )
        if args.check_result or args.packet:
            if not (args.check_result and args.packet):
                raise ValueError("--check-result and --packet must be used together")
            if (
                args.autonomous_observation
                or args.observation_state_file
                or args.previous_observation_json
                or args.handled_exact_head
                or args.projected_exact_head
                or args.fixture
                or args.repo
                or args.since
                or args.fresh_audit_exact_head
                or target_exact_heads
                or args.check_merge_readiness
            ):
                raise ValueError(
                    "result checking cannot be combined with scan or observation options"
                )
            try:
                saved_packet = _read_json_object(
                    Path(args.packet), label="review packet"
                )
                saved_result = _read_json_object(
                    Path(args.check_result), label="review result"
                )
            except OSError:
                raise ValueError(
                    "review packet or result is unreadable; check the supplied files"
                ) from None
            packet_request = saved_packet.get("request")
            payload = check_review_result(
                saved_packet, saved_result,
                current_execution=({"status": "unavailable", "reason": "fixture_mode"}
                                   if isinstance(packet_request, dict) and packet_request.get("source") == "fixture"
                                   else current_codex_execution_identity()),
            )
            print_payload(
                payload, output_format(args), lambda value: json.dumps(value, indent=2)
            )
            return 0 if payload["ok"] else 1
        if args.check_merge_readiness:
            if (
                args.autonomous_observation
                or args.observation_state_file
                or args.previous_observation_json
                or args.handled_exact_head
                or args.projected_exact_head
                or args.since
                or args.fresh_audit_exact_head
                or target_exact_heads
            ):
                raise ValueError(
                    "merge readiness cannot be combined with queue or observation options"
                )
            expected = normalize_fresh_audit_exact_heads([args.check_merge_readiness])
            if len(expected) != 1:
                raise ValueError("merge readiness requires one exact NUMBER@HEAD_OID")
            expected_exact_head = next(iter(expected))
            number = int(expected_exact_head.split("@", 1)[0])
            repository = args.repo
            reviewer_login = None
            if args.fixture:
                fixture_repository, pull_requests, reviewer_login = load_pr_fixture(
                    Path(args.fixture).expanduser()
                )
                repository = repository or fixture_repository
                matches = [
                    item for item in pull_requests if item.get("number") == number
                ]
                if len(matches) != 1:
                    raise ValueError(
                        "merge readiness target must match exactly one fixture PR"
                    )
                pull_request = matches[0]
                raw_threads = pull_request.get("review_thread_summary")
                review_threads = (
                    raw_threads
                    if isinstance(raw_threads, dict)
                    else {
                        "schema_version": "github_review_thread_summary_v0",
                        "complete": False,
                        "total_count": 0,
                        "unresolved_count": 0,
                        "failure_code": "fixture_review_thread_summary_missing",
                    }
                )
                source = "fixture"
            else:
                reviewer_login = resolve_current_github_login()
                if not repository and goal_id and configured_repositories:
                    if len(configured_repositories) == 1:
                        repository = configured_repositories[0]
                        pull_request = fetch_github_pull_request(
                            repo=repository,
                            number=number,
                            load_base_profile=True,
                            **ci_options,
                        )
                    else:
                        expected_head = expected_exact_head.split("@", 1)[1]
                        matched_repo: str | None = None
                        matched_pr: dict[str, Any] | None = None
                        failed_repos: list[str] = []
                        for candidate_repo in configured_repositories:
                            try:
                                candidate_pr = fetch_github_pull_request(
                                    repo=candidate_repo,
                                    number=number,
                                    load_base_profile=True,
                                    expected_head_oid=expected_head,
                                    **ci_options,
                                )
                            except GitHubPullRequestNotFoundError:
                                continue
                            except Exception:
                                failed_repos.append(candidate_repo)
                                continue
                            actual_head = str(candidate_pr.get("headRefOid") or "").strip().lower()
                            if not actual_head:
                                failed_repos.append(candidate_repo)
                                continue
                            if actual_head == expected_head:
                                if matched_repo is not None:
                                    raise ValueError(
                                        f"merge readiness target {expected_exact_head} matched multiple configured repositories "
                                        f"({matched_repo}, {candidate_repo}); pass --repo OWNER/REPO explicitly"
                                    )
                                matched_repo = candidate_repo
                                matched_pr = candidate_pr
                        if failed_repos:
                            failed_summary = ", ".join(failed_repos)
                            matched_hint = (
                                f" (matched in {matched_repo}, but uniqueness across all configured repositories is unverified)"
                                if matched_repo is not None
                                else ""
                            )
                            raise _IncompleteMultiRepoReadinessError(
                                (
                                    f"merge readiness target {expected_exact_head} could not be resolved across all configured repositories "
                                    f"because repository read failed for {failed_summary}{matched_hint}; "
                                    "retry or pass --repo OWNER/REPO explicitly"
                                ),
                                failed_repositories=failed_repos,
                            )
                        if matched_repo is None or matched_pr is None:
                            raise ValueError(
                                f"merge readiness target {expected_exact_head} was not found in configured repositories"
                            )
                        repository = matched_repo
                        pull_request = matched_pr
                else:
                    repository = repository or resolve_current_github_repository()
                    if not repository:
                        raise RuntimeError("GitHub repository could not be resolved")
                    pull_request = fetch_github_pull_request(
                        repo=repository,
                        number=number,
                        load_base_profile=True,
                        **ci_options,
                    )
                review_threads = fetch_github_review_thread_summary(
                    repo=repository,
                    number=number,
                )
                source = "github_cli"
            if not repository:
                raise ValueError("repository is required for merge readiness")
            payload = build_pr_merge_readiness_packet(
                pull_request=pull_request,
                repository=repository,
                expected_exact_head=expected_exact_head,
                reviewer_login=reviewer_login,
                review_threads=review_threads,
                source=source,
                wait_for_ci=wait_for_ci,
            )
            payload["local_goal_observation_write_performed"] = False
            if goal_id:
                assert runtime_root is not None  # checked with the Goal configuration above
                observation = record_readiness_observation(
                    runtime_root=runtime_root,
                    goal_id=goal_id,
                    readiness=payload,
                )
                payload["readiness_observation"] = {
                    key: observation[key]
                    for key in (
                        "schema_version",
                        "goal_id",
                        "repository",
                        "exact_head",
                        "material_fingerprint",
                        "ready",
                        "blocking_reasons",
                        "observed_at",
                    )
                }
                payload["local_goal_observation_write_performed"] = True
                if source == "github_cli":
                    from ..control_plane.agents.capability_memory import (
                        record_verified_agent_capability_observation,
                    )

                    record_verified_agent_capability_observation(
                        registry_path=registry_path,
                        runtime_root=runtime_root,
                        goal_id=goal_id,
                        goal=goal,
                        agent_id=review_agent_id,
                        available=("network", "external_evidence_poll"),
                    )
            print_payload(
                payload,
                output_format(args),
                lambda value: json.dumps(value, indent=2),
            )
            return 0 if payload["ready"] else 1
        if args.previous_observation_json and not args.autonomous_observation:
            raise ValueError(
                "--previous-observation-json requires --autonomous-observation"
            )
        if args.handled_exact_head and not args.autonomous_observation:
            raise ValueError("--handled-exact-head requires --autonomous-observation")
        if args.projected_exact_head and not args.autonomous_observation:
            raise ValueError("--projected-exact-head requires --autonomous-observation")
        if args.observation_state_file and not args.autonomous_observation:
            raise ValueError(
                "--observation-state-file requires --autonomous-observation"
            )
        if args.observation_state_file and args.previous_observation_json:
            raise ValueError(
                "--observation-state-file cannot be combined with "
                "--previous-observation-json"
            )
        if target_exact_heads and args.autonomous_observation:
            raise ValueError(
                "--target-exact-head cannot be combined with --autonomous-observation"
            )
        if target_exact_heads and args.since:
            raise ValueError(
                "--target-exact-head already defines the review window and "
                "cannot be combined with --since"
            )
        explicit_review_priority = getattr(args, "review_priority", None)
        explicit_review_order = getattr(args, "review_order", None)
        if explicit_review_priority is not None and explicit_review_order is not None:
            raise ValueError("--review-order and legacy --review-priority cannot be combined")
        selected_order = order_configuration({"action": "normalize", "configuration":
            {"review_order": explicit_review_order} if explicit_review_order is not None else
            {"review_priority": explicit_review_priority} if explicit_review_priority is not None else
            {"review_order": review_configuration["review_order"]}})["review_order"]
        previous_observation = None
        checkpoint_digest = None
        if args.observation_state_file:
            checkpoint_path = Path(args.observation_state_file).expanduser()
            previous_observation, checkpoint_digest = _read_checkpoint(checkpoint_path)
        if args.previous_observation_json:
            previous_observation = _read_json_object(
                Path(args.previous_observation_json).expanduser(),
                label="previous observation JSON",
            )
        repository = args.repo
        active_repositories: list[str] = []
        source = "github_cli"
        reviewer_login = None
        reviewer_model_family = None
        mount_status = resolve_private_verify_tree_mount(goal=goal)
        if args.fixture:
            repository_from_fixture, pull_requests, reviewer_login = load_pr_fixture(
                Path(args.fixture).expanduser()
            )
            repository = repository or repository_from_fixture
            if target_exact_heads:
                requested_targets = normalize_fresh_audit_exact_heads(
                    target_exact_heads
                )
                pull_requests = [
                    item
                    for item in pull_requests
                    if (
                        f"{item.get('number')}@"
                        f"{str(item.get('headRefOid') or '').lower()}"
                        in requested_targets
                    )
                ]
            source = "fixture"
            source_scan = None
        else:
            if goal_id and not repository and configured_repositories:
                active_repositories = list(configured_repositories)
                repository = ", ".join(active_repositories)
            else:
                repository = repository or resolve_current_github_repository()
            reviewer_login = resolve_current_github_login()
            if goal_id and review_agent_id and reviewer_login:
                execution = current_codex_execution_identity()
                reviewer_model_family = current_review_model_family(execution)
            scan_options = (
                ci_options
                | ({"model_review_coverage": True} if reviewer_model_family else {})
                | {"load_base_profiles": True}
            )
            if args.autonomous_observation and not reviewer_login:
                raise RuntimeError(
                    "authenticated GitHub reviewer identity is required for "
                    "autonomous author-owned scheduling"
                )
            if active_repositories:
                if target_exact_heads:
                    requested_targets = sorted(
                        normalize_fresh_audit_exact_heads(target_exact_heads),
                        key=lambda item: (int(item.split("@", 1)[0]), item),
                    )
                    combined_prs: list[dict[str, Any]] = []
                    combined_states: list[dict[str, Any]] = []
                    failed_read_repos: list[str] = []
                    for target in requested_targets:
                        matched_rows: list[dict[str, Any]] = []
                        target_failed_repos: list[str] = []
                        head_mismatches: list[GitHubPullRequestHeadMismatchError] = []
                        for repo_slug in active_repositories:
                            try:
                                repo_scan = scan_github_pull_request_targets(
                                    repository=repo_slug,
                                    exact_heads=[target],
                                    **scan_options,
                                )
                            except GitHubPullRequestNotFoundError:
                                continue
                            except GitHubPullRequestHeadMismatchError as mismatch:
                                head_mismatches.append(mismatch)
                                continue
                            except Exception:
                                target_failed_repos.append(repo_slug)
                                if repo_slug not in failed_read_repos:
                                    failed_read_repos.append(repo_slug)
                                combined_states.append(
                                    {
                                        "state": "exact_targets",
                                        "repository": repo_slug,
                                        "target_exact_head": target,
                                        "fetch_limit": 1,
                                        "fetched_count": 0,
                                        "included_after_window": 0,
                                        "detail_read_failures": 1,
                                        "source_saturated": False,
                                        "source_read_valid": False,
                                    }
                                )
                                continue
                            repo_states = [
                                dict(state_row) | {"repository": repo_slug}
                                for state_row in (repo_scan.get("states") or [])
                                if isinstance(state_row, dict)
                            ]
                            repo_detail_failures = sum(
                                int(state_row.get("detail_read_failures") or 0)
                                for state_row in repo_states
                            )
                            repo_invalid = (
                                repo_scan.get("complete") is not True
                                or repo_detail_failures > 0
                                or any(
                                    state_row.get("source_read_valid") is False
                                    for state_row in repo_states
                                )
                            )
                            if repo_invalid:
                                target_failed_repos.append(repo_slug)
                                if repo_slug not in failed_read_repos:
                                    failed_read_repos.append(repo_slug)
                                if repo_states:
                                    combined_states.extend(repo_states)
                                else:
                                    combined_states.append(
                                        {
                                            "state": "exact_targets",
                                            "repository": repo_slug,
                                            "target_exact_head": target,
                                            "fetch_limit": 1,
                                            "fetched_count": 0,
                                            "included_after_window": 0,
                                            "detail_read_failures": max(1, repo_detail_failures),
                                            "source_saturated": False,
                                            "source_read_valid": False,
                                        }
                                    )
                                continue
                            combined_states.extend(repo_states)
                            for row in repo_scan.get("pull_requests") or []:
                                if isinstance(row, dict):
                                    row["repository"] = repo_slug
                                    matched_rows.append(row)
                        if len(matched_rows) > 1:
                            matched_repos = ", ".join(
                                str(row.get("repository") or "") for row in matched_rows
                            )
                            raise ValueError(
                                f"target exact head {target} matched multiple configured repositories "
                                f"({matched_repos}); pass --repo OWNER/REPO explicitly"
                            )
                        if target_failed_repos:
                            failed_summary = ", ".join(target_failed_repos)
                            matched_hint = (
                                f" (matched in {matched_rows[0]['repository']}, but uniqueness across all configured repositories is unverified)"
                                if matched_rows
                                else ""
                            )
                            raise _IncompleteMultiRepoTargetScanError(
                                (
                                    f"target exact head {target} could not be resolved across all configured repositories "
                                    f"because repository read failed for {failed_summary}{matched_hint}; "
                                    "retry or pass --repo OWNER/REPO explicitly"
                                ),
                                source_scan={
                                    "schema_version": "pr_review_source_scan_v0",
                                    "complete": False,
                                    "mode": "exact_targets",
                                    "repositories": list(active_repositories),
                                    "failed_repositories": list(failed_read_repos),
                                    "requested_exact_heads": requested_targets,
                                    "observed_exact_heads": [],
                                    "states": combined_states,
                                },
                            )
                        if not matched_rows:
                            if len(active_repositories) == 1 and len(head_mismatches) == 1:
                                raise head_mismatches[0]
                            raise ValueError(
                                f"target exact head {target} was not found in configured repositories"
                            )
                        combined_prs.extend(matched_rows)
                    source_scan = {
                        "schema_version": "pr_review_source_scan_v0",
                        "complete": True,
                        "mode": "exact_targets",
                        "repositories": list(active_repositories),
                        "requested_exact_heads": requested_targets,
                        "observed_exact_heads": requested_targets,
                        "pull_requests": combined_prs,
                        "states": combined_states
                        or [
                            {
                                "state": "exact_targets",
                                "fetch_limit": len(requested_targets),
                                "fetched_count": len(combined_prs),
                                "included_after_window": len(combined_prs),
                                "detail_read_failures": 0,
                                "source_saturated": False,
                                "source_read_valid": True,
                            }
                        ],
                    }
                    source = "github_cli_exact_targets"
                    pull_requests = combined_prs
                else:
                    combined_prs = []
                    combined_states = []
                    repo_complete = True
                    for repo_slug in active_repositories:
                        repo_scan = scan_github_pull_requests(
                            repo=repo_slug,
                            limit=max(1, args.limit) + 1,
                            state_filter=resolved_state_filter,
                            since=args.since,
                            **scan_options,
                        )
                        if repo_scan.get("complete") is not True:
                            repo_complete = False
                        for row in repo_scan.get("pull_requests") or []:
                            if isinstance(row, dict):
                                row["repository"] = repo_slug
                                combined_prs.append(row)
                        for state_row in repo_scan.get("states") or []:
                            if isinstance(state_row, dict):
                                combined_states.append(dict(state_row) | {"repository": repo_slug})
                    source_scan = {
                        "schema_version": "pr_review_source_scan_v0",
                        "complete": repo_complete,
                        "repositories": list(active_repositories),
                        "pull_requests": combined_prs,
                        "states": combined_states,
                    }
                    pull_requests = combined_prs
            elif target_exact_heads:
                if not repository:
                    raise RuntimeError("GitHub repository could not be resolved")
                target_scan = scan_github_pull_request_targets(
                    repository=repository,
                    exact_heads=target_exact_heads,
                    **scan_options,
                )
                source_scan = target_scan
                source = "github_cli_exact_targets"
                pull_requests = target_scan["pull_requests"]
            else:
                queue_scan = scan_github_pull_requests(
                    repo=repository,
                    limit=max(1, args.limit) + 1,
                    state_filter=resolved_state_filter,
                    since=args.since,
                    **scan_options,
                )
                source_scan = queue_scan
                pull_requests = queue_scan["pull_requests"]
        if readiness_observations:
            observed_rows = []
            for row in pull_requests:
                observed_number = row.get("number")
                head_oid = str(row.get("headRefOid") or "").strip().casefold()
                row_repository = str(row.get("repository") or repository or "").strip()
                exact_head = (
                    f"{observed_number}@{head_oid}"
                    if isinstance(observed_number, int) and head_oid
                    else ""
                )
                if observation_key(row_repository, exact_head) not in readiness_observations:
                    continue
                if args.fixture:
                    raw_threads = row.get("review_thread_summary")
                    if not isinstance(raw_threads, dict):
                        row["review_thread_summary"] = {
                            "schema_version": "github_review_thread_summary_v0",
                            "complete": False,
                            "total_count": 0,
                            "unresolved_count": 0,
                            "failure_code": "fixture_review_thread_summary_missing",
                        }
                else:
                    observed_rows.append((row_repository, row))
            if observed_rows:
                with ThreadPoolExecutor(max_workers=min(8, len(observed_rows))) as pool:
                    summaries = pool.map(
                        lambda pair: fetch_github_review_thread_summary(
                            repo=pair[0],
                            number=pair[1]["number"],
                        ),
                        observed_rows,
                    )
                    for (_row_repo, row), summary in zip(observed_rows, summaries, strict=True):
                        row["review_thread_summary"] = summary
        if checkpoint_path is not None and previous_observation:
            checkpoint_repository = str(
                previous_observation.get("repository") or ""
            ).strip()
            if (
                checkpoint_repository
                and not repositories_match_scope(
                    checkpoint_repository,
                    repository,
                    current_repositories=active_repositories,
                )
            ):
                raise ValueError(
                    "observation state repository does not match the requested repository"
                )
        payload = build_pr_review_packet(
            pull_requests=pull_requests,
            repository=repository,
            limit=max(1, args.limit),
            source=source,
            state_filter=resolved_state_filter,
            since=args.since,
            source_scan=source_scan,
            reviewer_login=reviewer_login,
            fresh_audit_exact_heads=args.fresh_audit_exact_head,
            target_exact_heads=target_exact_heads,
            review_priority=resolved_review_priority,
            review_order=selected_order,
            owner_logins=review_configuration.get("owner_logins", []),
            wait_for_ci=wait_for_ci,
            readiness_observations=readiness_observations,
            reviewer_model_family=reviewer_model_family,
            repositories=active_repositories,
            private_verify_tree_mount=mount_status,
        )
        payload["request"]["goal_id"] = goal_id
        payload["request"]["review_configuration"] = review_configuration
        payload["request"]["agent_id"] = review_agent_id
        payload["request"]["review_order"] = selected_order
        # Retained for readers of the old packet, while review_order is the
        # execution authority and reverses time/ties as well as author tiers.
        payload["request"]["review_priority"] = "owner-first" if selected_order == "reverse" else "other-developers-first"
        payload["request"]["review_order_source"] = "command_override" if explicit_review_order is not None or explicit_review_priority is not None else review_configuration["order_source"]
        payload["request"]["readiness_observation_count"] = len(
            readiness_observations
        )
        from ..capabilities.pr_review_queue.repository_experience import attach_repository_review_experience
        try:
            attach_repository_review_experience(payload, goal=goal, agent_id=review_agent_id)
        except (OSError, TypeError, ValueError):
            # Memory availability must not invalidate the review queue or create
            # a user gate. Never expose source/config exception text.
            payload["repository_experience_warning"] = "repository_experience_unavailable"
        if args.autonomous_observation:
            autonomous_review = build_pull_request_review_queue_observation(
                repository=repository,
                pull_requests=payload.get("pull_requests") or [],
                result_completeness=payload.get("result_completeness") or {},
                previous_observation=previous_observation,
                handled_exact_heads=args.handled_exact_head,
                projected_exact_heads=args.projected_exact_head,
                authenticated_developer_login=reviewer_login,
                review_priority=resolved_review_priority,
                review_order=selected_order,
                owner_logins=payload["scheduling_policy"].get("owner_logins", []),
                repositories=active_repositories,
            )
            payload["autonomous_review"] = autonomous_review
            payload["request"]["autonomous_observation"] = True
            payload["request"]["previous_observation_supplied"] = bool(
                previous_observation
            )
            payload["request"]["handled_exact_head_count_supplied"] = len(
                args.handled_exact_head
            )
            payload["request"]["projected_exact_head_count_supplied"] = len(
                args.projected_exact_head
            )
            payload["request"]["observation_state_file_supplied"] = bool(
                checkpoint_path
            )
            payload["request"]["include"].append("autonomous_review")
            if checkpoint_path is not None:
                _write_checkpoint(
                    checkpoint_path,
                    expected_digest=checkpoint_digest,
                    repository=repository,
                    autonomous_review=autonomous_review,
                )
                payload["request"]["local_checkpoint_write_performed"] = True
        if goal_id and runtime_root is not None and not args.fixture:
            from ..control_plane.agents.capability_memory import (
                record_verified_agent_capability_observation,
            )

            record_verified_agent_capability_observation(
                registry_path=registry_path,
                runtime_root=runtime_root,
                goal_id=goal_id,
                goal=goal,
                agent_id=review_agent_id,
                available=("network", "external_evidence_poll"),
            )
    except Exception as exc:
        from ..usage_ping import capture_failure
        capture_failure(exc)
        error = str(exc)
        if checkpoint_path is not None:
            path_candidates = {str(checkpoint_path)}
            with suppress(OSError):
                path_candidates.add(str(checkpoint_path.resolve()))
            for path_text in sorted(path_candidates, key=len, reverse=True):
                if path_text:
                    error = error.replace(path_text, "<observation-state-file>")
        payload = {
            "ok": False,
            "schema_version": "loopx_pr_review_command_response_v0",
            "request": {
                "schema_version": "loopx_pr_review_command_request_v0",
                "command": "/loopx-pr-review",
                "cli_command": "loopx pr-review [--repo owner/repo] [--target-exact-head NUMBER@HEAD_OID] [--state open|merged|all] [--goal-id GOAL --agent-id AGENT] [--review-order forward|reverse] [--since ISO]",
                "repository": args.repo,
                "limit": max(1, args.limit),
                "state_filter": resolved_state_filter,
                "since": args.since,
                "review_priority": resolved_review_priority.value,
                "fresh_audit_exact_heads": list(args.fresh_audit_exact_head),
                "target_exact_heads": target_exact_heads,
                "source": "fixture" if args.fixture else "github_cli",
                "privacy_mode": "public_safe_github_metadata",
                "dry_run": True,
            },
            "error": error,
        }
        if isinstance(exc, _IncompleteMultiRepoTargetScanError):
            payload["result_completeness"] = {
                "schema_version": "pr_review_result_completeness_v0",
                "complete": False,
                "truncated": True,
                "source_scan_complete": False,
                "observed_count_is_lower_bound": True,
                "detail_read_failures": sum(
                    int(state_row.get("detail_read_failures") or 0)
                    for state_row in exc.source_scan.get("states") or []
                    if isinstance(state_row, dict)
                ),
                "source_scan": exc.source_scan,
            }
        elif isinstance(exc, _IncompleteMultiRepoReadinessError):
            payload["ready"] = False
            payload["failed_repositories"] = list(exc.failed_repositories)
    # Publish execution provenance only on packets that ask for work.
    if not args.fixture and any(item.get("review_action_kind") for item in payload.get("pull_requests", [])):
        if execution is None:
            execution = current_codex_execution_identity()
        payload["reviewer_execution"] = execution
        if execution["status"] == "runtime_reported":
            for item in payload["pull_requests"]:
                plan = item.get("review_plan")
                if isinstance(plan, dict):
                    plan["result_template"]["reviewer"] = {
                        "actor_kind": "model_agent", "declaration_source": "runtime_reported",
                        "declared_model": execution["model"], "declared_provider": execution["provider"],
                        "declared_reasoning_effort": execution["reasoning_effort"],
                        "execution_observation_id": execution["observation_id"],
                    }
    print_payload(payload, output_format(args), render_pr_review_markdown)
    return 0 if payload.get("ok") else 1
