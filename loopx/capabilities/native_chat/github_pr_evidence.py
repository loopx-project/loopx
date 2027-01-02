"""Read-only GitHub PR signal summarization and target verification helpers."""

from __future__ import annotations

import configparser
from collections import Counter
from datetime import datetime
from email.parser import HeaderParser
import json
import math
from pathlib import Path
import re
import subprocess
from time import monotonic
from typing import Any, Callable, Mapping, Sequence

from ..issue_fix.github_public import _REPO_PATTERN as _REPO_SLUG_RE
from ..pr_review_queue.review_body import (
    author_owned_review_title_matches,
    check_review_body,
    english_review_verdict,
    reviewer_declaration_lines,
)
from ...control_plane.effect_runtime import effect_runtime_result
from ...control_plane.runtime.time import chronology_key, parse_timestamp
from ...control_plane.todos.list_readback import list_goal_todos
from ...registry import load_registry, registry_goals

GITHUB_PR_LIST_FIELDS = (
    "number,title,url,headRefOid,headRefName,baseRefName,"
    "isDraft,author,reviewDecision,mergeStateStatus,mergeable,updatedAt,"
    "reviews,statusCheckRollup"
)
GITHUB_PR_VIEW_FIELDS = GITHUB_PR_LIST_FIELDS + ",state,mergedAt,mergeCommit,commits"

