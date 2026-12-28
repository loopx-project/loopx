"""Bounded GitHub reads for the pull-request review queue."""

from __future__ import annotations

from typing import Any, Callable, cast

import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path

from ...control_plane.effect_runtime import (
    EffectRuntimeRemoteError,
    EffectRuntimeStartupError,
    effect_runtime_result,
)
from ...presentation.markdown import as_dict
from .review_body import (
    author_owned_review_title_matches,
    check_review_body,
    english_review_verdict,
)
from .selection_execution import normalize_fresh_audit_exact_heads, normalize_merge_comparison

GitHubJsonRunner = Callable[..., Any]

DETAIL_FIELDS = (
    "headRefOid",
    "baseRefOid",
    "body",
    "files",
    "reviewDecision",
    "mergeStateStatus",
    "mergeable",
    "createdAt",
    "commits",
    "reviews",
)

PR_LIST_FIELDS = (
    "number",
    "title",
    "url",
    "state",
    "isDraft",
    "headRefName",
    "headRefOid",
    "baseRefName",
    "baseRefOid",
    "author",
    "createdAt",
    "updatedAt",
    "closedAt",
    "mergedAt",
    "mergeCommit",
    "changedFiles",
    "additions",
    "deletions",
)

MERGE_COMPARISON_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      number
      state
      isDraft
      headRefOid
      baseRefOid
      baseRefName
      baseRef { name target { oid } }
      potentialMergeCommit { oid parents(first: 2) { totalCount nodes { oid } } }
    }
  }
}
"""


class GitHubPullRequestNotFoundError(RuntimeError):
    """GitHub explicitly confirmed a pull request number does not exist in a repository."""

    def __init__(
        self,
        *,
        repository: str,
        number: int | str,
        message: str | None = None,
    ) -> None:
        self.repository = repository
        self.number = str(number)
        super().__init__(
            message or f"pull request #{self.number} was not found in {repository}"
        )


class GitHubPullRequestHeadMismatchError(ValueError):
    """GitHub returned a pull request whose head OID differs from the expected exact head."""

    def __init__(
        self,
        *,
        repository: str,
        number: int | str,
        expected_head: str,
        actual_head: str,
        message: str | None = None,
    ) -> None:
        self.repository = repository
        self.number = str(number)
        self.expected_head = expected_head
        self.actual_head = actual_head
        super().__init__(
            message
            or (
                f"target PR #{self.number} head changed: expected {expected_head}, "
                f"remote is {actual_head}"
            )
        )


def _subprocess_error_text(exc: subprocess.CalledProcessError) -> str:
    parts: list[str] = []
    for raw in (exc.stderr, exc.stdout):
        if isinstance(raw, bytes):
            text = raw.decode("utf-8", errors="replace").strip()
        elif isinstance(raw, str):
            text = raw.strip()
        else:
            text = ""
        if text:
            parts.append(text)
    return "\n".join(parts).casefold()


def is_github_pull_request_not_found_error(exc: BaseException) -> bool:
    """Return True only when GitHub explicitly confirmed a PR number is absent in an accessible repo."""

    if isinstance(exc, GitHubPullRequestNotFoundError):
        return True
    if not isinstance(exc, subprocess.CalledProcessError):
        return False
    combined = _subprocess_error_text(exc)
    if not combined:
        return False
    # Missing or inaccessible repositories are read failures, never verified PR-not-found.
    if "could not resolve to a repository" in combined:
        return False
    return (
        "could not resolve to a pullrequest" in combined
        or "no pull requests found" in combined
    )


def run_gh_json(args: list[str], *, cwd: Path | None = None) -> Any:
    proc = subprocess.run(
        ["gh", *args],
        cwd=cwd,
        check=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return json.loads(proc.stdout or "null")


def absent_base_profiles(
    refs: Sequence[str], *, repository: str, cwd: Path | None, run_gh_json: GitHubJsonRunner,
) -> set[str]:
    """Prove missing profiles in batches. Never use GraphQL to load policy."""
    from .repository_profile import REPOSITORY_REVIEW_PROFILE_PATH

    from ..issue_fix.github_public import _REPO_PATTERN

    if not _REPO_PATTERN.fullmatch(repository):
        return set()
    owner, name = repository.split("/")
    refs = [ref for ref in refs if re.fullmatch(r"[0-9a-f]{40}", ref)]
    absent: set[str] = set()
    # A missing path and an unresolved revision can both yield null. Require
    # the same response to positively identify each commit in this repository.
    for start in range(0, len(refs), 32):
        batch = refs[start:start + 32]
        if len(batch) < 3:  # Keep small target reads on Contents alone.
            break
        fields = " ".join(
            f'b{i}:object(oid:"{oid}"){{... on Commit {{oid}}}} '
            f'p{i}:object(expression:"{oid}:{REPOSITORY_REVIEW_PROFILE_PATH}"){{oid}}'
            for i, oid in enumerate(batch)
        )
        query = ('query($owner:String!,$name:String!){repository(owner:$owner,name:$name){'
                 'nameWithOwner ' + fields + '}}')
        try:
            result = run_gh_json(["api", "graphql", "-f", f"query={query}",
                                  "-f", f"owner={owner}", "-f", f"name={name}"], cwd=cwd)
        except (OSError, subprocess.SubprocessError, RuntimeError, ValueError):
            break  # Unsupported or unavailable GraphQL: use the regular Contents reads.
        if not isinstance(result, dict) or "errors" in result:
            break
        source = as_dict(as_dict(result.get("data")).get("repository"))
        if str(source.get("nameWithOwner")).casefold() != repository.casefold():
            break
        for i, oid in enumerate(batch):
            if (as_dict(source.get(f"b{i}")).get("oid") == oid
                    and f"p{i}" in source and source[f"p{i}"] is None):
                absent.add(oid)
    return absent


def _matches_git_type_change(
    rows: list[dict[str, Any]], status: str | None, totals: dict[str, Any] | None,
) -> bool:
    if status != "T" or totals is None or len(rows) != 2:
        return False
    if any(not row["line_counts_known"] or row.get("previous_filename") is not None for row in rows):
        return False
    added = next((row for row in rows if row["status"] == "added"), None)
    removed = next((row for row in rows if row["status"] == "removed"), None)
    return (
        added is not None and removed is not None
        and (added["additions"], added["deletions"]) == (totals["additions"], 0)
        and (removed["additions"], removed["deletions"]) == (0, totals["deletions"])
    )


def _read_git(args: list[str], *, cwd: Path) -> bytes:
    # Local objects only. Lazy fetching, external diff and textconv must not turn
    # a read-only inventory into provider execution or a network operation.
    return subprocess.run(
        ["git", "--no-replace-objects", *args], cwd=cwd, check=True,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_OPTIONAL_LOCKS": "0"},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
    ).stdout


def _origin_matches_repository(repository: str, cwd: Path) -> bool:
    remote = _read_git(["remote", "get-url", "origin"], cwd=cwd).decode().strip()
    match = re.fullmatch(
        r"(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)"
        r"([^/]+/[^/]+?)(?:\.git)?/?", remote,
    )
    return bool(match and match[1].casefold() == repository.casefold())


def compare_rebased_review(
    *, repository: str, head: str, base: str, approval: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Qualify a single-commit rebase using local Git objects from this repository."""
    old_head = approval["head_oid"]
    if not all(re.fullmatch(r"[0-9a-f]{40}", oid) for oid in (head, base, old_head)):
        return None
    cwd = Path.cwd()
    try:
        if not _origin_matches_repository(repository, cwd):
            return None
        # No patch generation, checkout, fetch or execution of PR content.
        def commit(oid: str) -> tuple[str, str, str]:
            metadata = _read_git(
                ["show", "-s", "--no-show-signature", "--no-notes", "--format=%T %ct %P", oid, "--"],
                cwd=cwd,
            )
            # Reject root and merge commits, which lack a unique direct parent.
            tree, committed_at, parent = metadata.decode("ascii").split()
            return tree, committed_at, parent

        old_tree, old_time, old_parent = commit(old_head)
        tree, _, parent = commit(head)
        submitted_at = datetime.fromisoformat(approval["submitted_at"].replace("Z", "+00:00"))
        if (tree != old_tree or parent != base or parent == old_parent
                or submitted_at.timestamp() < int(old_time)):
            return None
        _read_git(["merge-base", "--is-ancestor", old_parent, parent], cwd=cwd)
        base_trees = _read_git(["rev-parse", f"{old_parent}^{{tree}}", f"{parent}^{{tree}}"],
                               cwd=cwd).decode("ascii").splitlines()
        if len(base_trees) != 2 or base_trees[0] != base_trees[1]:
            return None
        return {"prior_head_oid": old_head, "head_oid": head, "prior_base_oid": old_parent,
                "base_oid": base, "base_tree_oid": base_trees[0], "head_tree_oid": tree,
                "prior_review_url": approval["url"], "prior_review_id": approval["review_id"]}
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _recover_git_pr_files(
    *, repository: str, snapshot: dict[str, Any], observed: list[dict[str, Any]],
    cwd: Path | None,
) -> list[dict[str, Any]] | None:
    """Reconcile local immutable objects with API renames and split type changes."""
    cwd = cwd if cwd is not None else Path.cwd()
    head, base = snapshot.get("headRefOid"), snapshot.get("baseRefOid")
    if any(not isinstance(oid, str) or not re.fullmatch(r"[0-9a-f]{40}", oid)
           for oid in (head, base)):
        return None
    head, base = cast(str, head), cast(str, base)
    try:
        if not _origin_matches_repository(repository, cwd):
            return None
        for oid in (head, base):
            _read_git(["cat-file", "-e", f"{oid}^{{commit}}"], cwd=cwd)
        bases = _read_git(["merge-base", "--all", base, head], cwd=cwd).splitlines()
        if len(bases) != 1:
            return None
        merge_base = bases[0].decode("ascii")
        args = ["diff", "--no-ext-diff", "--no-textconv", "--no-renames"]
        stats = _read_git([*args, "--numstat", "-z", merge_base, head, "--"], cwd=cwd)
        names = _read_git([*args, "--name-status", "-z", merge_base, head, "--"], cwd=cwd)
        if not stats.endswith(b"\0") or not names.endswith(b"\0"):
            return None
        inventory: dict[str, dict[str, Any]] = {}
        for entry in stats[:-1].split(b"\0"):
            added, deleted, raw_path = entry.split(b"\t", 2)
            binary = added == deleted == b"-"
            if not binary and (not added.isdigit() or not deleted.isdigit()):
                return None
            path = raw_path.decode("utf-8", errors="strict")
            if not path or path in inventory:
                return None
            inventory[path] = {"path": path, "additions": None if binary else int(added),
                               "deletions": None if binary else int(deleted), "source": "git"}
        tokens = names[:-1].split(b"\0")
        if len(tokens) % 2:
            return None
        statuses = {tokens[i + 1].decode("utf-8", errors="strict"):
                    tokens[i].decode("ascii") for i in range(0, len(tokens), 2)}
        if len(statuses) != len(inventory) or statuses.keys() != inventory.keys():
            return None
        rows_by_path: dict[str, list[dict[str, Any]]] = {}
        for item in observed:
            rows_by_path.setdefault(item["path"], []).append(item)
        rename_endpoints: set[str] = set()
        for path, rows in rows_by_path.items():
            if len(rows) > 1:
                if not _matches_git_type_change(rows, statuses.get(path), inventory.get(path)):
                    return None
                continue
            item = rows[0]
            if item.get("status") != "renamed":
                continue
            old = item.get("previous_filename")
            if (not isinstance(old, str) or old == path
                    or {old, path} & rename_endpoints
                    or statuses.get(old) != "D" or statuses.get(path) != "A"):
                return None
            rename_endpoints.update((old, path))
            del inventory[old]
            inventory[path] = {"path": path, "additions": item["additions"],
                               "deletions": item["deletions"], "source": "github"}
        if not rows_by_path.keys() <= inventory.keys():
            return None
        # Verify Git whole-diff totals with only API-confirmed rename folding.
        # Ordinary API rows may report 0/0 for generated/omitted diffs: replacing
        # their Git statistics before this check would conceal disagreements.
        # Git's valid -/- binary rows contribute no textual lines; retain None
        # for unknown per-file counts, rather than inventing API 0/0 values.
        if (len(inventory) != snapshot["changedFiles"]
                or sum(row["additions"] or 0 for row in inventory.values()) != snapshot["additions"]
                or sum(row["deletions"] or 0 for row in inventory.values()) != snapshot["deletions"]):
            return None
        for path, rows in rows_by_path.items():
            if len(rows) == 1:
                inventory[path] = {key: rows[0][key] for key in
                                   ("path", "additions", "deletions")} | {"source": "github"}
        return [inventory[path] for path in sorted(inventory)]
    except (OSError, subprocess.SubprocessError, UnicodeError, ValueError, KeyError):
        return None


