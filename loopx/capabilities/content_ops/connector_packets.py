from __future__ import annotations

import ipaddress
from collections.abc import Mapping
from http.client import HTTPMessage
from typing import IO
from urllib.error import HTTPError, URLError
from urllib.parse import SplitResult, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from loopx.control_plane.runtime.time import now_utc_iso

from .schemas import (
    CONNECTOR_TRIAL_SCHEMA_VERSION,
    CONTENT_OPS_CHATVIEW_CONNECTOR_REPORT_SCHEMA_VERSION,
    CONTENT_OPS_CONNECTOR_RUNTIME_POLICY_SCHEMA_VERSION,
    CONTENT_OPS_PRIVATE_CONNECTOR_GATE_PACKET_SCHEMA_VERSION,
    CONTENT_OPS_PRIVATE_CONNECTOR_OWNER_GATE_SCHEMA_VERSION,
    CONTENT_OPS_PUBLIC_HANDLE_OBSERVATION_PACKET_SCHEMA_VERSION,
    CONTENT_OPS_PUBLIC_HANDLE_OBSERVATION_SCHEMA_VERSION,
    SOURCE_ITEM_SCHEMA_VERSION,
)


ALLOWED_FRESHNESS = {"fresh", "stale", "unknown"}
ALLOWED_CONNECTOR_ACCESS_MODES = {
    "public_metadata_only", "private_metadata_only", "synthetic_fixture_only",
}


