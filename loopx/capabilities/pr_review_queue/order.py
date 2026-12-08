"""IO adapter for the typed direction owner; no host-side reverse policy."""

from typing import Any, cast
from collections.abc import Mapping, Sequence

from ...control_plane.effect_runtime import effect_runtime_result, EffectRuntimeRejected


def configuration(request: Mapping[str, Any]) -> dict[str, Any]:
    try:
        return cast(dict[str, Any], effect_runtime_result("capabilities.pr_review.configuration", dict(request)))
    except EffectRuntimeRejected as exc:
        if exc.diagnostic_code == "pr_review_configuration_type":
            raise TypeError(str(exc)) from exc
        raise ValueError(str(exc)) from exc


def order_queue(
    items: Sequence[Mapping[str, Any]],
    review_order: str | None,
    *,
    repositories: Sequence[str] = (),
) -> list[dict[str, Any]]:
    repo_list = [str(repo).strip() for repo in repositories if str(repo).strip()]
    if review_order is None and len(repo_list) <= 1:
        return [dict(item) for item in items]  # Existing Python API callers retain their legacy mode.
    effective_order = "forward" if review_order is None else review_order
    # The direction owner only needs eligibility, repository tier, and position,
    # not complete review plans/evidence. Keep large packets out of the IPC size budget.
    request: dict[str, Any] = {
        "items": [
            {
                "index": index,
                "review_action_kind": item.get("review_action_kind"),
                **(
                    {"repository": item.get("repository")}
                    if item.get("repository") is not None
                    else {}
                ),
            }
            for index, item in enumerate(items)
        ],
        "review_order": effective_order,
    }
    if len(repo_list) > 1:
        request["repositories"] = repo_list
    try:
        indices = effect_runtime_result("capabilities.pr_review.order", request)["indices"]
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from exc
    return [dict(items[index]) for index in indices]