def _fetch_complete_pr_files(
    *,
    repository: str,
    number: str,
    expected_count: int,
    cwd: Path | None,
    run_gh_json: GitHubJsonRunner,
    snapshot: dict[str, Any] | None = None,
) -> list[dict[str, Any]] | None:
    # The ordinary REST and closeout routes stay on the API. A versioned
    # snapshot can also reconcile a capped result or an exact split type change.
    recover = snapshot is not None and expected_count > 3000
    version_fields = ("headRefOid", "baseRefOid", "changedFiles", "additions", "deletions")

    def same_snapshot() -> bool:
        current = run_gh_json(["pr", "view", number, "--json", ",".join(version_fields),
                               "--repo", repository], cwd=cwd)
        return isinstance(current, dict) and all(
            current.get(key) == cast(dict[str, Any], snapshot).get(key) for key in version_fields
        )

    def verified_snapshot() -> bool:
        return snapshot is not None and all(
            type(snapshot.get(key)) is int and snapshot[key] >= 0
            for key in version_fields[2:]
        ) and same_snapshot()

    try:
        if recover and not verified_snapshot():
            return None
        payload = run_gh_json(
            ["api", "--paginate", "--slurp",
             f"repos/{repository}/pulls/{number}/files?per_page=100"], cwd=cwd,
        )
        if not isinstance(payload, list):
            return None
        pages = payload if all(isinstance(page, list) for page in payload) else [payload]
        files: list[dict[str, Any]] = []
        observed: list[dict[str, Any]] = []
        paths: set[str] = set()
        for page in pages:
            for item in page:
                if not isinstance(item, dict):
                    return None
                path = item.get("filename") or item.get("path")
                if not isinstance(path, str) or not path or (path in paths and snapshot is None):
                    return None
                paths.add(path)
                line_counts_known = all(type(item.get(key)) is int for key in ("additions", "deletions"))
                if recover and not line_counts_known:
                    return None
                additions = int(item.get("additions") or 0)
                deletions = int(item.get("deletions") or 0)
                if additions < 0 or deletions < 0:
                    return None
                row: dict[str, Any] = {"path": path, "additions": additions, "deletions": deletions}
                if isinstance(item.get("patch"), str):
                    from .change_window_overlap import helpers_from_patch_text
                    if helpers := helpers_from_patch_text(item["patch"]):
                        row["changed_helpers"] = helpers
                if item.get("status") == "renamed":
                    row["status"] = "renamed"
                    if isinstance(item.get("previous_filename"), str) and item["previous_filename"]:
                        row["previous_filename"] = item["previous_filename"]
                files.append(row)
                observed.append(row | {"status": item.get("status"), "line_counts_known": line_counts_known,
                                       "previous_filename": item.get("previous_filename")})
        if len(paths) != len(files):
            capped_split = recover or len(files) >= 3000
            if len(paths) > expected_count or (not capped_split and len(paths) != expected_count):
                return None
            if not recover and (
                not verified_snapshot()
                or (capped_split and not all(row["line_counts_known"] for row in observed))
            ):
                return None
        elif len(files) == expected_count:
            # REST pages are not pinned to the GraphQL detail's revision. Even
            # an ordinary PR can change without changing its file count.
            return files if snapshot is None or same_snapshot() else None
        elif not recover or not files or len(files) > expected_count:
            return None
        recovered = _recover_git_pr_files(
            repository=repository, snapshot=cast(dict[str, Any], snapshot), observed=observed, cwd=cwd,
        )
        return recovered if recovered is not None and same_snapshot() else None
    except Exception:
        # This provider's failed read remains an explicit incomplete source.
        return None


