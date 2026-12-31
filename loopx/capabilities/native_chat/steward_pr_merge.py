"""Protected GitHub PR merge preview, execution, and Steward private-chat handlers."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
from subprocess import TimeoutExpired
from typing import TYPE_CHECKING, Any, Callable, Mapping, NoReturn

from ...control_plane.effect_runtime import effect_runtime_result
from .github_pr_evidence import (
    inspect_github_pull_request,
    is_steward_repository_authorized,
    parse_github_pr_target,
    steward_repositories,
)


if TYPE_CHECKING:
    from ...chat.actions import ProtectedActionGate

_GIT_OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def _project_route_hold(repository: str, number: int, base: object) -> str | None:
    # The generic gh adapter cannot attest this project's review route,
    # signed history and readiness checks, even with admin bypass disabled.
    if repository.casefold() == "loopx-project/loopx" and base == "main":
        return (f"{repository}#{number} → main 需用项目专用工具 scripts/merge-reviewed-pr.mjs "
                "核验当前提交、评审和就绪状态。默认需要独立批准，明确授权的自合并可走专用自评流程。"
                "管家通用预览无法执行这些检查，未执行合并或后续升级。")
    return None


def _merge_ready(live: Mapping[str, Any], *, admin_bypass: bool) -> bool:
    if live.get("reapproval_required") or live.get("reviewDecision") in {"CHANGES_REQUESTED", "DISMISSED"}:
        return False
    return admin_bypass or (
        live.get("mergeStateStatus") in {"CLEAN", "HAS_HOOKS"}
        and not live.get("bypassed_gates")
    )


def pr_merge_preview(
    normalized: Mapping[str, Any], *, digest_fn: Callable[[Any], str], runner: Any
) -> tuple[dict[str, Any], list[str], str]:
    """Validate an open exact-head APPROVE PR and freeze preview state."""
    repository = str(normalized["repository"])
    pr_number = int(normalized["pr_number"])
    live = inspect_github_pull_request(repository, pr_number, runner=runner)
    if live is None:
        raise ValueError(f"无法核验 {repository}#{pr_number}，请检查仓库、PR 编号和 GitHub 连接。")
    if live.get("state") != "OPEN":
        raise ValueError(f"PR #{pr_number} is not open ({live.get('state')})")
    if hold := _project_route_hold(repository, pr_number, live.get("baseRefName")):
        raise ValueError(hold)
    if live.get("isDraft") is True:
        raise ValueError(f"PR #{pr_number} is still a Draft")
    if live.get("mergeable") == "CONFLICTING":
        raise ValueError(f"PR #{pr_number} has merge conflicts")
    if live.get("mergeable") != "MERGEABLE":
        raise ValueError(f"PR #{pr_number} mergeability could not be verified")
    admin_bypass = normalized["admin_bypass"]
    review_summary = live.get("review_summary") or {}
    if review_summary.get("has_review_conflict"):
        raise ValueError(f"PR #{pr_number} has conflicting exact-head reviews")
    if review_summary.get("effective_verdict") != "APPROVE":
        raise ValueError(f"PR #{pr_number} lacks a verified exact-head APPROVE review")
    best_review = next(
        (
            review
            for review in reversed(review_summary.get("exact_head_reviews") or [])
            if (review.get("valid_verdict_review") and review.get("verdict") == "APPROVE")
            or review.get("formal_github_verdict") == "APPROVE"
        ),
        None,
    )
    if best_review is None:
        raise ValueError(f"PR #{pr_number} has no identifiable exact-head APPROVE review")
    if not _merge_ready(live, admin_bypass=admin_bypass):
        if live.get("reapproval_required") or admin_bypass:
            raise ValueError(f"PR #{pr_number} requires fresh exact-head approval")
        raise ValueError(f"PR #{pr_number} is not ready for a normal merge")
    head_oid = str(live.get("headRefOid") or "").strip()
    base_ref = str(live.get("baseRefName") or "").strip()
    if not _GIT_OID.fullmatch(head_oid) or not base_ref:
        raise ValueError(f"PR #{pr_number} is missing head commit or base branch")
    pr_url = str(live.get("url") or f"https://github.com/{repository}/pull/{pr_number}")
    bypassed_gates = list(live.get("bypassed_gates") or []) if admin_bypass else []
    if admin_bypass and live.get("mergeStateStatus") == "BEHIND":
        bypassed_gates.append("BEHIND")
    approval_review = {
        key: best_review.get(key)
        for key in (
            "id", "url", "author_login", "reviewer_declaration",
            "state", "author_owned_fallback", "submitted_at",
        )
        if best_review.get(key) is not None
    }
    frozen = {
        **dict(normalized),
        "head_oid": head_oid,
        "base_ref": base_ref,
        "pr_url": pr_url,
        "approval_review": approval_review,
        "bypassed_gates": bypassed_gates,
    }
    fingerprint = digest_fn({
        "repository": repository,
        "pr_number": pr_number,
        "head_oid": head_oid,
        "base_ref": base_ref,
        "approval_review_id": approval_review.get("id"),
        "admin_bypass": admin_bypass,
    })
    evidence = [
        f"GitHub PR {repository}#{pr_number} verified open and APPROVE-reviewed at exact head {head_oid[:10]}.",
        *(
            [f"Admin Bypass gates to override: {', '.join(bypassed_gates)}."]
            if bypassed_gates
            else ["No branch-protection gates require bypass on this PR."]
        ),
    ]
    return frozen, evidence, fingerprint


def apply_pr_merge(
    service: Any,
    proposal_id: str,
    proposal: dict[str, Any],
    parameters: dict[str, Any],
    *,
    digest_fn: Callable[[Any], str],
    gate_cls: type[ProtectedActionGate],
    runner: Any,
) -> dict[str, Any]:
    """Execute or recover an exact-head GitHub PR merge with post-merge verification."""
    repository = str(parameters["repository"])
    pr_number = int(parameters["pr_number"])
    method = str(parameters.get("merge_method") or "squash")
    admin_bypass = bool(parameters.get("admin_bypass"))
    steps = ((proposal.get("checkpoint") or {}).get("steps") or {})

    def block(kind: str, summary: str, next_action: str) -> NoReturn:
        gate = {"kind": kind, "summary": summary, "next_action": next_action}
        service.store.mark_gated(proposal_id, gate=gate)
        raise gate_cls("pr.merge", gate=gate)

    def commit_receipt(after: Mapping[str, Any] | None, *, outcome: str) -> dict[str, Any]:
        merge_commit_oid = str((after or {}).get("merge_commit_oid") or "").strip()
        if (not after or after.get("state") != "MERGED"
                or not _GIT_OID.fullmatch(merge_commit_oid)
                or after.get("headRefOid") != parameters.get("head_oid")
                or after.get("baseRefName") != parameters.get("base_ref")):
            block("merge_verification_pending",
                  f"{repository}#{pr_number} 尚未核实原提交和目标分支的合入结果，依赖操作仍待处理。",
                  "核对 GitHub 合入提交后重试确认，原预览只会重新读取结果。")
        bypassed = [str(item) for item in parameters.get("bypassed_gates") or [] if item]
        receipt = {
            "receipt_id": digest_fn({
                "proposal_id": proposal_id,
                "repository": repository,
                "pr_number": pr_number,
                "merge_commit_oid": merge_commit_oid,
            })[:32],
            "outcome": outcome,
            "projection_verified": True,
            "resource_ids": {
                "repository": repository,
                "pr_number": str(pr_number),
                "head_oid": str(parameters.get("head_oid") or ""),
                "merge_commit_oid": merge_commit_oid,
            },
            "pr_url": str(
                parameters.get("pr_url") or after.get("url") or f"https://github.com/{repository}/pull/{pr_number}"
            ),
            "base_ref": str(parameters.get("base_ref") or after.get("baseRefName") or ""),
            "approval_review": dict(parameters.get("approval_review") or {}),
            "bypassed_gates": bypassed,
            "admin_bypass_used": admin_bypass,
        }
        stored = service.store.apply(
            proposal_id,
            current_state_fingerprint=str(proposal["expected_state_fingerprint"]),
            receipt=receipt,
        )
        return {"proposal": stored, "turn": None}

    live = inspect_github_pull_request(repository, pr_number, runner=runner)
    if "merge_attempted" in steps:
        # The process may have stopped after dispatch but before readback.
        # Even an OPEN observation does not make a second dispatch safe.
        return commit_receipt(live, outcome="pr_merged_recovered")
    if not live:
        block("github_pr_unavailable", f"无法核验 {repository}#{pr_number}，未执行合并。",
              "请检查仓库、PR 编号及 GitHub 连接后重试确认。")
    if hold := _project_route_hold(repository, pr_number, live.get("baseRefName")):
        block("protected_action", hold, "请停用这份通用预览。")

    review_summary = live.get("review_summary") or {}
    exact_ids = {r.get("id") for r in (review_summary.get("exact_head_reviews") or []) if r.get("id")}
    expected_review_id = (parameters.get("approval_review") or {}).get("id")
    still_matching = (
        live.get("state") == "OPEN"
        and live.get("isDraft") is not True
        and live.get("mergeable") == "MERGEABLE"
        and _merge_ready(live, admin_bypass=admin_bypass)
        and live.get("headRefOid") == parameters.get("head_oid")
        and live.get("baseRefName") == parameters.get("base_ref")
        and not review_summary.get("has_review_conflict")
        and review_summary.get("effective_verdict") == "APPROVE"
        and (not expected_review_id or expected_review_id in exact_ids)
    )
    if not still_matching:
        mismatch_fp = digest_fn({
            "repository": repository,
            "pr_number": pr_number,
            "state": live.get("state"),
            "head_oid": live.get("headRefOid"),
            "base_ref": live.get("baseRefName"),
            "verdict": review_summary.get("effective_verdict"),
            "conflict": review_summary.get("has_review_conflict"),
            "mergeable": live.get("mergeable"),
        })
        if mismatch_fp == proposal.get("expected_state_fingerprint"):
            mismatch_fp = mismatch_fp + ":stale"
        stale = service.store.apply(proposal_id, current_state_fingerprint=mismatch_fp, receipt={})
        return {"proposal": stale, "turn": None}

    service.store.save_checkpoint(
        proposal_id,
        step="merge_attempted",
        receipt={
            "repository": repository,
            "pr_number": pr_number,
            "head_oid": str(parameters["head_oid"]),
            "admin_bypass": admin_bypass,
        },
    )
    cmd = [
        "gh", "pr", "merge", str(pr_number), "--repo", repository,
        f"--{method}", "--delete-branch", "--match-head-commit", str(parameters["head_oid"]),
    ]
    if admin_bypass:
        cmd.append("--admin")
    try:
        completed = runner(cmd, capture_output=True, text=True, check=False, timeout=30)
    except (OSError, TimeoutExpired):
        return commit_receipt(None, outcome="pr_merged")
    if completed.returncode != 0:
        block("github_merge_failed", f"GitHub 未确认 {repository}#{pr_number} 合并成功。",
              "先核对远端状态，确认未合入后再生成新预览。")
    after = inspect_github_pull_request(repository, pr_number, runner=runner)
    return commit_receipt(after, outcome="pr_merged")


def steward_pr_merge_extra_auth(
    registry_path: Path,
    runtime_root: Path | None,
    steward_context: Mapping[str, Any],
    proposal: Mapping[str, Any],
) -> dict[str, Any]:
    """Supply `repository_authorized` for `pr.merge` proposals without duplicating policy."""
    if proposal.get("action_kind") != "pr.merge":
        return {}
    repo = str((proposal.get("normalized_parameters") or {}).get("repository") or "")
    return {
        "repository_authorized": is_steward_repository_authorized(
            registry_path, steward_context, repo, runtime_root=runtime_root
        )
    }


def merge_protected_action(response: Mapping[str, Any]) -> Mapping[str, Any] | None:
    raw = response.get("protected_action")
    return raw if isinstance(raw, Mapping) and raw.get("operation") == "merge" else None


def preview_reply_block(
    conversations: Any,
    *,
    request_ref: str,
    reply_view: Mapping[str, Any] | None,
    source_text: str,
    context: Mapping[str, Any],
    audience: Mapping[str, Any],
    created: str,
    expiry: str,
    protected: Mapping[str, Any],
) -> str:
    """Create and format a `pr.merge` confirmation preview for the owner private chat."""
    runtime_root = getattr(conversations.controller, "coordination_runtime_root", None)
    authorized_repos = steward_repositories(
        conversations.actions.registry_path, context, runtime_root=runtime_root
    )
    default_repo = next(iter(authorized_repos.values())) if len(authorized_repos) == 1 else None
    try:
        repository, pr_number = parse_github_pr_target(
            protected.get("target"), default_repository=default_repo, reply=reply_view, source_text=source_text,
        )
        request = {
            "action_kind": "pr.merge",
            "summary": str(protected.get("summary") or f"合并 {repository}#{pr_number}")[:500],
            "idempotency_key": f"external-pr-merge-{request_ref}",
            "context": {"kind": "manager", "goal_id": "loopx-manager", **audience, "expires_at": expiry},
            "normalized_parameters": {
                "repository": repository,
                "pr_number": pr_number,
                "merge_method": "squash",
                "admin_bypass": protected.get("admin_bypass", False),
            },
        }
        conversations.bindings._core("collaboration.steward.authorize_creation", {
            "context": context,
            "proposal": {**request, "created_at": created},
            "now": datetime.now(timezone.utc).isoformat(),
            "operation": "preview",
            "repository_authorized": repository.casefold() in authorized_repos,
        })
        proposal = conversations.actions.preview(request)
    except (ValueError, KeyError, RuntimeError) as exc:
        return f"受保护合并尚未执行：{exc}"
    params = proposal["normalized_parameters"]
    review = params.get("approval_review") or {}
    reviewer_label = str(
        review.get("reviewer_declaration") or review.get("author_login") or "GitHub reviewer"
    )
    review_ref = str(review.get("url") or review.get("id") or "exact-head")
    gates = params.get("bypassed_gates") or []
    gates_text = "、".join(gates) if gates else "无"
    mode = "管理员合并（admin bypass）" if params["admin_bypass"] else "常规合并"
    return (
        f"待确认受保护合并：{params['pr_url']}（目标分支 {params['base_ref']}，待合入提交 {params['head_oid']}）\n"
        f"合并方式：{mode}\n"
        f"批准依据：{reviewer_label}（{review_ref}）\n"
        f"预计绕过门槛：{gates_text}\n"
        f"尚未执行合并。请在本私聊于预览生成后 15 分钟内发送 /confirm {proposal['proposal_id']}；"
        f"取消：/cancel {proposal['proposal_id']}。"
    )


def run_steward_pr_merge_command(
    conversations: Any,
    *,
    path: Path,
    row: dict[str, Any],
    context: Mapping[str, Any],
    proposal: dict[str, Any],
    write_json: Callable[[Path, Any], None],
    gate_cls: type[ProtectedActionGate],
) -> None:
    """Execute `/confirm` or `/cancel` for a `pr.merge` preview and format private-chat report."""
    argument = str(row["command_argument"]["argument"])
    try:
        runtime_root = getattr(conversations.controller, "coordination_runtime_root", None)
        auth_extra = steward_pr_merge_extra_auth(
            conversations.actions.registry_path, runtime_root, context, proposal
        )
        effect_runtime_result("collaboration.steward.authorize_creation", {
            "context": context,
            "proposal": proposal,
            "now": row["created_at"],
            "operation": "confirm",
            **auth_extra,
        })
        row.update(proposal_id=argument, confirmation_recorded=True)
        write_json(path, row)
        if row["command"] == "cancel_commission":
            cancelled = conversations.actions.cancel(argument)
            steps = (cancelled.get("checkpoint") or {}).get("steps") or {}
            row["response"] = (
                "已取消后续确认。此前已尝试合并，请核对 GitHub 实际状态，取消预览不能撤销已发出的请求。"
                if "merge_attempted" in steps else "已取消受保护合并预览；没有执行 GitHub 合并。"
            )
        else:
            result = conversations.actions.apply(
                argument, steward_context=context, steward_confirmed_at=row["created_at"]
            )
            applied = result["proposal"]
            if applied.get("status") == "stale":
                row.update(
                    status="command_completed",
                    failure_kind="StalePreview",
                    response="受保护合并预览已失效：PR 最新提交、评审结论或可合并状态已变化，未执行合并；请重新核验并生成预览。",
                )
                return
            if applied.get("status") != "applied":
                raise ValueError("the protected merge preview could not be applied")
            receipt = applied["receipt"]
            resources = receipt["resource_ids"]
            review = receipt.get("approval_review") or {}
            reviewer_label = str(
                review.get("reviewer_declaration") or review.get("author_login") or "GitHub reviewer"
            )
            review_ref = str(review.get("url") or review.get("id") or "exact-head")
            gates = receipt.get("bypassed_gates") or []
            admin_bypass = receipt["admin_bypass_used"]
            mode = "管理员合并（admin bypass）" if admin_bypass else "常规合并"
            mode_label = "原预览方式" if receipt.get("outcome") == "pr_merged_recovered" else "合并方式"
            gates_text = "、".join(gates) if admin_bypass and gates else "无"
            row.update(
                merge_receipt=receipt,
                response=(
                    f"已核实合入 PR：{receipt.get('pr_url')}\n"
                    f"目标分支：{receipt.get('base_ref') or '-'}；合入提交：{resources.get('merge_commit_oid')}\n"
                    f"{mode_label}：{mode}\n"
                    f"批准评审：{reviewer_label}（{review_ref}）\n"
                    f"记录的绕过门槛：{gates_text}"
                ),
            )
        row["status"] = "command_completed"
    except gate_cls as exc:
        gate = getattr(exc, "gate", {})
        summary = gate.get("summary") or str(exc)
        row.update(
            status="command_completed",
            failure_kind=type(exc).__name__,
            response=f"受保护操作未完成：{summary} {gate.get('next_action', '')}".strip(),
        )
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        row.update(
            status="command_completed",
            failure_kind=type(exc).__name__,
            response="管家操作未完成：原工作区、授权、预览有效期或原生执行入口没有通过核验。原操作已保留；请在本机核对回执后再决定是否重试。",
        )
    finally:
        write_json(path, row)
