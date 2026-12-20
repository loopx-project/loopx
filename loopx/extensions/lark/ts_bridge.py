"""Single thin Python bridge to canonical TypeScript `@loopx/lark` modules.

Replaces 12 standalone Python Lark modules whose implementations were migrated
to `packages/loopx-lark/src/` with zero dual-language Python fallbacks.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import math
from pathlib import Path
import re
from typing import Any, cast

from ...control_plane.collaboration.action_store import ActionConflictError
from ...control_plane.effect_runtime import effect_runtime_result
from ...control_plane.runtime.runtime_projection_route import (
    compact_goal_source_runtime_route,
    resolve_goal_source_runtime_route,
)
from ..ts_runtime import TsExtensionInvocationError, invoke_ts_module_export
from .outbound import LARK_POST_REQUEST_MAX_BYTES, LarkOutboundTextError

_TS_BOT_SCOPES = "packages/loopx-lark/src/bot-scopes.ts"
_TS_MARKDOWN_POST = "packages/loopx-lark/src/markdown-post.ts"
_TS_CARD_TEMPLATES = "packages/loopx-lark/src/card-templates.ts"
_TS_GOAL_CHANNEL = "packages/loopx-lark/src/goal-channel-contract.ts"
_TS_EXPLORE = "packages/loopx-lark/src/explore-projection.ts"

DEFAULT_MAX_MARKDOWN_CHARS = 3600
DEFAULT_TITLE_MAX_CHARS = 72
DEFAULT_FOOTER_MAX_CHARS = 96
DEFAULT_TRUNCATION_SUFFIX = "\n\n...truncated."
MESSAGE_ID_RE = re.compile(r"\bom_[A-Za-z0-9_]+\b")
PRESET_CARD_TEMPLATE_SCHEMA_VERSION = "loopx_lark_card_template_v0"
TEAM_PLAN_CARD_ACTION_SCHEMA_VERSION = "loopx_team_plan_card_action_v0"

BOARD_STYLE_AUTO_FLOW = "auto_flow"
BOARD_STYLE_SEMANTIC_LANE_COLUMNS = "semantic_lane_columns"
BOARD_STYLES = frozenset({BOARD_STYLE_AUTO_FLOW, BOARD_STYLE_SEMANTIC_LANE_COLUMNS})
_GOAL_ID_FIELD = "LoopX Goal ID"
_RESULT_ID_FIELD = "LoopX Result ID"


def _rpc(module: str, export: str, payload: Mapping[str, Any]) -> Any:
    try:
        return invoke_ts_module_export(module, export, dict(payload))
    except TsExtensionInvocationError as exc:
        if exc.error_type == "LarkOutboundTextError":
            raise LarkOutboundTextError(exc.error_message) from None
        if exc.error_type == "ActionConflictError":
            raise ActionConflictError(exc.error_message) from None
        if exc.error_type in {"ValueError", "TypeError"}:
            raise ValueError(exc.error_message) from None
        raise


def _check_finite(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("payload value must be a finite number")
    if isinstance(value, Mapping):
        return {str(k): _check_finite(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_check_finite(v) for v in value]
    return value


# --- bot-scopes.ts ---
_SCOPE_EXPORTS = {f"{key.upper()}_BOT_SCOPES": key for key in ("core", "inbox", "sink", "recommended")}


def recommended_bot_scope_apply_url(app_id: str, host: str = "open.larkoffice.com") -> str:
    return cast(str, _rpc(_TS_BOT_SCOPES, "botScopesRpcDispatch", {"op": "apply_url", "appId": app_id, "host": host}))


# --- goal-channel-contract.ts ---
def goal_channel_delivery_route(
    goal_id: object, resolve_goal_channel: Callable[[str], Mapping[str, Any]]
) -> dict[str, Any]:
    safe_id = cast(str, _rpc(_TS_GOAL_CHANNEL, "goalChannelContractRpcDispatch", {"op": "validate_goal_id", "goalId": goal_id}))
    binding = dict(resolve_goal_channel(safe_id))
    return cast(dict[str, Any], _rpc(_TS_GOAL_CHANNEL, "goalChannelContractRpcDispatch", {"op": "validate_route", "goalId": safe_id, "binding": binding}))


def goal_channel_binding_digest(binding: Mapping[str, Any]) -> str:
    return cast(str, _rpc(_TS_GOAL_CHANNEL, "goalChannelContractRpcDispatch", {"op": "binding_digest", "binding": dict(binding)}))


# --- markdown-post.ts ---
def normalize_lark_markdown_emphasis(text: str) -> str:
    return cast(str, _rpc(_TS_MARKDOWN_POST, "markdownPostRpcDispatch", {"op": "normalize_emphasis", "text": text}))


def lark_markdown_post_content(text: str, *, image_keys: tuple[str, ...] = ()) -> str:
    return cast(str, _rpc(_TS_MARKDOWN_POST, "markdownPostRpcDispatch", {"op": "post_content", "text": text, "imageKeys": list(image_keys)}))


def lark_markdown_preview_matches(
    *, text: str, payload: Mapping[str, Any], attachment_keys: tuple[str, ...] = (), image_keys: tuple[str, ...] = ()
) -> bool:
    return bool(_rpc(_TS_MARKDOWN_POST, "markdownPostRpcDispatch", {
        "op": "preview_matches", "text": text, "payload": dict(payload),
        "attachmentKeys": list(attachment_keys), "imageKeys": list(image_keys),
    }))


def lark_markdown_readback_attachment_keys(
    *, text: str, message: Mapping[str, Any], attachment_keys: tuple[str, ...] = (),
    attachment_names: tuple[str, ...] = (), image_keys: tuple[str, ...] = (),
) -> tuple[str, ...] | None:
    res = _rpc(_TS_MARKDOWN_POST, "markdownPostRpcDispatch", {
        "op": "readback_attachment_keys", "text": text, "message": dict(message),
        "attachmentKeys": list(attachment_keys), "attachmentNames": list(attachment_names), "imageKeys": list(image_keys),
    })
    return tuple(res) if isinstance(res, list) else None


def lark_markdown_readback_matches(
    *, text: str, message: Mapping[str, Any], attachment_keys: tuple[str, ...] = (),
    attachment_names: tuple[str, ...] = (), image_keys: tuple[str, ...] = (),
) -> bool:
    return bool(_rpc(_TS_MARKDOWN_POST, "markdownPostRpcDispatch", {
        "op": "readback_matches", "text": text, "message": dict(message),
        "attachmentKeys": list(attachment_keys), "attachmentNames": list(attachment_names), "imageKeys": list(image_keys),
    }))


def post_request_bytes(text: str, template: Mapping[str, Any]) -> int:
    return int(_rpc(_TS_MARKDOWN_POST, "markdownPostRpcDispatch", {"op": "post_request_bytes", "text": text, "template": dict(template)}))


def split_lark_markdown_posts(text: str, template: Mapping[str, Any]) -> list[str]:
    return cast(list[str], _rpc(_TS_MARKDOWN_POST, "markdownPostRpcDispatch", {
        "op": "split_posts", "text": text, "template": dict(template), "maxBytes": LARK_POST_REQUEST_MAX_BYTES,
    }))


# --- card-templates.ts (reply cards, preset templates, triage cards, team plan) ---
@dataclass(frozen=True)
class PresetCardFieldSpec:
    name: str
    required: bool
    summary: str

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "required": self.required, "summary": self.summary}


@dataclass(frozen=True)
class PresetCardTemplateSpec:
    template_id: str
    title: str
    header_template: str
    summary: str
    use_cases: tuple[str, ...]
    fields: tuple[PresetCardFieldSpec, ...]
    example_payload: Mapping[str, Any]

    def to_dict(self, *, include_example: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "template_id": self.template_id, "title": self.title, "header_template": self.header_template,
            "summary": self.summary, "use_cases": list(self.use_cases), "fields": [f.to_dict() for f in self.fields],
        }
        if include_example:
            data["example_payload"] = dict(self.example_payload)
        return data


def _preset_spec(raw: Mapping[str, Any]) -> PresetCardTemplateSpec:
    return PresetCardTemplateSpec(
        template_id=str(raw["template_id"]), title=str(raw["title"]), header_template=str(raw["header_template"]),
        summary=str(raw["summary"]), use_cases=tuple(str(u) for u in raw.get("use_cases", ())),
        fields=tuple(PresetCardFieldSpec(str(f["name"]), bool(f["required"]), str(f["summary"])) for f in raw.get("fields", ())),
        example_payload=dict(raw.get("example_payload") or {}),
    )


def __getattr__(name: str) -> Any:
    # Importing a transport must not start Node or load unrelated catalogs.
    if name == "PRESET_CARD_TEMPLATES":
        globals()[name] = {
            item["template_id"]: _preset_spec(item)
            for item in list_preset_card_templates(include_examples=True)
        }
    elif name in _SCOPE_EXPORTS:
        bundles = _rpc(_TS_BOT_SCOPES, "botScopesRpcDispatch", {"op": "bundles"})
        for attribute, key in _SCOPE_EXPORTS.items():
            globals()[attribute] = tuple(bundles[key])
    else:
        raise AttributeError(name)
    return globals()[name]


def compact_markdown(text: object, *, max_chars: int = DEFAULT_MAX_MARKDOWN_CHARS, suffix: str = DEFAULT_TRUNCATION_SUFFIX) -> str:
    return cast(str, _rpc(_TS_CARD_TEMPLATES, "cardTemplatesRpcDispatch", {"op": "compact_markdown", "text": text, "maxChars": max_chars, "suffix": suffix}))


def compact_plain_text(text: object, *, max_chars: int = DEFAULT_TITLE_MAX_CHARS) -> str:
    return cast(str, _rpc(_TS_CARD_TEMPLATES, "cardTemplatesRpcDispatch", {"op": "compact_plain_text", "text": text, "maxChars": max_chars}))


def build_lark_markdown_reply_card(
    markdown: object, *, title: str = "LoopX result", template: str = "blue",
    footer: str | None = None, max_markdown_chars: int = DEFAULT_MAX_MARKDOWN_CHARS,
) -> dict[str, Any]:
    return cast(dict[str, Any], _rpc(_TS_CARD_TEMPLATES, "cardTemplatesRpcDispatch", {
        "op": "build_markdown_reply_card", "markdown": markdown, "title": title,
        "template": template, "footer": footer, "maxMarkdownChars": max_markdown_chars,
    }))


def extract_reply_message_id(output: object, *, parent_message_id: str | None = None) -> str | None:
    return cast(str | None, _rpc(_TS_CARD_TEMPLATES, "cardTemplatesRpcDispatch", {"op": "extract_reply_message_id", "output": output, "parentMessageId": parent_message_id}))


def sanitize_lark_md_text(text: object) -> str:
    return cast(str, _rpc(_TS_CARD_TEMPLATES, "cardTemplatesRpcDispatch", {"op": "sanitize_lark_md", "text": text}))


def list_preset_card_templates(*, include_examples: bool = False) -> list[dict[str, Any]]:
    return cast(list[dict[str, Any]], _rpc(_TS_CARD_TEMPLATES, "cardTemplatesRpcDispatch", {"op": "list_presets", "includeExamples": include_examples}))


def get_preset_card_template(template_id: str) -> PresetCardTemplateSpec:
    return _preset_spec(cast(Mapping[str, Any], _rpc(_TS_CARD_TEMPLATES, "cardTemplatesRpcDispatch", {"op": "get_preset", "templateId": str(template_id or "")})))


def render_preset_card_template(template_id: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise ValueError("card template payload must be a JSON object")
    return cast(dict[str, Any], _rpc(_TS_CARD_TEMPLATES, "cardTemplatesRpcDispatch", {
        "op": "render_preset", "templateId": str(template_id or ""), "payload": _check_finite(dict(payload)),
    }))


def steward_triage_without_buttons(card: Mapping[str, Any], *, query_result: bool = False) -> dict[str, Any]:
    return cast(dict[str, Any], _rpc(_TS_CARD_TEMPLATES, "cardTemplatesRpcDispatch", {"op": "triage_without_buttons", "card": dict(card), "queryResult": query_result}))


def build_steward_triage_card(
    projection: Mapping[str, Any] | None = None,
    *,
    operation: str = "query",
    callback: Mapping[str, str] | None = None,
    focus: str = "",
    goal: str | None = None,
    projects: Sequence[str] = (),
    offset: str = "0",
) -> dict[str, Any]:
    return cast(dict[str, Any], _rpc(_TS_CARD_TEMPLATES, "cardTemplatesRpcDispatch", {
        "op": "triage_card", "operation": operation, "projection": projection,
        "callback": callback, "focus": focus, "goal": goal, "projects": list(projects), "offset": offset,
    }))


def _team_plan_frame(proposal: Mapping[str, Any]) -> dict[str, Any]:
    plan = effect_runtime_result("presentation.action_review_plan.compile", {"proposal": proposal})
    frame = plan.get("reviewCardFrame") if isinstance(plan, Mapping) else None
    if (
        not isinstance(frame, Mapping)
        or frame.get("schemaVersion") != "review_card_frame_v0"
        or frame.get("actionKind") != "team.plan"
        or frame.get("proposalId") != proposal.get("proposal_id")
        or frame.get("stateFingerprint") != proposal.get("expected_state_fingerprint")
    ):
        raise ValueError("team plan review frame is unavailable")
    return dict(frame)


def build_team_plan_review_card(proposal: Mapping[str, Any], *, audience_id: str) -> dict[str, Any]:
    return cast(dict[str, Any], _rpc(_TS_CARD_TEMPLATES, "cardTemplatesRpcDispatch", {"op": "team_plan_review_card", "frame": _team_plan_frame(proposal), "audienceId": audience_id}))


def build_team_plan_result_card(proposal: Mapping[str, Any]) -> dict[str, Any]:
    return cast(dict[str, Any], _rpc(_TS_CARD_TEMPLATES, "cardTemplatesRpcDispatch", {"op": "team_plan_result_card", "frame": _team_plan_frame(proposal)}))


# --- explore-projection.ts ---
@dataclass(frozen=True)
class ExploreBoardStyle:
    name: str
    renderer: str
    source_key: str
    input_format: str
    extension: str


def _board_style_obj(raw: Mapping[str, Any]) -> ExploreBoardStyle:
    return ExploreBoardStyle(
        name=str(raw["name"]), renderer=str(raw["renderer"]), source_key=str(raw["source_key"]),
        input_format=str(raw["input_format"]), extension=str(raw["extension"]),
    )


def _node_record_values(node: Mapping[str, Any], *, goal_id: str, source_id: str) -> dict[str, Any]:
    return cast(dict[str, Any], _rpc(_TS_EXPLORE, "exploreProjectionRpcDispatch", {"op": "node_record_values", "node": dict(node), "goalId": goal_id, "sourceId": source_id}))


def _edge_record_values(edge: Mapping[str, Any], *, goal_id: str, source_id: str) -> dict[str, Any]:
    return cast(dict[str, Any], _rpc(_TS_EXPLORE, "exploreProjectionRpcDispatch", {"op": "edge_record_values", "edge": dict(edge), "goalId": goal_id, "sourceId": source_id}))


def _finding_record_values(finding: Mapping[str, Any], *, goal_id: str, source_id: str) -> dict[str, Any]:
    return cast(dict[str, Any], _rpc(_TS_EXPLORE, "exploreProjectionRpcDispatch", {"op": "finding_record_values", "finding": dict(finding), "goalId": goal_id, "sourceId": source_id}))


def explore_board_style(name: str) -> ExploreBoardStyle:
    return _board_style_obj(cast(Mapping[str, Any], _rpc(_TS_EXPLORE, "exploreProjectionRpcDispatch", {"op": "board_style", "name": name})))


def resolve_explore_board_style(visual_sink: Mapping[str, Any]) -> ExploreBoardStyle:
    return _board_style_obj(cast(Mapping[str, Any], _rpc(_TS_EXPLORE, "exploreProjectionRpcDispatch", {"op": "resolve_board_style", "visualSink": dict(visual_sink)})))


def resolve_explore_board_style_update(requested_style: str | None, existing_sink: Mapping[str, Any]) -> ExploreBoardStyle:
    return _board_style_obj(cast(Mapping[str, Any], _rpc(_TS_EXPLORE, "exploreProjectionRpcDispatch", {"op": "resolve_board_style_update", "requestedStyle": requested_style, "existingSink": dict(existing_sink)})))


def summarize_explore_visual_sync(
    *, views: Mapping[str, Mapping[str, Any]], configured_roles: list[str], recommended_roles: list[str], execute: bool
) -> dict[str, Any]:
    return cast(dict[str, Any], _rpc(_TS_EXPLORE, "exploreProjectionRpcDispatch", {
        "op": "summarize_visual_sync", "views": {k: dict(v) for k, v in views.items()},
        "configuredRoles": list(configured_roles), "recommendedRoles": list(recommended_roles), "execute": execute,
    }))


def board_source_with_delivery_marker(source: str, marker: str, *, style: ExploreBoardStyle) -> str:
    return cast(str, _rpc(_TS_EXPLORE, "exploreProjectionRpcDispatch", {"op": "board_source_with_marker", "source": source, "marker": marker, "inputFormat": style.input_format}))


def cross_role_stage_token_conflict_delivery(
    *, bundle: Mapping[str, Any], visual_sinks: Mapping[str, Any], requested_roles: list[str],
    active_roles: list[str], execute: bool, schema_version: str,
) -> dict[str, Any] | None:
    return cast(dict[str, Any] | None, _rpc(_TS_EXPLORE, "exploreProjectionRpcDispatch", {
        "op": "cross_role_stage_token_conflict", "bundle": dict(bundle),
        "visualSinks": {k: dict(v) if isinstance(v, Mapping) else v for k, v in visual_sinks.items()},
        "requestedRoles": list(requested_roles), "activeRoles": list(active_roles),
        "execute": execute, "schemaVersion": schema_version,
    }))


def finalize_visual_role_results(results: Mapping[str, dict[str, Any]], *, execute: bool) -> None:
    updated = cast(dict[str, dict[str, Any]], _rpc(_TS_EXPLORE, "exploreProjectionRpcDispatch", {
        "op": "finalize_visual_role_results", "results": {k: dict(v) for k, v in results.items()}, "execute": execute,
    }))
    for role, row in updated.items():
        if role in results:
            results[role].update(row)


def resolve_explore_source_registry(
    *, registry_path: Path, goal_id: str, runtime_root_override: str | None = None
) -> tuple[Path, dict[str, Any]]:
    route = resolve_goal_source_runtime_route(
        registry_path=registry_path, goal_id=goal_id, runtime_root_override=runtime_root_override
    )
    return Path(str(route["source_registry"])), compact_goal_source_runtime_route(route)


def source_projection_coverage_guard(
    *, local: Mapping[str, Any], projection: Mapping[str, Any], goal_id: str
) -> dict[str, Any]:
    return cast(dict[str, Any], _rpc(_TS_EXPLORE, "exploreProjectionRpcDispatch", {
        "op": "source_projection_coverage_guard", "local": dict(local), "projection": dict(projection), "goalId": goal_id,
    }))