def fetch_complete_pr_reviews(*, repository: str, number: str, cwd: Path | None,
                              run_gh_json: GitHubJsonRunner) -> list[dict[str, Any]]:
    """One complete provider history for queue coverage and approval closeout."""
    pages = run_gh_json(["api", "--paginate", "--slurp",
                        f"repos/{repository}/pulls/{number}/reviews?per_page=100"],
                       **({"cwd": cwd} if cwd is not None else {}))
    if not isinstance(pages, list) or not pages or any(not isinstance(page, list) for page in pages):
        raise ValueError("paginated review readback is incomplete")
    reviews = [row for page in pages for row in page]
    if any(not isinstance(row, dict) for row in reviews):
        raise ValueError("review readback is malformed")
    return reviews


def fetch_complete_pr_review_comments(*, repository: str, number: str, cwd: Path | None,
                                      run_gh_json: GitHubJsonRunner) -> list[dict[str, Any]] | None:
    """Read completely paginated PR inline comments; return None when incomplete."""
    try:
        pages = run_gh_json(["api", "--paginate", "--slurp",
                             f"repos/{repository}/pulls/{number}/comments?per_page=100"],
                            **({"cwd": cwd} if cwd is not None else {}))
    except Exception:
        return None
    if not isinstance(pages, list) or not pages or any(not isinstance(page, list) for page in pages):
        return None
    comments = [row for page in pages for row in page]
    if any(not isinstance(row, dict) for row in comments):
        return None
    return comments