def _require_text(value: object, label: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{label} is required")
    return text


def _require_choice(value: str, allowed: set[str], label: str) -> str:
    if value not in allowed:
        raise ValueError(f"{label} must be one of {sorted(allowed)}")
    return value


def _non_negative_int(value: object, label: str) -> int:
    if not isinstance(value, (int, float, str)):
        raise ValueError(f"{label} must be an integer")
    count = int(value)
    if count < 0:
        raise ValueError(f"{label} must be non-negative")
    return count


def _normalise_api_path_counts(values: Mapping[str, object] | None) -> dict[str, int]:
    counts: dict[str, int] = {}
    for raw_path, raw_count in (values or {}).items():
        path = str(raw_path or "").strip()
        if not path.startswith("/api/"):
            raise ValueError("ChatView API path counts must use /api/ path classes")
        counts[path] = _non_negative_int(raw_count, f"api path count for {path}")
    return dict(sorted(counts.items()))


def _normalise_public_https_url(url: str) -> tuple[str, SplitResult]:
    parsed = urlsplit(str(url or "").strip())
    if parsed.scheme != "https":
        raise ValueError("public handle observation requires an https URL")
    if parsed.username or parsed.password:
        raise ValueError("public handle URL must not include credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("public handle URL must not include query or fragment data")

    host = parsed.hostname
    if not host:
        raise ValueError("public handle URL must include a host")
    lowered_host = host.lower().rstrip(".")
    if lowered_host in {"localhost"} or lowered_host.endswith((".localhost", ".local")):
        raise ValueError("public handle URL must not target localhost or local hosts")
    if parsed.port not in (None, 443):
        raise ValueError("public handle URL must use the default https port")

    try:
        address = ipaddress.ip_address(lowered_host.strip("[]"))
    except ValueError:
        address = None
    if address is not None and (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    ):
        raise ValueError("public handle URL must not target private or local addresses")

    path = parsed.path or "/"
    normalised = urlunsplit(("https", parsed.netloc, path, "", ""))
    return normalised, parsed._replace(path=path, query="", fragment="")


class _NoFollowPublicHandleRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, req: Request, fp: IO[bytes], code: int, msg: str, headers: HTTPMessage, newurl: str,
    ) -> Request | None:
        _normalise_public_https_url(newurl)
        return None


def _public_handle_attribution(parsed: SplitResult) -> str:
    return f"{parsed.hostname}{parsed.path.rstrip('/') or '/'}"


def _metadata_source_item(
    *,
    source_item_id: str,
    source_kind: str,
    source_status: str,
    freshness: str,
    terms_note: str,
    attribution: str,
    summary: str,
    extra_key: str,
    extra_value: Mapping[str, object],
) -> dict[str, object]:
    return {
        "schema_version": SOURCE_ITEM_SCHEMA_VERSION,
        "source_item_id": source_item_id,
        "source_kind": source_kind,
        "source_status": source_status,
        "freshness": freshness,
        "terms_note": terms_note,
        "allowed_use": "metadata_only",
        "attribution": attribution,
        "summary": summary,
        extra_key: dict(extra_value),
    }


def _packet_envelope(
    *,
    ok: bool,
    schema_version: str,
    mode: str,
    next_safe_action: object,
    external_reads_performed: bool = False,
    include_private_content_flag: bool = True,
    extra_flags: Mapping[str, object] | None = None,
    **fields: object,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "ok": ok,
        "schema_version": schema_version,
        "mode": mode,
        **fields,
        "external_reads_performed": external_reads_performed,
        "external_writes_performed": False,
        "private_source_bodies_read": False,
    }
    if include_private_content_flag:
        payload["private_source_content_read"] = False
    payload["autopublish_allowed"] = False
    if extra_flags:
        payload.update(extra_flags)
    payload["next_safe_action"] = next_safe_action
    return payload


def build_content_ops_connector_runtime_policy(
    *,
    connector_id: str,
    connector_name: str,
    access_mode: str,
    connector_url: str | None = None,
) -> dict[str, object]:
    """Build the runtime policy that keeps connector runs inside source bounds."""

    _require_choice(access_mode, ALLOWED_CONNECTOR_ACCESS_MODES, "access_mode")
    base: dict[str, object] = {
        "schema_version": CONTENT_OPS_CONNECTOR_RUNTIME_POLICY_SCHEMA_VERSION,
        "connector_id": connector_id,
        "connector_name": connector_name,
        "access_mode": access_mode,
    }
    if access_mode == "public_metadata_only":
        return {
            **base,
            "safe_default": "head_only_metadata_probe",
            "browser_open_allowed_before_gate": False,
            "browser_open_risk": (
                "public browser pages can autoload timelines, post text, media, "
                "video streams, analytics, and engagement counters"
            ),
            "allowed_probe_methods": ["HEAD"],
            "allowed_before_approval": [
                "verify URL and host",
                "read response status and content-type headers",
                "record attribution and freshness metadata",
            ],
            "forbidden_before_approval": [
                "timeline body capture", "media download", "login-gated reads",
                "posting or engagement actions",
            ],
        }
    if access_mode == "private_metadata_only":
        return {
            **base,
            "connector_url": connector_url,
            "safe_default": "gate_projection_only",
            "browser_open_allowed_before_gate": False,
            "browser_open_risk": (
                "the default web app route may autoload private-source message "
                "lists or message-detail APIs before an agent can intervene"
            ),
            "allowed_probe_methods": [],
            "allowed_before_approval": [
                "store this compact gate packet", "display the owner question",
                "prepare fixture-only smoke coverage",
            ],
            "forbidden_url_path_prefixes_before_approval": [
                "/api/messages", "/api/reports", "/api/channel-state",
            ],
            "forbidden_before_approval": [
                "browser-opening the default private connector route",
                "private source content read", "message-list API calls",
                "message-detail API calls", "derived report ingestion",
                "source quote", "source summary", "external posting", "autopublish",
            ],
        }
    return {
        **base,
        "safe_default": "fixture_only",
        "browser_open_allowed_before_gate": False,
        "allowed_before_approval": ["fixture-only validation"],
        "forbidden_before_approval": ["external reads", "external writes"],
    }


def build_content_ops_public_handle_observation_packet(
    *,
    url: str,
    source_item_id: str,
    surface: str = "x_public_feed",
    source_kind: str = "x_public_profile_handle",
    freshness: str = "fresh",
    terms_note: str | None = None,
    timeout_seconds: float = 10.0,
    fetch: bool = True,
) -> dict[str, object]:
    """Observe a public handle as a metadata-only ``source_item_v0`` record.

    The live path issues at most one HEAD request. It never reads response
    content, sends cookies, logs in, posts, or follows redirects.
    """

    clean_source_item_id = _require_text(source_item_id, "source_item_id")
    _require_choice(freshness, ALLOWED_FRESHNESS, "freshness")
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")

    normalised_url, parsed_url = _normalise_public_https_url(url)
    effective_terms_note = terms_note or (
        "public metadata-only handle observation; no login, body capture, posting, or private source use"
    )
    observation: dict[str, object] = {
        "schema_version": CONTENT_OPS_PUBLIC_HANDLE_OBSERVATION_SCHEMA_VERSION,
        "surface": surface,
        "input_url": normalised_url,
        "url_effective": normalised_url,
        "url_host": parsed_url.hostname,
        "url_path": parsed_url.path,
        "http_method": "HEAD" if fetch else "none",
        "http_status": None,
        "content_type": None,
        "redirect_location": None,
        "content_bytes_read": 0,
        "external_write_performed": False,
        "login_used": False,
        "cookies_sent": False,
        "private_source_content_read": False,
        "autopublish_allowed": False,
    }

    if fetch:
        request = Request(
            normalised_url,
            headers={"User-Agent": "loopx-content-ops-public-handle-metadata/0.1"},
            method="HEAD",
        )
        opener = build_opener(_NoFollowPublicHandleRedirect)
        response = None
        try:
            response = opener.open(request, timeout=timeout_seconds)
            observation["http_status"] = response.getcode()
            observation["url_effective"] = response.geturl()
            observation["content_type"] = response.headers.get("Content-Type")
        except HTTPError as exc:
            observation["http_status"] = exc.code
            observation["url_effective"] = exc.geturl()
            observation["content_type"] = exc.headers.get("Content-Type")
            location = exc.headers.get("Location")
            if location:
                redirect_url = urljoin(normalised_url, location)
                _normalise_public_https_url(redirect_url)
                observation["redirect_location"] = redirect_url
        except URLError as exc:
            raise RuntimeError(f"public handle HEAD observation failed: {exc.reason}") from exc
        finally:
            if response is not None:
                response.close()
        _normalise_public_https_url(str(observation["url_effective"]))
    else:
        observation["observation_status"] = "not_fetched"

    source_item = _metadata_source_item(
        source_item_id=clean_source_item_id,
        source_kind=source_kind,
        source_status="public",
        freshness=freshness,
        terms_note=effective_terms_note,
        attribution=_public_handle_attribution(parsed_url),
        summary=(
            "Public handle observed as metadata-only; no source content was "
            "captured and no external write was attempted."
        ),
        extra_key="observation",
        extra_value=observation,
    )
    runtime_policy = build_content_ops_connector_runtime_policy(
        connector_id=f"{surface}_{source_kind}",
        connector_name="public handle browser connector",
        access_mode="public_metadata_only",
        connector_url=normalised_url,
    )
    return _packet_envelope(
        ok=True,
        schema_version=CONTENT_OPS_PUBLIC_HANDLE_OBSERVATION_PACKET_SCHEMA_VERSION,
        mode="content-ops-observe-public-handle",
        external_reads_performed=bool(fetch),
        surface=surface,
        source_item=source_item,
        source_item_schema_version=SOURCE_ITEM_SCHEMA_VERSION,
        observation=observation,
        runtime_policy=runtime_policy,
        extra_flags={"external_read_kind": "http_head" if fetch else "none", "promotion_target": "source_item_v0"},
        next_safe_action=(
            "promote the compact source_item_v0 into content_ops_surface_v0 "
            "only after attribution and allowed_use remain metadata_only"
        ),
    )


def build_content_ops_private_connector_gate_packet(
    *,
    connector_id: str = "chatlog_alpha_chatview",
    connector_name: str = "chatlog-alpha/chatview",
    surface: str = "wechat_private_archive",
    proposed_source_item_id: str = "source_wechat_metadata_signal_001",
    source_kind: str = "wechat_private_connector_metadata",
    owner_label: str = "WeChat archive owner",
    freshness: str = "unknown",
) -> dict[str, object]:
    """Project a concrete owner gate before private connector intake.

    This packet is a routing artifact only. It does not connect to private
    sources, read source content, quote material, or authorize publication.
    """

    clean_connector_id = _require_text(connector_id, "connector_id")
    clean_source_item_id = _require_text(proposed_source_item_id, "proposed_source_item_id")
    _require_choice(freshness, ALLOWED_FRESHNESS, "freshness")
    clean_connector_name = str(connector_name).strip()
    clean_owner_label = str(owner_label).strip()

    gate_id = f"owner_gate_{clean_connector_id}"
    runtime_policy = build_content_ops_connector_runtime_policy(
        connector_id=clean_connector_id,
        connector_name=clean_connector_name,
        access_mode="private_metadata_only",
        connector_url="https://chatview.zaynjarvis.com/" if clean_connector_id == "chatlog_alpha_chatview" else None,
    )
    gate: dict[str, object] = {
        "schema_version": CONTENT_OPS_PRIVATE_CONNECTOR_OWNER_GATE_SCHEMA_VERSION,
        "gate_id": gate_id,
        "connector_id": clean_connector_id,
        "connector_name": clean_connector_name,
        "surface": surface,
        "status": "blocked_until_user_approval",
        "approval_required": True,
        "owner_label": clean_owner_label,
        "requested_decision": "approve_metadata_only_intake_or_reject",
        "approval_options": [
            "approve metadata-only intake", "reject connector intake", "request a narrower source handle",
        ],
        "forbidden_until_approved": [
            "source content read", "source quote", "source summary", "external posting", "autopublish",
        ],
        "allowed_before_approval": [
            "store this compact gate packet", "display the owner question", "prepare fixture-only smoke coverage",
        ],
        "runtime_policy": runtime_policy,
    }
    source_item = _metadata_source_item(
        source_item_id=clean_source_item_id,
        source_kind=source_kind,
        source_status="private_needs_review",
        freshness=freshness,
        terms_note=(
            "private connector metadata-only placeholder; owner approval is "
            "required before any source content read, quote, summary, or publication"
        ),
        attribution=f"{clean_owner_label} via {clean_connector_name}",
        summary=(
            "Private connector is represented only as an owner-gated metadata "
            "signal; no source content was read or copied."
        ),
        extra_key="owner_gate",
        extra_value=gate,
    )
    user_todo_projection: dict[str, object] = {
        "role": "user",
        "action_kind": "content_ops_private_connector_owner_gate",
        "title": (
            f"Approve, reject, or narrow metadata-only intake for {connector_name} "
            "before LoopX reads any private source content."
        ),
        "gate_id": gate_id,
        "connector_id": clean_connector_id,
        "source_item_id": source_item["source_item_id"],
        "validation_surface": "owner decision recorded before private source use",
    }
    return _packet_envelope(
        ok=True,
        schema_version=CONTENT_OPS_PRIVATE_CONNECTOR_GATE_PACKET_SCHEMA_VERSION,
        mode="content-ops-project-private-connector-gate",
        surface=surface,
        connector={
            "connector_id": clean_connector_id,
            "connector_name": clean_connector_name,
            "access_mode": "private_metadata_only",
            "source_status": "private_needs_review",
            "allowed_use": "metadata_only",
            "promotion_target": "source_item_v0_after_owner_gate",
        },
        owner_gate=gate,
        runtime_policy=runtime_policy,
        source_item=source_item,
        user_todo_projection=user_todo_projection,
        extra_flags={"owner_gate_required": True},
        next_safe_action=(
            "surface the projected owner gate; do not read private source content "
            "until an owner decision updates the gate"
        ),
    )


def build_content_ops_chatview_report_packet(
    *,
    channel_count: int,
    recent_record_count: int,
    report_count: int,
    api_request_count: int,
    api_path_counts: Mapping[str, object] | None = None,
    connector_url: str = "https://chatview.zaynjarvis.com/",
    source_item_id: str = "source_chatview_metadata_signal_001",
    owner_label: str = "ChatView owner",
    generated_at: str | None = None,
) -> dict[str, object]:
    """Build a public-safe ChatView report that remains aggregation-compatible."""

    channels = _non_negative_int(channel_count, "channel_count")
    recent_records = _non_negative_int(recent_record_count, "recent_record_count")
    reports = _non_negative_int(report_count, "report_count")
    api_requests = _non_negative_int(api_request_count, "api_request_count")
    path_counts = _normalise_api_path_counts(api_path_counts)
    clean_source_item_id = _require_text(source_item_id, "source_item_id")
    normalised_url, _parsed = _normalise_public_https_url(connector_url)

    operator_card = (
        f"{channels} channels, {recent_records} recent records, {reports} reports "
        "detected; private source use remains gated."
    )
    packet = build_content_ops_private_connector_gate_packet(
        connector_id="chatlog_alpha_chatview",
        connector_name="chatlog-alpha/chatview",
        surface="wechat_private_archive",
        proposed_source_item_id=clean_source_item_id,
        source_kind="wechat_private_connector_metadata",
        owner_label=owner_label,
        freshness="fresh",
    )
    source_item = packet.get("source_item")
    if isinstance(source_item, dict):
        source_item["summary"] = (
            f"ChatView metadata signal: {operator_card} No source body or response payload was saved."
        )
        source_item["terms_note"] = (
            "metadata-only ChatView connector report; owner approval is required "
            "before any source content read, quote, summary, or publication"
        )
    user_todo = packet.get("user_todo_projection")
    if isinstance(user_todo, dict):
        user_todo["title"] = (
            "Approve, reject, or narrow ChatView metadata use before LoopX reads "
            "any private source content."
        )
        user_todo["validation_surface"] = "owner decision recorded after reviewing the public-safe operator card"

    report: dict[str, object] = {
        "schema_version": CONTENT_OPS_CHATVIEW_CONNECTOR_REPORT_SCHEMA_VERSION,
        "generated_at": generated_at if generated_at is not None else now_utc_iso(),
        "connector_url": normalised_url,
        "operator_card": operator_card,
        "observed_shape": {
            "channel_count": channels,
            "recent_record_count": recent_records,
            "report_count": reports,
            "api_request_count": api_requests,
            "api_path_counts": path_counts,
        },
        "aggregation": {
            "aggregation_ready": True,
            "private_gate_packet_schema_version": CONTENT_OPS_PRIVATE_CONNECTOR_GATE_PACKET_SCHEMA_VERSION,
            "source_item_id": clean_source_item_id,
        },
        "boundary": {
            "source_bodies_saved": False,
            "response_payloads_saved": False,
            "external_write_performed": False,
            "autopublish_allowed": False,
        },
    }
    packet.update(
        _packet_envelope(
            ok=True,
            schema_version=CONTENT_OPS_PRIVATE_CONNECTOR_GATE_PACKET_SCHEMA_VERSION,
            mode="content-ops-project-chatview-report",
            chatview_report=report,
            operator_card=operator_card,
            aggregation_ready=True,
            next_safe_action=(
                "aggregate this private gate packet with public source packets, "
                "or ask the owner to approve a narrower ChatView source handle"
            ),
        )
    )
    return packet


def _require_packet_flag(payload: Mapping[str, object], key: str, expected: object) -> None:
    if payload.get(key) != expected:
        raise ValueError(f"packet {key} must be {expected!r}")


def _connector_trial_from_public_packet(
    packet: Mapping[str, object],
    source_item: Mapping[str, object],
    runtime_policy: Mapping[str, object],
    index: int,
) -> dict[str, object]:
    raw_observation = packet.get("observation")
    observation = raw_observation if isinstance(raw_observation, Mapping) else {}
    surface = str(packet.get("surface") or observation.get("surface") or "public_feed")
    source_item_id = str(source_item.get("source_item_id") or "").strip()
    if not source_item_id:
        raise ValueError("public handle packet source_item_id is required")
    return {
        "schema_version": CONNECTOR_TRIAL_SCHEMA_VERSION,
        "trial_id": f"trial_public_packet_{index + 1}",
        "surface": surface,
        "tool_hint": str(
            runtime_policy.get("connector_name") or "public metadata connector"
        ),
        "access_mode": "public_metadata_only",
        "source_status": str(source_item.get("source_status") or "public"),
        "freshness": str(source_item.get("freshness") or "unknown"),
        "allowed_use": str(source_item.get("allowed_use") or "metadata_only"),
        "trial_state": "metadata_packet_collected",
        "proposed_source_item_id": source_item_id,
        "terms_note": str(
            source_item.get("terms_note")
            or "metadata-only public source packet already collected"
        ),
        "promotion_target": "source_item_v0",
        "requires_user_gate": False,
        "external_write_allowed": False,
    }


def _connector_trial_from_private_gate_packet(
    packet: Mapping[str, object],
    source_item: Mapping[str, object],
    index: int,
) -> dict[str, object]:
    raw_connector = packet.get("connector")
    connector = raw_connector if isinstance(raw_connector, Mapping) else {}
    source_item_id = str(source_item.get("source_item_id") or "").strip()
    if not source_item_id:
        raise ValueError("private connector gate source_item_id is required")
    return {
        "schema_version": CONNECTOR_TRIAL_SCHEMA_VERSION,
        "trial_id": f"trial_private_gate_packet_{index + 1}",
        "surface": str(
            packet.get("surface") or connector.get("surface") or "private_archive"
        ),
        "tool_hint": str(
            connector.get("connector_name") or "private metadata connector"
        ),
        "access_mode": "private_metadata_only",
        "source_status": "private_needs_review",
        "freshness": str(source_item.get("freshness") or "unknown"),
        "allowed_use": "metadata_only",
        "trial_state": "needs_owner_gate",
        "proposed_source_item_id": source_item_id,
        "terms_note": str(
            source_item.get("terms_note")
            or "private connector metadata remains gated before source use"
        ),
        "promotion_target": "source_item_v0_after_owner_gate",
        "requires_user_gate": True,
        "external_write_allowed": False,
    }


def source_item_and_trial_from_public_packet(
    packet: Mapping[str, object],
    index: int,
) -> tuple[dict[str, object], dict[str, object]]:
    if (
        packet.get("schema_version")
        != CONTENT_OPS_PUBLIC_HANDLE_OBSERVATION_PACKET_SCHEMA_VERSION
    ):
        raise ValueError(
            "public packet schema_version must be "
            "content_ops_public_handle_observation_packet_v0"
        )
    _require_packet_flag(packet, "ok", True)
    _require_packet_flag(packet, "external_writes_performed", False)
    _require_packet_flag(packet, "private_source_content_read", False)
    _require_packet_flag(packet, "autopublish_allowed", False)
    raw_runtime_policy = packet.get("runtime_policy")
    runtime_policy = raw_runtime_policy if isinstance(raw_runtime_policy, Mapping) else {}
    if runtime_policy.get("safe_default") != "head_only_metadata_probe":
        raise ValueError("public packet runtime policy must be HEAD-only")
    if runtime_policy.get("browser_open_allowed_before_gate") is not False:
        raise ValueError("public packet must not allow browser open before gate")
    source_item = packet.get("source_item")
    if not isinstance(source_item, Mapping):
        raise ValueError("public packet must include source_item")
    return dict(source_item), _connector_trial_from_public_packet(
        packet,
        source_item,
        runtime_policy,
        index,
    )


def source_item_and_trial_from_private_gate_packet(
    packet: Mapping[str, object],
    index: int,
) -> tuple[dict[str, object], dict[str, object]]:
    if (
        packet.get("schema_version")
        != CONTENT_OPS_PRIVATE_CONNECTOR_GATE_PACKET_SCHEMA_VERSION
    ):
        raise ValueError(
            "private gate packet schema_version must be "
            "content_ops_private_connector_gate_packet_v0"
        )
    _require_packet_flag(packet, "ok", True)
    _require_packet_flag(packet, "owner_gate_required", True)
    _require_packet_flag(packet, "external_reads_performed", False)
    _require_packet_flag(packet, "external_writes_performed", False)
    _require_packet_flag(packet, "private_source_content_read", False)
    _require_packet_flag(packet, "autopublish_allowed", False)
    raw_runtime_policy = packet.get("runtime_policy")
    runtime_policy = raw_runtime_policy if isinstance(raw_runtime_policy, Mapping) else {}
    if runtime_policy.get("safe_default") != "gate_projection_only":
        raise ValueError("private packet runtime policy must be gate-only")
    if runtime_policy.get("browser_open_allowed_before_gate") is not False:
        raise ValueError("private packet must not allow browser open before gate")
    source_item = packet.get("source_item")
    if not isinstance(source_item, Mapping):
        raise ValueError("private gate packet must include source_item")
    return dict(source_item), _connector_trial_from_private_gate_packet(
        packet,
        source_item,
        index,
    )