_GITHUB_URL_TARGET_RE = re.compile(
    r"^https://github\.com/([^/]+/[^/]+)/pull/([1-9][0-9]*)(?:[/?#].*)?$"
)
_REPO_NUM_TARGET_RE = re.compile(
    r"^(?:git:github\.com/)?([^/#]+/[^/#]+)#([1-9][0-9]*)$"
)
_BARE_NUM_TARGET_RE = re.compile(r"^#?([1-9][0-9]*)$")
_REMOTE_GITHUB_RE = re.compile(
    r"(?:^git:github\.com/|^git@github\.com:|^ssh://git@github\.com/|^https?://github\.com/)"
    r"([^/]+/[^/]+?)(?:\.git)?/?$"
)
_CHECK_FAIL_CONCLUSIONS = frozenset(
    {"FAILURE", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"}
)
_CHECK_PASS_CONCLUSIONS = frozenset({"SUCCESS", "NEUTRAL", "SKIPPED"})
_KNOWN_BOT_LOGINS = frozenset(
    {"mergify", "codecov", "codecov-commenter", "github-actions", "dependabot"}
)
_MAINTAINER_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
_REPOSITORY_REVIEWER_ASSOCIATIONS = frozenset(
    {"OWNER", "MEMBER", "COLLABORATOR", "CONTRIBUTOR"}
)
_NON_MAINTAINER_ASSOCIATIONS = frozenset(
    {"NONE", "CONTRIBUTOR", "FIRST_TIMER", "FIRST_TIME_CONTRIBUTOR", "MANNEQUIN"}
)


def _parse_iso_timestamp(value: Any) -> tuple[datetime, str] | None:
    raw = str(value or "").strip()
    parsed = parse_timestamp(raw)
    return None if parsed is None else (parsed, raw)


def _is_bot_login(login: str) -> bool:
    cleaned = str(login or "").strip().casefold()
    return not cleaned or cleaned.endswith("[bot]") or cleaned in _KNOWN_BOT_LOGINS


def _is_bot_actor(raw_user: Any, login: str) -> bool:
    if _is_bot_login(login):
        return True
    if isinstance(raw_user, Mapping):
        actor_type = str(raw_user.get("__typename") or raw_user.get("type") or "").strip().casefold()
        if actor_type == "bot":
            return True
    return False


def normalize_github_repo_slug(value: Any) -> str | None:
    """Normalize a `git:github.com/`, HTTPS, or SSH remote string to `owner/repo`."""
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if _REPO_SLUG_RE.fullmatch(raw):
        return raw.removesuffix(".git")
    match = _REMOTE_GITHUB_RE.match(raw)
    if match and _REPO_SLUG_RE.fullmatch(match.group(1)):
        return match.group(1)
    return None


_QUALIFIED_PR = re.compile(
    rf"(?<![\w./:@=?&%-])(?:https://github\.com/({_REPO_SLUG_RE.pattern})/pull/|({_REPO_SLUG_RE.pattern})#)"
    r"([1-9][0-9]*)(?![\w-])", re.ASCII | re.IGNORECASE,
)


def _source_repository(
    source: str, number: str, reply: Mapping[str, Any] | None, fallback: str | None,
) -> str | None:
    """Constrain a proposed target without deriving an operation or grant."""
    if reply is not None:
        # The journal message includes quoted text. Only its verified operator
        # field can express the current choice.
        current = reply.get("source_text")
        if not isinstance(current, str):
            return None
        source = current

    def references(text: str) -> set[tuple[str, str]]:
        return {((url or slug).casefold(), n) for url, slug, n in _QUALIFIED_PR.findall(text)}

    candidates = references(source)
    numbers = {n for _, n in candidates}
    numbers.update(re.findall(r"(?:#|\bPR)([1-9][0-9]*)(?![\w-])", source, re.ASCII | re.IGNORECASE))
    if not numbers:
        # Bare follow-up numbers may touch Chinese text. Version components,
        # timestamps and hexadecimal fragments are not PR identifiers.
        numbers.update(re.findall(r"(?<![\w.:/-])[1-9][0-9]*(?![\w:/-]|\.[0-9])", source, re.ASCII))
    if len(numbers) > 1:
        raise ValueError("当前消息包含多个编号，请指定要合并的编号。")
    if numbers and number not in numbers:
        raise ValueError("提议的 PR 编号与当前消息不符，请核对当前目标。")
    if not candidates:
        if reply is None:
            return fallback
        parent = reply.get("parent")
        if (not isinstance(parent, Mapping) or parent.get("complete") is not True
                or not isinstance(parent.get("content"), str)):
            return None
        candidates = references(parent["content"])
        if not numbers and len({n for _, n in candidates}) > 1:
            raise ValueError("引用包含多个 PR，请指定要合并的编号。")
    # Count collisions before grants so an inaccessible namesake cannot
    # silently redirect the requested operation.
    matches = {repo for repo, n in candidates if n == number}
    return next(iter(matches)) if len(matches) == 1 else None


def parse_github_pr_target(
    target: Any, *, default_repository: str | None = None,
    reply: Mapping[str, Any] | None = None, source_text: str = "",
) -> tuple[str, int]:
    """Resolve a proposed target. A model-supplied slug cannot repair missing reply evidence."""
    if not isinstance(target, str):
        raise ValueError("protected merge target must be a string")
    raw = target.strip()
    qualified = _GITHUB_URL_TARGET_RE.fullmatch(raw) or _REPO_NUM_TARGET_RE.fullmatch(raw)
    bare = _BARE_NUM_TARGET_RE.fullmatch(raw)
    repository: str | None
    if qualified and _REPO_SLUG_RE.fullmatch(qualified.group(1)):
        repository, number = qualified.groups()
    elif bare:
        repository, number = default_repository, bare.group(1)
    else:
        raise ValueError(
            "protected merge target must be an explicit GitHub PR URL or <owner>/<repo>#<number>"
        )
    repository = _source_repository(source_text, number, reply, repository)
    if qualified and repository and repository.casefold() != qualified.group(1).casefold():
        raise ValueError(f"提议的仓库与 PR #{number} 的来源不符，请核对仓库名。")
    if repository and _REPO_SLUG_RE.fullmatch(repository):
        return repository, int(number)
    raise ValueError(f"无法仅凭 PR #{number} 确定仓库，请补充仓库名 owner/repo。")


def _git_origin_slug(repo_path: Path) -> str | None:
    git_entry = repo_path / ".git"
    if not git_entry.exists():
        return None
    config_path: Path | None = None
    if git_entry.is_dir():
        config_path = git_entry / "config"
    elif git_entry.is_file():
        try:
            content = git_entry.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            content = ""
        for line in content.splitlines():
            if line.lower().startswith("gitdir:"):
                gitdir = Path(line.split(":", 1)[1].strip())
                if not gitdir.is_absolute():
                    gitdir = (repo_path / gitdir).resolve()
                commondir = gitdir / "commondir"
                if commondir.is_file():
                    rel = commondir.read_text(encoding="utf-8", errors="ignore").strip()
                    config_path = (gitdir / rel / "config").resolve()
                else:
                    config_path = gitdir / "config"
                break
    if config_path and config_path.is_file():
        parser = configparser.ConfigParser(interpolation=None)
        try:
            parser.read(config_path, encoding="utf-8")
            url = parser.get('remote "origin"', "url", fallback="").strip()
            slug = normalize_github_repo_slug(url)
            if slug:
                return slug
        except (configparser.Error, OSError):
            pass
    try:
        completed = subprocess.run(
            ["git", "-C", str(repo_path), "config", "--get", "remote.origin.url"],
            capture_output=True, text=True, encoding="utf-8", check=False, timeout=3,
        )
        if completed.returncode == 0:
            return normalize_github_repo_slug(completed.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def repository_slugs_for_goals(
    registry_path: Path,
    goal_ids: Sequence[str],
    *,
    runtime_root: Path | None = None,
) -> set[str]:
    """Collect normalized GitHub `owner/repo` slugs declared by authorized Goals."""
    allowed_ids = {str(gid) for gid in goal_ids if gid}
    if not allowed_ids:
        return set()
    registry = load_registry(registry_path)
    slugs: set[str] = set()
    for goal in registry_goals(registry):
        gid = str(goal.get("id") or "")
        if gid not in allowed_ids:
            continue
        for key in ("task_repository", "github_repository", "repository"):
            slug = normalize_github_repo_slug(goal.get(key))
            if slug:
                slugs.add(slug)
        repo_dir = str(goal.get("repo") or "").strip()
        if repo_dir:
            slug = _git_origin_slug(Path(repo_dir).expanduser())
            if slug:
                slugs.add(slug)
        try:
            todos = list_goal_todos(
                registry_path=registry_path,
                runtime_root_arg=str(runtime_root) if runtime_root else None,
                goal_id=gid,
                role="all",
            ).get("todos", [])
            for row in todos:
                if isinstance(row, Mapping):
                    slug = normalize_github_repo_slug(row.get("task_repository"))
                    if slug:
                        slugs.add(slug)
        except (OSError, ValueError, RuntimeError):
            continue
    return slugs


def steward_repositories(
    registry_path: Path,
    steward_context: Mapping[str, Any],
    *,
    runtime_root: Path | None = None,
) -> dict[str, str]:
    """One scoped inventory per decision, preserving GitHub display spelling."""
    goal_ids = steward_context.get("goal_ids") or []
    if not isinstance(goal_ids, Sequence) or isinstance(goal_ids, (str, bytes)):
        return {}
    allowed = repository_slugs_for_goals(
        registry_path, [str(gid) for gid in goal_ids if gid], runtime_root=runtime_root
    )
    return {slug.casefold(): slug for slug in sorted(allowed)}


def is_steward_repository_authorized(
    registry_path: Path,
    steward_context: Mapping[str, Any],
    repository: str,
    *,
    runtime_root: Path | None = None,
) -> bool:
    """Return True when `repository` belongs to an authorized Goal in `steward_context`."""
    if not _REPO_SLUG_RE.fullmatch(repository):
        return False
    return repository.casefold() in steward_repositories(
        registry_path, steward_context, runtime_root=runtime_root
    )


def _summarize_checks(rollup: Any, *, truncated: bool = False) -> dict[str, Any]:
    items = [row for row in (rollup or []) if isinstance(row, Mapping)]
    pass_count = fail_count = pending_count = 0
    for item in items:
        conclusion = str(item.get("conclusion") or "").strip().upper()
        status = str(item.get("status") or "").strip().upper()
        state = str(item.get("state") or "").strip().upper()
        if conclusion in _CHECK_FAIL_CONCLUSIONS or state in {"FAILURE", "ERROR"}:
            fail_count += 1
        elif (status and status != "COMPLETED") or (not conclusion and state in {"PENDING", "EXPECTED"}):
            pending_count += 1
        elif conclusion in _CHECK_PASS_CONCLUSIONS or state == "SUCCESS":
            pass_count += 1
    result: dict[str, Any] = {
        "total": len(items),
        "pass_count": pass_count,
        "fail_count": fail_count,
        "pending_count": pending_count,
    }
    if truncated:
        result["truncated"] = True
    return result


def _resolve_head_committed_at(row: Mapping[str, Any], *, head_oid: str) -> str | None:
    direct = row.get("headCommitCommittedAt") or row.get("head_committed_at")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    commits = row.get("commits")
    if isinstance(commits, list) and head_oid:
        for commit in commits:
            if not isinstance(commit, Mapping):
                continue
            oid = str(commit.get("oid") or "").strip()
            committed = commit.get("committedDate")
            if oid.casefold() == head_oid.casefold() and isinstance(committed, str) and committed.strip():
                return committed.strip()
    return None


def _extract_review_record(
    review: Mapping[str, Any],
    *,
    head_oid: str,
    pr_author: str,
    head_committed_at: str | None = None,
) -> dict[str, Any]:
    raw_author = review.get("author") or review.get("user") or {}
    author_login = str(
        raw_author.get("login") if isinstance(raw_author, Mapping) else ""
    ).strip()
    author_association = (
        str(review.get("authorAssociation") or review.get("author_association") or "")
        .strip()
        .upper()
        or None
    )
    author_is_bot = _is_bot_actor(raw_author, author_login)
    state = str(review.get("state") or "").strip().upper()
    body = str(review.get("body") or "")
    verdict = english_review_verdict(body)
    author_is_pr_author = bool(
        author_login and pr_author and author_login.casefold() == pr_author.casefold()
    )
    # Align independent_review identity with pr_review_approval_closeout.ts:
    # OWNER/MEMBER/COLLABORATOR/CONTRIBUTOR, non-PR-author, non-bot.
    independent_reviewer = bool(
        author_login
        and not author_is_pr_author
        and not author_is_bot
        and author_association in _REPOSITORY_REVIEWER_ASSOCIATIONS
    )
    formal_approve_disqualified = bool(
        author_is_bot
        or (
            author_association is not None
            and author_association not in _REPOSITORY_REVIEWER_ASSOCIATIONS
        )
    )
    formal_github_verdict = (
        "APPROVE"
        if state == "APPROVED" and not author_is_pr_author and not formal_approve_disqualified
        else "REQUEST_CHANGES"
        if state == "CHANGES_REQUESTED" and not author_is_pr_author
        else None
    )
    author_owned_fallback = bool(
        author_is_pr_author
        and state == "COMMENTED"
        and author_owned_review_title_matches(body, verdict)
    )
    body_check_behavior = check_review_body(body, head_oid=head_oid, behavior_bearing=True)
    bilingual_valid = bool(
        body_check_behavior["valid"]
        or check_review_body(body, head_oid=head_oid, behavior_bearing=False)["valid"]
    )
    formal_matches_verdict = (
        (state == "APPROVED" and verdict == "APPROVE" and formal_github_verdict == "APPROVE")
        or (state == "CHANGES_REQUESTED" and verdict == "REQUEST_CHANGES")
    )
    independent_commented_review = bool(
        independent_reviewer
        and state == "COMMENTED"
        and bilingual_valid
        and verdict in {"APPROVE", "REQUEST_CHANGES"}
    )
    valid_verdict_review = bool(
        bilingual_valid
        and verdict in {"APPROVE", "REQUEST_CHANGES"}
        and (
            (not author_is_pr_author and formal_matches_verdict)
            or author_owned_fallback
            or independent_commented_review
        )
    )
    has_formal_body_conflict = bool(
        formal_github_verdict and verdict and formal_github_verdict != verdict
    )
    independent_review = bool(
        independent_reviewer
        and not has_formal_body_conflict
        and (
            formal_github_verdict == "APPROVE"
            or (independent_commented_review and verdict == "APPROVE")
        )
    )
    decls = reviewer_declaration_lines(body)
    submitted_at = str(review.get("submittedAt") or review.get("submitted_at") or "").strip() or None
    head_commit_ts = _parse_iso_timestamp(head_committed_at)
    submitted_ts = _parse_iso_timestamp(submitted_at)
    covers_head_commit = (
        True
        if head_commit_ts is None
        else (submitted_ts is not None and submitted_ts[0] >= head_commit_ts[0])
    )
    head_binding = body_check_behavior["head_binding"]
    body_mentions_head = head_binding["exact_head_mentioned"] is True
    record: dict[str, Any] = {
        "id": str(review.get("id") or review.get("node_id") or "").strip() or None,
        "url": str(review.get("url") or review.get("html_url") or "").strip() or None,
        "author_login": author_login or None,
        "author_association": author_association,
        "author_is_bot": author_is_bot,
        "author_is_pr_author": author_is_pr_author,
        "independent_review": independent_review,
        "state": state or None,
        "verdict": verdict,
        "formal_github_verdict": formal_github_verdict,
        "author_owned_fallback": author_owned_fallback,
        "bilingual_valid": bilingual_valid,
        "valid_verdict_review": valid_verdict_review,
        "reviewer_declaration": decls[0] if decls else None,
        "submitted_at": submitted_at,
    }
    if not covers_head_commit:
        record["covers_head_commit"] = False
        record["head_binding"] = head_binding
        if valid_verdict_review or body_mentions_head:
            record["explicitly_binds_head"] = True
    return record


def _actor_actionable_verdict(record: Mapping[str, Any]) -> str | None:
    state = str(record.get("state") or "").strip().upper()
    if state == "DISMISSED":
        return "DISMISSED"
    verdict = record.get("verdict")
    if record.get("valid_verdict_review"):
        return str(verdict) if verdict in {"APPROVE", "REQUEST_CHANGES"} else None
    formal = record.get("formal_github_verdict")
    if formal and verdict and formal != verdict:
        return "CONFLICT"
    if formal in {"APPROVE", "REQUEST_CHANGES"}:
        return str(formal)
    has_reviewer_declaration = bool(str(record.get("reviewer_declaration") or "").strip())
    if (
        state == "COMMENTED"
        and verdict == "REQUEST_CHANGES"
        and (record.get("author_is_pr_author") is not True or has_reviewer_declaration)
        and not (
            record.get("covers_head_commit") is False
            and record.get("explicitly_binds_head") is not True
        )
    ):
        return "REQUEST_CHANGES"
    return None


def _classify_approval_sources(record: Mapping[str, Any]) -> list[str]:
    sources: set[str] = set()
    decl = str(record.get("reviewer_declaration") or "").strip().casefold()
    if decl:
        if "gpt" in decl or "openai" in decl:
            sources.add("declared_gpt_openai")
        elif "gemini" in decl or "google" in decl or "antigravity" in decl:
            sources.add("declared_gemini_antigravity")
        else:
            sources.add("declared_other")
        if record.get("independent_review") is True:
            sources.add("independent_review")
        return sorted(sources)
    if record.get("independent_review") is True:
        return ["independent_review"]
    if record.get("valid_verdict_review") is True:
        return ["legacy_bilingual_no_declaration"]
    if record.get("author_is_pr_author") is not True and record.get("formal_github_verdict") == "APPROVE":
        return ["formal_github_approved_no_declaration"]
    return ["other_approved"]


def _review_commit_oid(review: Mapping[str, Any]) -> str:
    commit = review.get("commit")
    if isinstance(commit, Mapping):
        return str(commit.get("oid") or "").strip()
    return str(review.get("commit_id") or "").strip()


def _reviews_coverage_incomplete(
    row: Mapping[str, Any],
    *,
    raw_reviews: Sequence[Mapping[str, Any]],
    head_oid: str,
) -> bool:
    # Direct PR snapshots carry flat lists. GraphQL uses None for an unobserved page.
    has_previous = row.get("reviewsHasPreviousPage", False)
    if row.get("latestReviewsHasNextPage", False) is not False or not isinstance(has_previous, bool):
        return True
    if not has_previous:
        return False
    raw_page_nodes = row.get("reviewsPageNodes")
    page_reviews = (
        [item for item in raw_page_nodes if isinstance(item, Mapping)]
        if isinstance(raw_page_nodes, list)
        else list(raw_reviews)
    )
    if not page_reviews or not head_oid:
        return True
    head_cf = head_oid.casefold()
    # If the chronological reviews page already crossed into a prior commit before head_oid,
    # every exact-head review is contained within the observed suffix.
    for item in page_reviews:
        oid = _review_commit_oid(item)
        if oid and oid.casefold() != head_cf:
            return False
    return True


def _post_reply_role(
    entry: Mapping[str, Any],
    *,
    pr_author: str,
    rc_reviewer_logins: set[str],
) -> tuple[int, str] | None:
    raw_user = entry.get("author") or entry.get("user") or {}
    login = str(raw_user.get("login") if isinstance(raw_user, Mapping) else "").strip()
    if _is_bot_actor(raw_user, login):
        return None
    if pr_author and login.casefold() == pr_author.casefold():
        return 1, "author"
    assoc = str(entry.get("authorAssociation") or entry.get("author_association") or "").strip().upper()
    if assoc in _MAINTAINER_ASSOCIATIONS or (
        bool(login) and login.casefold() in rc_reviewer_logins and assoc not in _NON_MAINTAINER_ASSOCIATIONS
    ):
        return 0, "maintainer"
    return None


def _summarize_request_changes_stall(
    row: Mapping[str, Any],
    *,
    raw_reviews: Sequence[Mapping[str, Any]],
    latest_record_by_actor: Mapping[tuple[str, str, int | None], tuple[str, dict[str, Any]]],
    head_oid: str,
    pr_author: str,
) -> tuple[str | None, str | None, bool, bool]:
    rc_candidates: list[tuple[datetime, str, dict[str, Any], str]] = []
    for verdict_val, rec in latest_record_by_actor.values():
        if verdict_val != "REQUEST_CHANGES":
            continue
        parsed = _parse_iso_timestamp(rec.get("submitted_at"))
        if parsed is not None:
            rc_candidates.append((parsed[0], str(rec.get("id") or ""), rec, parsed[1]))
    if not rc_candidates:
        return None, None, False, False
    latest_rc_dt, _latest_id, latest_rec, rc_iso = max(
        rc_candidates, key=lambda item: (item[0], item[1])
    )
    latest_rc_review_id = latest_rec.get("id")
    rc_reviewer_logins = {
        str(rec.get("author_login") or "").strip().casefold()
        for _dt, _rid, rec, _iso in rc_candidates
        if rec.get("author_login") and not rec.get("author_is_pr_author")
    }
    anchors: list[tuple[datetime, str]] = [(latest_rc_dt, rc_iso)]
    for commit_key in ("headCommitPushedAt", "headCommitCommittedAt"):
        parsed_commit = _parse_iso_timestamp(row.get(commit_key))
        if parsed_commit is not None:
            anchors.append(parsed_commit)
    stalled_anchor_dt, stalled_since = max(anchors, key=lambda pair: pair[0])

    earliest_comment_dt: datetime | None = None
    has_post_anchor_comment_reply = False
    post_replies: list[tuple[datetime, int, str]] = []
    for comment in row.get("comments") or []:
        if not isinstance(comment, Mapping):
            continue
        parsed_ts = _parse_iso_timestamp(comment.get("createdAt") or comment.get("created_at"))
        if parsed_ts is None:
            continue
        if earliest_comment_dt is None or parsed_ts[0] < earliest_comment_dt:
            earliest_comment_dt = parsed_ts[0]
        if parsed_ts[0] <= stalled_anchor_dt:
            continue
        role_info = _post_reply_role(comment, pr_author=pr_author, rc_reviewer_logins=rc_reviewer_logins)
        if role_info is not None:
            has_post_anchor_comment_reply = True
            post_replies.append((parsed_ts[0], role_info[0], role_info[1]))

    for review in raw_reviews:
        if str(review.get("state") or "").strip().upper() != "COMMENTED":
            continue
        parsed_ts = _parse_iso_timestamp(review.get("submittedAt") or review.get("submitted_at"))
        if parsed_ts is None or parsed_ts[0] <= stalled_anchor_dt:
            continue
        if _actor_actionable_verdict(
            _extract_review_record(
                review,
                head_oid=head_oid,
                pr_author=pr_author,
                head_committed_at=_resolve_head_committed_at(row, head_oid=head_oid),
            )
        ) is not None:
            continue
        role_info = _post_reply_role(review, pr_author=pr_author, rc_reviewer_logins=rc_reviewer_logins)
        if role_info is not None:
            post_replies.append((parsed_ts[0], role_info[0], role_info[1]))

    post_replies.sort(key=lambda item: (item[0], item[1]))
    author_replied = bool(pr_author and post_replies and post_replies[-1][2] == "author")
    # GraphQL comments(last: N) returns a newest-last suffix, so coverage is complete when
    # there is no earlier page, the fetched suffix reaches the anchor, or a newer reply
    # from the PR author or a maintainer in the visible suffix supersedes older comments.
    comments_coverage_complete = (
        row.get("commentsHasPreviousPage") is not True
        or (earliest_comment_dt is not None and earliest_comment_dt <= stalled_anchor_dt)
        or has_post_anchor_comment_reply
    )
    return latest_rc_review_id, stalled_since, author_replied, not comments_coverage_complete


def summarize_github_pr_signal(row: Mapping[str, Any], *, for_merge: bool = False) -> dict[str, Any]:
    """Project compact, deterministic exact-head review, check, and gate facts."""
    head_oid = str(row.get("headRefOid") or "").strip()
    head_committed_at = _resolve_head_committed_at(row, head_oid=head_oid)
    raw_author = row.get("author")
    pr_author = str(
        raw_author.get("login") if isinstance(raw_author, Mapping) else (raw_author or "")
    ).strip()
    raw_reviews = [item for item in (row.get("reviews") or []) if isinstance(item, Mapping)]
    stale_count = 0
    exact_reviews: list[dict[str, Any]] = []
    history: list[dict[str, Any]] = []
    for review in raw_reviews:
        commit_oid = _review_commit_oid(review)
        current = bool(head_oid and commit_oid.casefold() == head_oid.casefold())
        if not current:
            stale_count += 1
            if not for_merge:
                continue
        record = _extract_review_record(
            review, head_oid=head_oid, pr_author=pr_author, head_committed_at=head_committed_at,
        )
        if current:
            exact_reviews.append(record)
        if for_merge:
            instant = parse_timestamp(record["submitted_at"])
            history.append({
                "state": record["state"], "login": record["author_login"] or "", "head": commit_oid,
                "time": instant.timestamp() if instant else 0, "submitted_at": record["submitted_at"],
                "conclusion": {"valid": record["valid_verdict_review"], "verdict": record["verdict"]},
            })
    timed_reviews = [(chronology_key(review["submitted_at"]), review) for review in exact_reviews]
    # An undated verdict could supersede a dated one. Preserve the legacy
    # decision order when the evidence cannot establish their chronology.
    if any(not has_instant and _actor_actionable_verdict(review) is not None
           for (has_instant, _, _), review in timed_reviews):
        exact_reviews.sort(key=lambda review: (review["submitted_at"] or "", review["id"] or ""))
    else:
        timed_reviews.sort(key=lambda entry: (entry[0], entry[1]["id"] or ""))
        exact_reviews = [review for _, review in timed_reviews]

    actionable_reviews = [_actor_actionable_verdict(record) for record in exact_reviews]
    declared_author_reviews = [
        (index, {
            "state": record["state"],
            "verdict": actionable_reviews[index],
            "is_author": True,
            "declaration": record["reviewer_declaration"],
        })
        for index, record in enumerate(exact_reviews)
        if record["author_is_pr_author"] and record["reviewer_declaration"]
        and actionable_reviews[index] is not None
    ]
    dispositions = {}
    if len(declared_author_reviews) > 1:
        projected = effect_runtime_result(
            "capabilities.pr_review.author_comment_dispositions",
            {"reviews": [review for _, review in declared_author_reviews]},
        )
        dispositions = dict(zip(
            (index for index, _ in declared_author_reviews), projected["dispositions"], strict=True
        ))

    latest_record_by_actor: dict[tuple[str, str, int | None], tuple[str, dict[str, Any]]] = {}
    formal_verdict_by_login: dict[str, str] = {}
    inconsistent_verdict = False
    for index, (record, actionable) in enumerate(zip(exact_reviews, actionable_reviews, strict=True)):
        if actionable is None:
            continue
        login_key = (record["author_login"] or "").casefold()
        disposition = dispositions.get(index)
        if disposition == "dismiss_record_only":
            continue
        actor_key = (
            login_key,
            (record["reviewer_declaration"] or "").casefold(),
            index if disposition == "preserve_objection" else None,
        )
        state = str(record.get("state") or "").upper()
        is_non_author = record.get("author_is_pr_author") is not True
        if actionable == "DISMISSED":
            latest_record_by_actor.pop(actor_key, None)
            if is_non_author and login_key:
                formal_verdict_by_login.pop(login_key, None)
        elif actionable == "CONFLICT":
            inconsistent_verdict = True
            latest_record_by_actor[actor_key] = ("REQUEST_CHANGES", record)
            if is_non_author and login_key and state in {"APPROVED", "CHANGES_REQUESTED"}:
                formal_verdict_by_login[login_key] = "REQUEST_CHANGES"
        else:
            # Align with pr_review_approval_closeout.ts effectiveOpinions:
            # a non-author COMMENTED review cannot displace that reviewer's
            # still-active formal CHANGES_REQUESTED opinion on the same head.
            if (
                is_non_author
                and state == "COMMENTED"
                and actionable == "APPROVE"
                and login_key
                and formal_verdict_by_login.get(login_key) == "REQUEST_CHANGES"
            ):
                continue
            if is_non_author and login_key and state in {"APPROVED", "CHANGES_REQUESTED"}:
                formal_verdict_by_login[login_key] = actionable
            latest_record_by_actor[actor_key] = (actionable, record)

    latest_rc_review_id, stalled_since, author_replied_after_rc, comments_coverage_incomplete = (
        _summarize_request_changes_stall(
            row,
            raw_reviews=raw_reviews,
            latest_record_by_actor=latest_record_by_actor,
            head_oid=head_oid,
            pr_author=pr_author,
        )
    )

    verdicts = {verdict for verdict, _ in latest_record_by_actor.values()}
    review_decision = str(row.get("reviewDecision") or "").strip().upper()
    has_conflict = (
        inconsistent_verdict
        or verdicts == {"APPROVE", "REQUEST_CHANGES"}
        or (review_decision == "CHANGES_REQUESTED" and "APPROVE" in verdicts)
    )
    if has_conflict or "REQUEST_CHANGES" in verdicts or review_decision == "CHANGES_REQUESTED":
        effective_verdict = "REQUEST_CHANGES"
    elif "APPROVE" in verdicts or (
        review_decision == "APPROVED" and any(r["formal_github_verdict"] == "APPROVE" for r in exact_reviews)
    ):
        effective_verdict = "APPROVE"
    else:
        effective_verdict = "NONE"

    approval_sources: list[str] = []
    if effective_verdict == "APPROVE" and not has_conflict:
        source_set: set[str] = set()
        for verdict_val, rec in latest_record_by_actor.values():
            if verdict_val == "APPROVE":
                source_set.update(_classify_approval_sources(rec))
        if not source_set and review_decision == "APPROVED":
            source_set.add("formal_github_approved_no_declaration")
        approval_sources = sorted(source_set) if source_set else ["other_approved"]

    reviews_coverage_incomplete = _reviews_coverage_incomplete(
        row,
        raw_reviews=raw_reviews,
        head_oid=head_oid,
    )
    checks_summary = _summarize_checks(
        row.get("statusCheckRollup"),
        truncated=bool(row.get("statusCheckRollupTruncated") is True),
    )
    merge_state = str(row.get("mergeStateStatus") or "").strip().upper()
    bypassed_gates: list[str] = []
    if review_decision == "REVIEW_REQUIRED":
        bypassed_gates.append("REVIEW_REQUIRED")
    if merge_state == "BLOCKED":
        bypassed_gates.append("BLOCKED_MERGE_STATE")
    if checks_summary["fail_count"] > 0:
        bypassed_gates.append("FAILING_CHECKS")
    if checks_summary["pending_count"] > 0:
        bypassed_gates.append("PENDING_CHECKS")
    if merge_state == "UNSTABLE":
        bypassed_gates.append("UNSTABLE_MERGE_STATE")

    merge_commit = row.get("mergeCommit")
    merge_commit_oid = (
        str(merge_commit.get("oid") or "").strip() or None
        if isinstance(merge_commit, Mapping)
        else None
    )
    summary: dict[str, Any] = {
        "number": row.get("number"),
        "title": row.get("title"),
        "url": row.get("url"),
        "headRefOid": row.get("headRefOid"),
        "headRefName": row.get("headRefName"),
        "baseRefName": row.get("baseRefName"),
        "isDraft": row.get("isDraft"),
        "author": row.get("author"),
        "reviewDecision": row.get("reviewDecision"),
        "mergeStateStatus": row.get("mergeStateStatus"),
        "mergeable": row.get("mergeable"),
        "updatedAt": row.get("updatedAt"),
        "stalled_since": stalled_since,
        "author_replied_after_request_changes": author_replied_after_rc,
        "comments_coverage_incomplete": comments_coverage_incomplete,
        "reviews_coverage_incomplete": reviews_coverage_incomplete,
        "checks_summary": checks_summary,
        "review_summary": {
            "effective_verdict": effective_verdict,
            "has_review_conflict": has_conflict,
            "stale_review_count": stale_count,
            "latest_request_changes_review_id": latest_rc_review_id,
            "stalled_since": stalled_since,
            "author_replied_after_request_changes": author_replied_after_rc,
            "comments_coverage_incomplete": comments_coverage_incomplete,
            "reviews_coverage_incomplete": reviews_coverage_incomplete,
            "approval_sources": approval_sources,
            "exact_head_reviews": exact_reviews,
        },
        "bypassed_gates": bypassed_gates,
    }
    for optional_key in ("state", "mergedAt"):
        if optional_key in row:
            summary[optional_key] = row.get(optional_key)
    if "mergeCommit" in row:
        summary["merge_commit_oid"] = merge_commit_oid
    if history and head_oid:
        # Steward ships without the optional PR-review CLI. Share the typed
        # history owner and keep raw review text out of the runtime request.
        selection = effect_runtime_result("capabilities.pr_review.conclusion.select", {
            "head": head_oid, "author": pr_author, "head_committed_at": head_committed_at,
            "reviews": sorted(history, key=lambda entry: entry["time"], reverse=True),
        })
        summary["reapproval_required"] = selection.get("reapproval_required") is True
    return summary


_GITHUB_PR_LIST_PAGE_SIZE = 50
_GITHUB_OPEN_PRS_PAGE_SIZES = (50, 25, 15, 10)
_TRANSIENT_GITHUB_GATEWAY_RE = re.compile(
    r"(?:HTTP\s+50[234]\b"
    r"|502\s+Bad\s+Gateway"
    r"|503\s+Service\s+Unavailable"
    r"|504\s+Gateway\s+Timeout"
    r"|unexpected\s+EOF"
    r"|\bEOF\b"
    r"|connection\s+reset\s+by\s+peer"
    r"|TLS\s+handshake\s+timeout"
    r"|i/o\s+timeout)",
    re.IGNORECASE,
)
_GITHUB_PR_LIST_MAX_PAGES = 25
_GITHUB_PR_COMMENT_MAX_BACKFILL_PAGES = 3
_GITHUB_PR_REVIEW_MAX_BACKFILL_PAGES = 3
_GITHUB_PR_REVIEWS_PAGE_QUERY = """query($owner: String!, $name: String!, $number: Int!, $before: String!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviews(last: 50, before: $before) {
        pageInfo {
          hasPreviousPage
          startCursor
        }
        nodes {
          id
          state
          submittedAt
          body
          authorAssociation
          author {
            __typename
            login
          }
          commit {
            oid
          }
        }
      }
    }
  }
}"""
_GITHUB_PR_COMMENTS_PAGE_QUERY = """query($owner: String!, $name: String!, $number: Int!, $before: String!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      comments(last: 50, before: $before) {
        pageInfo {
          hasPreviousPage
          startCursor
        }
        nodes {
          createdAt
          authorAssociation
          author {
            __typename
            login
          }
        }
      }
    }
  }
}"""
_GITHUB_OPEN_PRS_GRAPHQL_QUERY = """query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(
      states: OPEN,
      first: 50,
      after: $cursor,
      orderBy: {field: UPDATED_AT, direction: DESC}
    ) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        number
        title
        url
        headRefOid
        headRefName
        baseRefName
        isDraft
        reviewDecision
        mergeStateStatus
        mergeable
        updatedAt
        author {
          login
        }
        comments(last: 20) {
          pageInfo {
            hasPreviousPage
            startCursor
          }
          nodes {
            createdAt
            authorAssociation
            author {
              __typename
              login
            }
          }
        }
        latestReviews(first: 20) {
          pageInfo {
            hasNextPage
          }
          nodes {
            id
            state
            submittedAt
            body
            authorAssociation
            author {
              __typename
              login
            }
            commit {
              oid
            }
          }
        }
        reviews(last: 20) {
          pageInfo {
            hasPreviousPage
            startCursor
          }
          nodes {
            id
            state
            submittedAt
            body
            authorAssociation
            author {
              __typename
              login
            }
            commit {
              oid
            }
          }
        }
        commits(last: 1) {
          nodes {
            commit {
              oid
              committedDate
              pushedDate
              statusCheckRollup {
                contexts(first: 100) {
                  pageInfo {
                    hasNextPage
                  }
                  nodes {
                    __typename
                    ... on CheckRun {
                      name
                      status
                      conclusion
                    }
                    ... on StatusContext {
                      context
                      state
                    }
                  }
                }
              }
            }
          }
        }
      }
    }
  }
}"""


def _merge_unique_reviews(
    page_reviews: Sequence[Mapping[str, Any]],
    latest_reviews: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    seen_ids: set[str] = set()
    merged: list[Mapping[str, Any]] = []
    for item in page_reviews:
        rid = str(item.get("id") or item.get("node_id") or "").strip()
        if rid:
            if rid in seen_ids:
                continue
            seen_ids.add(rid)
        merged.append(item)
    for item in latest_reviews:
        rid = str(item.get("id") or item.get("node_id") or "").strip()
        if rid:
            if rid in seen_ids:
                continue
            seen_ids.add(rid)
        merged.append(item)
    return merged


def _graphql_review_page(
    connection: Any, direction: str,
) -> tuple[list[Mapping[str, Any]], bool | None, str | None]:
    """Keep unavailable review coverage distinct from a fully observed empty list."""
    if not isinstance(connection, Mapping):
        return [], None, None
    nodes = connection.get("nodes")
    page_info = connection.get("pageInfo")
    if not isinstance(nodes, list) or not isinstance(page_info, Mapping):
        return [], None, None
    more = page_info.get(direction)
    if not isinstance(more, bool) or not all(isinstance(node, Mapping) for node in nodes):
        return [], None, None
    cursor = page_info.get("startCursor")
    start_cursor = cursor.strip() if isinstance(cursor, str) else ""
    return nodes, more, start_cursor or None


def _normalize_graphql_pr_node(node: Mapping[str, Any]) -> dict[str, Any]:
    page_reviews, reviews_has_previous_page, reviews_start_cursor = _graphql_review_page(
        node.get("reviews"), "hasPreviousPage",
    )
    latest_reviews, latest_reviews_has_next_page, _ = _graphql_review_page(
        node.get("latestReviews"), "hasNextPage",
    )
    reviews = _merge_unique_reviews(page_reviews, latest_reviews)

    raw_comments = node.get("comments")
    comments_page_info: Mapping[str, Any] = {}
    if isinstance(raw_comments, Mapping):
        raw_nodes = raw_comments.get("nodes")
        comments = [item for item in raw_nodes if isinstance(item, Mapping)] if isinstance(raw_nodes, list) else []
        raw_page_info = raw_comments.get("pageInfo")
        if isinstance(raw_page_info, Mapping):
            comments_page_info = raw_page_info
    elif isinstance(raw_comments, list):
        comments = [item for item in raw_comments if isinstance(item, Mapping)]
    else:
        comments = []
    comments_has_previous_page = bool(comments_page_info.get("hasPreviousPage") is True)
    comments_start_cursor = str(comments_page_info.get("startCursor") or "").strip() or None

    raw_commits = node.get("commits")
    commit_nodes = raw_commits.get("nodes") if isinstance(raw_commits, Mapping) else None
    first_commit = (
        commit_nodes[0].get("commit")
        if isinstance(commit_nodes, list) and commit_nodes and isinstance(commit_nodes[0], Mapping)
        else None
    )
    head_oid = str(node.get("headRefOid") or "").strip()
    head_committed_at = node.get("headCommitCommittedAt")
    head_pushed_at = node.get("headCommitPushedAt")
    if isinstance(first_commit, Mapping):
        commit_oid = str(first_commit.get("oid") or "").strip()
        if not commit_oid or not head_oid or commit_oid.casefold() == head_oid.casefold():
            if head_committed_at is None:
                head_committed_at = first_commit.get("committedDate")
            if head_pushed_at is None:
                head_pushed_at = first_commit.get("pushedDate")

    rollup = node.get("statusCheckRollup")
    rollup_truncated = bool(node.get("statusCheckRollupTruncated") is True)
    if rollup is None:
        raw_rollup = first_commit.get("statusCheckRollup") if isinstance(first_commit, Mapping) else None
        raw_contexts = raw_rollup.get("contexts") if isinstance(raw_rollup, Mapping) else None
        context_nodes = raw_contexts.get("nodes") if isinstance(raw_contexts, Mapping) else None
        context_page_info = raw_contexts.get("pageInfo") if isinstance(raw_contexts, Mapping) else None
        if isinstance(context_page_info, Mapping) and context_page_info.get("hasNextPage") is True:
            rollup_truncated = True
        rollup = [item for item in context_nodes if isinstance(item, Mapping)] if isinstance(context_nodes, list) else []

    return {
        "number": node.get("number"),
        "title": node.get("title"),
        "url": node.get("url"),
        "headRefOid": node.get("headRefOid"),
        "headRefName": node.get("headRefName"),
        "baseRefName": node.get("baseRefName"),
        "isDraft": node.get("isDraft"),
        "author": node.get("author"),
        "reviewDecision": node.get("reviewDecision"),
        "mergeStateStatus": node.get("mergeStateStatus"),
        "mergeable": node.get("mergeable"),
        "updatedAt": node.get("updatedAt"),
        "headCommitCommittedAt": head_committed_at,
        "headCommitPushedAt": head_pushed_at,
        "comments": comments,
        "commentsHasPreviousPage": comments_has_previous_page,
        "commentsStartCursor": comments_start_cursor,
        "reviews": reviews,
        "reviewsPageNodes": page_reviews,
        "latestReviewNodes": latest_reviews,
        "reviewsHasPreviousPage": reviews_has_previous_page,
        "reviewsStartCursor": reviews_start_cursor,
        "latestReviewsHasNextPage": latest_reviews_has_next_page,
        "statusCheckRollup": rollup,
        "statusCheckRollupTruncated": rollup_truncated,
    }


def _backfill_pr_reviews_if_needed(
    norm_node: dict[str, Any],
    summary: dict[str, Any],
    *,
    owner: str,
    name: str,
    number: int,
    runner: Callable[..., Any],
) -> dict[str, Any]:
    """Boundedly backfill older PR review pages when exact-head review coverage is truncated."""
    attempts = 0
    while (
        summary.get("reviews_coverage_incomplete") is True
        and norm_node.get("reviewsHasPreviousPage") is True
        and attempts < _GITHUB_PR_REVIEW_MAX_BACKFILL_PAGES
    ):
        review_cursor = str(norm_node.get("reviewsStartCursor") or "").strip()
        if not review_cursor:
            break
        attempts += 1
        try:
            completed = runner(
                [
                    "gh",
                    "api",
                    "graphql",
                    "-f",
                    f"query={_GITHUB_PR_REVIEWS_PAGE_QUERY}",
                    "-f",
                    f"owner={owner}",
                    "-f",
                    f"name={name}",
                    "-F",
                    f"number={number}",
                    "-f",
                    f"before={review_cursor}",
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=20,
            )
        except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
            break
        if completed.returncode != 0:
            break
        try:
            payload = json.loads(completed.stdout or "{}")
        except (ValueError, TypeError):
            break
        if not isinstance(payload, Mapping) or payload.get("errors"):
            break
        data = payload.get("data")
        repo = data.get("repository") if isinstance(data, Mapping) else None
        pr_data = repo.get("pullRequest") if isinstance(repo, Mapping) else None
        reviews_conn = pr_data.get("reviews") if isinstance(pr_data, Mapping) else None
        older_reviews, next_has_prev, next_cursor = _graphql_review_page(reviews_conn, "hasPreviousPage")
        if next_has_prev is None:
            break
        stalled_cursor = next_has_prev and (not next_cursor or next_cursor == review_cursor)
        updated_page_nodes = [*older_reviews, *norm_node.get("reviewsPageNodes", [])]
        norm_node["reviewsPageNodes"] = updated_page_nodes
        norm_node["reviews"] = _merge_unique_reviews(
            updated_page_nodes,
            norm_node.get("latestReviewNodes", []),
        )
        norm_node["reviewsHasPreviousPage"] = next_has_prev
        norm_node["reviewsStartCursor"] = None if stalled_cursor else next_cursor
        summary = summarize_github_pr_signal(norm_node)
        if stalled_cursor:
            break
    return summary


def _backfill_pr_comments_if_needed(
    norm_node: dict[str, Any],
    summary: dict[str, Any],
    *,
    owner: str,
    name: str,
    number: int,
    runner: Callable[..., Any],
) -> dict[str, Any]:
    """Boundedly backfill older PR comment pages when active RC reply coverage is truncated."""
    attempts = 0
    while (
        summary.get("comments_coverage_incomplete") is True
        and attempts < _GITHUB_PR_COMMENT_MAX_BACKFILL_PAGES
    ):
        comment_cursor = str(norm_node.get("commentsStartCursor") or "").strip()
        if not comment_cursor:
            break
        attempts += 1
        try:
            completed = runner(
                [
                    "gh",
                    "api",
                    "graphql",
                    "-f",
                    f"query={_GITHUB_PR_COMMENTS_PAGE_QUERY}",
                    "-f",
                    f"owner={owner}",
                    "-f",
                    f"name={name}",
                    "-F",
                    f"number={number}",
                    "-f",
                    f"before={comment_cursor}",
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=20,
            )
        except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
            break
        if completed.returncode != 0:
            break
        try:
            payload = json.loads(completed.stdout or "{}")
        except (ValueError, TypeError):
            break
        if not isinstance(payload, Mapping) or payload.get("errors"):
            break
        data = payload.get("data")
        repo = data.get("repository") if isinstance(data, Mapping) else None
        pr_data = repo.get("pullRequest") if isinstance(repo, Mapping) else None
        comments_conn = pr_data.get("comments") if isinstance(pr_data, Mapping) else None
        older_nodes = comments_conn.get("nodes") if isinstance(comments_conn, Mapping) else None
        page_info = comments_conn.get("pageInfo") if isinstance(comments_conn, Mapping) else None
        if not isinstance(older_nodes, list) or not isinstance(page_info, Mapping):
            break
        older_comments = [item for item in older_nodes if isinstance(item, Mapping)]
        next_has_prev = page_info.get("hasPreviousPage") is True
        next_cursor = str(page_info.get("startCursor") or "").strip() or None
        stalled_cursor = next_has_prev and (not next_cursor or next_cursor == comment_cursor)
        norm_node["comments"] = [*older_comments, *norm_node["comments"]]
        norm_node["commentsHasPreviousPage"] = next_has_prev
        norm_node["commentsStartCursor"] = None if stalled_cursor else next_cursor
        summary = summarize_github_pr_signal(norm_node)
        if stalled_cursor:
            break
    return summary


def _is_transient_github_graphql_gateway_error(completed: Any) -> bool:
    if getattr(completed, "returncode", 0) == 0:
        return False
    # The CLI can fail to decode a large GraphQL page before emitting JSON.
    # Discard the page and retry the same cursor within the existing size budget.
    stdout = getattr(completed, "stdout", "") or ""
    stderr = str(getattr(completed, "stderr", "") or "").strip()
    if not stdout and stderr in ("invalid UTF-8 string", "unexpected end of JSON input"):
        return True
    return bool(_TRANSIENT_GITHUB_GATEWAY_RE.search(f"{stderr}\n{stdout}"))


def observe_github_repository_prs(
    repo_slug: str,
    *,
    runner: Callable[..., Any] = subprocess.run,
    backfill_comments: bool = False,
    max_pages: int = _GITHUB_PR_LIST_MAX_PAGES,
) -> dict[str, Any]:
    """Read bounded public/authorized open PR signal metadata without side effects."""
    if isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages < 1:
        raise ValueError("max_pages must be a positive integer")
    normalized = normalize_github_repo_slug(repo_slug)
    if not normalized or "/" not in normalized:
        return {"status": "unavailable", "repository": repo_slug}
    owner, name = normalized.split("/", 1)
    raw_nodes_by_number: dict[int, Mapping[str, Any]] = {}
    seen_cursors: set[str] = set()
    cursor: str | None = None
    truncated = False
    size_index = 0
    pages_fetched = 0
    try:
        while True:
            page_size = _GITHUB_OPEN_PRS_PAGE_SIZES[size_index]
            effective_max_pages = (
                max_pages
                if page_size == _GITHUB_PR_LIST_PAGE_SIZE
                else min(
                    max_pages * 5,
                    math.ceil(max_pages * (_GITHUB_PR_LIST_PAGE_SIZE / page_size)),
                )
            )
            if pages_fetched >= effective_max_pages:
                truncated = True
                break
            query = (
                _GITHUB_OPEN_PRS_GRAPHQL_QUERY
                if page_size == _GITHUB_PR_LIST_PAGE_SIZE
                else _GITHUB_OPEN_PRS_GRAPHQL_QUERY.replace("first: 50,", f"first: {page_size},", 1)
            )
            cmd = [
                "gh",
                "api",
                "graphql",
                "-f",
                f"query={query}",
                "-f",
                f"owner={owner}",
                "-f",
                f"name={name}",
            ]
            if cursor is not None:
                cmd.extend(["-f", f"cursor={cursor}"])
            try:
                completed = runner(
                    cmd,
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=20,
                )
            except (subprocess.TimeoutExpired, UnicodeDecodeError):
                if size_index + 1 < len(_GITHUB_OPEN_PRS_PAGE_SIZES):
                    size_index += 1
                    continue
                return {"status": "unavailable", "repository": repo_slug}
            if completed.returncode != 0:
                if (
                    _is_transient_github_graphql_gateway_error(completed)
                    and size_index + 1 < len(_GITHUB_OPEN_PRS_PAGE_SIZES)
                ):
                    size_index += 1
                    continue
                return {"status": "unavailable", "repository": repo_slug}
            payload = json.loads(completed.stdout or "{}")
            if not isinstance(payload, Mapping) or payload.get("errors"):
                return {"status": "unavailable", "repository": repo_slug}
            data = payload.get("data")
            repo = data.get("repository") if isinstance(data, Mapping) else None
            pull_requests = repo.get("pullRequests") if isinstance(repo, Mapping) else None
            nodes = pull_requests.get("nodes") if isinstance(pull_requests, Mapping) else None
            if not isinstance(nodes, list):
                return {"status": "unavailable", "repository": repo_slug}
            page_info = pull_requests.get("pageInfo")
            has_next_page = page_info.get("hasNextPage") if isinstance(page_info, Mapping) else None
            if not isinstance(has_next_page, bool):
                return {"status": "unavailable", "repository": repo_slug}
            for node in nodes:
                number = node.get("number") if isinstance(node, Mapping) else None
                if type(number) is not int or number <= 0:
                    return {"status": "unavailable", "repository": repo_slug}
                raw_nodes_by_number[number] = node
            pages_fetched += 1
            if not has_next_page:
                break
            next_cursor = page_info.get("endCursor")
            if not isinstance(next_cursor, str) or not next_cursor.strip() or next_cursor in seen_cursors:
                return {"status": "unavailable", "repository": repo_slug}
            if pages_fetched >= effective_max_pages:
                truncated = True
                break
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        items: list[dict[str, Any]] = []
        for number in sorted(raw_nodes_by_number):
            norm_node = _normalize_graphql_pr_node(raw_nodes_by_number[number])
            summary = summarize_github_pr_signal(norm_node)
            summary = _backfill_pr_reviews_if_needed(
                norm_node,
                summary,
                owner=owner,
                name=name,
                number=number,
                runner=runner,
            )
            if backfill_comments:
                summary = _backfill_pr_comments_if_needed(
                    norm_node,
                    summary,
                    owner=owner,
                    name=name,
                    number=number,
                    runner=runner,
                )
            items.append(summary)
        result: dict[str, Any] = {"status": "ok", "repository": repo_slug, "items": items}
        if truncated:
            result["truncated"] = True
        return result
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        return {"status": "unavailable", "repository": repo_slug}


def _review_link_signature(review: Mapping[str, Any]) -> tuple[str, str, str, datetime] | None:
    author = review.get("author") or review.get("user")
    login = str((author.get("login") if isinstance(author, Mapping) else None) or "").strip().casefold()
    state = str(review.get("state") or "").strip().upper()
    commit = review.get("commit")
    head = str((commit.get("oid") if isinstance(commit, Mapping) else review.get("commit_id")) or "").strip().casefold()
    instant = parse_timestamp(review.get("submittedAt") or review.get("submitted_at"))
    return (login, state, head, instant) if login and state and head and instant is not None else None


_REVIEW_PAGE_LINK = re.compile(r'<[^<>\r\n]+>\s*;\s*rel="(next|prev|first|last)"')


def _rest_review_page(stdout: str) -> tuple[list[Any], bool | None]:
    if not stdout.startswith("HTTP/"):
        rows = json.loads(stdout)
        return (rows, None) if isinstance(rows, list) else ([], None)
    headers, separator, body = stdout.replace("\r\n", "\n").partition("\n\n")
    status, _, fields = headers.partition("\n")
    if not separator or not re.fullmatch(r"HTTP/\S+ 200(?: .*)?", status):
        return [], None
    rows = json.loads(body)
    if not isinstance(rows, list):
        return [], None
    parsed = HeaderParser().parsestr(fields)
    if parsed.defects:
        return rows, None
    relations = []
    for link in parsed.get_all("Link", []):
        found = _REVIEW_PAGE_LINK.findall(link)
        if not found or _REVIEW_PAGE_LINK.sub("", link).strip(" ,\t\n"):
            return rows, None
        relations.extend(found)
    return rows, "next" in relations


def _read_rest_review_pages(repo_slug: str, pr_number: int, *, runner: Callable[..., Any]) -> tuple[list[Any], bool]:
    deadline = monotonic() + 10
    rows: list[Any] = []
    for page in range(1, 4):
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        try:
            completed = runner(
                ["gh", "api", f"repos/{repo_slug}/pulls/{pr_number}/reviews?per_page=100&page={page}", "--include"],
                capture_output=True, text=True, check=False, timeout=remaining,
            )
            if completed.returncode != 0:
                break
            page_rows, has_next = _rest_review_page(completed.stdout or "")
        except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
            break
        rows.extend(page_rows)
        if has_next is False:
            return rows, all(isinstance(review, Mapping) for review in rows)
        if has_next is None:
            break
    return rows, False


def _enrich_review_urls(
    row: dict[str, Any],
    repo_slug: str,
    pr_number: int,
    *,
    runner: Callable[..., Any],
) -> None:
    reviews = row.get("reviews")
    if not isinstance(reviews, list) or not reviews:
        return
    if all(isinstance(r, Mapping) and r.get("url") for r in reviews):
        return
    rest_rows, complete = _read_rest_review_pages(repo_slug, pr_number, runner=runner)
    by_node: dict[str, set[str]] = {}
    by_signature: dict[tuple[str, str, str, datetime], list[tuple[str, str]]] = {}
    for rest_review in rest_rows:
        if not isinstance(rest_review, Mapping):
            continue
        node_id = str(rest_review.get("node_id") or "").strip()
        url = str(rest_review.get("html_url") or "")
        if node_id:
            links = by_node.setdefault(node_id, set())
            if url:
                links.add(url)
        signature = _review_link_signature(rest_review)
        if signature is not None:
            by_signature.setdefault(signature, []).append((node_id, url))

    view_reviews = [(review, _review_link_signature(review)) for review in reviews if isinstance(review, dict)]
    view_counts = Counter(signature for _, signature in view_reviews)
    for review, signature in view_reviews:
        if review.get("url"):
            continue
        node_id = str(review.get("id") or "").strip()
        if node_id in by_node:
            links = by_node[node_id]
            if len(links) == 1:
                review["url"] = next(iter(links))
            continue
        if not complete or signature is None or view_counts[signature] != 1:
            continue
        candidates = by_signature.get(signature, [])
        if len(candidates) == 1:
            rest_node_id, url = candidates[0]
            if url and (not node_id or not rest_node_id):
                review["url"] = url


def inspect_github_pull_request(
    repo_slug: str, pr_number: int, *, runner: Callable[..., Any] = subprocess.run
) -> dict[str, Any] | None:
    """Inspect a single PR with exact-head review summary and review HTML URLs."""
    try:
        completed = runner(
            [
                "gh", "pr", "view", str(pr_number), "--repo", repo_slug,
                "--json", GITHUB_PR_VIEW_FIELDS,
            ],
            capture_output=True, text=True, check=False, timeout=15,
        )
        if completed.returncode != 0:
            return None
        row = json.loads(completed.stdout or "{}")
        # A renamed repository may redirect gh. Do not transfer a grant to its new target.
        expected = f"https://github.com/{repo_slug}/pull/{pr_number}"
        if (not isinstance(row, dict) or type(row.get("number")) is not int
                or row["number"] != pr_number or str(row.get("url")).casefold() != expected.casefold()):
            return None
        _enrich_review_urls(row, repo_slug, pr_number, runner=runner)
        return summarize_github_pr_signal(row, for_merge=row.get("state") == "OPEN")
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        return None