def _parse_review_epoch_ms(value: object) -> int | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(round(parsed.timestamp() * 1000))


def _empty_commented_non_author_review_ids(
    reviews: Sequence[Mapping[str, Any]], *, author: str, head_oid: object,
) -> set[int]:
    if not isinstance(head_oid, str) or not head_oid.strip():
        return set()
    expected_head = head_oid.strip().casefold()
    author_key = author.strip().casefold()
    min_head_sort_key: dict[str, tuple[int, int]] = {}
    unbounded_head_actors: set[str] = set()
    for review in reviews:
        review_id = review.get("id")
        user = review.get("user")
        login = user.get("login") if isinstance(user, Mapping) else None
        commit_id = review.get("commit_id")
        state = str(review.get("state") or "").strip().upper()
        if (
            type(review_id) is int and review_id > 0
            and isinstance(login, str) and login.strip()
            and login.strip().casefold() != author_key
            and isinstance(commit_id, str) and commit_id.strip().casefold() == expected_head
            and state not in {"PENDING", "DISMISSED"}
        ):
            actor_key = login.strip().casefold()
            epoch_ms = _parse_review_epoch_ms(review.get("submitted_at"))
            if epoch_ms is None:
                unbounded_head_actors.add(actor_key)
            else:
                sort_key = (epoch_ms, review_id)
                existing = min_head_sort_key.get(actor_key)
                if existing is None or sort_key < existing:
                    min_head_sort_key[actor_key] = sort_key

    candidate_ids: set[int] = set()
    for review in reviews:
        review_id = review.get("id")
        user = review.get("user")
        login = user.get("login") if isinstance(user, Mapping) else None
        commit_id = review.get("commit_id")
        state = str(review.get("state") or "").strip().upper()
        body = review.get("body")
        body_text = body if isinstance(body, str) else str(body or "")
        if not (
            type(review_id) is int and review_id > 0
            and isinstance(login, str) and login.strip()
            and login.strip().casefold() != author_key
            and isinstance(commit_id, str) and commit_id.strip()
            and state == "COMMENTED" and not body_text.strip()
        ):
            continue
        if commit_id.strip().casefold() == expected_head:
            candidate_ids.add(review_id)
            continue
        # Only inspect older-head empty COMMENTED wrappers when the same reviewer
        # has current-head activity that this later/tied review could displace.
        actor_key = login.strip().casefold()
        if actor_key in unbounded_head_actors:
            candidate_ids.add(review_id)
        elif actor_key in min_head_sort_key:
            epoch_ms = _parse_review_epoch_ms(review.get("submitted_at"))
            if epoch_ms is None or (epoch_ms, review_id) > min_head_sort_key[actor_key]:
                candidate_ids.add(review_id)
    return candidate_ids


def _empty_commented_review_provenance(
    reviews: Sequence[Mapping[str, Any]], *, author: str, head_oid: object,
    repository: str, number: str, cwd: Path | None, run_gh_json: GitHubJsonRunner,
) -> dict[int, str]:
    """Classify candidate empty non-author COMMENTED reviews into three states:

    - ``reply_only``: >=1 attributed inline comments, all valid positive-int ``in_reply_to_id``.
    - ``inline_root``: >=1 attributed inline root comment (missing or ``None`` ``in_reply_to_id``).
    - ``unknown``: inline comments fetch failed/empty/malformed, contained an unattributable
      entry without a valid ``pull_request_review_id``, had malformed reply links, or yielded
      0 comments attributed to the candidate review.
    """
    candidate_ids = _empty_commented_non_author_review_ids(reviews, author=author, head_oid=head_oid)
    if not candidate_ids:
        return {}
    comments = fetch_complete_pr_review_comments(
        repository=repository, number=number, cwd=cwd, run_gh_json=run_gh_json,
    )
    if comments is None:
        return {review_id: "unknown" for review_id in candidate_ids}
    matched_counts: dict[int, int] = {}
    root_ids: set[int] = set()
    malformed_reply_ids: set[int] = set()
    has_unattributable_comment = False
    for comment in comments:
        review_id = comment.get("pull_request_review_id")
        if type(review_id) is not int or review_id <= 0:
            has_unattributable_comment = True
            continue
        if review_id not in candidate_ids:
            continue
        matched_counts[review_id] = matched_counts.get(review_id, 0) + 1
        if "in_reply_to_id" not in comment or comment.get("in_reply_to_id") is None:
            root_ids.add(review_id)
            continue
        parent_id = comment.get("in_reply_to_id")
        if type(parent_id) is not int or parent_id <= 0:
            malformed_reply_ids.add(review_id)

    provenance: dict[int, str] = {}
    for review_id in candidate_ids:
        if review_id in root_ids:
            provenance[review_id] = "inline_root"
        elif (
            has_unattributable_comment
            or review_id in malformed_reply_ids
            or matched_counts.get(review_id, 0) == 0
        ):
            provenance[review_id] = "unknown"
        else:
            provenance[review_id] = "reply_only"
    return provenance


def _attach_review_provenance(row: dict[str, Any], details: dict[str, Any], *,
                              repository: str, number: str, cwd: Path | None,
                              run_gh_json: GitHubJsonRunner,
                              model_review_coverage: bool = False,
                              complete_review_history: bool = False) -> bool:
    author = row.get("author")
    author = author.get("login") if isinstance(author, dict) else None
    # This only avoids unnecessary provider reads. Eligibility belongs to TS;
    # no association, state or actor-type policy is duplicated here.
    if not details["reviews"]:
        return True
    if not author:
        if model_review_coverage or complete_review_history:
            row["reviews_complete"] = False
        return True
    if not (model_review_coverage or complete_review_history) and not any(isinstance(review, dict)
            and isinstance(review.get("author"), dict) and review["author"].get("login")
            and review["author"]["login"].casefold() != author.casefold()
            for review in details["reviews"]):
        return True
    try:
        reviews = fetch_complete_pr_reviews(repository=repository, number=number,
                                            cwd=cwd, run_gh_json=run_gh_json)
        normalized: list[dict[str, Any]] = []
        for review in reviews:
            user = review.get("user") or {}
            if (not isinstance(user, dict) or not isinstance(user.get("login"), str)
                    or type(review.get("id")) is not int or any(
                        not isinstance(review.get(key), str)
                        for key in ("state", "commit_id", "html_url"))):
                raise ValueError("review provenance readback is malformed")
            normalized.append({"id": review.get("id"), "url": review.get("html_url"),
                "author": {"login": user.get("login"), "is_bot": {"User": False, "Bot": True}.get(cast(str, user.get("type")))},
                "authorAssociation": review.get("author_association"), "state": review.get("state"),
                "submittedAt": review.get("submitted_at"), "commit": {"oid": review.get("commit_id")},
                "body": review.get("body")})
        head_oid = row.get("headRefOid")
        commits = details.get("commits")
        if not isinstance(commits, list):
            commits = []
        listed_oids = {
            commit["oid"] for commit in commits
            if isinstance(commit, dict) and isinstance(commit.get("oid"), str)
        }
        # gh can truncate the commit inventory before the PR head. Any review
        # reported on the current head (including reattributed short objections)
        # still needs the exact head's committed timestamp.
        if listed_oids and head_oid not in listed_oids and any(
            review["commit"]["oid"] == head_oid
            for review in normalized
        ):
            if not isinstance(head_oid, str) or not re.fullmatch(r"[a-fA-F0-9]{40}|[a-fA-F0-9]{64}", head_oid):
                raise ValueError("review head is not a full commit ID")
            head_commit = run_gh_json(["api", f"repos/{repository}/git/commits/{head_oid}"], cwd=cwd)
            if not isinstance(head_commit, dict) or head_commit.get("sha") != head_oid:
                raise ValueError("head commit readback does not match the review head")
            committer = head_commit.get("committer")
            committed_at = committer.get("date") if isinstance(committer, dict) else None
            if _parse_review_epoch_ms(committed_at) is None:
                raise ValueError("review head commit timestamp is unavailable")
            details["commits"] = [*commits, {"oid": head_oid, "committedDate": committed_at}]
        provenance_by_id = _empty_commented_review_provenance(
            reviews, author=author, head_oid=head_oid,
            repository=repository, number=number, cwd=cwd, run_gh_json=run_gh_json,
        )
        for item, review in zip(normalized, reviews, strict=True):
            provenance = provenance_by_id.get(review["id"])
            if provenance is not None:
                item["comment_provenance"] = provenance
                if provenance == "reply_only":
                    item["thread_reply_only"] = True
        after = run_gh_json(["pr", "view", number, "--json", "headRefOid,baseRefOid",
                             "--repo", repository], cwd=cwd)
        if not isinstance(after, dict) or any(after.get(key) != row.get(key)
                for key in ("headRefOid", "baseRefOid")):
            return False
    except Exception:
        # Keep the versioned detail for dissent readback. The source caller
        # reports an incomplete scan when model coverage needs this history.
        row["reviews_complete"] = False
        return True
    details["reviews"] = normalized
    row["reviews_complete"] = True
    return True


def _with_changed_helpers(
    detail_files: list[Any], *, row: dict[str, Any], repository: str, number: str,
    cwd: Path | None, run_gh_json: GitHubJsonRunner,
) -> list[Any]:
    if (not detail_files or row.get("isDraft") is True
            or any(isinstance(item, dict) and item.get("changed_helpers") for item in detail_files)):
        return detail_files
    snapshot = row if all(key in row for key in (
        "headRefOid", "baseRefOid", "changedFiles", "additions", "deletions")) else None
    rest = _fetch_complete_pr_files(repository=repository, number=number, expected_count=len(detail_files),
                                    cwd=cwd, run_gh_json=run_gh_json, snapshot=snapshot)
    if not isinstance(rest, list):
        return detail_files
    row["_changed_helpers_complete"] = True
    helpers = {item["path"]: item["changed_helpers"] for item in rest
               if isinstance(item, dict) and item.get("changed_helpers")}
    return [dict(item) | {"changed_helpers": helpers[item["path"]]}
            if isinstance(item, dict) and helpers.get(item.get("path")) else item for item in detail_files]


def attach_changed_window_helper_files(
    row: dict[str, Any],
    *,
    repository: str | None,
    cwd: Path | None = None,
    run_gh_json: GitHubJsonRunner = run_gh_json,
) -> bool:
    """Attach helper names only for a caller-selected overlap candidate row."""
    number = str(row.get("number") or "").strip()
    files = row.get("files")
    if not number or not repository or not isinstance(files, list) or not files:
        return False
    updated = _with_changed_helpers(
        files, row=row, repository=repository, number=number, cwd=cwd,
        run_gh_json=run_gh_json,
    )
    if updated is not files:
        row["files"] = updated
    return updated is not files or any(
        isinstance(item, dict) and item.get("changed_helpers") for item in files
    )


def attach_changed_window_peer_files(
    row: dict[str, Any],
    *,
    repository: str | None,
    cwd: Path | None = None,
    run_gh_json: GitHubJsonRunner = run_gh_json,
) -> bool:
    """Attach bounded file/helper facts for a recent closed/merged overlap peer."""
    number = str(row.get("number") or "").strip()
    if not number or not repository:
        return False
    if any(type(row.get(key)) is not int or row[key] < 0
           for key in ("changedFiles", "additions", "deletions")):
        return False
    files = _fetch_complete_pr_files(
        repository=repository,
        number=number,
        expected_count=row["changedFiles"],
        cwd=cwd,
        run_gh_json=run_gh_json,
        snapshot=row,
    )
    if files is None:
        return False
    row["files"] = files
    return True


def attach_pr_review_details(
    row: dict[str, Any],
    *,
    repository: str | None,
    cwd: Path | None = None,
    run_gh_json: GitHubJsonRunner = run_gh_json,
    wait_for_ci: bool = True,
    model_review_coverage: bool = False,
    complete_review_history: bool = False,
    collect_changed_helpers: bool = False,
) -> bool:
    """Attach complete per-PR details after the lightweight list scan."""

    detail_fields = DETAIL_FIELDS + (("statusCheckRollup",) if wait_for_ci else ())
    number = str(row.get("number") or "").strip()
    if not number or not repository:
        return False
    try:
        details = run_gh_json(
            [
                "pr",
                "view",
                number,
                "--json",
                ",".join(detail_fields),
                "--repo",
                repository,
            ],
            cwd=cwd,
        )
    except Exception:
        return False
    try:
        expected_file_count = int(row["changedFiles"])
    except (KeyError, TypeError, ValueError):
        return False
    if not isinstance(details, dict) or any(
        key not in details for key in detail_fields
    ):
        return False
    if not isinstance(details["reviews"], list):
        return False
    # Query the version alongside computed merge fields: an unversioned
    # GitHub detail query can return UNKNOWN while readiness has known state.
    # Never combine details from a different head/base with the list snapshot.
    if any(
        not row.get(key) or details[key] != row[key]
        for key in ("headRefOid", "baseRefOid")
    ):
        return False
    # GitHub computes mergeStateStatus/mergeable lazily on demand; do at most
    # one bounded confirmation re-read when an open non-draft PR returns UNKNOWN.
    if (
        str(row.get("state") or "").upper() == "OPEN"
        and row.get("isDraft") is not True
        and (
            str(details.get("mergeStateStatus") or "").upper() in {"", "UNKNOWN"}
            or str(details.get("mergeable") or "").upper() in {"", "UNKNOWN"}
        )
    ):
        try:
            confirmed = run_gh_json(
                [
                    "pr",
                    "view",
                    number,
                    "--json",
                    ",".join(detail_fields),
                    "--repo",
                    repository,
                ],
                cwd=cwd,
            )
        except Exception:
            confirmed = None
        if (
            isinstance(confirmed, dict)
            and not any(key not in confirmed for key in detail_fields)
            and isinstance(confirmed["reviews"], list)
        ):
            if any(
                not row.get(key) or confirmed[key] != row[key]
                for key in ("headRefOid", "baseRefOid")
            ):
                return False
            details = confirmed
    detail_files = details["files"]
    if not isinstance(detail_files, list):
        return False
    if len(detail_files) != expected_file_count:
        detail_files = _fetch_complete_pr_files(
            repository=repository,
            number=number,
            expected_count=expected_file_count,
            snapshot=row,
            cwd=cwd,
            run_gh_json=run_gh_json,
        )
        if detail_files is None:
            return False
        details["files"] = detail_files
        row["_changed_helpers_complete"] = True
    elif collect_changed_helpers:
        detail_files = _with_changed_helpers(detail_files, row=row, repository=repository,
                                             number=number, cwd=cwd, run_gh_json=run_gh_json)
        details["files"] = detail_files
    model_history_required = (
        model_review_coverage and row.get("state") == "OPEN" and row.get("isDraft") is not True
    )
    for _ in range(2 if model_history_required else 1):
        if not _attach_review_provenance(row, details, repository=repository, number=number,
                                        cwd=cwd, run_gh_json=run_gh_json,
                                        model_review_coverage=model_history_required,
                                        complete_review_history=complete_review_history):
            return False
        if row.get("reviews_complete") is not False:
            break
    for key in detail_fields:
        row[key] = details[key]
    return not (model_history_required and row.get("reviews_complete") is False)


def _exact_scope_commit_counts(row: Mapping[str, Any], *, cwd: Path) -> dict[str, int] | None:
    """Read immutable parent history without fetching or trusting commit messages."""
    base, head = row.get("baseRefOid"), row.get("headRefOid")
    if any(not isinstance(oid, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", oid)
           for oid in (base, head)):
        return None
    try:
        if _read_git(["rev-parse", "--is-shallow-repository"], cwd=cwd).strip() != b"false":
            return None
        head_range = f"{base}..{head}"
        return {
            "commit_count": int(_read_git(["rev-list", "--count", head_range], cwd=cwd)),
            "merge_commit_count": int(_read_git(["rev-list", "--merges", "--count", head_range], cwd=cwd)),
        }
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _scope_request_changes_count(pr: Mapping[str, Any]) -> int | None:
    reviews = pr.get("reviews")
    if not isinstance(reviews, list) or (reviews and pr.get("reviews_complete") is not True):
        return None
    author = str(as_dict(pr.get("author")).get("login") or "").casefold()
    changed_heads: set[str] = set()
    for review in reviews:
        if not isinstance(review, Mapping) or not isinstance(review.get("state"), str):
            return None
        state = review["state"].upper()
        commit = as_dict(review.get("commit")).get("oid")
        if state == "CHANGES_REQUESTED":
            if not isinstance(commit, str) or not re.fullmatch(r"[a-fA-F0-9]{40}|[a-fA-F0-9]{64}", commit):
                return None
            changed_heads.add(commit.casefold())
        elif state == "COMMENTED" and author and str(
            as_dict(review.get("author")).get("login") or ""
        ).casefold() == author:
            body = str(review.get("body") or "")
            if (
                isinstance(commit, str) and re.fullmatch(r"[a-fA-F0-9]{40}|[a-fA-F0-9]{64}", commit)
                and english_review_verdict(body) == "REQUEST_CHANGES"
                and author_owned_review_title_matches(body, "REQUEST_CHANGES")
                and check_review_body(body, head_oid=commit, behavior_bearing=False)["valid"]
            ):
                changed_heads.add(commit.casefold())
    return len(changed_heads)


def _assess_exact_scope_budget(row: dict[str, Any], *, cwd: Path) -> dict[str, Any] | None:
    scale = {"changed_files": row.get("changedFiles"), "additions": row.get("additions"),
             "deletions": row.get("deletions")}
    if not all(type(value) is int and value >= 0 for value in scale.values()):
        return None
    try:
        assessment = effect_runtime_result(
            "capabilities.change_scope_budget.assess",
            {**scale, **(_exact_scope_commit_counts(row, cwd=cwd) or {}),
             "request_changes_rounds": _scope_request_changes_count(row)},
        )
        return assessment if isinstance(assessment, dict) else None
    except (EffectRuntimeRemoteError, EffectRuntimeStartupError):
        return None


def _read_github_merge_comparison(
    row: dict[str, Any],
    *,
    repository: str,
    number: str,
    cwd: Path | None,
    run_gh_json: GitHubJsonRunner,
) -> dict[str, str] | None:
    owner, separator, name = repository.partition("/")
    expected_url = f"https://github.com/{repository}/pull/{number}"
    if (
        not separator
        or str(row.get("url") or "").casefold() != expected_url.casefold()
        or row.get("state") != "OPEN"
        or row.get("isDraft") is True
    ):
        return None
    try:
        current = run_gh_json(
            [
                "api", "graphql", "--hostname", "github.com",
                "-f", f"query={MERGE_COMPARISON_QUERY}",
                "-f", f"owner={owner}", "-f", f"name={name}", "-F", f"number={number}",
            ],
            cwd=cwd,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    for field in ("data", "repository", "pullRequest"):
        if not isinstance(current, dict):
            return None
        current = current.get(field)
    if not isinstance(current, dict) or current.get("number") != int(number):
        return None
    version_fields = ("state", "headRefOid", "baseRefOid", "baseRefName")
    if any(not isinstance(current.get(field), str) for field in version_fields):
        return None
    if any(current[field] != row.get(field) for field in version_fields) or current.get("isDraft") is not False:
        raise RuntimeError(f"target PR #{number} changed during merge comparison read")

    target_ref, candidate = current.get("baseRef"), current.get("potentialMergeCommit")
    if not isinstance(target_ref, dict) or not isinstance(candidate, dict):
        return None
    if target_ref.get("name") != row["baseRefName"]:
        return None
    target, parents = target_ref.get("target"), candidate.get("parents")
    if not isinstance(target, dict) or not isinstance(parents, dict):
        return None
    nodes = parents.get("nodes")
    if parents.get("totalCount") != 2 or not isinstance(nodes, list) or len(nodes) != 2:
        return None
    base_oid, head_oid = target.get("oid"), row["headRefOid"]
    if [node.get("oid") for node in nodes if isinstance(node, dict)] != [base_oid, head_oid]:
        return None
    return normalize_merge_comparison(
        {"base_oid": base_oid, "head_oid": head_oid, "merge_oid": candidate.get("oid")},
        head_oid=head_oid,
    )


def scan_github_pull_request_targets(
    *,
    repository: str,
    exact_heads: Sequence[str],
    cwd: Path | None = None,
    run_gh_json: GitHubJsonRunner = run_gh_json,
    wait_for_ci: bool = True,
    model_review_coverage: bool = False,
    load_base_profiles: bool = False,
) -> dict[str, Any]:
    """Read only explicitly requested exact heads, without scanning a queue."""

    targets = normalize_fresh_audit_exact_heads(exact_heads)
    if not targets:
        raise ValueError("at least one target exact head is required")

    pull_requests: list[dict[str, Any]] = []
    for target in sorted(
        targets, key=lambda item: (int(item.split("@", 1)[0]), item)
    ):
        number, expected_head = target.split("@", 1)
        try:
            row = run_gh_json(
                [
                    "pr",
                    "view",
                    number,
                    "--json",
                    ",".join(PR_LIST_FIELDS),
                    "--repo",
                    repository,
                ],
                cwd=cwd,
            )
        except Exception as exc:
            if is_github_pull_request_not_found_error(exc):
                raise GitHubPullRequestNotFoundError(
                    repository=repository,
                    number=number,
                ) from exc
            raise RuntimeError(f"target PR #{number} metadata read failed") from exc
        if not isinstance(row, dict):
            raise RuntimeError(f"target PR #{number} metadata read was not an object")
        actual_head = str(row.get("headRefOid") or "").strip().lower()
        if not actual_head:
            raise ValueError(
                f"target PR #{number} head changed: expected {expected_head}, "
                "remote is unavailable"
            )
        if actual_head != expected_head:
            raise GitHubPullRequestHeadMismatchError(
                repository=repository,
                number=number,
                expected_head=expected_head,
                actual_head=actual_head,
            )
        details_ok = attach_pr_review_details(
            row,
            repository=repository,
            cwd=cwd,
            **({"wait_for_ci": False} if not wait_for_ci else {}),
            **({"model_review_coverage": True} if model_review_coverage else {}),
            run_gh_json=run_gh_json,
            complete_review_history=True,
        )
        if not details_ok:
            raise RuntimeError(f"target PR #{number} detail read was incomplete")
        row["scope_budget"] = _assess_exact_scope_budget(row, cwd=cwd or Path.cwd())
        comparison = _read_github_merge_comparison(
            row, repository=repository, number=number, cwd=cwd, run_gh_json=run_gh_json,
        )
        if comparison is not None:
            row["merge_comparison"] = comparison
        row["repository"] = repository
        row.pop("_changed_helpers_complete", None)
        pull_requests.append(row)

    if load_base_profiles:
        from .repository_profile import attach_base_review_profiles_from_github
        attach_base_review_profiles_from_github(
            pull_requests,
            repository=repository,
            cwd=cwd,
            run_gh_json=run_gh_json,
        )

    return {
        "schema_version": "pr_review_source_scan_v0",
        "complete": True,
        "mode": "exact_targets",
        "requested_exact_heads": sorted(targets),
        "observed_exact_heads": sorted(targets),
        "pull_requests": pull_requests,
        "states": [
            {
                "state": "exact_targets",
                "fetch_limit": len(targets),
                "fetched_count": len(pull_requests),
                "included_after_window": len(pull_requests),
                "detail_read_failures": 0,
                "source_saturated": False,
                "source_read_valid": True,
            }
        ],
    }


PR_REVIEW_DETAIL_MAX_WORKERS = 8


def attach_pr_review_details_concurrently(
    rows: Sequence[dict[str, Any]],
    *,
    repository: str | None,
    cwd: Path | None = None,
    attach: Callable[..., bool] = attach_pr_review_details,
    run_gh_json: GitHubJsonRunner = run_gh_json,
    wait_for_ci: bool = True,
    model_review_coverage: bool = False,
    collect_changed_helpers: bool = False,
) -> list[bool]:
    """Read per-PR details concurrently while preserving queue order."""

    if not rows:
        return []
    worker_count = min(PR_REVIEW_DETAIL_MAX_WORKERS, len(rows))

    def read(row: dict[str, Any]) -> bool:
        return attach(
            row,
            repository=repository,
            cwd=cwd,
            run_gh_json=run_gh_json,
            **({"wait_for_ci": False} if not wait_for_ci else {}),
            **({"model_review_coverage": True} if model_review_coverage else {}),
            **({"collect_changed_helpers": True} if collect_changed_helpers else {}),
        )

    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        return list(executor.map(read, rows))
